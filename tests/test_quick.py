"""Tests of the quick tier: what metalperftrace keeps becomes a summary, what it lacks is refused and never made up, and the
recording script stops its program."""
import json
import os
import pathlib
import subprocess
import threading
import time
import unittest
from unittest import mock

from support import PKG, darwin_only, pids_named, slow, stubborn_program, wait_until  # also puts src/ on sys.path

from metal_gpu_trace import analysis, config, experiments, paths, perf_report, preflight, quick_report, recording


def times(count, mean, top):
    return {"Count": count, "Total (ms)": count * mean, "Average (ms)": mean, "Max (ms)": top, "Min (ms)": 0}


def frames(count, gpu, top):
    return {"Frame Count": count, "On-GPU Walltime Stats": times(count, gpu, top), "Command Buffer Count": count * 2,
            "Next Drawable Wait Walltime Stats": times(count, 1.0, 2.0)}


def session(pid, shown=(300, 4.0, 9.0), skipped=(100, 8.0, 20.0), active=4.0):
    glass = times(max(shown[0] - 1, 0), 13.3, 40.0)
    return {"PID": pid, "Process": "game", "Layers": [{"Total Session Stats": {
        "Presented Frame Stats": frames(*shown), "Skipped Frame Stats": frames(*skipped), "Time Active (sec)": active,
        "Frame-On-Glass Interval Stats": glass}}]}


def no_gpu_times(made):
    for kind in quick_report.KINDS:
        made["Layers"][0]["Total Session Stats"][kind]["On-GPU Walltime Stats"] = {"Count": 0}
    return made


def quick_run(tmp_path, name="fast_20261228-210000", sessions=None, pids=(7,), sleep=lambda s: None):
    """Writes a quick summary into tmp_path from made-up sessions, as perf_record.sh has it written."""
    (tmp_path / f"{name}.t0").write_text("1798510258494\n")
    (tmp_path / f"{name}.rss.csv").write_text("time_s,rss_kib\n0,1024\n1,2048\n")
    asked = iter(sessions if sessions is not None else [[session(7)]])
    with mock.patch.object(quick_report, "collect", lambda since: next(asked)):
        return quick_report.summarize(tmp_path / name, list(pids), "game", "/Users/ann/game --level /Users/ann/x", 5.0,
                                      "exited (code 0)", sleep=sleep)


def test_the_footprint_is_read_only_when_it_was_sampled(tmp_path):
    """A recording made before it was sampled has no key; seconds nobody could read are left out, not counted as 0."""
    assert "process_footprint_mib" not in quick_run(tmp_path)
    (tmp_path / "x.rss.csv").write_text("")  # a sampler that ended before its first row
    empty = {}
    perf_report.add_samples(empty, tmp_path / "x.trace", None)
    assert empty == {"process_rss_mib": {"count": 0}}, empty
    for rows, want in (("0,1024,2048\n1,1024,\n2,1024,4096\n", (2, 4.0)), ("0,1024,\n", (0, None))):
        summary = {}
        (tmp_path / "x.rss.csv").write_text("time_s,rss_kib,footprint_kib\n" + rows)
        perf_report.add_samples(summary, tmp_path / "x.trace", None)
        got = summary["process_footprint_mib"]
        assert (got["count"], got.get("max")) == want and summary["process_rss_mib"]["max"] == 1.0, summary


def test_a_quick_summary_counts_shown_and_skipped_frames(tmp_path):
    """Frames, FPS and GPU ms cover both kinds, weighted by their count; numbers that need each frame's time are null."""
    summary = quick_run(tmp_path)
    gpu = summary["gpu"]
    assert (gpu["frames"], gpu["on_glass_frames"], gpu["fps_estimate"], gpu["measured_s"]) == (400, 300, 100.0, 4.0), gpu
    assert gpu["frame_gpu_ms"] == {"count": 400, "mean": 5.0, "max": 20.0}, gpu
    assert gpu["on_glass_interval_ms"]["count"] == 299 and gpu["frame_interval_ms"] == {"count": 0}, gpu
    assert [gpu[k] for k in ("fps_1pct_low", "fps_01pct_low", "stutter_rate_pct", "frame_jitter_ms")] == [None] * 4, gpu
    assert summary["common"]["frame_pacing"]["source"] == "metalperftrace", summary["common"]
    assert summary["process_rss_mib"]["max"] == 2.0 and "/Users" not in json.dumps(summary), summary
    assert json.loads((tmp_path / f"{summary['label']}.json").read_text()) == summary
    locked = quick_run(tmp_path, sessions=[[session(7, shown=(0, 0, 0))]])["gpu"]
    assert (locked["frames"], locked["on_glass_frames"], locked["on_glass_interval_ms"]) == (100, 0, {"count": 0}), locked


