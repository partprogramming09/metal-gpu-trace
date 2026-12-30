"""Measures a pull request on this Mac: python3 -I tools/measure_pr.py PR [--rounds 2] [--api d3d11 --wine DIR --prefix DIR]

Records the same test program with the recorder of the pull request (B) and with the one of the commit it starts from (A),
in the order A B B A, and says whether the numbers or the summary's keys differ. You start it: no GitHub runner is set up
on the Mac and nothing is sent to GitHub. It runs the pull request's code as you, so read the change first; one from a
fork is refused without --fork. Exits 0 when nothing differs, 1 when something does or the pull request cannot record,
2 when it could not be measured and 130 when you stop it."""
import argparse
import json
import os
import pathlib
import signal
import statistics
import subprocess
import sys
import tempfile
import traceback

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
# the program is the same on both sides, so any number that moves comes from the recorder. A separated range alone is not
# enough: four runs a side separate by chance about once in 35, for each metric
DIFFERENCE_PCT = 5
# one late frame in a whole recording is chance, however large a share of almost no stutter it is
LEAST_CHANGE = {"stutter_rate_pct": 1}
# written only when something happened during the run, or named after it: their absence says nothing of the recorder
BY_CHANCE = {"noisy_environment", "noisy_basis", "background_load", "unpresented", "gpu_unattributed"}
NAMED_BY_THE_RUN = {"causes", "by_operation", "gpu_performance_state_share", "thermal_state_share"}
# what a side may read from the environment: the tokens of the shell that starts this are not for a pull request's code
ENV_KEYS = ("HOME", "PATH", "TMPDIR", "USER", "LOGNAME", "LANG", "SHELL", "DEVELOPER_DIR")
STOP_S = 60  # for a recording to stop its program once told to
PROGRAM = """
import json, sys
src, name, api, wine = sys.argv[1:5]
sys.path.insert(0, src)
from metal_gpu_trace import workloads
workloads.tool_workload_fetch(name)
program, wine, args, env = workloads.workload_command(name, api, None, wine or None, "")
print("RESULT " + json.dumps({"program": str(program), "wine": wine and str(wine), "args": args, "env": env}))
"""
RECORD = """
import json, signal, sys
src, label, options = sys.argv[1:4]
stop = []
signal.signal(signal.SIGTERM, lambda *_: stop.append(1))  # the recorder then stops its program and frees its lock
sys.path.insert(0, src)
from metal_gpu_trace import paths, recording
# the side before call_context.py keeps `cancelled` in the recorder itself
getattr(recording, "call_context", recording).cancelled = lambda: bool(stop)
try:
    print("RESULT " + json.dumps(recording.record_new_summary(label, **json.loads(options))[0]))
except paths.ToolError as error:
    sys.exit(str(error))
"""


class CannotMeasure(Exception):
    """Why there is no answer: exit code 2."""


def run(*command, cwd=ROOT):
    """Returns the output of git or gh, or raises CannotMeasure with what it said."""
    try:
        done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CannotMeasure(f"{command[0]}: {error}") from None
    if done.returncode:
        raise CannotMeasure(f"{' '.join(command[:3])}: {done.stderr.strip()}")
    return done.stdout.strip()


def pull_request(number, fork=False):
    """Fetches the pull request and returns (the commit it starts from, its last commit)."""
    info = json.loads(run("gh", "pr", "view", str(number), "--json", "headRefOid,baseRefOid,isCrossRepository"))
    if info["isCrossRepository"] and not fork:
        raise CannotMeasure(f"#{number} comes from a fork, and measuring it runs its code on this Mac as you: read the change, then add --fork")
    # baseRefOid, not the branch: the branch of a merged pull request already holds it, or is gone
    run("git", "fetch", "--quiet", "origin", info["baseRefOid"], f"pull/{number}/head")
    head = info["headRefOid"]
    return run("git", "merge-base", info["baseRefOid"], head), head


