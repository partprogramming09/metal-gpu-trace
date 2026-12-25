"""Tests of the window visibility sampler: classifying a window-server snapshot, reading the CSV back, the summary and
the hitch label."""
import sys
import unittest
from unittest import mock

import support  # noqa: F401  (puts src/ on sys.path)

from metal_gpu_trace import perf_report, window_state

PID, OTHER = 100, 200
WIN = [PID, 0, 0, 800, 600]


def test_classify_a_snapshot():
    """classify says no_window, offscreen, onscreen or covered by the program's largest on-screen window, measures only
    windows of other programs in front of it, and ignores helper windows under MIN_SIDE."""
    for name, found, expected in (
        ("no window", {"on": [], "own": []}, ("no_window", None)),
        ("only a helper", {"on": [[PID, 0, 0, 10, 10]], "own": [[PID, 0, 0, 10, 10]]}, ("no_window", None)),
        ("hidden or minimized", {"on": [[OTHER, 0, 0, 800, 600]], "own": [WIN]}, ("offscreen", None)),
        ("in front", {"on": [WIN, [OTHER, 0, 0, 800, 600]], "own": [WIN]}, ("onscreen", 0.0)),
        ("fully covered", {"on": [[OTHER, 0, 0, 800, 600], WIN], "own": [WIN]}, ("covered", 1.0)),
        ("left half covered", {"on": [[OTHER, 0, 0, 400, 600], WIN], "own": [WIN]}, ("covered", 0.5)),
        ("a quarter covered", {"on": [[OTHER, 0, 0, 400, 300], WIN], "own": [WIN]}, ("onscreen", 0.25)),
        ("its own window in front", {"on": [[PID, 0, 0, 800, 600], [PID, 0, 0, 900, 700]],
                                     "own": [WIN, [PID, 0, 0, 900, 700]]}, ("onscreen", 0.0)),
    ):
        assert window_state.classify(found, {PID}) == expected, name


def test_read_samples_and_summary(tmp_path):
    """read_samples keeps rows with a whole Unix ms time and a known state; summary shares them out, {"samples": 0}
    with none; a missing file reads as []."""
    path = tmp_path / "run.window.csv"
    path.write_text("unix_ms,state,covered_share\n5000,no_window,\n6000,onscreen,0.0\nx,onscreen,\n7000,bogus,\n"
                    "8000,covered,0.8\n9000,offscreen,\n")
    samples = window_state.read_samples(path)
    assert samples == [(5000, "no_window"), (6000, "onscreen"), (8000, "covered"), (9000, "offscreen")], samples
    assert window_state.summary(samples) == {
        "samples": 4, "share": {"no_window": 0.25, "onscreen": 0.25, "covered": 0.25, "offscreen": 0.25},
        "source": "CGWindowListCopyWindowInfo"}
    assert window_state.summary([]) == {"samples": 0}
    assert window_state.read_samples(tmp_path / "missing.window.csv") == []


def test_main_stamps_the_wall_clock_and_skips_failed_snapshots(tmp_path):
    """main writes one row per tick stamped with the wall clock in Unix ms, finds the program by its exe without a pid,
    writes nothing for a tick whose snapshot failed, and answers usage with too few arguments."""
    wall = iter([100.0, 102.0, 103.0, 104.5, 106.2])  # one per written row; the run is late by its last one
    snaps = iter([{"on": [WIN], "own": [WIN]}, None, {"on": [], "own": [WIN]}, {"on": [], "own": []},
                  {"on": [WIN], "own": [WIN]}, {"on": [WIN], "own": [WIN]}])
    out = tmp_path / "run.window.csv"
    with (mock.patch.object(window_state.time, "time", lambda: next(wall)),
          mock.patch.object(window_state.time, "monotonic", lambda: 0.0),
          mock.patch.object(window_state.time, "sleep", lambda s: None),
          mock.patch.object(window_state.disk_io, "matching_pids", lambda exe: [PID] if exe == "game.exe" else []),
          mock.patch.object(window_state, "snapshot", lambda pids: next(snaps)),
          mock.patch.object(window_state.signal, "signal", lambda *a: None)):
        assert window_state.main([str(out), "0", "game.exe"]) == 0
    assert out.read_text().splitlines() == ["unix_ms,state,covered_share", "100000,onscreen,0.0", "102000,offscreen,",
                                            "103000,no_window,", "104500,onscreen,0.0", "106200,onscreen,0.0"]
    assert window_state.main([str(out)]) == 2