def test_the_programs_busiest_layer_is_read(tmp_path):
    """Another program's layer is never taken, and among the program's processes the one with most frames is."""
    summary = quick_run(tmp_path, sessions=[[session(9, skipped=(9000, 1, 1)), session(7), session(8, skipped=(500, 2, 2))]], pids=(7, 8))
    assert summary["process"]["pid"] == "8" and summary["gpu"]["frames"] == 800, summary["process"]


def test_a_program_with_no_frame_is_an_error_after_one_more_try(tmp_path):
    waits = []
    assert quick_run(tmp_path, sessions=[[], [session(7)]], sleep=waits.append)["gpu"]["frames"] == 400 and len(waits) == 1
    for sessions in ([[], []], [[session(9)]] * 2, [[session(7, (0, 0, 0), (0, 0, 0))]] * 2, [[{"PID": 7}]] * 2):
        try:
            quick_run(tmp_path, "none_20261228-210000", sessions)
        except RuntimeError as error:
            assert "no frame of the program" in str(error) and "exited (code 0)" in str(error), error
        else:
            raise AssertionError(sessions)
    assert not (tmp_path / "none_20261228-210000.json").exists()


def test_a_wine_run_without_frames_says_why(tmp_path):
    """The layer that draws with OpenGL is named, and so is the exception Wine wrote."""
    (tmp_path / "w.t0").write_text("1798510258494\n")
    (tmp_path / "w.wine.log").write_text("wine: Unhandled page fault on read access to 0000000000000000 at address 0000000140001000 (thread 0024), starting debugger...\n")
    with mock.patch.object(quick_report, "collect", lambda since: []):
        for name, words in (("wine", ("OpenGL", "page fault")), ("game", ())):
            try:
                quick_report.summarize(tmp_path / "w", [7], name, sleep=lambda s: None)
            except RuntimeError as error:
                assert all(word in str(error) for word in words) and ("Wine" in str(error)) is bool(words), error
            else:
                raise AssertionError(name)


def refusal(call):
    try:
        call()
    except paths.ToolError as error:
        return str(error)
    raise AssertionError("not refused")


def test_quick_refuses_what_only_instruments_records(tmp_path):
    asked = {"wine": "native", "memory": False, "counters": None, "memory_faults": False, "watch": False, "env": ""}
    here = tmp_path / "metalperftrace"
    with mock.patch.object(recording.sys, "platform", "darwin"), mock.patch.object(quick_report, "TOOL", str(here)):
        assert "macOS 27" in refusal(lambda: recording.check_quick(**asked))
        here.touch()
        recording.check_quick(**asked)
        recording.check_quick(**{**asked, "wine": "/w"})
        recording.check_quick(**{**asked, "wine": "attach"})
        for change, word in (({"memory": True}, "memory"), ({"counters": True}, "counters"),
                             ({"memory_faults": True}, "memory_faults"), ({"watch": True}, "watch"),
                             ({"env": "A=1 MTL_DEBUG_LAYER=1"}, "Metal validation")):
            assert word in refusal(lambda change=change: recording.check_quick(**{**asked, **change})), change
        recording.check_quick(**{**asked, "env": "MTL_DEBUG_LAYER=0 MTL_SHADER_VALIDATION=0"})  # 0 turns it off
    with mock.patch.object(recording.sys, "platform", "win32"):
        assert "macOS 27" in refusal(lambda: recording.check_quick(**asked))


