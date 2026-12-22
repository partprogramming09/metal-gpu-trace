"""Tests of the Windows engine's pure parts (no ctypes, no Windows, no pytest): they run on every system through
tests/run.py. What needs Windows stays in test_perf_record_windows.py."""
import pathlib

from metal_gpu_trace import perf_record_windows as prw
from metal_gpu_trace import perf_record_windows_presentmon as pm


def test_precision_telemetry_calculation():
    """Validation of 1% Low, 0.1% Low, stutter rate, frame jitter, and thermal throttling drift."""
    # 0. Too few frames for a percentile low, and nothing to judge stutter or throttling from
    few = prw.compute_precision_telemetry([16.666] * 99, [10.0] * 99)
    assert few["fps_1pct_low"] is None and few["fps_01pct_low"] is None
    mid = prw.compute_precision_telemetry([16.666] * 999, [10.0] * 999)
    assert mid["fps_1pct_low"] == 60.0 and mid["fps_01pct_low"] is None
    single = prw.compute_precision_telemetry([16.666], [])
    assert single["stutter_rate_pct"] is None and single["frame_jitter_ms"] is None
    assert prw.compute_precision_telemetry([], [])["stutter_rate_pct"] is None
    no_gpu = prw.compute_precision_telemetry([16.666] * 200, [])
    assert no_gpu["throttling_analysis"]["thermal_throttling_detected"] is None

    # 1. 1000 perfectly paced 60 FPS frames (16.666 ms)
    totals_60 = [10.0] * 1000
    res = prw.compute_precision_telemetry([16.666] * 1000, totals_60)
    assert res["fps_estimate"] == 60.0
    assert res["fps_1pct_low"] == 60.0
    assert res["fps_01pct_low"] == 60.0
    assert res["stutter_rate_pct"] == 0.0
    assert res["frame_jitter_ms"] == 0.0
    assert res["throttling_analysis"]["thermal_throttling_detected"] is False
    assert res["throttling_analysis"]["fps_drift_pct"] == 0.0

    # 2. Injected stutters (40 frames of 40 ms > 1.5 * 16.666 = 25 ms)
    res_stutter = prw.compute_precision_telemetry([16.666] * 960 + [40.0] * 40, totals_60)
    assert res_stutter["stutter_rate_pct"] == 4.0
    assert res_stutter["frame_jitter_ms"] > 0.0
    assert res_stutter["fps_1pct_low"] == round(1000.0 / 40.0, 1)
    assert res_stutter["fps_01pct_low"] == round(1000.0 / 40.0, 1)

    # 3. Thermal throttling drift: first 20 frames 60 FPS / 10 ms GPU, last 20 frames 40 FPS / 18 ms GPU
    gaps_throttle = [16.666] * 20 + [20.0] * 60 + [25.0] * 20
    totals_throttle = [10.0] * 20 + [14.0] * 60 + [18.0] * 20
    res_throttle = prw.compute_precision_telemetry(gaps_throttle, totals_throttle)
    assert res_throttle["throttling_analysis"]["thermal_throttling_detected"] is True
    assert res_throttle["throttling_analysis"]["fps_initial"] == 60.0
    assert res_throttle["throttling_analysis"]["fps_final"] == 40.0
    assert res_throttle["throttling_analysis"]["fps_drift_pct"] == round(((60.0 - 40.0) / 60.0) * 100, 1)


def test_read_presentmon_csv_keeps_valid_frames_and_marks_missing_gpu_time(tmp_path):
    """A row with no usable MsBetweenPresents is dropped; MsGPUTime that is missing or not positive is None."""
    csv_path = tmp_path / "pm.csv"
    csv_path.write_text("\ufeffApplication,MsBetweenPresents,MsGPUTime\r\n"
                        "a.exe,16.0,9.5\r\na.exe,0,5\r\na.exe,x,5\r\na.exe,17.5,\r\na.exe,33.0,-1\r\n"
                        "a.exe,20.0,n/a\r\n", encoding="utf-8")  # a GPU time that is not a number keeps the frame
    assert prw.read_presentmon_csv(csv_path) == ([16.0, 17.5, 33.0, 20.0], [9.5, None, None, None])
    csv_path.write_text("Application,MsGPUTime\r\na.exe,3\r\n")
    assert prw.read_presentmon_csv(csv_path) == ([], [])
    assert prw.read_presentmon_csv(tmp_path / "missing.csv") == ([], [])


def test_presentmon_csv_fixture():
    """A synthetic PresentMon 1.x CSV (tests/data/presentmon/sample.csv), faithful to the real format: a utf-8 BOM,
    the 1.x header and 72 rows of game.exe. 70 frames survive, exactly two carry no GPU time (one empty, one zero),
    three injected spikes show, and the telemetry reads ~60 FPS with a stutter rate."""
    csv_path = pathlib.Path(__file__).parent / "data" / "presentmon" / "sample.csv"
    raw = csv_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert raw.decode("utf-8-sig").splitlines()[0] == (
        "Application,ProcessID,SwapChainAddress,Runtime,SyncInterval,PresentFlags,AllowsTearing,PresentMode,"
        "TimeInSeconds,MsBetweenPresents,MsBetweenDisplayChange,MsInPresentAPI,MsUntilRenderComplete,"
        "MsUntilDisplayed,MsGPUTime")
    intervals, gpu = pm.read_presentmon_csv(csv_path)
    assert len(intervals) == 70 and len(gpu) == 70
    assert gpu.count(None) == 2
    assert len([gap for gap in intervals if 33.0 <= gap <= 50.0]) == 3
    telemetry = pm.compute_precision_telemetry(intervals, [time or 0.0 for time in gpu])
    assert 55.0 <= telemetry["fps_estimate"] <= 62.0
    assert telemetry["stutter_rate_pct"] is not None