def test_a_failed_ps_is_not_a_missing_window(tmp_path):
    """A second whose ps failed writes no row; one where no process matches is still no_window."""
    for pids, rows in ((None, []), ([], ["100000,no_window,"])):
        out = tmp_path / "run.window.csv"
        with (mock.patch.object(window_state.disk_io, "ticks", lambda *_: iter([0])),
              mock.patch.object(window_state.time, "time", lambda: 100.0),
              mock.patch.object(window_state.disk_io, "matching_pids", lambda exe, pids=pids: pids),
              mock.patch.object(window_state.signal, "signal", lambda *a: None)):
            assert window_state.main([str(out), "0", "game.exe"]) == 0
        assert out.read_text().splitlines()[1:] == rows, pids


def test_attribute_hitches_window_label():
    """attribute_hitches labels each hitch with the worst window state over (lo - 1000, hi + 1000] without changing
    its cause, None with no sample there, and leaves the field out with no samples."""
    starts = [0.0, 10.0, 20.0, 30.0, 100.0, 110.0]  # frame 4 has a 70 ms hitch in [30, 100]
    frames, totals = list(range(len(starts))), [4.0] * len(starts)
    for samples, label in (
        ([(0.0, "onscreen"), (1000.0, "offscreen")], "offscreen"),
        ([(0.0, "no_window"), (1000.0, "covered")], "covered"),
        ([(0.0, "onscreen")], "onscreen"),
        ([(5000.0, "offscreen")], None),
    ):
        found = perf_report.attribute_hitches(frames, starts, totals, [], [], [], window=samples)
        assert found["causes"] == {"cpu_or_wait": 1} and found["worst"][0]["window_state"] == label, (samples, found)
    assert "window_state" not in perf_report.attribute_hitches(frames, starts, totals, [], [], [])["worst"][0]


def test_the_window_scripts_keep_a_window_above_the_others(tmp_path):
    """A program that keeps its window over the rest (full screen, always on top) has a window, and the menu bar or
    another program's floating panel covers nothing. The scripts run in osascript over a made list of windows."""
    if sys.platform != "darwin":
        raise unittest.SkipTest("osascript is part of macOS")
    import json
    import subprocess
    from metal_gpu_trace import window_watch

    def run(script, *listed):
        windows = [{"kCGWindowOwnerPID": pid, "kCGWindowLayer": layer, "kCGWindowNumber": n,
                    "kCGWindowBounds": {"X": 0, "Y": 0, "Width": side, "Height": side}}
                   for n, (pid, layer, side) in enumerate(listed)]
        head, body = script.split("function run(argv) {", 1)
        body = body.replace("$.CGWindowListCopyWindowInfo", "listed").replace("ObjC.castRefToObject", "").replace("ObjC.deepUnwrap", "")
        fake = f"{head}const listed = () => ({json.dumps(windows)});\nfunction run(argv) {{{body}"
        done = subprocess.run(["osascript", "-l", "JavaScript", "-e", fake, str(PID)], capture_output=True, text=True, timeout=20)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)
    above = (OTHER, 24, 800), (PID, 3, 800), (OTHER, 0, 800), (PID, -2000, 800)
    found = run(window_state.JXA, *above)
    assert [box[0] for box in found["on"]] == [PID, OTHER] and len(found["own"]) == 1, found
    assert window_state.classify(found, {PID}) == ("onscreen", 0.0)
    assert [w[0] for w in run(window_watch.JXA, *above)] == [1]
    # its own overlay over the screen is not the window that draws: that one is covered by another program
    overlay = (PID, 25, 2000), (OTHER, 0, 900), (PID, 0, 800)
    assert window_state.classify(run(window_state.JXA, *overlay), {PID}) == ("covered", 1.0)
    assert [w[0] for w in run(window_watch.JXA, *overlay)] == [2]
    helper = (PID, 3, 800), (PID, 0, 20)  # a tiny helper window does not hide the one kept above
    assert window_state.classify(run(window_state.JXA, *helper), {PID}) == ("onscreen", 0.0)