def test_attach_takes_a_tier(tmp_path):
    """perf_attach records at the tier asked, standard by default; what a tier cannot do is refused before anything runs."""
    here = tmp_path / "metalperftrace"
    here.touch()
    seen = []
    with mock.patch.object(recording.sys, "platform", "darwin"), mock.patch.object(quick_report, "TOOL", str(here)), \
         mock.patch.object(recording, "record", lambda *a, **k: seen.append(k)):
        for tier, memory, counters, keep in ((None, True, False, False), ("quick", False, False, False), ("light", False, False, False),
                                             ("deep", True, True, True)):
            recording.tool_perf_attach("x", "Game.exe", **({"tier": tier} if tier else {}))
            got = seen.pop()
            assert (got["tier"], got["memory"], got["counters"], got["keep_trace"]) == (tier or "standard", memory, counters, keep), got
        for bad, word in (({"tier": "fast"}, "tier is one of"), ({"tier": "quick", "memory_faults": True}, "memory_faults")):
            assert word in refusal(lambda bad=bad: recording.tool_perf_attach("x", "Game.exe", **bad)), bad
    with mock.patch.object(recording.sys, "platform", "win32"), mock.patch.object(recording, "record", lambda *a, **k: seen.append(k)):
        for tier, word in (("deep", "macOS only"), ("quick", "macOS 27")):
            assert word in refusal(lambda tier=tier: recording.tool_perf_attach("x", "Game.exe", tier=tier)), tier
    assert seen == []


def test_quick_needs_no_xctrace_and_little_disk():
    ask = dict(wine="native", seconds=60, environ={"PATH": ""}, read=lambda argv: "", alive=lambda pid: False, platform="darwin",
               which=lambda *a, **k: None, sleep=lambda s: None)
    names = [c["name"] for c in preflight.environment_report(**ask, quick=True)["checks"]]
    assert "xctrace" not in names and "xctrace" in [c["name"] for c in preflight.environment_report(**ask)["checks"]], names
    assert preflight.disk_needed(60, {}, True) == 1 and preflight.disk_needed(60, {}) == 50


def test_quick_runs_compare_only_with_quick_runs(tmp_path):
    """Two quick runs compare on FPS and GPU ms; beside an Instruments run every comparison is refused, and so is what needs
    each frame. A series that mixes them gives no change."""
    for name in ("s-1_20261228-210000", "s-2_20261228-210100"):
        quick_run(tmp_path, name)
    slow_run = json.loads((tmp_path / "s-1_20261228-210000.json").read_text())
    slow_run["gpu"].pop("source")
    (tmp_path / "s-3_20261228-210200.json").write_text(json.dumps(slow_run))
    one, two, other = "s-1_20261228-210000", "s-2_20261228-210100", "s-3_20261228-210200"
    with mock.patch.multiple(config, OUT=tmp_path, BASELINES=tmp_path / "baselines.json"):
        same = analysis.tool_perf_compare(one, two)
        assert same["metrics"]["fps"]["change"] == 0 and "quick" in same["encoders"]["not_comparable"], same
        analysis.tool_perf_baseline("ref", [one, two])
        verdict = analysis.tool_perf_check(two, "ref")
        assert verdict["verdict"] == "same" and "tier quick" in verdict["hint_unchecked"], verdict
        for call in (lambda: analysis.tool_perf_compare(one, other), lambda: analysis.tool_perf_compare(other, one),
                     lambda: analysis.tool_perf_check(other, "ref"), lambda: analysis.tool_perf_baseline("mix", [one, other])):
            assert "only with others of tier quick" in refusal(call)
        for call in (lambda: analysis.tool_perf_diagnose(one), lambda: analysis.tool_perf_soak(one),
                     lambda: analysis.tool_perf_memory_breakdown(one), lambda: analysis.tool_perf_compare(one, two, skip_s=1)):
            assert "tier light or more" in refusal(call)
        mixed = analysis.tool_perf_history("s-")
        assert mixed["change"] is None and "tier quick" in mixed["hint"], mixed
        assert analysis.tool_perf_gate(one, fps_min=60)["pass"] is True


def test_an_experiment_quick_cannot_answer_is_refused_before_recording():
    def never(*_, **__):
        raise AssertionError("it recorded")
    with mock.patch.object(recording, "record_new_summary", never), mock.patch.object(experiments.sys, "platform", "darwin"):
        for call in (lambda: experiments.tool_perf_ab("x", "A=1", "A=2", skip_s=5, tier="quick"),
                     lambda: experiments.tool_perf_sweep("x", "A", [1, 2], skip_s=5, tier="quick"),
                     lambda: experiments.tool_perf_baseline_record("x", skip_s=5, tier="quick"),
                     lambda: experiments.tool_perf_cold_warm("x", tier="quick")):
            assert "tier light or more" in refusal(call)


