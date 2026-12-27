"""tools/measure_pr.py: what it refuses, what it calls different and what a pull request's code may see."""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import subprocess

from support import ROOT, posix_only

spec = importlib.util.spec_from_file_location("measure_pr", ROOT / "tools" / "measure_pr.py")
measure_pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(measure_pr)


@contextlib.contextmanager
def replaced(**names):
    before = {name: getattr(measure_pr, name) for name in names}
    for name, value in names.items():
        setattr(measure_pr, name, value)
    try:
        yield
    finally:
        for name, value in before.items():
            setattr(measure_pr, name, value)


def test_a_fork_is_refused_before_its_code_is_fetched(tmp_path):
    calls = []

    def run(*command, **_):
        calls.append(command[:2])
        return json.dumps({"headRefOid": "b" * 40, "baseRefOid": "a" * 40, "isCrossRepository": True})

    with replaced(run=run), contextlib.redirect_stderr(io.StringIO()) as said:
        assert measure_pr.main(["7"]) == 2
    assert calls == [("gh", "pr")] and "--fork" in said.getvalue()
    with replaced(run=run):
        measure_pr.pull_request(7, fork=True)
    assert ("git", "fetch") in calls


@posix_only("the command runs on a Mac")
def test_a_side_sees_no_token_and_says_why_it_failed(tmp_path):
    os.environ["MEASURE_PR_TOKEN"] = "secret"
    try:
        seen, error = measure_pr.side("import json, os; print('noise'); print('RESULT ' + json.dumps(dict(os.environ)))", tmp_path, out=tmp_path, timeout=30)
    finally:
        del os.environ["MEASURE_PR_TOKEN"]
    assert error is None and "MEASURE_PR_TOKEN" not in seen and seen["METAL_TRACE_OUT"] == str(tmp_path)
    for script, why in (("import sys; sys.exit('the screen is locked')", "the screen is locked"), ("pass", "it ended without a result")):
        assert measure_pr.side(script, tmp_path, out=tmp_path, timeout=30) == (None, why)


def test_what_counts_as_a_difference(tmp_path):
    from metal_gpu_trace import experiments
    def metric(a, b):
        return {"a": a, "b": b, "verdict": experiments.ab_verdict(a, b, True), "effect_size_pct": experiments.effect_size_pct(a, b)}
    for a, b, different in (([60, 60.1], [60.2, 60.3], False),   # apart, by less than 5 %
                            ([60, 50], [55, 45], False),          # far, but the ranges touch
                            ([60, 61], [50, 51], True),
                            ([50, 51], [60, 61], True),           # better is different too: the program is the same
                            ([0, 0], [2, 3], True),               # no percentage from 0
                            ([], [], False),
                            ([60, 61], [], True)):
        assert measure_pr.differences({"fps": metric(a, b)}) == ["fps"] * different, (a, b)
    for b, different in (([0.14, 0.14], False), ([2, 3], True)):      # one late frame, and stutter
        assert measure_pr.differences({"stutter_rate_pct": metric([0, 0], b)}) == ["stutter_rate_pct"] * different, b


def test_only_keys_that_every_run_agrees_on_are_lost_or_added(tmp_path):
    a = [{"gpu": {"fps": 1, "ms": {"old": 1}}, "noisy": True, "hitches": {"causes": {"late": 1}}}, {"gpu": {"fps": 1, "ms": {"old": 1}}, "hitches": {"causes": {"late": 1}}}]
    b = [{"gpu": {"fps": None, "ms": {"new": 1}}, "hitches": {"causes": {}}},
         {"gpu": {"fps": None, "ms": {"new": 1}}, "hitches": {"causes": {}}, "sometimes": 1}]
    assert measure_pr.key_changes(a, b) == (["gpu.fps", "gpu.ms.old"], ["gpu.ms.new"])


@posix_only("the command runs on a Mac")
def test_a_side_that_is_stopped_gets_to_clean_up(tmp_path):
    script = """
import pathlib, signal, sys, time
def stop(*_):
    pathlib.Path("cleaned").touch()
    sys.exit("stopped")
signal.signal(signal.SIGTERM, stop)
time.sleep(60)
"""
    assert measure_pr.side(script, tmp_path, out=tmp_path, timeout=1) == (None, "no answer in 1 s")
    assert (tmp_path / "cleaned").exists()


def test_a_recording_that_fails_is_blamed_on_the_pull_request_only_if_it_fails_twice_and_its_base_records(tmp_path):
    trees = {"a": pathlib.Path("base"), "b": pathlib.Path("pr")}

    def answer(*failing):
        with replaced(side=lambda script, src, label, options, **_: (None, "broken") if label in failing else (label, None)):
            try:
                return measure_pr.record_sides(trees, {"seconds": 1}, tmp_path, 1, say=lambda *a, **k: None)
            except measure_pr.CannotMeasure:
                return "not measured"

    assert answer("b1", "b1-again") == (None, "broken")
    assert answer("b1", "again") == answer("a1") == "not measured"
    assert answer("b1") == ({"a": ["a1", "a2"], "b": ["b1-again", "b2"]}, None)


def test_one_short_recording_is_chance_and_all_of_them_a_difference(tmp_path):
    def answer(base, pull):
        try:
            return measure_pr.too_short(base, pull)
        except measure_pr.CannotMeasure:
            return "not measured"

    assert answer([900, 900], [900, 900]) is False and answer([900, 900], [0, 33]) is True
    assert answer([900, 900], [900, 33]) == answer([33, 900], [900, 900]) == answer([33, 33], [33, 33]) == "not measured"


@posix_only("the command runs on a Mac")
def test_a_merged_pull_request_is_compared_with_where_it_started(tmp_path):
    def git(*command):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *command], cwd=tmp_path, check=True,
                              capture_output=True, text=True).stdout.strip()
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "start")
    start = git("rev-parse", "HEAD")
    git("checkout", "-q", "-b", "change")
    git("commit", "-q", "--allow-empty", "-m", "change")
    head = git("rev-parse", "HEAD")
    git("checkout", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "merged", "change")

    def run(*command, **_):
        if command[0] == "gh":
            return json.dumps({"headRefOid": head, "baseRefOid": start, "isCrossRepository": False})
        return "" if command[1] == "fetch" else git(*command[1:])

    with replaced(run=run):
        assert measure_pr.pull_request(7) == (start, head)
