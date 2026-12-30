"""Tests of the window visibility sampler: classifying a window-server snapshot, reading the CSV back, the summary and
the hitch label."""
from unittest import mock

import support  # noqa: F401  (puts src/ on sys.path)

from metal_gpu_trace import mac_probes, perf_report_frames, window_state, window_watch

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
        found = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], window=samples)
        assert found["causes"] == {"cpu_or_wait": 1} and found["worst"][0]["window_state"] == label, (samples, found)
    assert "window_state" not in perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [])["worst"][0]


def test_a_window_kept_above_the_others_is_the_programs():
    """A program that keeps its window over the rest (full screen, always on top) has a window, and the menu bar or
    another program's floating panel covers nothing."""
    def ask(*listed, hidden=()):
        """Returns the state of the window and the ids window_watch may picture, for windows (pid, layer, side)."""
        def windows(option=mac_probes.ON_SCREEN):
            asked.append(option)
            rows = listed + (tuple(hidden) if option == mac_probes.ALL_WINDOWS else ())
            return [(n, pid, layer, 0.0, 0.0, side, side) for n, (pid, layer, side) in enumerate(rows)]
        asked = []
        with mock.patch.object(mac_probes, "windows", windows):
            state = window_state.classify(window_state.snapshot([PID]), {PID})
            asked_for_state, picture = list(asked), window_watch.window_of([PID])
        return state, picture and picture[0], len(asked_for_state)
    assert ask((OTHER, 24, 800), (PID, 3, 800), (OTHER, 0, 800), (PID, -2000, 800)) == (("onscreen", 0.0), 1, 1)
    # its own overlay over the screen is not the window that draws: that one is covered by another program
    assert ask((PID, 25, 2000), (OTHER, 0, 900), (PID, 0, 800)) == (("covered", 1.0), 2, 1)
    assert ask((PID, 3, 800), (PID, 0, 20)) == (("onscreen", 0.0), 0, 1)  # a tiny helper does not hide the one above
    # the long list of every window is read only when none of the program's is on screen
    assert ask((OTHER, 0, 800), hidden=[(PID, 0, 800)]) == (("offscreen", None), None, 2)
    assert ask((OTHER, 0, 800), hidden=[(PID, -5, 800)]) == (("no_window", None), None, 2)


def test_a_silent_window_server_is_not_a_missing_window():
    with mock.patch.object(mac_probes, "windows", lambda *_: None):
        assert window_state.snapshot([PID]) is None and window_watch.window_of([PID]) is None