def test_another_program_on_the_gpu_is_flagged(tmp_path):
    """The program's 400 frames of 5 ms in 4 s are half of the GPU's time: 50 % in use is its own, 80 % is not."""
    header = "time_s,device_pct,renderer_pct,tiler_pct,split_scenes,recovery_count,in_use_mib\n"
    for used, flag in ((50, False), (80, True)):
        (tmp_path / "fast_20261228-210000.agx.csv").write_text(header + f"0,{used},1,1,0,0,9\n")
        summary = quick_run(tmp_path)
        assert summary["noisy_environment"] is flag and ("noisy_basis" in summary) is flag, (used, summary)
    # a slow start does not hide the other program: only the seconds the layer drew count
    (tmp_path / "fast_20261228-210000.agx.csv").write_text(header + "".join(f"{t},{5 if t < 20 else 80},1,1,0,0,9\n" for t in range(24)))
    dated = session(7)
    dated["Layers"][0]["Total Session Stats"] |= {"Start Date": "2026-12-29T02:11:18.000Z", "End Date": "2026-12-29T02:11:23.000Z"}
    summary = quick_run(tmp_path, sessions=[[dated]])
    assert summary["noisy_environment"] is True and summary["gpu_activity"]["device_pct"]["mean"] < 20, summary
    untimed = quick_run(tmp_path, sessions=[[no_gpu_times(session(7))]])
    assert "noisy_environment" not in untimed, untimed  # frames without a GPU time say nothing about who used it


def fake_wine(tmp_path, wine):
    """Writes a Wine whose `wine` is the given shell lines and whose wineserver writes that it was asked to stop."""
    folder = tmp_path / "wine"
    (folder / "bin").mkdir(parents=True)
    for name, lines in (("wine", wine), ("wineserver", f'echo "$WINEPREFIX $*" >> {tmp_path}/server.log')):
        (folder / "bin" / name).write_text(f"#!/bin/sh\n{lines}\n")
        (folder / "bin" / name).chmod(0o755)
    with (folder / "bin" / "wineserver").open("a") as server:
        server.write(f'[ ! -e {tmp_path}/lock/program ] || echo "group kept" >> {tmp_path}/server.log\n')
    (tmp_path / "prefix").mkdir()
    return folder


def script(tmp_path, program, seconds="2", wine=("native", "-"), **env):
    """Runs a quick recording of `program` that draws nothing and returns it with the files it left."""
    out = tmp_path / "runs"
    env = dict(os.environ, **{"PERF_QUICK": "1", "PERF_OUT": str(out), "PERF_LOCK": str(tmp_path / "lock"), "PERF_MIN_FREE_GB": "0", **env})
    done = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "q", seconds, *map(str, wine), str(tmp_path), str(program)], env=env,
                          capture_output=True, text=True, timeout=60)
    return done, [*out.iterdir(), *(p for p in [tmp_path / "lock"] if p.exists())]


def needs_metalperftrace():
    if not pathlib.Path(quick_report.TOOL).exists():
        raise unittest.SkipTest("metalperftrace comes with macOS 27")


@slow
@darwin_only
def test_the_script_stops_a_quick_program(tmp_path):
    """At the time limit the program is stopped, also one that ignores SIGTERM, and so is what a #! script started, though ps
    names its shell. A program that draws nothing leaves an error, no file and no lock."""
    needs_metalperftrace()
    program = stubborn_program(tmp_path / f"quick-{os.getpid()}")
    launcher = tmp_path / "launch.sh"
    launcher.write_text(f"#!/bin/sh\n{program}\nexit 0\n")
    launcher.chmod(0o755)
    for target in (program, launcher):
        try:
            (done, files), left = script(tmp_path, target), pids_named(program.name)
        finally:
            subprocess.run(["pkill", "-KILL", "-x", program.name], capture_output=True)
        assert done.returncode == 1 and "stopped at the time limit" in done.stderr.splitlines()[-1], (target, done)
        assert left == [] and files == [], (target, left, files)