def test_read_presentmon_extras_v2_and_v1_fixtures():
    """v2.csv extracts busy/wait and present modes; sample.csv (1.x) returns empty busy/wait and 70 present modes."""
    v2_path = pathlib.Path(__file__).parent / "data" / "presentmon" / "v2.csv"
    v2 = prw.read_presentmon_extras(v2_path)
    assert v2["gpu_busy_ms"] == [9.2, 10.4, 8.7]
    assert v2["gpu_wait_ms"] == [0.0, 1.1, 0.3]
    assert v2["cpu_busy_ms"] == [5.1, 6.3, 4.8]
    assert v2["cpu_wait_ms"] == [11.5667, 10.3667, 11.8667]
    assert v2["present_modes"] == [
        "Hardware: Independent Flip", "Hardware: Independent Flip", "Composed: Flip", "Hardware: Independent Flip",
    ]
    v1_path = pathlib.Path(__file__).parent / "data" / "presentmon" / "sample.csv"
    v1 = pm.read_presentmon_extras(v1_path)
    assert v1["gpu_busy_ms"] == [] and v1["gpu_wait_ms"] == []
    assert v1["cpu_busy_ms"] == [] and v1["cpu_wait_ms"] == []
    assert len(v1["present_modes"]) == 70


def test_read_presentmon_extras_edge_cases(tmp_path):
    """Handles NA, empty, negative, zero busy with zero wait, missing PresentMode, and missing file."""
    header = "MsBetweenPresents,MsGPUBusy,MsGPUWait,MsCPUBusy,MsCPUWait,PresentMode\r\n"
    cases = [
        ("16.0,NA,0.5,5.0,-1,Hardware: Flip\r\n", {"gpu_busy_ms": [], "gpu_wait_ms": [], "cpu_busy_ms": [5.0],
                                                  "cpu_wait_ms": [], "present_modes": ["Hardware: Flip"]}),
        ("16.0,,0.0,0.0,0.0,\r\n", {"gpu_busy_ms": [], "gpu_wait_ms": [], "cpu_busy_ms": [], "cpu_wait_ms": [],
                                     "present_modes": ["unknown"]}),
        ("16.0,4.0,-0.2,3.0,0.0,Other\r\n", {"gpu_busy_ms": [4.0], "gpu_wait_ms": [], "cpu_busy_ms": [3.0],
                                             "cpu_wait_ms": [0.0], "present_modes": ["Other"]}),
    ]
    for idx, (row, expected) in enumerate(cases):
        p = tmp_path / f"case_{idx}.csv"
        p.write_text(header + row, encoding="utf-8")
        assert pm.read_presentmon_extras(p) == expected, row
    assert pm.read_presentmon_extras(tmp_path / "missing.csv") == {
        "gpu_busy_ms": [], "gpu_wait_ms": [], "cpu_busy_ms": [], "cpu_wait_ms": [], "present_modes": [],
    }


def test_presentmon_block_shape_and_kept_out_of_common():
    """The block holds four stats blocks, the mode share and its source; no frame gives no block; common ignores it."""
    from metal_gpu_trace import metrics
    block = pm.presentmon_block(pm.read_presentmon_extras(pathlib.Path(__file__).parent / "data" / "presentmon" / "v2.csv"))
    assert block["gpu_busy_ms"]["count"] == 3 and block["gpu_busy_ms"]["p50"] == 9.2
    assert block["cpu_wait_ms"]["count"] == 3
    assert block["present_mode_share"] == {"Hardware: Independent Flip": 0.75, "Composed: Flip": 0.25}
    assert block["source"] == "presentmon-csv"
    assert pm.presentmon_block({"gpu_busy_ms": [], "gpu_wait_ms": [], "cpu_busy_ms": [], "cpu_wait_ms": [],
                                "present_modes": []}) is None
    common = metrics.common_block({"device": {"platform": "Windows"}, "presentmon": block})
    assert "presentmon" not in common and "presentmon-csv" not in str(common)


def test_windows_disk_read_stats_from_samples():
    """Windows summary computes process_disk_read_mib_s from per-second (time_s, read_bytes) samples."""
    from metal_gpu_trace import disk_io, metrics
    mib = 2**20
    rates = disk_io.rates([(0, 0), (1, 80 * mib), (2, 120 * mib)])
    got = metrics.stats([rate for _, rate in rates])
    assert got["count"] == 2 and got["mean"] == 60.0 and got["max"] == 80.0, got


def test_keep_last_trims_a_watched_run_to_its_window():
    """A watched Windows run keeps only the frames that start in the last `window_s` seconds before it stopped, with
    their numbers and times unchanged; an empty run or one shorter than the window stays whole."""
    frames = [{"frame": n, "start_ms": n * 500.0} for n in range(1, 101)]  # 0.5 s apart, 50 s in all
    cases = [
        (frames, 10, list(range(80, 101))),
        (frames, 60, list(range(1, 101))),
        ([], 30, []),
        (frames[:1], 30, [1]),
    ]
    for rows, window, kept in cases:
        assert [f["frame"] for f in prw.keep_last(rows, window)] == kept, (window, kept)