def side(script, src, *args, out, timeout):
    """Runs `script` with the package in `src` and returns (its result, None) or (None, why it gave none)."""
    env = {key: os.environ[key] for key in ENV_KEYS if key in os.environ} | {"METAL_TRACE_OUT": str(out)}
    # a session of its own: a Ctrl-C would reach it too and end it before it stops the program it records
    child = subprocess.Popen([sys.executable, "-I", "-c", script, str(src), *args], env=env, cwd=out,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        stdout, stderr = child.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f"no answer in {timeout} s"
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.communicate(timeout=STOP_S)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.communicate()
    result = [line for line in stdout.splitlines() if line.startswith("RESULT ")]
    if child.returncode or not result:
        return None, (stderr.strip().splitlines() or ["it ended without a result"])[-1]
    return json.loads(result[-1][len("RESULT "):]), None


def keys(summary):
    """Returns the dotted names of a summary's keys that hold a value, at any depth: one that turned null is lost too."""
    return {name for key, value in summary.items() if value is not None and key not in BY_CHANCE
            for name in [key, *(f"{key}.{inner}" for inner in
                                (keys(value) if isinstance(value, dict) and key not in NAMED_BY_THE_RUN else ()))]}


def key_changes(a, b):
    """Returns (lost, added): keys in every summary of one side and in none of the other. One that comes and goes between
    equal runs, such as a noisy environment, is neither."""
    every, some = (lambda runs: set.intersection(*map(keys, runs))), (lambda runs: set.union(*map(keys, runs)))
    return sorted(every(a) - some(b)), sorted(every(b) - some(a))


def differences(metrics):
    """Returns the names of the metrics that only one side has, or whose ranges do not touch and that moved DIFFERENCE_PCT or more, in either direction."""
    def moved(name, m):
        change = abs(statistics.median(m["b"]) - statistics.median(m["a"]))
        return (m["verdict"] in ("better", "worse") and change >= LEAST_CHANGE.get(name, 0)
                and (m["effect_size_pct"] is None or abs(m["effect_size_pct"]) >= DIFFERENCE_PCT))
    return [name for name, m in metrics.items() if bool(m["a"]) != bool(m["b"]) or m["a"] and moved(name, m)]


def record_sides(trees, options, out, rounds, say=print):
    """Records A B B A `rounds` times and returns the run names of each side, or (None, why) when the pull request cannot
    record, twice, and the commit it starts from, tried in between, can."""
    runs = {"a": [], "b": []}
    timeout = options["seconds"] * 15 + 400

    def record(which, label):
        return side(RECORD, trees[which] / "src", label, json.dumps(options), out=out, timeout=timeout)
    for which in "abba" * rounds:
        label = f"{which}{len(runs[which]) + 1}"
        name, error = record(which, label)
        say(f"  {'base' if which == 'a' else 'PR  '} {name or error}", flush=True)
        if error and which == "a":
            raise CannotMeasure(f"the base cannot record here: {error}")
        if error:
            if base_error := record("a", "again")[1]:
                raise CannotMeasure(f"neither side can record here any more: {base_error}")
            name, error = record("b", f"{label}-again")
            say(f"  PR   {name or error}", flush=True)
        if error:
            return None, error
        runs[which].append(name)
    return runs, None


def too_short(base, pull):
    """Returns whether every recording of the pull request has fewer than 100 frames, given the frames of each side's
    recordings. Raises CannotMeasure when one of the base has, or only some of the pull request's: that is chance."""
    if min(base) < 100 or min(pull) < 100 <= max(pull):
        raise CannotMeasure(f"a recording has fewer than 100 frames (base {base}, PR {pull}): keep the program's window visible and measure again")
    return max(pull) < 100


def report(result, lost, added):
    """Returns the text of the answer and whether something differs."""
    width = max(24, *(len(" ".join(f"{v:.2f}" for v in m[s])) + 2 for m in result["metrics"].values() for s in "ab"))
    different = differences(result["metrics"])
    lines = [f"{'metric':<20}{'base':<{width}}{'PR':<{width}}verdict"]
    for name, m in result["metrics"].items():
        values = (" ".join(f"{v:.2f}" for v in m[s]) for s in "ab")
        lines.append(f"{name:<20}" + "".join(f"{v:<{width}}" for v in values) + ("DIFFERENT" if name in different else "same" if m["a"] else "no value"))
    lines += [f"summary keys lost: {', '.join(lost)}"] * bool(lost) + [f"summary keys added: {', '.join(added)}"] * bool(added)
    lines += [f"note: {result[key]}" for key in ("noisy_environment", "unpresented") if result.get(key)]
    return "\n".join(lines), bool(different or lost)


def measure(args):
    """Records both sides in temporary worktrees, prints the answer and returns the exit code; the worktrees go away."""
    from metal_gpu_trace import config, experiments
    base, head = pull_request(args.pr, args.fork)
    print(f"#{args.pr}: {head[:10]} against {base[:10]}, {4 * args.rounds} recordings of {args.seconds} s", flush=True)
    with tempfile.TemporaryDirectory(prefix="measure-pr-") as folder:
        folder = pathlib.Path(folder).resolve()
        out, trees = folder / "runs", {"a": folder / "base", "b": folder / "pr"}
        out.mkdir()
        try:
            for which, commit in (("a", base), ("b", head)):
                run("git", "worktree", "add", "--quiet", "--detach", str(trees[which]), commit)
            # the base picks the program: a pull request that names another archive must not change what is measured
            program, error = side(PROGRAM, trees["a"] / "src", "drawstress", args.api, args.wine or "", out=out, timeout=600)
            if error:
                raise CannotMeasure(error)
            program["env"] = " ".join(filter(None, [program["env"], args.env]))
            options = {**program, "seconds": args.seconds, **({"prefix": args.prefix} if args.prefix else {})}
            runs, error = record_sides(trees, options, out, args.rounds)
            if error:
                print(f"the pull request cannot record, and its base can: {error}")
                return 1
            config.reload({"METAL_TRACE_OUT": str(out)})
            summaries = [[json.loads((out / f"{name}.json").read_text(encoding="utf-8")) for name in runs[s]] for s in "ab"]
            result = experiments.ab_report("pr", "", "", runs)
            frames = [[(s.get("gpu") or {}).get("frames") or 0 for s in side] for side in summaries]
            short = too_short(*frames)
            text, different = report(result, *key_changes(*summaries))
            print(text)
            if short:
                print(f"frames: {frames[0]} in the base's recordings and {frames[1]} in the pull request's")
            return int(different or short)
        finally:
            for tree in trees.values():
                subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=ROOT, capture_output=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pr", type=int, help="the pull request's number")
    parser.add_argument("--rounds", type=int, default=2, choices=range(1, 6), help="times A B B A is recorded")
    parser.add_argument("--seconds", type=int, help="of each recording: 12, or 30 under Wine")
    parser.add_argument("--api", default="mtl", help="what drawstress runs: mtl, or d3d11, d3d11-x86, d3d12 with --wine")
    parser.add_argument("--wine", help="the Wine folder, for a Direct3D api")
    parser.add_argument("--prefix", help="its prefix; every program running in it is closed")
    parser.add_argument("--env", default="", help="NAME=VALUE pairs for the program")
    parser.add_argument("--fork", action="store_true", help="you read the change and accept running a fork's code")
    args = parser.parse_args(argv)
    if args.wine and not args.prefix:
        parser.error("--wine needs --prefix: at the end of each recording every program of that prefix is closed")
    # each side runs in another folder, where a relative path would name something else
    args.wine, args.prefix = (path and str(pathlib.Path(path).expanduser().resolve()) for path in (args.wine, args.prefix))
    args.seconds = args.seconds or (30 if args.wine else 12)
    try:
        return measure(args)
    except CannotMeasure as error:
        print(f"not measured: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("stopped: nothing was measured", file=sys.stderr)
        return 130
    except Exception:  # Python would exit 1, which here means that something differs
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(main())