@slow
@darwin_only
def test_the_script_says_how_a_quick_program_ended(tmp_path):
    """Any exit code is one: 255 (exit(-1)) is not a signal, and 139 is SIGSEGV's."""
    needs_metalperftrace()
    program = tmp_path / "ends.sh"
    for code, said in ((255, "exited (code 255)"), (139, "SIGSEGV")):
        program.write_text(f"#!/bin/sh\nexit {code}\n")
        program.chmod(0o755)
        done, files = script(tmp_path, program)
        assert said in done.stderr.splitlines()[-1] and files == [], done


@slow
@darwin_only
def test_the_script_runs_a_quick_wine_program_and_stops_its_prefix(tmp_path):
    """Wine gets the prefix and the program, a leader that ends is waited for no longer than a launcher needs, and the
    prefix's server is told to stop."""
    needs_metalperftrace()
    wine = fake_wine(tmp_path, f'echo "$WINEPREFIX $*" > {tmp_path}/ran; echo "wine: Unhandled page fault" >&2; exit 3')
    done, files = script(tmp_path, tmp_path / "game.exe", "20", (wine, tmp_path / "prefix"))
    assert (tmp_path / "ran").read_text().split() == [str(tmp_path / "prefix"), str(tmp_path / "game.exe")]
    assert (tmp_path / "server.log").read_text().split()[:2] == [str(tmp_path / "prefix"), "-k"]
    assert "group kept" not in (tmp_path / "server.log").read_text(), "an empty group's number may be another program's by now"
    assert "exited (code 3)" in done.stderr.splitlines()[-1] and "OpenGL" in done.stderr and files == [], done


@slow
@darwin_only
def test_a_wine_recording_ends_with_its_server(tmp_path):
    """Also when the server dies before Wine's own server runs, and `wineserver -k` therefore fails."""
    needs_metalperftrace()
    program = stubborn_program(tmp_path / f"wquick-{os.getpid()}")
    wine = fake_wine(tmp_path, f"exec {program}")
    (wine / "bin" / "wineserver").write_text("#!/bin/sh\nexit 1\n")
    server = subprocess.Popen(["sleep", "3"])
    threading.Thread(target=server.wait, daemon=True).start()  # reaped: a zombie would look alive
    started = time.monotonic()
    try:
        (done, files), left = script(tmp_path, tmp_path / "game.exe", "40", (wine, tmp_path / "prefix"), PERF_PARENT_PID=str(server.pid)), pids_named(program.name)
    finally:
        subprocess.run(["pkill", "-KILL", "-x", program.name], capture_output=True)
    assert time.monotonic() - started < 20 and done.returncode == 143 and left == [] and files == [], (done, left, files)


@slow
@darwin_only
def test_the_script_only_watches_an_attached_quick_program(tmp_path):
    """A quick attach never signals the program: not at the time limit, nor when the server that asked for it dies. One
    that draws nothing leaves an error, no file and no lock."""
    needs_metalperftrace()
    program = stubborn_program(tmp_path / f"aquick-{os.getpid()}")
    running = subprocess.Popen([str(program)], start_new_session=True)
    server = subprocess.Popen(["sleep", "3"])
    threading.Thread(target=server.wait, daemon=True).start()
    try:
        wait_until(lambda: pids_named(program.name) == [running.pid])
        asked, out = time.monotonic(), tmp_path / "runs"
        measuring = []  # the program may end at any moment: measuring starts at once, not after a wait for Wine's programs
        def note():
            wait_until(lambda: list(out.glob("*.t0")))
            measuring.append(time.monotonic() - asked)
        watcher = threading.Thread(target=note, daemon=True)
        watcher.start()
        done, files = script(tmp_path, running.pid, "6", wine=("attach", "-"))
        watcher.join(1)
        assert measuring and measuring[0] < 4, measuring
        assert done.returncode == 1 and "still running" in done.stderr.splitlines()[-1] and files == [], (done, files)
        assert running.poll() is None, "the attached program must keep running"
        done, files = script(tmp_path, running.pid, "40", wine=("attach", "-"), PERF_PARENT_PID=str(server.pid))
        assert done.returncode == 143 and files == [] and running.poll() is None, (done, files)
    finally:
        running.kill()
        running.wait()
