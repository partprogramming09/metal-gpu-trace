"""Tests of the analysis tools: compare, baseline, gate, history, diagnose, A/B, sweep and cold/warm."""
import json
import os
import pathlib
import sys
import tempfile

import support  # noqa: F401  (puts src/ on sys.path)
from metal_gpu_trace import config, perf_report_frames  # noqa: E402
from test_tabledb import GPU, sample, store, use  # noqa: E402


def test_diagnose(tmp_path):
    """perf_diagnose gives a verdict from a summary's encoder numbers and asks to record again an older summary."""
    from metal_gpu_trace import analysis, config, paths
    saved, config.OUT = config.OUT, tmp_path
    try:
        encoders = {"per_frame": {"p50": 7}, "command_buffers_per_frame": {"p50": 5},
                    "short_share": {"25": 0.497, "50": 0.572}, "by_label": []}
        (tmp_path / "new.json").write_text(json.dumps({"gpu": {"frames": 1378}, "encoders": encoders}))
        (tmp_path / "old.json").write_text(json.dumps({"gpu": {"frames": 1378}}))
        got = analysis.tool_perf_diagnose("new")
        assert got["too_many_short_encoders"] and not got["too_short"], got
        assert got["bottleneck"] == "UNKNOWN" and got["stutter_analysis"]["verdict"] == "UNKNOWN", got
        no_spans = {"gpu": {"frames": 500, "frame_gpu_ms": {"count": 500, "mean": 14.5},
                            "frame_interval_ms": {"count": 499, "mean": 16.7, "p50": 16.6, "p95": 17.0},
                            "stutter_rate_pct": 0.0, "frame_jitter_ms": 0.4},
                    "encoders": {"per_frame": {"count": 0}, "command_buffers_per_frame": {"count": 0},
                                 "short_share": {"25": 0.0}, "by_label": []},
                    "gpu_idle": {"idle_ms_per_frame": {"count": 0}, "gaps_over_1ms": 0, "idle_share": None}}
        (tmp_path / "pm.json").write_text(json.dumps(no_spans))
        got = analysis.tool_perf_diagnose("pm")
        assert got["bottleneck"] == "UNKNOWN" and got["stutter_analysis"]["verdict"] == "SMOOTH", got
        busy = {**no_spans, "gpu_idle": {"idle_ms_per_frame": {"count": 1}, "gaps_over_1ms": 0, "idle_share": 0.4},
                "hitches": {"count": 3, "causes": {"shader_compile": 3}, "worst": []}}
        (tmp_path / "cpu.json").write_text(json.dumps(busy))
        got = analysis.tool_perf_diagnose("cpu")
        assert got["bottleneck"] == "CPU_SUBMISSION_BOUND" and got["hitches"]["count"] == 3, got
        assert any("shader compiler" in r for r in got["recommendations"]), got
        assert not any("queues ahead" in r for r in got["recommendations"]), got
        waiting = {**busy, "hitches": {"count": 3, "causes": {"memory_wait": 3}, "worst": []}}
        (tmp_path / "vm.json").write_text(json.dumps(waiting))
        got = analysis.tool_perf_diagnose("vm")
        assert any("compressed or swapped out" in r for r in got["recommendations"]), got
        for hz, fps, p50, p95, label in ((60, 60.1, 16.6, 17.2, "DISPLAY_SYNCED"), (120, 119.9, 8.33, 8.9, "DISPLAY_SYNCED"),
                                         (None, 60.1, 16.6, 25.0,"CPU_SUBMISSION_BOUND"),
                                         (None, 45.0, 22.2, 22.8, "CPU_SUBMISSION_BOUND")):
            vs = {**busy, "template": "Windows Native Trace",
                  "gpu": {**busy["gpu"], "fps_estimate": fps,
                          "frame_interval_ms": {"count": 499, "mean": 16.7, "p50": p50, "p95": p95}}}
            (tmp_path / "vs.json").write_text(json.dumps(vs))
            got = analysis.tool_perf_diagnose("vs")
            assert got["bottleneck"] == label and got["display_synced_hz"] == hz, (fps, got["bottleneck"])
            advice = " ".join(got["recommendations"])
            assert ("instancing" in advice or "queues ahead" in advice) == (label == "CPU_SUBMISSION_BOUND"), got
        # too many short encoders lowers the CPU threshold to 0.20; at 60 Hz that idle is still the display's wait
        for idle, fps, p95, label in ((0.22, 60.1, 17.2, "DISPLAY_SYNCED"), (0.22, 60.1, 25.0, "CPU_SUBMISSION_BOUND"),
                                      (0.19, 60.1, 17.2, "BALANCED")):
            shorty = {**no_spans, "encoders": {**no_spans["encoders"], "per_frame": {"count": 9, "p50": 8},
                                               "short_share": {"25": 0.5}},
                      "gpu": {**no_spans["gpu"], "fps_estimate": fps,
                              "frame_interval_ms": {"count": 499, "mean": 16.7, "p50": 16.6, "p95": p95}},
                      "gpu_idle": {**no_spans["gpu_idle"], "idle_share": idle}}
            (tmp_path / "shorty.json").write_text(json.dumps(shorty))
            got = analysis.tool_perf_diagnose("shorty")
            assert got["too_many_short_encoders"] and got["bottleneck"] == label, (idle, p95, got["bottleneck"])
        for fps, p50, p95, synced in ((119.9, 8.33, 8.9, 120), (60.1, 16.6, 17.2, 60), (119.9, 8.3, 14.0, None),
                                      (97.0, 10.3, 10.6, None), (None, None, None, None),
                                      (118.9, 8.41, 9.824, 120)):
            sync = {**no_spans, "gpu": {**no_spans["gpu"], "fps_estimate": fps,
                                        "frame_interval_ms": {"count": 499, "mean": 16.7, "p50": p50, "p95": p95}}}
            (tmp_path / "sync.json").write_text(json.dumps(sync))
            got = analysis.tool_perf_diagnose("sync")
            assert got["display_synced_hz"] == synced, (fps, got["display_synced_hz"])
            assert any("vsync" in r for r in got["recommendations"]) == bool(synced), got
        hung = {**no_spans, "gpu_activity": {"samples": 9, "device_pct": {"mean": 50}, "split_scenes": 12, "recoveries": 1,
                                             "gpu_recovered": True}}
        (tmp_path / "hung.json").write_text(json.dumps(hung))
        got = analysis.tool_perf_diagnose("hung")
        assert got["gpu_activity"]["gpu_recovered"] is True, got
        assert any("recovered 1 time" in r for r in got["recommendations"]), got
        assert any("split 12 scenes" in r for r in got["recommendations"]), got
        calm = {**no_spans, "gpu_activity": {"samples": 9, "split_scenes": 0, "recoveries": 0, "gpu_recovered": False}}
        (tmp_path / "calm.json").write_text(json.dumps(calm))
        got = analysis.tool_perf_diagnose("calm")
        assert not any("recovered" in r or "split" in r for r in got["recommendations"]), got
        spilled = {**no_spans, "shader_spills": {"events": 4, "bytes": 8192, "encoders": 2}}
        (tmp_path / "spilled.json").write_text(json.dumps(spilled))
        got = analysis.tool_perf_diagnose("spilled")
        assert any("spill" in r and "8192" in r for r in got["recommendations"]), got
        (tmp_path / "partial.json").write_text(json.dumps({**no_spans, "shader_spills": {"events": 1}}))
        assert any("1 shader register spills" in r and "encoders" not in r for r in analysis.tool_perf_diagnose("partial")["recommendations"])
        (tmp_path / "nospill.json").write_text(json.dumps({**no_spans, "shader_spills": {"events": 0}}))
        assert not any("spill" in r for r in analysis.tool_perf_diagnose("nospill")["recommendations"])
        (tmp_path / "winbusy.json").write_text(json.dumps({**busy, "template": "Windows Native Trace"}))
        assert any("queues ahead" in r for r in analysis.tool_perf_diagnose("winbusy")["recommendations"])
        assert not analysis.tool_perf_diagnose("new", min_encoders=8)["too_many_short_encoders"]
        for run, kwargs, words in (("old", {}, "record it again"), ("new", {"short_us": 30}, "short_us is one of")):
            try:
                analysis.tool_perf_diagnose(run, **kwargs)
                raise AssertionError(f"{run} {kwargs} must fail")
            except paths.ToolError as error:
                assert words in str(error), error
    finally:
        config.OUT = saved

def test_compare(tmp_path):
    """perf_compare reports encoder and idle changes and each label's change in GPU ms per frame, largest first,
    and names a run summarized before encoders existed instead of returning nothing for it."""
    from metal_gpu_trace import analysis, config, paths

    def summary(frames, encoders, buffers, short, idle, labels):
        return {"gpu": {"frames": frames, "fps_estimate": 100.0},
                "encoders": {"per_frame": {"p50": encoders}, "command_buffers_per_frame": {"p50": buffers},
                             "short_share": {"25": short, "50": short},
                             "by_label": [{"label": n, "per_frame": c, "total_ms": t} for n, c, t in labels]},
                "gpu_idle": {"idle_share": idle, "idle_ms_per_frame": {"p50": idle * 10}}}
    saved, config.OUT = config.OUT, tmp_path
    try:
        # a: 100 frames; b: 200 frames, so Blit's total doubles while its ms per frame stays
        (tmp_path / "a.json").write_text(json.dumps(summary(100, 2, 1, 0.02, 0.4, [
            ("Render Command", 1.0, 500.0), ("Blit Command", 1.0, 10.0), ("Old Pass", 1.0, 50.0)])))
        (tmp_path / "b.json").write_text(json.dumps(summary(200, 7, 5, 0.5, 0.75, [
            ("Render Command", 3.0, 800.0), ("Blit Command", 4.0, 20.0), ("New Pass", 1.0, 400.0)])))
        (tmp_path / "old.json").write_text(json.dumps({"gpu": {"frames": 300, "fps_estimate": 90.0}}))
        got = analysis.tool_perf_compare("a", "b")
        assert got["encoders"]["encoders_per_frame_p50"] == {"a": 2, "b": 7, "change": 5, "change_pct": 250.0}
        assert got["encoders"]["short_encoder_share"] == {"a": 0.02, "b": 0.5, "change": 0.48, "change_pct": None}
        assert got["encoders"]["gpu_idle_share"]["change"] == 0.35, got["encoders"]
        assert [(r["label"], r["state"], r["ms_per_frame_change"]) for r in got["labels"]] == [
            ("New Pass", "new", 2.0), ("Render Command", "changed", -1.0), ("Old Pass", "gone", -0.5),
            ("Blit Command", "changed", 0.0)], got["labels"]
        assert got["metrics"]["fps"]["change"] == 0.0 and got["too_short"] == []
        old = analysis.tool_perf_compare("old", "b")
        assert old["encoders"]["missing_in"] == ["old"] and "labels" not in old, old
        assert old["metrics"]["fps"] == {"a": 90.0, "b": 100.0, "change": 10.0, "change_pct": 11.1}, old["metrics"]
        try:
            analysis.tool_perf_compare("a", "b", short_us=30)
            raise AssertionError("short_us 30 must fail")
        except paths.ToolError as error:
            assert "short_us is one of" in str(error), error
    finally:
        config.OUT = saved

def test_baseline(tmp_path):
    """perf_baseline saves copies of several runs as a reference with their range, perf_runs leaves the reference
    file out, and perf_check judges a run against that range: same inside it, regressed when FPS falls below it by
    more than the margin or an encoder per frame is added, improved when FPS rises above it, and still usable once
    the reference's runs are deleted."""
    from metal_gpu_trace import analysis, config, paths

    def summary(fps, gpu_ms, encoders, frames=300):
        return {"gpu": {"frames": frames, "fps_estimate": fps, "frame_gpu_ms": {"mean": gpu_ms, "p95": gpu_ms * 2},
                        "frame_interval_ms": {"p95": 20.0}},
                "encoders": {"per_frame": {"p50": encoders}, "command_buffers_per_frame": {"p50": 5},
                             "short_share": {"25": 0.5}, "by_label": [{"label": "Render", "per_frame": 1.0, "total_ms": 1.0}]},
                "gpu_idle": {"idle_share": 0.4, "idle_ms_per_frame": {"p50": 4}}}
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        for tick, (name, fps) in enumerate((("r1", 60.0), ("r2", 62.0), ("r3", 61.0))):
            path = tmp_path / f"{name}.json"
            path.write_text(json.dumps(summary(fps, 4.3, 7)))
            os.utime(path, (1_000_000 + tick, 1_000_000 + tick))  # distinct times: file clocks can tie on Windows
        got = analysis.tool_perf_baseline("ds", ["r1", "r2", "r3"])
        assert got["range"]["fps"] == {"min": 60.0, "max": 62.0} and got["runs"] == ["r1", "r2", "r3"], got
        assert [r["run"] for r in analysis.tool_perf_runs()["rows"]] == ["r3", "r2", "r1"]
        assert analysis.tool_perf_baseline()["baselines"][0]["name"] == "ds"
        cases = {"same": summary(59.0, 4.4, 7), "regressed_fps": summary(55.0, 4.3, 7),
                 "regressed_enc": summary(61.0, 4.3, 8), "improved": summary(65.0, 4.3, 7),
                 "short": summary(61.0, 4.3, 7, frames=50), "old": {"gpu": {"frames": 300, "fps_estimate": 61.0}},
                 "edge": summary(58.0, 4.3, 7)}
        for name, s in cases.items():
            (tmp_path / f"{name}.json").write_text(json.dumps(s))
        assert analysis.tool_perf_check("same", "ds")["verdict"] == "same"
        fps = analysis.tool_perf_check("regressed_fps", "ds")
        assert fps["verdict"] == "regressed" and fps["regressed"][0]["metric"] == "fps", fps
        enc = analysis.tool_perf_check("regressed_enc", "ds")
        assert [r["metric"] for r in enc["regressed"]] == ["encoders_per_frame_p50"], enc
        assert enc["comparison"]["encoders"]["encoders_per_frame_p50"]["b"] == 8
        assert analysis.tool_perf_check("improved", "ds")["verdict"] == "improved"
        # 60, 62, 61: mean 61, sd 1, t(2) 2.920 * sqrt(4/3) = 3.372; GPU ms is equal in every run, so it has no band
        for name, verdict, falls in (("same", "same", "inside"), ("regressed_fps", "regressed", "worse"),
                                     ("improved", "improved", "better"), ("edge", "regressed", "inside")):
            got = analysis.tool_perf_check(name, "ds")
            assert got["verdict"] == verdict and got["noise"]["fps"]["falls"] == falls, (name, got)
            assert got["noise"]["fps"]["band90"] == [57.628, 64.372] and list(got["noise"]) == ["fps"], got["noise"]
        assert "hint" in analysis.tool_perf_check("short", "ds")
        old = analysis.tool_perf_check("old", "ds")
        assert old["verdict"] == "same" and "encoders_per_frame_p50" in old["unchecked"], old
        for name in ("r1", "r2", "r3"):
            (tmp_path / f"{name}.json").unlink()
        assert analysis.tool_perf_check("same", "ds")["verdict"] == "same", "a reference outlives its runs"
        for bad in (("bad name!", ["same"]), ("nope", None), (None, ["same"])):
            try:
                analysis.tool_perf_baseline(*bad)
                raise AssertionError(bad)
            except paths.ToolError:
                pass
        try:
            analysis.tool_perf_check("same", "nope")
            raise AssertionError("missing reference must fail")
        except paths.ToolError as error:
            assert "no reference" in str(error)
    finally:
        config.OUT, config.BASELINES = saved

def test_check_against_a_one_run_reference_says_its_noise_is_not_measured(tmp_path):
    """A reference of several runs already carries the noise in its range; a one-run reference has none, so a 3.1 %
    dip reads regressed. The verdict stays, and the result says the noise was not measured."""
    from metal_gpu_trace import analysis, config

    def summary(fps):
        return {"gpu": {"frames": 300, "fps_estimate": fps, "frame_gpu_ms": {"mean": 4.3, "p95": 8.6},
                        "frame_interval_ms": {"p95": 20.0}},
                "encoders": {"per_frame": {"p50": 7}, "command_buffers_per_frame": {"p50": 5}, "short_share": {"25": 0.5},
                             "by_label": [{"label": "Render", "per_frame": 1.0, "total_ms": 1.0}]},
                "gpu_idle": {"idle_share": 0.4, "idle_ms_per_frame": {"p50": 4}}}
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        for tick, (name, fps) in enumerate((("r1", 100.0), ("r2", 97.0), ("dip", 96.9))):
            path = tmp_path / f"{name}.json"
            path.write_text(json.dumps(summary(fps)))
            os.utime(path, (1_000_000 + tick, 1_000_000 + tick))
        analysis.tool_perf_baseline("one", ["r1"])
        analysis.tool_perf_baseline("two", ["r1", "r2"])
        one = analysis.tool_perf_check("dip", "one")
        assert one["verdict"] == "regressed" and "not measured" in one["note"], one
        analysis.tool_perf_baseline("flat", ["dip"])
        assert "note" not in analysis.tool_perf_check("dip", "flat"), "a same verdict needs no noise warning"
        two = analysis.tool_perf_check("dip", "two")
        assert two["verdict"] == "same" and "note" not in two, two
        assert "noise" not in one and "noise" not in two, "a band needs 3 reference runs"
    finally:
        config.OUT, config.BASELINES = saved

def test_baseline_record(tmp_path):
    """perf_baseline_record records count runs named name-1.. with perf_record's arguments and saves them as the
    reference; count outside 1 to 10 fails before recording."""
    from metal_gpu_trace import config, experiments, paths, recording
    made = []

    def fake_record(label, **kw):
        made.append((label, kw))
        (tmp_path / f"{label}_20261018-000000.json").write_text(json.dumps(
            {"gpu": {"frames": 300, "fps_estimate": 60.0 + len(made), "frame_gpu_ms": {"mean": 4.0}},
             "encoders": {"per_frame": {"p50": 7}, "command_buffers_per_frame": {"p50": 5}}}))
    saved = recording.tool_perf_record, config.OUT, config.BASELINES
    recording.tool_perf_record, config.OUT, config.BASELINES = fake_record, tmp_path, tmp_path / "baselines.json"
    try:
        got = experiments.tool_perf_baseline_record("ds", count=2, workload="drawstress", api="d3d12", seconds=30)
        assert [m[0] for m in made] == ["ds-1", "ds-2"] and made[0][1] == {"workload": "drawstress", "api": "d3d12", "seconds": 30}
        assert got["runs"] == ["ds-1_20261018-000000", "ds-2_20261018-000000"], got
        assert got["range"]["fps"] == {"min": 61.0, "max": 62.0}, got
        for bad in (0, 11):
            try:
                experiments.tool_perf_baseline_record("ds", count=bad)
                raise AssertionError(bad)
            except paths.ToolError:
                pass
        assert len(made) == 2
    finally:
        recording.tool_perf_record, config.OUT, config.BASELINES = saved

def test_perf_sweep(tmp_path):
    """perf_sweep records one run per value of one variable, alternating the order each round, takes each metric's
    median per value, fits GPU ms per frame on draws (dim^3) and refuses bad input before recording."""
    from metal_gpu_trace import config, experiments, paths, recording
    made = []

    def fake_record(label, **kw):
        made.append((label, kw.get("dim"), kw.get("env", "")))
        dim = kw.get("dim") or 10
        (tmp_path / f"{label}_20261018-000000.json").write_text(json.dumps(
            {"gpu": {"frames": 300, "fps_estimate": 1000 / (0.5 + 0.001 * dim ** 3), "frame_gpu_ms": {"mean": 0.5 + 0.001 * dim ** 3},
                     "stutter_rate_pct": 1.0}}))
    saved = recording.tool_perf_record, config.OUT
    recording.tool_perf_record, config.OUT = fake_record, tmp_path
    try:
        got = experiments.tool_perf_sweep("t", "dim", [10, 20, 30], rounds=2, seconds=30)
        assert [m[0] for m in made] == ["t-1-r1", "t-2-r1", "t-3-r1", "t-3-r2", "t-2-r2", "t-1-r2"], made
        assert [m[1] for m in made] == [10, 20, 30, 30, 20, 10], made
        assert [r["value"] for r in got["rows"]] == [10, 20, 30] and len(got["rows"][0]["runs"]) == 2, got
        assert got["rows"][2]["metrics"]["frame_gpu_ms_mean"] == 27.5, got
        fit = got["fit"]
        assert fit["x"] == "dim^3" and abs(fit["ms_per_unit"] - 0.001) < 1e-9 and abs(fit["ms_fixed"] - 0.5) < 1e-9, fit
        assert fit["r2"] == 1.0 and not got["too_short"], got
        made.clear()
        env = experiments.tool_perf_sweep("e", "env:MULLION_X", ["0", "1"], env="A=1")
        assert [m[2] for m in made] == ["A=1 MULLION_X=0", "A=1 MULLION_X=1"] and env["fit"] is None, (made, env)
        made.clear()
        for variable, values, rounds in (("fps", [1, 2], 1), ("dim", [10], 1), ("dim", list(range(2, 11)), 1),
                                         ("dim", [2, 3, 4, 5, 6, 7, 8], 4), ("dim", [10, "x"], 1), ("env:bad name", [1, 2], 1),
                                         ("dim", [10, 20], 0)):
            try:
                experiments.tool_perf_sweep("t", variable, values, rounds=rounds)
                raise AssertionError((variable, values, rounds))
            except paths.ToolError:
                pass
        assert not made
    finally:
        recording.tool_perf_record, config.OUT = saved

def sweep_with_app_column(tmp_path, columns_by_dim, **call):
    """Runs perf_sweep over dim with recording stubbed; each run's summary holds the app_metrics `columns_by_dim` gives."""
    from metal_gpu_trace import config, experiments, recording
    made, tmp_path = [], pathlib.Path(tempfile.mkdtemp(dir=tmp_path))  # a folder per call: run names repeat

    def fake_record(label, **kw):
        made.append(kw)
        dim = kw.get("dim") or 10
        block = {"columns": columns_by_dim(dim)} if columns_by_dim(dim) is not None else {}
        (tmp_path / f"{label}_20261018-000000.json").write_text(json.dumps(
            {"gpu": {"frames": 300, "fps_estimate": 60.0, "frame_gpu_ms": {"mean": 4.0}}, "app_metrics": block}))
    saved = recording.tool_perf_record, config.OUT
    recording.tool_perf_record, config.OUT = fake_record, tmp_path
    try:
        return experiments.tool_perf_sweep("t", "dim", [10, 20, 30], **call), made
    finally:
        recording.tool_perf_record, config.OUT = saved


def test_perf_sweep_measures_a_column_of_the_programs_own_telemetry(tmp_path):
    """metric="app_metrics.<col>" reports the median over rounds of that column's mean per value and fits it on the swept
    variable; without it the answer has no `metric`, and a light recording is the default."""
    got, made = sweep_with_app_column(tmp_path, lambda d: {"draws": {"mean": 2.0 * d ** 3 + 5}}, rounds=2,
                                      metric="app_metrics.draws")
    assert got["metric"] == "app_metrics.draws", got
    assert [r["metrics"]["app_metrics.draws"] for r in got["rows"]] == [2005.0, 16005.0, 54005.0], got["rows"]
    fit = got["app_fit"]
    assert fit["x"] == "dim^3" and abs(fit["per_unit"] - 2.0) < 1e-6 and abs(fit["fixed"] - 5.0) < 1e-6 and fit["r2"] == 1.0, fit
    assert all(kw["tier"] == "light" for kw in made), "a program-telemetry sweep needs no memory table"
    plain, made = sweep_with_app_column(tmp_path, lambda d: {"draws": {"mean": 1.0}})
    assert "metric" not in plain and "app_fit" not in plain and all("tier" not in kw for kw in made), plain
    _, made = sweep_with_app_column(tmp_path, lambda d: {"draws": {"mean": 1.0}}, metric="app_metrics.draws", tier="deep")
    assert all(kw["tier"] == "deep" for kw in made), "an explicit tier wins"


def test_perf_sweep_says_when_the_column_is_missing_from_a_run(tmp_path):
    got, _ = sweep_with_app_column(tmp_path, lambda d: {"draws": {"mean": 3.0}} if d != 20 else None, metric="app_metrics.draws")
    values = [r["metrics"]["app_metrics.draws"] for r in got["rows"]]
    assert values == [3.0, None, 3.0] and got["app_fit"] is None, got
    got, _ = sweep_with_app_column(tmp_path, lambda d: {"other": {"mean": 3.0}}, metric="app_metrics.draws")
    assert all(r["metrics"]["app_metrics.draws"] is None for r in got["rows"]) and got["app_fit"] is None, got


def test_perf_sweep_refuses_a_bad_metric_before_recording(tmp_path):
    from metal_gpu_trace import experiments, paths
    for bad in ("fps", "app_metrics.", "app_metrics.a b", "app_metrics.x/y", "app_metrics." + "a" * 65, 7, ""):
        try:
            experiments.tool_perf_sweep("t", "dim", [10, 20], metric=bad)
            raise AssertionError(bad)
        except paths.ToolError as error:
            assert "app_metrics" in str(error), error


def test_perf_ab(tmp_path):
    """perf_ab records A B B A, passes each side's env on, and calls a metric better or worse only when every B value
    lies outside A's range; a bad env or rounds fails before recording."""
    from metal_gpu_trace import config, experiments, paths, recording
    made = []

    def fake_record(label, **kw):
        made.append((label, kw["env"]))
        fps = 100.0 if label.split("-")[-1][0] == "a" else 150.0
        (tmp_path / f"{label}_20261018-000000.json").write_text(json.dumps(
            {"gpu": {"frames": 300, "fps_estimate": fps + len(made) / 10, "frame_gpu_ms": {"mean": 4.0},
                     "stutter_rate_pct": 2.0}}))
    saved = recording.tool_perf_record, config.OUT
    recording.tool_perf_record, config.OUT = fake_record, tmp_path
    try:
        got = experiments.tool_perf_ab("t", "", "MULLION_X=1", seconds=30)
        assert made == [("t-a1", ""), ("t-b1", "MULLION_X=1"), ("t-b2", "MULLION_X=1"), ("t-a2", "")], made
        assert got["metrics"]["fps_estimate"]["verdict"] == "better", got
        assert got["metrics"]["frame_gpu_ms_mean"]["verdict"] == "same", got
        assert got["metrics"]["fps_1pct_low"]["verdict"] == "unknown" and not got["too_short"], got
        for kwargs in ({"env_b": "NOT A PAIR"}, {"rounds": 0}, {"rounds": 6}):
            try:
                experiments.tool_perf_ab("t", **({"env_a": "", "env_b": ""} | kwargs))
                raise AssertionError(kwargs)
            except paths.ToolError:
                pass
        assert len(made) == 4
    finally:
        recording.tool_perf_record, config.OUT = saved
    assert experiments.ab_verdict([10, 12], [11, 20], True) == "same"
    assert experiments.ab_verdict([10, 12], [5, 9], True) == "worse" and experiments.ab_verdict([10, 12], [5, 9], False) == "better"

def test_cold_warm(tmp_path):
    """perf_report counts hitches per minute, and cold_warm_report counts the shader_compile hitches only the first run has."""
    from metal_gpu_trace import config, experiments, paths, recording
    starts = [i * 10.0 for i in range(100)]
    starts[50:] = [t + 100 for t in starts[50:]]
    found = perf_report_frames.attribute_hitches(list(range(100)), starts, [1.0] * 100, [(500, 560)], [], [])
    assert found["count"] == 1 and found["per_minute"] == round(1 / ((starts[-1] - starts[0]) / 60000), 2), found
    assert perf_report_frames.attribute_hitches([0], [0.0], [1.0], [], [], [])["count"] == 0

    def summary(compiles, busy):
        return {"gpu": {"frames": 900}, "hitches": {"count": compiles + 1, "per_minute": 3.0,
                                                    "causes": {"shader_compile": compiles, "cpu_or_wait": 1}},
                "graphics_compiler": {"busy_ms": busy}}
    report = experiments.cold_warm_report("g", ("g-first_1", summary(5, 120.0)), ("g-second_1", summary(1, 8.0)))
    assert report["first_seen_hitches"] == 4 and report["first"]["compiler_busy_ms"] == 120.0, report
    assert report["extra_hitches_in_first"] == 4, report
    assert experiments.cold_warm_report("g", ("a", summary(0, 0.0)), ("b", summary(2, 3.0)))["first_seen_hitches"] == 0
    single = perf_report_frames.attribute_hitches([0, 1], [0.0, 10.0], [1.0, 1.0], [], [], [])
    assert single["per_minute"] == 0.0 and perf_report_frames.attribute_hitches([0], [0.0], [1.0], [], [], [])["per_minute"] is None
    original_out, original_record = config.OUT, recording.tool_perf_record
    config.OUT = tmp_path
    made = []

    def fake_record(label, **kwargs):  # writes the summary a real recording would
        made.append((label, kwargs))
        (tmp_path / f"{label}_20260101-000000.json").write_text(json.dumps(summary(5 if label.endswith("first") else 1, 9.0)))
    recording.tool_perf_record = fake_record
    try:
        if sys.platform == "win32":  # the tool reads Metal tables: macOS only
            try:
                experiments.tool_perf_cold_warm("w", program="x", seconds=5)
            except paths.ToolError:
                return
            raise AssertionError("perf_cold_warm must refuse to run on Windows")
        real = experiments.tool_perf_cold_warm("w", program="x", seconds=5)
    finally:
        config.OUT, recording.tool_perf_record = original_out, original_record
    assert [m[0] for m in made] == ["w-first", "w-second"] and made[0][1] == {"program": "x", "seconds": 5}, made
    assert real["first_seen_hitches"] == 4 and real["first"]["run"] == "w-first_20260101-000000", real
    try:
        experiments.tool_perf_cold_warm("bad name", program="x")
        raise AssertionError("a name with a space must be refused")
    except paths.ToolError:
        pass

def test_markdown_and_export(tmp_path):
    """perf_compare markdown=true adds tables with the headline numbers and the labels that changed most, and
    perf_export_trace writes one Chrome trace slice per GPU frame without making a new run."""
    from metal_gpu_trace import analysis, config, paths, traces

    def summary(fps, ms):
        return {"gpu": {"frames": 300, "fps_estimate": fps, "frame_gpu_ms": {"mean": ms, "p95": ms * 2},
                        "frame_interval_ms": {"p95": 20.0}},
                "encoders": {"per_frame": {"p50": 7}, "command_buffers_per_frame": {"p50": 5},
                             "short_share": {"25": 0.5}, "by_label": [{"label": "Render", "per_frame": 1.0, "total_ms": ms * 300}]},
                "gpu_idle": {"idle_share": 0.4, "idle_ms_per_frame": {"p50": 4}}}
    (tmp_path / "a.json").write_text(json.dumps(summary(60.0, 4.0)))
    (tmp_path / "b.json").write_text(json.dumps(summary(50.0, 5.0)))
    (tmp_path / "a.frames.csv").write_text("frame,start_ms,gpu_ms_compute,gpu_ms_fragment,gpu_ms_vertex,gpu_ms_total\n"
                                           "1,10.5,0.1,0.2,0.3,0.6\n2,27.0,0.1,0.2,0.3,0.6\n")
    saved, config.OUT = config.OUT, tmp_path
    try:
        assert "markdown" not in analysis.tool_perf_compare("a", "b")
        md = analysis.tool_perf_compare("a", "b", markdown=True)["markdown"]
        assert "| fps | 60.0 | 50.0 | -10.0 | -16.7 |" in md and "| Render |" in md, md
        got = traces.tool_perf_export_trace("a")
        assert got == {"file": "a.chrome-trace", "frames": 2}, got
        events = json.loads((tmp_path / got["file"]).read_text())["traceEvents"]
        assert events[0]["ts"] == 10500.0 and events[0]["dur"] == 600.0 and events[0]["args"]["fragment"] == 0.2, events
        assert sorted(r["run"] for r in analysis.tool_perf_runs()["rows"]) == ["a", "b"], "the export is not a run"
        try:
            traces.tool_perf_export_trace("b")
            raise AssertionError("a run without frames.csv must fail")
        except paths.ToolError as error:
            assert "per-frame" in str(error)
    finally:
        config.OUT = saved

def test_judge_matches_perf_check(tmp_path):
    """analysis.judge is perf_check's rule: it says worse for exactly the metrics perf_check lists as regressed and
    better for those it lists as improved."""
    from metal_gpu_trace import analysis, config

    for name, fps in (("r1", 62.4), ("r2", 62.4), ("r3", 62.2)):
        (tmp_path / f"{name}.json").write_text(json.dumps(_change_summary("g", fps)))
    saved = config.OUT, config.BASELINES
    config.OUT, config.BASELINES = tmp_path, tmp_path / "baselines.json"
    try:
        analysis.tool_perf_baseline("ref", ["r1", "r2", "r3"])
        span = analysis.ranges(analysis.load_baselines()["ref"]["summaries"])
        for i, (fps, gpu, enc, buf) in enumerate(((70.0, 4.0, 7, 5), (50.0, 5.0, 8, 6), (62.3, 3.0, 6, 4), (64.2, 4.1, 7, 5), (60.4, 4.1, 7, 5))):
            (tmp_path / f"x{i}.json").write_text(json.dumps(_change_summary("g", fps, gpu, enc, buf)))
            check = analysis.tool_perf_check(f"x{i}", "ref")
            s = json.loads((tmp_path / f"x{i}.json").read_text())
            for metric, (get, _) in analysis.CHECKED.items():
                got = analysis.judge(metric, get(s), span[metric], 3)
                assert (got == "worse") == (metric in [r["metric"] for r in check["regressed"]]), (i, metric, got)
                assert (got == "better") == (metric in [r["metric"] for r in check["improved"]]), (i, metric, got)
        assert analysis.judge("fps", None, span["fps"], 3) is None and analysis.judge("fps", 60.0, None, 3) is None
    finally:
        config.OUT, config.BASELINES = saved

def _warn_summary(fps, gpu_ms, frames, duration, layer):
    return {"gpu": {"frames": frames, "fps_estimate": fps, "frame_gpu_ms": {"mean": gpu_ms, "p50": gpu_ms, "p95": gpu_ms},
                    "frame_interval_ms": {"p95": 20.0}},
            "encoders": {"per_frame": {"p50": 7}, "command_buffers_per_frame": {"p50": 5}, "short_share": {"25": 0.5}, "by_label": []},
            "gpu_idle": {"idle_share": 0.4, "idle_ms_per_frame": {"p50": 4}}, "duration_s": duration, "layer": layer}


def _change_summary(program, fps, gpu_ms=4.0, encoders=7, buffers=5, peak=90.0):
    s = _warn_summary(fps, gpu_ms, 400, 60.0, {"none": "native"})
    s["encoders"].update(per_frame={"p50": encoders}, command_buffers_per_frame={"p50": buffers})
    return {**s, "process": {"arguments": program}, "metal_memory_mib": {"peak": peak}}


def test_windows_against_metal(tmp_path):
    """A Windows run against a Metal run says which numbers do not compare and skips the encoders, in perf_compare, its
    Markdown; two runs from one side compare as before."""
    from metal_gpu_trace import analysis, config

    def summary(platform, fps):
        return {"device": {"platform": platform},
                "gpu": {"frames": 300, "fps_estimate": fps, "frame_gpu_ms": {"mean": 4.0, "p95": 6.0}, "frame_interval_ms": {"p95": 20.0}},
                "encoders": {"per_frame": {"p50": 7}, "command_buffers_per_frame": {"p50": 5}, "short_share": {"25": 0.5},
                             "by_label": []},
                "gpu_idle": {"idle_share": 0.4, "idle_ms_per_frame": {"p50": 4}}}
    for run, platform in (("mac", "macOS"), ("mac2", "macOS"), ("win", "Windows")):
        (tmp_path / f"{run}.json").write_text(json.dumps(summary(platform, 60.0)))
        (tmp_path / f"{run}.frames.csv").write_text("frame,start_ms,gpu_ms_total\n1,0.0,4.0\n2,16.0,4.0\n")
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        cross = analysis.tool_perf_compare("mac", "win", markdown=True)
        assert cross["measure"]["a"] == "metal" and cross["measure"]["b"] == "windows", cross.get("measure")
        assert cross["measure"]["not_comparable"] == ["gpu_ms_mean", "gpu_ms_p95", "metal_mib_peak"]
        assert "not_comparable" in cross["encoders"] and "labels" not in cross
        assert "Not comparable between a Windows and a Metal run" in cross["markdown"]
        assert "measure" not in analysis.tool_perf_compare("mac", "mac2")
        for run, locked in (("mac", True), ("mac2", False)):
            locked_summary = summary("macOS", 60.0)
            locked_summary["machine"] = {"screen_locked": locked}
            (tmp_path / f"{run}.json").write_text(json.dumps(locked_summary))
        screen = analysis.tool_perf_compare("mac", "mac2")["screen"]
        assert screen["a"] is True and screen["b"] is False and "GPU ms" in screen["note"] and "unlocked" in screen["note"], screen
        for run, share in (("mac", {"Minimum": 0.65, "Medium": 0.35, "Maximum": 0.0}), ("mac2", {"Minimum": 1.0})):
            state_summary = summary("macOS", 60.0)
            state_summary["gpu_performance_state_share"] = share
            (tmp_path / f"{run}.json").write_text(json.dumps(state_summary))
        state = analysis.tool_perf_compare("mac", "mac2")["gpu_state"]
        assert state["a"] == 0.35 and state["b"] == 0.0 and "GPU ms" in state["note"] and "performance state" in state["note"], state
        for share_b in ({"Minimum": 0.8, "Medium": 0.2}, None):
            near = summary("macOS", 60.0)
            if share_b:
                near["gpu_performance_state_share"] = share_b
            (tmp_path / "mac2.json").write_text(json.dumps(near))
            assert "gpu_state" not in analysis.tool_perf_compare("mac", "mac2"), share_b
        for run, low, changed in (("mac", False, False), ("mac2", True, False)):
            power_summary = summary("macOS", 60.0)
            power_summary["machine"] = {"power": {"start": {"low_power_mode": low, "thermal_warning": False},
                                                  "end": {"low_power_mode": low, "thermal_warning": False}, "changed": changed}}
            (tmp_path / f"{run}.json").write_text(json.dumps(power_summary))
        power = analysis.tool_perf_compare("mac", "mac2")["power"]
        assert power["a"]["low_power_mode"] is False and power["b"]["low_power_mode"] is True and "low power" in power["note"], power
        power_summary["machine"]["power"]["changed"] = True  # same state at the start, but it changed in the middle of b
        power_summary["machine"]["power"]["start"]["low_power_mode"] = False
        (tmp_path / "mac2.json").write_text(json.dumps(power_summary))
        assert "changed during" in analysis.tool_perf_compare("mac", "mac2")["power"]["note"]
        (tmp_path / "mac2.json").write_text(json.dumps(summary("macOS", 60.0)))  # a generation without the key: no warning
        assert "power" not in analysis.tool_perf_compare("mac", "mac2")
        locked_summary["machine"] = {"screen_locked": True}
        (tmp_path / "mac2.json").write_text(json.dumps(locked_summary))
        assert "screen" not in analysis.tool_perf_compare("mac", "mac2")
        (tmp_path / "mac.json").write_text(json.dumps(summary("macOS", 60.0)))
        (tmp_path / "mac2.json").write_text(json.dumps(summary("macOS", 60.0)))
        assert "screen" not in analysis.tool_perf_compare("mac", "mac2")
        slow = summary("Windows", 60.0)
        slow["gpu"]["frame_gpu_ms"]["mean"] = 9.0
        (tmp_path / "win-slow.json").write_text(json.dumps(slow))
        analysis.tool_perf_baseline("ref", ["mac", "mac2"])
        check = analysis.tool_perf_check("win-slow", "ref")
        assert check["verdict"] == "same" and "gpu_ms_mean" in check["unchecked"] and "hint_measure" in check, check
        assert analysis.tool_perf_check("mac2", "ref")["verdict"] == "same" and "hint_measure" not in analysis.tool_perf_check("mac2", "ref")
    finally:
        config.OUT, config.BASELINES = saved

def test_gate_and_spread(tmp_path):
    """perf_gate passes only when every budget holds and fails on a missing number; perf_baseline reports the spread of
    its runs as a % of the midpoint."""
    from metal_gpu_trace import analysis, config, paths

    def summary(fps):
        return {"gpu": {"frames": 300, "fps_estimate": fps, "fps_1pct_low": 40.0, "stutter_rate_pct": 0.5,
                        "frame_gpu_ms": {"mean": 4.0, "p95": 6.0}}, "hitches": {"count": 2}, "metal_memory_mib": {"peak": 120.0},
                "encoders": {"per_frame": {"p50": 3}, "command_buffers_per_frame": {"p50": 2}}}
    for run, fps in (("g1", 60.0), ("g2", 66.0)):
        (tmp_path / f"{run}.json").write_text(json.dumps(summary(fps)))
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        ok = analysis.tool_perf_gate("g1", fps_min=55, hitches_max=2, metal_mib_max=150)
        assert ok["pass"] and [c["ok"] for c in ok["checks"]] == [True, True, True], ok
        bad = analysis.tool_perf_gate("g1", fps_min=61, gpu_ms_p95_max=6.0)
        assert not bad["pass"] and [c["ok"] for c in bad["checks"]] == [False, True], bad
        (tmp_path / "g3.json").write_text(json.dumps({"gpu": {"frames": 300}}))
        missing = analysis.tool_perf_gate("g3", fps_1pct_low_min=30)
        assert not missing["pass"] and missing["checks"][0]["value"] is None, missing
        for kwargs in ({}, {"run": "nope", "fps_min": 1}):
            try:
                analysis.tool_perf_gate(**({"run": "g1"} | kwargs))
                raise AssertionError(f"{kwargs} must fail")
            except paths.ToolError:
                pass
        got = analysis.tool_perf_baseline("ref", ["g1", "g2"])
        assert got["spread_pct"]["fps"] == 9.5 and got["range"]["fps"] == {"min": 60.0, "max": 66.0}, got
    finally:
        config.OUT, config.BASELINES = saved

def test_history(tmp_path):
    """perf_history lists the runs of a prefix oldest first with the change from first to last, flags a series that
    mixes Windows and Metal or has under 3 runs, and refuses an unknown prefix."""
    from metal_gpu_trace import analysis, config, paths

    def summary(platform, fps, hitches):
        return {"device": {"platform": platform}, "gpu": {"frames": 300, "fps_estimate": fps, "frame_gpu_ms": {"mean": 4.0}},
                "hitches": {"count": hitches}}
    for i, (platform, fps, hitches) in enumerate((("macOS", 60.0, 1), ("macOS", 57.0, 3), ("macOS", 54.0, 4))):
        path = tmp_path / f"v{i}.json"
        path.write_text(json.dumps(summary(platform, fps, hitches)))
        os.utime(path, (1000 + i, 1000 + i))
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        got = analysis.tool_perf_history("v")
        assert [r["run"] for r in got["runs"]] == ["v0", "v1", "v2"] and got["change"]["fps"]["change"] == -6.0, got
        assert got["change"]["hitches"]["change"] == 3 and "hint" not in got, got
        assert analysis.tool_perf_history("v", limit=2)["runs"][0]["run"] == "v1"
        assert "under 3 runs" in analysis.tool_perf_history("v0")["hint"]
        (tmp_path / "w0.json").write_text(json.dumps(summary("Windows", 50.0, 0)))
        (tmp_path / "v9.json").write_text(json.dumps(summary("Windows", 50.0, 0)))
        assert "mixes Windows and Metal" in analysis.tool_perf_history("v")["hint"]
        for prefix in ("zzz", "../v"):
            try:
                analysis.tool_perf_history(prefix)
                raise AssertionError(f"{prefix} must fail")
            except paths.ToolError:
                pass
    finally:
        config.OUT, config.BASELINES = saved

def test_listings_survive_hostile_files(tmp_path):
    """perf_runs and perf_history skip a link to nothing, a file of the wrong type and a summary cut short, and never take
    panel.json for a recording; read_frames leaves out a frame number too big for a float; names fit the files they make."""
    from metal_gpu_trace import analysis, config, paths

    good = {"gpu": {"frames": 300, "fps_estimate": 60.0, "frame_gpu_ms": {"mean": 4.0}}, "hitches": {"count": 1}}
    for name in ("v0", "v1"):
        (tmp_path / f"{name}.json").write_text(json.dumps(good))
    os.symlink(tmp_path / "nowhere.json", tmp_path / "v2.json")
    (tmp_path / "v3.json").write_text('{"gpu": {"frames": 3')
    for name, hostile in (("v4", {"gpu": "x", "process": "x"}), ("v5", {"metal_memory_mib": "x"}), ("v6", {"layer": 5}),
                          ("v7", {"layer": {"a": 1}}), ("v8", {"process_rss_mib": "x"})):
        (tmp_path / f"{name}.json").write_text(json.dumps(hostile))
    (tmp_path / "panel.json").write_text(json.dumps([{"id": "tests", "on": True}]))
    (tmp_path / "v0.frames.csv").write_text("frame,start_ms,gpu_ms_total\n" + "9" * 400 + ",1.0,1.0\n1," + "9" * 400 + ",1.0\n2,5.0,1.0\n")
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        runs = {r["run"] for r in analysis.tool_perf_runs()["rows"]}
        assert {"v0", "v1"} <= runs and not runs & {"v2", "v3", "panel"}, runs
        assert [r["run"] for r in analysis.tool_perf_history("v")["runs"]][:2] == ["v0", "v1"]
        try:
            analysis.tool_perf_history("p")
            raise AssertionError("panel.json is not a recording")
        except paths.ToolError as error:
            assert "no run starts with p" in str(error), error
        assert analysis.read_frames("v0") == [(2, 5.0, 1.0)]
    finally:
        config.OUT, config.BASELINES = saved
    (tmp_path / "baselines.json").write_text("{}")
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        for spelling in ("Baselines", "BASELINES", "Panel", "panel"):  # a volume that ignores case opens the same file
            try:
                paths.run_path(spelling)
                raise AssertionError(f"{spelling} is not a recording")
            except paths.ToolError:
                pass
    finally:
        config.OUT, config.BASELINES = saved
    assert paths.name_ok("a" * 120) and not paths.name_ok("a" * 121) and not paths.name_ok("\u00e9" * 61)
    assert not paths.name_ok(".trace") and not paths.name_ok("..a"), "a name that starts with a dot is hidden"


def test_tools_answer_a_summary_of_the_wrong_type_with_a_tool_error(tmp_path):
    """perf_compare, perf_check, perf_gate, perf_diagnose and perf_baseline say a recording or a reference is not in the
    form the recorder writes with a ToolError, never with a stray exception, whichever section has the wrong type."""
    from metal_gpu_trace import analysis, config, paths

    def write(name, summary):
        (tmp_path / f"{name}.json").write_text(json.dumps(summary))
    for name in ("r1", "r2", "r3", "good"):
        write(name, _change_summary("g", 60.0))
    hostile = {"s1": {"gpu": "x"}, "s2": {"gpu": {"fps_estimate": "fast", "frame_gpu_ms": "x", "frames": "many"}},
               "s3": {"encoders": "x", "gpu": {"fps_estimate": 60.0}}, "s4": {"encoders": {"per_frame": "x", "short_share": 3}},
               "s5": {"hitches": 5, "metal_memory_mib": [1], "gpu": {"fps_estimate": [60]}}, "s6": {"encoders": {"per_frame": {"p50": "x"}, "short_share": {"25": "x"}}}}
    for name, summary in hostile.items():
        write(name, summary)
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        analysis.tool_perf_baseline("ref", ["r1", "r2", "r3"])
        evil = {"summaries": [{"gpu": "x"}, {"gpu": {"fps_estimate": "x"}}], "runs": ["r1", "r2"], "skip_s": 0}
        (tmp_path / "baselines.json").write_text(json.dumps({"ref": json.loads((tmp_path / "baselines.json").read_text())["ref"], "evil": evil}))
        calls = []
        for bad in hostile:
            calls += [(f"compare {bad}", lambda bad=bad: analysis.tool_perf_compare("good", bad)),
                      (f"compare {bad} first", lambda bad=bad: analysis.tool_perf_compare(bad, "good")),
                      (f"check {bad}", lambda bad=bad: analysis.tool_perf_check(bad, "ref")),
                      (f"gate {bad}", lambda bad=bad: analysis.tool_perf_gate(bad, fps_min=30.0, hitches_max=3, metal_mib_max=100.0)),
                      (f"diagnose {bad}", lambda bad=bad: analysis.tool_perf_diagnose(bad)),
                      (f"baseline {bad}", lambda bad=bad: analysis.tool_perf_baseline("n_" + bad, [bad, "r1", "r2"]))]
        calls += [("check against evil", lambda: analysis.tool_perf_check("good", "evil")),
                  ("list references", lambda: analysis.tool_perf_baseline())]
        refused = 0
        for label, call in calls:
            try:
                call()
            except paths.ToolError as error:
                refused += 1
                assert str(tmp_path) not in str(error), (label, error)
            except Exception as error:  # noqa: BLE001 (the point of the test)
                raise AssertionError(f"{label}: {type(error).__name__} escaped: {error}") from None
        assert refused >= len(hostile), f"only {refused} of {len(calls)} calls were refused"
    finally:
        config.OUT, config.BASELINES = saved

def test_write_file_does_not_follow_a_link(tmp_path):
    """paths.write_file writes a file, replacing one, and refuses a link instead of writing through it."""
    from metal_gpu_trace import paths

    target = tmp_path / "page.html"
    paths.write_file(target, "one")
    paths.write_file(target, "two")
    assert target.read_text() == "two"
    victim = tmp_path / "precious.txt"
    victim.write_text("PRECIOUS")
    link = tmp_path / "link.html"
    os.symlink(victim, link)
    try:
        paths.write_file(link, "overwritten")
        raise AssertionError("a link must be refused")
    except paths.ToolError as error:
        assert "link" in str(error) and str(tmp_path) not in str(error), error
    assert victim.read_text() == "PRECIOUS"
    (tmp_path / "folder").mkdir()
    try:
        paths.write_file(tmp_path / "folder", "x")
        raise AssertionError("a folder is not a file")
    except paths.ToolError:
        pass


def test_the_tools_that_write_into_the_runs_folder_do_not_follow_a_link(tmp_path):
    """perf_baseline and trace_chrome (the files they write) refuse a link planted in the runs folder."""
    from metal_gpu_trace import analysis, config, paths, traces

    victim = tmp_path / "precious.txt"
    victim.write_text("{}")
    runs = tmp_path / "runs"
    runs.mkdir()
    for name in ("r1", "r2", "r3"):
        (runs / f"{name}.json").write_text(json.dumps(_change_summary("g", 60.0)))
    (runs / "r1.frames.csv").write_text("frame,start_ms,gpu_ms_total\n1,0.0,4.0\n")
    os.symlink(victim, runs / "baselines.json")
    os.symlink(victim, runs / "r1.chrome-trace")
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (runs, runs / "baselines.json")
    try:
        for call in (lambda: analysis.tool_perf_baseline("ref", ["r1", "r2", "r3"]),
                     lambda: traces.tool_perf_export_trace("r1")):
            try:
                call()
                raise AssertionError("a link must be refused")
            except paths.ToolError:
                pass
        (runs / "baselines.json").unlink()
        (runs / "baselines.json").write_text("not json")
        try:
            analysis.tool_perf_baseline()
            raise AssertionError("a baselines.json that is not JSON must be refused")
        except paths.ToolError as error:
            assert "baselines.json" in str(error) and str(tmp_path) not in str(error), error
    finally:
        config.OUT, config.BASELINES = saved
    assert victim.read_text() == "{}"


def test_importing_the_server_survives_an_unusable_metal_trace_out(tmp_path):
    """A METAL_TRACE_OUT that cannot be resolved (a link loop raises on Python before 3.13) does not stop the import:
    project.apply reports it in every tool call instead."""
    import subprocess
    import sys

    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    src = pathlib.Path(__file__).resolve().parent.parent / "src"
    code = (f"import sys; sys.path.insert(0, {str(src)!r}); from metal_gpu_trace import config, project; "
            "project.apply(None, {'METAL_TRACE_OUT': " + repr(str(loop)) + "}); print('ok', bool(config.PROJECT_ERROR) or sys.version_info >= (3, 13))")
    got = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=tmp_path,
                         env={"HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
                              "PATH": os.environ.get("PATH", ""), "METAL_TRACE_OUT": str(loop)})  # Windows reads USERPROFILE
    assert got.returncode == 0 and got.stdout.strip() == "ok True", got.stderr[-300:]


def test_read_frames_parses_a_file_once_and_follows_its_changes(tmp_path):
    """Reading the same unchanged frames.csv again does not parse it again (a tool reads it several times per
    request); a file that changed, in size or in time, is read afresh; the caller may change what it gets."""
    import os
    from metal_gpu_trace import analysis, config

    csv_path = tmp_path / "r.frames.csv"
    csv_path.write_text("frame,start_ms,gpu_ms_total\n1,0.0,4.0\n2,16.0,4.0\n")
    parsed = []
    real = analysis._csv_rows
    analysis._csv_rows = lambda *a, **k: (parsed.append(1), real(*a, **k))[1]
    saved, config.OUT = config.OUT, tmp_path
    try:
        first = analysis.read_frames("r")
        assert first == [(1, 0.0, 4.0), (2, 16.0, 4.0)] and len(parsed) == 1
        first.append("changed by the caller")
        assert analysis.read_frames("r") == [(1, 0.0, 4.0), (2, 16.0, 4.0)] and len(parsed) == 1, "the cache is not shared"
        csv_path.write_text("frame,start_ms,gpu_ms_total\n1,0.0,4.0\n2,16.0,4.0\n3,32.0,5.0\n")
        assert len(analysis.read_frames("r")) == 3 and len(parsed) == 2
        csv_path.write_text("frame,start_ms,gpu_ms_total\n1,0.0,9.0\n2,16.0,9.0\n3,32.0,9.0\n")  # same size, same second
        os.utime(csv_path, ns=(csv_path.stat().st_atime_ns, csv_path.stat().st_mtime_ns + 1000))  # NTFS keeps 100 ns
        assert analysis.read_frames("r")[0] == (1, 0.0, 9.0) and len(parsed) == 3
    finally:
        analysis._csv_rows, config.OUT = real, saved


def test_windows_runs_without_encoders(tmp_path):
    """Two Windows runs recorded with PresentMon or DWM have no encoder spans: comparing them and diagnosing one gives
    no encoder verdict instead of the misleading "short_us is one of ..." error, also against a summary written
    before 0.23.0 (every cut at 0.0)."""
    from metal_gpu_trace import analysis, config, metrics, paths
    empty = {"device": {"platform": "Windows"}, "gpu": {"frames": 200},
             "encoders": metrics.encoder_stats([], {}), "gpu_idle": metrics.idle_gaps([])}
    old = {**empty, "encoders": {**empty["encoders"], "short_share": {str(c): 0.0 for c in metrics.SHORT_US}}}
    for sa, expected in ((empty, None), (old, 0.0)):
        result = analysis.compare_summaries(sa, empty, "a", "b")
        assert result["encoders"]["short_encoder_share"]["a"] == expected, result["encoders"]
        assert result["encoders"]["short_encoder_share"]["b"] is None, result["encoders"]
    try:
        analysis.compare_summaries(empty, empty, "a", "b", short_us=33)
    except paths.ToolError as error:
        assert "short_us is one of" in str(error)
    else:
        raise AssertionError("an unknown short_us must still be refused")
    saved = config.OUT
    config.OUT = tmp_path
    try:
        (tmp_path / "w.json").write_text(json.dumps(empty), encoding="utf-8")
        verdict = analysis.tool_perf_diagnose("w")
        try:
            analysis.tool_perf_diagnose("w", short_us=33)
        except paths.ToolError as error:
            assert "short_us is one of" in str(error)
        else:
            raise AssertionError("diagnose must refuse an unknown short_us")
    finally:
        config.OUT = saved
    assert verdict["too_many_short_encoders"] is False, verdict


def test_perf_runs_names_the_project(tmp_path):
    """perf_runs says which project's recordings it lists, and null without a project file."""
    from metal_gpu_trace import analysis, config
    saved = config.OUT, config.BASELINES, config.PROJECT
    config.OUT, config.BASELINES = tmp_path, tmp_path / "baselines.json"
    try:
        config.PROJECT = None
        assert analysis.tool_perf_runs()["project"] is None
        config.PROJECT = {"name": "mullion"}
        assert analysis.tool_perf_runs()["project"] == "mullion"
    finally:
        config.OUT, config.BASELINES, config.PROJECT = saved


def test_unpresented_is_surfaced(tmp_path):
    """A run whose program stopped presenting carries gpu.unpresented: perf_compare, perf_check, perf_baseline and
    perf_diagnose say so with a note, and perf_gate fails it, since its frame numbers cover only part of the run."""
    from metal_gpu_trace import analysis, config
    stall = {"frames": [252], "from_s": 3.363, "span_s": 17.4, "command_buffers": 4141, "gpu_ms": 10977.0,
             "share_of_gpu_time": 0.91}

    def summary(unpresented=None):
        gpu = {"frames": 300, "fps_estimate": 230.0, "frame_gpu_ms": {"mean": 2.6, "p95": 3.4}, "frame_interval_ms": {"p95": 7.0}}
        if unpresented:
            gpu["unpresented"] = unpresented
        return {"gpu": gpu, "encoders": {"per_frame": {"p50": 2}, "command_buffers_per_frame": {"p50": 1},
                                         "short_share": {"25": 0.01}, "by_label": []},
                "gpu_idle": {"idle_share": 0.4, "idle_ms_per_frame": {"p50": 1.6}}}
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        (tmp_path / "good.json").write_text(json.dumps(summary()))
        (tmp_path / "bad.json").write_text(json.dumps(summary(stall)))
        compared = analysis.tool_perf_compare("good", "bad")
        assert compared["unpresented"]["runs"] == {"bad": stall} and "window" in compared["unpresented"]["note"], compared
        assert "unpresented" not in analysis.tool_perf_compare("good", "good")
        assert analysis.tool_perf_baseline("ref", ["good", "bad"])["unpresented"]["runs"] == {"bad": stall}
        assert "unpresented" not in analysis.tool_perf_baseline("clean", ["good"])
        assert analysis.tool_perf_check("bad", "clean")["unpresented"]["runs"] == {"bad": stall}
        gate = analysis.tool_perf_gate("bad", fps_min=1)
        assert not gate["pass"] and gate["unpresented"]["runs"] == {"bad": stall}, gate
        assert analysis.tool_perf_gate("good", fps_min=1)["pass"]
        diagnosis = analysis.tool_perf_diagnose("bad")
        assert diagnosis["unpresented"]["runs"] == {"bad": stall} and "3.363" in diagnosis["recommendations"][0], diagnosis
        assert "unpresented" not in analysis.tool_perf_diagnose("good")
        frames = "frame,start_ms,gpu_ms_total\n" + "".join(f"{i},{1000 + i * 10},2.0\n" for i in range(300))
        early = dict(stall, from_s=0.2, span_s=1.5)
        (tmp_path / "load.json").write_text(json.dumps(summary(early)))
        (tmp_path / "load.frames.csv").write_text(frames)
        assert not analysis.tool_perf_gate("load", fps_min=1)["pass"], "the whole run holds the stall"
        assert analysis.tool_perf_gate("load", fps_min=1, skip_s=1)["pass"], "skip_s past the stall leaves it out"
        (tmp_path / "late.json").write_text(json.dumps(summary(stall)))
        (tmp_path / "late.frames.csv").write_text(frames)
        assert not analysis.tool_perf_gate("late", fps_min=1, skip_s=1)["pass"], "a stall after the cut stays"
        assert "stopped presenting" in diagnosis["recommendations"][0], diagnosis["recommendations"][0]
    finally:
        config.OUT, config.BASELINES = saved


def _put_table_run(out, run, gz):
    """Writes a summary and a 400-frame table (10 ms frames, a 40 ms hitch at frames 21 and 301) for `run`, as `.csv.gz`
    (a recording made now) or as plain `.csv` (one made before the gzip change), with a Metal memory table likewise."""
    from metal_gpu_trace import tables
    t, starts = 0.0, []
    for i in range(400):
        t += 40.0 if i in (20, 300) else 10.0
        starts.append(round(t, 3))
    worst = [{"frame": f, "interval_ms": 40.0, "cause": "shader_compile", "cpu_pct": 100.0} for f in (21, 301)]
    summary = {"gpu": {"frames": 400, "fps_estimate": 90.0, "frame_gpu_ms": {"mean": 4.0, "p50": 4.0, "p95": 4.0, "max": 4.0},
                       "frame_interval_ms": {"p95": 10.0}},
               "hitches": {"count": 2, "threshold_ms": 15.0, "causes": {"shader_compile": 2}, "worst": worst},
               "metal_memory_mib": {"peak": 90.0},
               "encoders": {"per_frame": {"p50": 2}, "command_buffers_per_frame": {"p50": 1}, "short_share": {"25": 0.1},
                            "by_label": []},
               "gpu_idle": {"idle_share": 0.1, "idle_ms_per_frame": {"p50": 1}}}
    (out / f"{run}.json").write_text(json.dumps(summary))
    frames = [(i + 1, s, 4.0) for i, s in enumerate(starts)]
    memory = [(s, (90 if s < 1500 else 60) * 2**20) for s in starts[::10]]
    tables.write(out, f"{run}.frames", ["frame", "start_ms", "gpu_ms_total"], frames, compress=gz)
    tables.write(out, f"{run}.metal_memory", ["time_ms", "metal_allocated_bytes"], memory, compress=gz)


def test_old_csv_and_new_csv_gz_read_the_same_in_every_tool(tmp_path):
    """A recording whose tables are plain `.csv` (made before 0.26.0) answers perf_compare, perf_history, perf_gate and
    perf_export_trace with the same numbers as one whose tables are `.csv.gz`."""
    from metal_gpu_trace import analysis, config, traces
    for run, gz in (("old1", False), ("old2", False), ("new1", True), ("new2", True)):
        _put_table_run(tmp_path, run, gz)
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        assert (tmp_path / "old1.frames.csv").exists() and (tmp_path / "new1.frames.csv.gz").exists()
        old = analysis.tool_perf_compare("old1", "old2", skip_s=1.5)
        new = analysis.tool_perf_compare("new1", "new2", skip_s=1.5)
        assert old["metrics"] == new["metrics"] and old["skipped_s"] == new["skipped_s"] == 1.5, (old, new)
        assert new["metrics"]["metal_mib_peak"]["a"] == 60.0, "memory comes from the gz table too"
        hist = {p: [{k: v for k, v in r.items() if k != "run"} for r in analysis.tool_perf_history(p, skip_s=1.5)["runs"]]
                for p in ("old", "new")}
        assert hist["old"] == hist["new"] and len(hist["new"]) == 2, hist
        assert analysis.tool_perf_gate("old1", hitches_max=1, skip_s=1.5) == dict(
            analysis.tool_perf_gate("new1", hitches_max=1, skip_s=1.5), run="old1")
        a, b = traces.tool_perf_export_trace("old1"), traces.tool_perf_export_trace("new1")
        assert a["frames"] == b["frames"] == 400, (a, b)
        assert (tmp_path / "old1.chrome-trace").read_text() == (tmp_path / "new1.chrome-trace").read_text()
    finally:
        config.OUT, config.BASELINES = saved


def test_truncated_gz_gives_tool_error(tmp_path):
    """A `.csv.gz` that is cut short, damaged or not gzip at all is a ToolError that says to record again, in every
    reader, never a gzip or zlib exception."""
    from metal_gpu_trace import analysis, config, paths, traces
    _put_table_run(tmp_path, "cut", True)
    for name in ("frames", "metal_memory"):
        path = tmp_path / f"cut.{name}.csv.gz"
        data = path.read_bytes()
        path.write_bytes(data[: len(data) // 2])
    (tmp_path / "bad.json").write_text("{}")
    (tmp_path / "bad.frames.csv.gz").write_text("not gzip at all")
    saved, config.OUT = config.OUT, tmp_path
    try:
        for call in (lambda: analysis.read_frames("cut"), lambda: analysis.read_memory("cut"),
                     lambda: analysis.read_frames("bad"), lambda: traces.tool_perf_export_trace("cut"),
                     lambda: traces.tool_perf_export_trace("bad")):
            try:
                call()
            except paths.ToolError as error:
                assert "cannot be read; record it again" in str(error), error
            else:
                raise AssertionError("an unreadable table must raise ToolError")
    finally:
        config.OUT = saved


def test_schema_of_defaults_to_one():
    """A summary says which generation it is in `schema_version`; one without it, or with a value that is not a whole
    number of 1 or more, is generation 1."""
    from metal_gpu_trace import metrics
    assert metrics.SCHEMA_VERSION == 3
    for value in (None, "2", 0, -1, True, 2.0, [2]):
        assert metrics.schema_of({"schema_version": value}) == 1, value
    assert metrics.schema_of({}) == 1 and metrics.schema_of({"schema_version": 2}) == 2
    assert metrics.schema_of({"schema_version": 3}) == 3
    for hostile in (None, [], "x", 7):
        assert metrics.schema_of(hostile) == 1, hostile


COMMON_KEYS = {"frame_pacing", "memory_pressure", "boundness", "submission_overhead", "api", "background_load"}  # a new key needs its docs


def _mac_summary(**more):
    return {"device": {"platform": "macOS"}, "gpu": {"fps_estimate": 60.0, "fps_1pct_low": 50.0, "fps_01pct_low": 40.0,
                                                      "stutter_rate_pct": 1.5, "frame_jitter_ms": 0.8},
            "metal_memory_mib": {"samples": 3, "peak": 120.0}, "process_rss_mib": {"count": 3, "max": 300.0},
            "layer": {"fingerprint": "abc", "wine": "wine", "wine_version": "9.0"}, **more}


def _windows_summary(source="presentmon", **more):
    return {"device": {"platform": "Windows"}, "gpu": {"fps_estimate": 90.0, "fps_1pct_low": 70.0, "fps_01pct_low": 60.0,
                                                        "stutter_rate_pct": 0.5, "frame_jitter_ms": 0.3, "source": source},
            "process_rss_mib": {"count": 3, "max": 500.0}, "layer": {"none": "native Windows"}, **more}


def test_common_block_has_the_same_keys_on_both_platforms():
    """schema_version 3 adds `common`: the same keys whatever engine wrote the summary, so a new key is a decision."""
    from metal_gpu_trace import metrics
    for s in (_mac_summary(), _windows_summary(), {}):
        assert set(metrics.common_block(s)) == COMMON_KEYS, s
    for s in (_mac_summary(), _windows_summary()):
        common = metrics.common_block(s)
        for name in ("boundness", "submission_overhead"):  # not measured the same way on both: never invented
            assert common[name]["comparable"] is False and common[name]["reason"], common[name]


def test_common_api_of_a_windows_run_is_read_from_the_engine_not_guessed():
    """A Windows summary's common.api.runtime is the engine's graphics_api.runtime when it is a known one; a missing,
    odd or `unknown` value stays `unknown`, and a layer the engine found (dxvk) wins over the recorder's label."""
    from metal_gpu_trace import metrics
    win = _windows_summary()
    assert metrics.common_block(win)["api"]["runtime"] == "unknown"
    win["graphics_api"] = {"runtime": "d3d12", "translation_layer": None}
    assert metrics.common_block(win)["api"]["runtime"] == "d3d12"
    win["graphics_api"] = {"runtime": "d3d11", "translation_layer": "dxvk"}
    assert metrics.common_block(win)["api"] == {"runtime": "d3d11", "translation_layer": "dxvk"}
    for odd in ({"runtime": "banana"}, {"runtime": 5}, "d3d12", None, {}):
        win["graphics_api"] = odd
        assert metrics.common_block(win)["api"]["runtime"] == "unknown", odd
    assert metrics.common_block(_mac_summary())["api"]["runtime"] == "metal"  # macOS is untouched


def test_common_block_names_where_each_number_comes_from():
    from metal_gpu_trace import metrics
    mac, win = metrics.common_block(_mac_summary()), metrics.common_block(_windows_summary())
    assert mac["frame_pacing"] == {"fps_estimate": 60.0, "fps_1pct_low": 50.0, "fps_01pct_low": 40.0,
                                   "stutter_rate_pct": 1.5, "frame_jitter_ms": 0.8, "source": "xctrace"}
    assert win["frame_pacing"]["source"] == "presentmon" and win["frame_pacing"]["fps_estimate"] == 90.0
    assert mac["memory_pressure"] == {"peak_mib": 120.0, "source": "metal-allocated"}  # not the RSS, which is also there
    assert win["memory_pressure"] == {"peak_mib": 500.0, "source": "process-rss"}
    assert mac["api"] == {"runtime": "metal", "translation_layer": "abc wine 9.0"}
    assert win["api"] == {"runtime": "unknown", "translation_layer": "native"}  # the runtime is read from PresentMon later


def test_common_block_keeps_what_was_not_measured_empty():
    from metal_gpu_trace import metrics
    log = _windows_summary(source="drawstress-log")
    log["gpu"].update(fps_1pct_low=None, fps_01pct_low=None, stutter_rate_pct=None, frame_jitter_ms=None)
    pacing = metrics.common_block(log)["frame_pacing"]
    assert pacing["fps_1pct_low"] is None and pacing["stutter_rate_pct"] is None and pacing["source"] == "drawstress-log"
    bare = metrics.common_block({"gpu": {}})
    assert bare["memory_pressure"] == {"peak_mib": None, "source": None}
    assert bare["api"]["translation_layer"] == "unknown" and bare["frame_pacing"]["fps_estimate"] is None
    for hostile in (None, [], "x", {"gpu": None, "layer": "x", "metal_memory_mib": []}):
        assert set(metrics.common_block(hostile)) == COMMON_KEYS, hostile


def test_compare_reads_every_generation_and_does_not_subtract_unlike_memory(tmp_path):
    """perf_compare over generations 1, 2 and 3: memory pressure is compared only when both runs measured it the same
    way (a Metal allocation against a process RSS are two things)."""
    from metal_gpu_trace import analysis, config, metrics
    base = {"gpu": {"frames": 500, "fps_estimate": 60.0, "frame_gpu_ms": {"mean": 5.0, "p95": 6.0},
                    "frame_interval_ms": {"p95": 17.0}},
            "encoders": {"per_frame": {"p50": 7}, "command_buffers_per_frame": {"p50": 5}, "short_share": {"25": 0.5},
                         "by_label": []}}
    runs = {"g1": base, "g2": {"schema_version": 2, **base}, "g3a": {"schema_version": 3, **_mac_summary(**base)},
            "g3b": {"schema_version": 3, **_mac_summary(**base)}, "g3w": {"schema_version": 3, **_windows_summary(**base)}}
    runs["g3a"]["common"] = metrics.common_block(runs["g3a"])
    runs["g3b"]["common"] = metrics.common_block(runs["g3b"])
    runs["g3b"]["common"]["memory_pressure"]["peak_mib"] = 150.0
    runs["g3w"]["common"] = metrics.common_block(runs["g3w"])
    for name, s in runs.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(s))
    saved, config.OUT = config.OUT, tmp_path
    try:
        for a, b in (("g1", "g2"), ("g1", "g3a"), ("g2", "g3a"), ("g3a", "g3b")):
            analysis.tool_perf_compare(a, b)
        same = analysis.tool_perf_compare("g3a", "g3b")["memory_pressure"]
        assert same["comparable"] is True and same["change"]["change"] == 30.0, same
        unlike = analysis.tool_perf_compare("g3a", "g3w")["memory_pressure"]
        assert unlike["comparable"] is False and unlike["a"]["source"] == "metal-allocated" \
            and unlike["b"]["source"] == "process-rss" and "change" not in unlike, unlike
        assert "memory_pressure" not in analysis.tool_perf_compare("g1", "g2")  # an older summary has none
    finally:
        config.OUT = saved


def test_skip_s_rebuilds_the_common_block(tmp_path):
    """With skip_s the Metal memory is recomputed without the start-up: `common` must follow it, or perf_compare gives two
    different memory peaks in one answer."""
    from metal_gpu_trace import analysis, config, metrics
    _put_table_run(tmp_path, "r", True)
    s = json.loads((tmp_path / "r.json").read_text())
    s["schema_version"], s["common"] = 3, metrics.common_block(s)
    assert s["common"]["memory_pressure"]["peak_mib"] == 90.0
    (tmp_path / "r.json").write_text(json.dumps(s))
    saved, config.OUT = config.OUT, tmp_path
    try:
        whole = analysis.steady_summary("r", 0)
        assert whole["common"]["memory_pressure"]["peak_mib"] == 90.0
        late = analysis.steady_summary("r", 1.6)  # past the first 1 500 ms, where the 90 MiB were held
        assert late["common"]["memory_pressure"]["peak_mib"] == late["metal_memory_mib"]["peak"] == 60.0, late["common"]
        assert late["common"]["frame_pacing"]["fps_estimate"] == late["gpu"]["fps_estimate"]
    finally:
        config.OUT = saved


def test_common_survives_hostile_fields():
    """A summary edited by hand or written by another version never breaks `common` or the comparison of it."""
    from metal_gpu_trace import analysis, metrics
    for layer in ({"bad": 1}, {"fingerprint": "abc"}, {"moltenvk": True, "dylib": "x"},
                  {"moltenvk": True, "dylib": {"sha256": 123}}):
        assert metrics.common_block({"layer": layer})["api"]["translation_layer"], layer
    ok = {"common": {"memory_pressure": {"source": "metal-allocated", "peak_mib": 20.0}}}
    for bad in ({"common": {"memory_pressure": {"source": "metal-allocated", "peak_mib": "10"}}},
                {"common": ["x"]}, {"common": {"memory_pressure": "x"}}):
        assert analysis.memory_pressure_change(bad, ok) is None, bad
    unmeasured = {"common": {"memory_pressure": {"source": None, "peak_mib": None}}}
    assert analysis.memory_pressure_change(unmeasured, ok) is None  # not measured is not measured differently


def _allocations():
    """The `resource_allocations` of a summary: 1 000 events over 10 s, textures the largest and mostly recycled."""
    return {"events": 1000, "mib": 800.0, "per_frame": 2.5,
            "by_type": {"Buffer": {"count": 600, "mib": 100.0}, "Texture": {"count": 380, "mib": 690.0},
                        "Heap": {"count": 20, "mib": 10.0}},
            "live": {"count": 60, "mib": 120.0, "by_mode": {"Private": {"count": 40, "mib": 100.0}, "Shared": {"count": 20, "mib": 20.0}},
                     "by_type": {"Buffer": {"count": 40, "mib": 20.0}, "Texture": {"count": 15, "mib": 95.0},
                                 "Heap": {"count": 5, "mib": 5.0}}},
            "freed": {"count": 900, "mib": 650.0}, "freed_before_recording": 3,
            "after_3s": {"count": 700, "mib": 500.0}, "per_second": [100] * 10}


def test_memory_breakdown_groups_allocations_by_type(tmp_path):
    """perf_memory_breakdown answers from the saved summary, no trace: each type's allocated and live size, how much of
    what was allocated is still live (a low share is churn) and the allocation rate after the start-up."""
    from metal_gpu_trace import analysis, config
    (tmp_path / "m.json").write_text(json.dumps({"resource_allocations": _allocations(), "metal_memory_mib": {"peak": 140.0}}))
    saved, config.OUT = config.OUT, tmp_path
    try:
        got = analysis.tool_perf_memory_breakdown("m")
        assert [t["type"] for t in got["types"]] == ["Texture", "Buffer", "Heap"], got["types"]  # largest allocated first
        texture = got["types"][0]
        assert texture["allocated"] == {"count": 380, "mib": 690.0, "mean_mib": 1.816}, texture
        assert texture["live"] == {"count": 15, "mib": 95.0} and texture["live_share_pct"] == 13.8, texture
        assert texture["gone"] == 365  # allocated and no longer live
        assert got["live"]["count"] == 60 and got["live"]["by_mode"]["Private"]["mib"] == 100.0
        assert got["freed"] == {"count": 900, "mib": 650.0} and got["freed_before_recording"] == 3
        assert got["allocated_mib_per_live_mib"] == 6.67 and got["peak_metal_mib"] == 140.0
        assert got["events_per_s_after_3s"] == 100.0, got  # 700 events over the 7 s after the third
        assert [t["type"] for t in analysis.tool_perf_memory_breakdown("m", top=1)["types"]] == ["Texture"]
        assert got["how_to_read"]
    finally:
        config.OUT = saved


def test_memory_breakdown_of_a_run_without_live_numbers(tmp_path):
    """A run recorded before `live` existed (found on a real one): what is live is unknown, never zero."""
    from metal_gpu_trace import analysis, config
    old = {k: v for k, v in _allocations().items() if k not in ("live", "freed", "freed_before_recording")}
    (tmp_path / "old.json").write_text(json.dumps({"resource_allocations": old}))
    saved, config.OUT = config.OUT, tmp_path
    try:
        got = analysis.tool_perf_memory_breakdown("old")
        assert got["live"] is None and got["allocated_mib_per_live_mib"] is None and got["freed"] is None, got
        for t in got["types"]:
            assert t["live"] is None and t["live_share_pct"] is None and t["gone"] is None, t
        assert got["types"][0]["allocated"]["count"] == 380 and "record" in got["how_to_read"]
    finally:
        config.OUT = saved


def test_memory_breakdown_refuses_numbers_that_cannot_be_right(tmp_path):
    """NaN, a negative size, a boolean or a `per_second` that is not a list never reach the client as numbers."""
    from metal_gpu_trace import analysis, config, paths
    def run(**changes):
        found = _allocations()
        found.update(changes)
        return {"resource_allocations": found}
    nan = float("nan")
    bad = {"nan": run(mib=nan), "inf": run(mib=float("inf")), "negative": run(mib=-5.0), "bool": run(events=True),
           "type_nan": run(by_type={"Buffer": {"count": 1, "mib": nan}}),
           "type_negative": run(by_type={"Buffer": {"count": -1, "mib": 1.0}}),
           "live_nan": run(live={"count": 1, "mib": nan, "by_type": {}}),
           "per_second_text": run(per_second="abcdef"), "per_second_map": run(per_second={"0": 1})}
    for name, body in bad.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(body))
    saved, config.OUT = config.OUT, tmp_path
    try:
        for name in bad:
            try:
                analysis.tool_perf_memory_breakdown(name)
            except paths.ToolError as error:
                assert "not in the form" in str(error), (name, str(error))
            else:
                raise AssertionError(f"{name} should be a ToolError")
        # edges that are valid: a start-up shorter than 3 s has no later rate; a type of zero resources has no mean
        (tmp_path / "short.json").write_text(json.dumps(run(per_second=[5, 5, 5],
                                                            by_type={"Buffer": {"count": 0, "mib": 0.0}})))
        got = analysis.tool_perf_memory_breakdown("short")
        assert got["events_per_s_after_3s"] is None and got["types"][0]["allocated"]["mean_mib"] is None, got
    finally:
        config.OUT = saved


def test_memory_breakdown_says_why_it_cannot(tmp_path):
    """A run without allocation events is a ToolError that says what to record; odd fields never become a crash."""
    from metal_gpu_trace import analysis, config, paths
    for name, body in (("none", {"gpu": {}}), ("zero", {"resource_allocations": {"events": 0}}),
                       ("win", {"device": {"platform": "Windows"}, "gpu": {}}),
                       ("odd", {"resource_allocations": {"events": 5, "by_type": [1]}})):
        (tmp_path / f"{name}.json").write_text(json.dumps(body))
    saved, config.OUT = config.OUT, tmp_path
    try:
        for name, why in (("none", "no resource allocations"), ("zero", "no resource allocations"), ("win", "Windows"),
                          ("odd", "not in the form")):
            try:
                analysis.tool_perf_memory_breakdown(name)
            except paths.ToolError as error:
                assert why in str(error), (name, str(error))
            else:
                raise AssertionError(f"{name} should be a ToolError")
        for bad in (0, -1, "x"):
            try:
                analysis.tool_perf_memory_breakdown("none", top=bad)
            except paths.ToolError:
                pass
            else:
                raise AssertionError(f"top={bad!r} should be a ToolError")
    finally:
        config.OUT = saved


def test_old_summaries_read_in_every_tool(tmp_path):
    """A summary recorded before schema_version existed (generation 1, plain `.frames.csv`, no `tier`, no `retention`)
    goes through every tool that reads recordings without error; perf_runs lists its generation."""
    from metal_gpu_trace import analysis, config
    for run, gz in (("v1a", False), ("v1b", False), ("v2a", True)):
        _put_table_run(tmp_path, run, gz)
    s = json.loads((tmp_path / "v2a.json").read_text())
    (tmp_path / "v2a.json").write_text(json.dumps({"schema_version": 2, **s}))
    assert "schema_version" not in json.loads((tmp_path / "v1a.json").read_text())
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        rows = {r["run"]: r["schema_version"] for r in analysis.tool_perf_runs()["rows"]}
        assert rows == {"v1a": 1, "v1b": 1, "v2a": 2}, rows
        analysis.tool_perf_compare("v1a", "v1b")
        analysis.tool_perf_compare("v1a", "v2a", skip_s=1.5)
        analysis.tool_perf_baseline("v1ref", ["v1a", "v1b"])
        assert analysis.tool_perf_history("v1")["runs"], "history"
        analysis.tool_perf_diagnose("v1a")
        analysis.tool_perf_gate("v1a", fps_min=1)
        assert analysis.tool_perf_check("v1a", "v1ref")["verdict"] in ("same", "better", "worse", "different")
    finally:
        config.OUT, config.BASELINES = saved


def test_compare_notes_tier_difference(tmp_path):
    """perf_compare says so when the two recordings were made at different tiers; same tier or an older recording
    without one says nothing."""
    from metal_gpu_trace import analysis, config
    for run, tier in (("l", "light"), ("s", "standard"), ("s2", "standard"), ("old", None)):
        _put_table_run(tmp_path, run, True)
        if tier:
            data = json.loads((tmp_path / f"{run}.json").read_text())
            (tmp_path / f"{run}.json").write_text(json.dumps({**data, "tier": tier}))
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        got = analysis.tool_perf_compare("l", "s")
        assert got["tier"]["a"] == "light" and got["tier"]["b"] == "standard", got.get("tier")
        assert "memory only between recordings of the same tier" in got["tier"]["note"]
        assert "tier" not in analysis.tool_perf_compare("s", "s2")
        assert "tier" not in analysis.tool_perf_compare("old", "s")
    finally:
        config.OUT, config.BASELINES = saved


def _actions_summary(**changes):
    """A clean 20 s run of 300 frames with no hitches; `changes` replace whole top-level keys."""
    base = {"label": "game", "duration_s": 20.0, "gpu": {"frames": 300, "fps_estimate": 60.0},
            "hitches": {"count": 0, "causes": {}, "worst": []}}
    return {**base, **changes}


def _shader_hitches(end_ms, cause="shader_compile"):
    return {"count": 2, "causes": {cause: 2},
            "worst": [{"frame": 5, "cause": cause, "window_ms": [50.0, 100.0]},
                      {"frame": 9, "cause": cause, "window_ms": [150.0, end_ms]}]}


FRAMES = [(i, i * 10.0, 4.0) for i in range(300)]


def _tools(actions):
    return [a["tool"] for a in actions]


def test_actions_cold_warm_on_shader_hitches():
    from metal_gpu_trace import analysis
    got = analysis.suggested_actions(_actions_summary(hitches=_shader_hitches(200.0)), "game_1")
    assert got[0] == {"tool": "perf_experiment", "arguments": {"action": "cold_warm", "name": "game-cw"}, "reason": got[0]["reason"]}, got
    assert "game_1" in got[0]["reason"] and "same program arguments" in got[0]["reason"]
    assert _tools(got) == ["perf_experiment"], "no frames file: no skip_s rule"


def test_actions_skip_s_from_startup_compile():
    from metal_gpu_trace import analysis
    got = analysis.suggested_actions(_actions_summary(hitches=_shader_hitches(1400.0)), "game_1", rows=FRAMES)
    assert _tools(got) == ["perf_experiment", "perf_compare"], got
    assert got[1]["arguments"] == {"skip_s": 2} and "20 longest" in got[1]["reason"], got[1]  # 1.4 s, rounded up


def test_actions_skip_s_not_suggested_when_late_or_already_skipped():
    from metal_gpu_trace import analysis
    late = analysis.suggested_actions(_actions_summary(hitches=_shader_hitches(9000.0)), "r", rows=FRAMES)  # 9 s > 25 % of 20 s
    assert _tools(late) == ["perf_experiment"], late
    early = _actions_summary(hitches=_shader_hitches(1400.0))
    assert "perf_compare" not in _tools(analysis.suggested_actions(early, "r", skip_s=2, rows=FRAMES)), "already skipped"
    assert "perf_compare" in _tools(analysis.suggested_actions(early, "r", skip_s=1, rows=FRAMES))
    other = _actions_summary(hitches=_shader_hitches(1400.0, cause="memory_growth"))
    assert analysis.suggested_actions(other, "r", rows=FRAMES) == [], "only shader compilation asks for skip_s"


def test_actions_without_frames_file_skips_rule_2():
    from metal_gpu_trace import analysis
    got = analysis.suggested_actions(_actions_summary(hitches=_shader_hitches(1400.0)), "r", rows=None)
    assert "perf_compare" not in _tools(got) and "perf_experiment" in _tools(got)
    assert "perf_compare" not in _tools(analysis.suggested_actions(_actions_summary(hitches=_shader_hitches(1400.0)), "r", rows=[]))


def test_actions_short_run():
    from metal_gpu_trace import analysis
    got = analysis.suggested_actions(_actions_summary(gpu={"frames": 60}), "r")
    assert got[0]["tool"] == "perf_record" and got[0]["arguments"] == {"seconds": 30}, got
    assert analysis.suggested_actions(_actions_summary(gpu={"frames": 100}), "r") == []


def test_actions_noisy():
    from metal_gpu_trace import analysis
    got = analysis.suggested_actions(_actions_summary(noisy_environment=True), "r")
    assert got[0]["tool"] == "perf_record" and got[0]["arguments"] == {} and "GPU" in got[0]["reason"], got
    assert analysis.suggested_actions(_actions_summary(noisy_environment=False), "r") == []


def test_actions_unpresented():
    from metal_gpu_trace import analysis
    got = analysis.suggested_actions(_actions_summary(gpu={"frames": 300, "unpresented": {"frames": [200], "from_s": 9.0}}), "r")
    assert got[0]["tool"] == "perf_record" and "visible" in got[0]["reason"], got


def test_actions_thermal():
    from metal_gpu_trace import analysis
    drift = _actions_summary(gpu={"frames": 300, "throttling_analysis": {"thermal_throttling_detected": True}})
    got = analysis.suggested_actions(drift, "r")
    assert got[0]["tool"] == "perf_experiment" and got[0]["arguments"] == {"action": "ab", "cooldown_s": 60}, got
    assert "starting value, not a measurement" in got[0]["reason"]
    by_cause = analysis.suggested_actions(_actions_summary(hitches=_shader_hitches(200.0, cause="thermal")), "r")
    assert _tools(by_cause) == ["perf_experiment"], by_cause


def test_actions_empty_for_clean_run():
    from metal_gpu_trace import analysis
    assert analysis.suggested_actions(_actions_summary(), "r", rows=FRAMES) == []


def test_actions_survive_hostile_summaries():
    from metal_gpu_trace import analysis
    for hostile in ({}, {"gpu": "x"}, {"gpu": {"frames": "many"}}, {"hitches": []}, {"hitches": {"causes": []}},
                    {"hitches": {"causes": {"shader_compile": 1}, "worst": ["x", {"cause": "shader_compile", "window_ms": "?"},
                                                                           {"cause": "shader_compile", "window_ms": [1]}]},
                     "duration_s": "long"},
                    {"hitches": {"causes": {"shader_compile": 1}, "worst": [{"cause": "shader_compile", "window_ms": [0, float("nan")]}]},
                     "duration_s": 20}, {"label": 5, "hitches": {"causes": {"shader_compile": 1}}}):
        assert isinstance(analysis.suggested_actions(hostile, "r", rows=FRAMES), list), hostile


def test_every_suggested_tool_exists():
    from metal_gpu_trace import analysis, registry
    every = {"hitches": _shader_hitches(1400.0), "gpu": {"frames": 10, "unpresented": {"frames": [1]},
                                                         "throttling_analysis": {"thermal_throttling_detected": True}},
             "noisy_environment": True, "label": "g", "duration_s": 20.0}
    got = analysis.suggested_actions(every, "r", rows=FRAMES)
    assert len(got) >= 6, _tools(got)
    for action in got:
        assert action["tool"] in registry.TOOLS, action
        assert set(action) == {"tool", "arguments", "reason"} and isinstance(action["arguments"], dict)
        properties = registry.TOOLS[action["tool"]][1]["properties"]
        assert set(action["arguments"]) <= set(properties), (action, sorted(properties))


def test_diagnose_and_compare_have_the_field(tmp_path):
    from metal_gpu_trace import analysis, config
    for run in ("a", "b"):
        _put_table_run(tmp_path, run, True)
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        s = json.loads((tmp_path / "a.json").read_text())
        (tmp_path / "a.json").write_text(json.dumps({**s, "label": "a", "duration_s": 4.0}))
        diagnosed = analysis.tool_perf_diagnose("a")
        assert "recommendations" in diagnosed and _tools(diagnosed["suggested_actions"]) == ["perf_experiment"], diagnosed["suggested_actions"]
        compared = analysis.tool_perf_compare("a", "b")
        assert [(x["tool"]) for x in compared["suggested_actions"]].count("perf_experiment") == 2, compared["suggested_actions"]
        assert any("a:" in x["reason"] for x in compared["suggested_actions"]) and any("b:" in x["reason"] for x in compared["suggested_actions"])
        clean = {k: v for k, v in s.items() if k != "hitches"}
        (tmp_path / "b.json").write_text(json.dumps(clean))
        assert analysis.tool_perf_diagnose("b")["suggested_actions"] == []
    finally:
        config.OUT, config.BASELINES = saved


def _noisy_run(tmp_path, run, noisy):
    _put_table_run(tmp_path, run, True)
    data = json.loads((tmp_path / f"{run}.json").read_text())
    if noisy is not None:
        data["noisy_environment"] = noisy
        if noisy:
            data["noisy_basis"] = {"gpu_device_pct_mean": 90.0, "process_busy_pct": 50.0, "external_pct": 40.0}
    (tmp_path / f"{run}.json").write_text(json.dumps(data))


def test_compare_warns_with_the_runs(tmp_path):
    from metal_gpu_trace import analysis, config
    for run, noisy in (("q1", False), ("q2", False), ("n1", True), ("old", None)):
        _noisy_run(tmp_path, run, noisy)
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        got = analysis.tool_perf_compare("q1", "n1")["noisy_environment"]
        assert got["runs"] == ["n1"] and "another process" in got["note"] and "repeat" in got["note"], got
        assert analysis.tool_perf_compare("n1", "n1")["noisy_environment"]["runs"] == ["n1"]
        assert "noisy_environment" not in analysis.tool_perf_compare("q1", "q2")
        assert "noisy_environment" not in analysis.tool_perf_compare("q1", "old"), "an old summary has no flag"
    finally:
        config.OUT, config.BASELINES = saved


def test_baseline_warns(tmp_path):
    from metal_gpu_trace import analysis, config
    for run, noisy in (("q1", False), ("q2", False), ("n1", True)):
        _noisy_run(tmp_path, run, noisy)
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        quiet = analysis.tool_perf_baseline("quiet", ["q1", "q2"])
        assert "noisy_environment" not in quiet, quiet
        noisy = analysis.tool_perf_baseline("loud", ["q1", "n1"])
        assert noisy["noisy_environment"]["runs"] == ["n1"], noisy.get("noisy_environment")
    finally:
        config.OUT, config.BASELINES = saved


def test_old_summary_without_flag_is_fine(tmp_path):
    from metal_gpu_trace import analysis, config
    _noisy_run(tmp_path, "old1", None)
    _noisy_run(tmp_path, "old2", None)
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        assert "noisy_environment" not in analysis.tool_perf_compare("old1", "old2")
        assert "noisy_environment" not in analysis.tool_perf_baseline("oldref", ["old1", "old2"])
        assert analysis.tool_perf_diagnose("old1")["suggested_actions"] is not None
    finally:
        config.OUT, config.BASELINES = saved


def test_actions_label_and_rows_edge_cases():
    from metal_gpu_trace import analysis
    hitches = _shader_hitches(1400.0)
    long_label = "x" * 95  # <label>-cw-second would pass 100 characters: the name is cut so it stays valid
    for label, expected in (("", "r_1-cw"), (long_label, "x" * 90 + "-cw"), ("g" * 90, "g" * 90 + "-cw"), (7, "r_1-cw"),
                            ("bad label!", "r_1-cw")):
        got = analysis.suggested_actions(_actions_summary(label=label, hitches=hitches), "r_1")
        assert got[0]["arguments"] == {"action": "cold_warm", "name": expected}, (label, got[0])
    for rows in ([()], [[]], [None], [("a", "b")], lambda: None, lambda: [()]):
        assert _tools(analysis.suggested_actions(_actions_summary(hitches=hitches), "r", rows=rows)) == ["perf_experiment"], rows


def test_frames_are_read_only_when_a_rule_needs_them(tmp_path):
    from metal_gpu_trace import analysis, config
    _put_table_run(tmp_path, "m", True)
    data = json.loads((tmp_path / "m.json").read_text())
    data["hitches"] = {"count": 1, "causes": {"memory_growth": 1}, "worst": []}
    (tmp_path / "m.json").write_text(json.dumps({**data, "label": "m"}))
    reads = []
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    real = analysis._frames_or_none
    analysis._frames_or_none = lambda run: reads.append(run) or real(run)
    try:
        analysis.tool_perf_diagnose("m")
        analysis.tool_perf_compare("m", "m")
        assert reads == [], "no shader_compile cause: the frames table stays closed"
        _put_table_run(tmp_path, "s", True)
        analysis.tool_perf_diagnose("s")
        assert reads == ["s"], reads
    finally:
        analysis._frames_or_none = real
        config.OUT, config.BASELINES = saved


def test_compare_accepts_skip_s_as_none_or_text(tmp_path):
    """skip_s as steady_summary takes it (None, a numeric string) must not break the suggestions."""
    from metal_gpu_trace import analysis, config
    for run in ("a", "b"):
        _put_table_run(tmp_path, run, True)
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        for skip in (None, "2", 0, "0", 1.5):
            got = analysis.tool_perf_compare("a", "b", skip_s=skip)
            assert isinstance(got["suggested_actions"], list), skip
    finally:
        config.OUT, config.BASELINES = saved


def test_compare_start_latency(tmp_path):
    """perf_compare shows the change in the GPU's start latency p50, and an older summary without it gives no number
    instead of an error."""
    from metal_gpu_trace import analysis, config
    saved, config.OUT = config.OUT, tmp_path
    try:
        def summary(latency):
            gpu = {"frames": 300, "fps_estimate": 60.0, "frame_interval_ms": {}, "frame_gpu_ms": {}}
            return {"gpu": {**gpu, "start_latency_ms": {"count": 9, "p50": latency}} if latency else gpu}
        for name, latency in (("a", 1.0), ("b", 1.5), ("old", None)):
            (tmp_path / f"{name}.json").write_text(json.dumps(summary(latency)))
        assert analysis.tool_perf_compare("a", "b")["metrics"]["gpu_start_latency_ms_p50"] == {
            "a": 1.0, "b": 1.5, "change": 0.5, "change_pct": 50.0}
        got = analysis.tool_perf_compare("old", "b")["metrics"]["gpu_start_latency_ms_p50"]
        assert got["a"] is None and got["b"] == 1.5, got
    finally:
        config.OUT = saved


def test_perf_runs_says_whether_the_tables_file_exists(tmp_path):
    from metal_gpu_trace import analysis
    for name in ("a", "b"):
        (tmp_path / f"{name}.json").write_text('{"schema_version": 3, "gpu": {}}')
    store(tmp_path, {"metal-gpu-intervals": (GPU, sample())}, label="a")
    saved = use(tmp_path)
    try:
        got = {r["run"]: r["tables_kept"] for r in analysis.tool_perf_runs()["rows"]}
    finally:
        config.OUT = saved
    assert got == {"a": True, "b": False}, got


def _runs_folder(tmp_path):
    """Writes four summaries with a known age order (r1 oldest) and returns their names."""
    def s(frames, layer=None, tier=None, **extra):
        return {"gpu": {"frames": frames, "fps_estimate": 60.0, "frame_gpu_ms": {"mean": 5.0, "p95": 6.0},
                        "frame_interval_ms": {"mean": 16.7, "p50": 16.6, "p95": 17.0}},
                "encoders": {"per_frame": {"p50": 3}, "command_buffers_per_frame": {"p50": 2}, "short_share": {"25": 0.1},
                             "by_label": []},
                **({"tier": tier} if tier else {}), **extra}
    made = {"pm-a": s(300, tier="light"), "pm-b": s(50, tier="standard", noisy_environment=True),
            "xx-c": s(500, tier="deep"), "pm-d": s(400, tier="standard")}
    made["pm-d"]["gpu"]["unpresented"] = {"from_s": 1, "span_s": 2}
    for age, (name, body) in enumerate(made.items()):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(body))
        os.utime(path, (1_700_000_000 + age, 1_700_000_000 + age))
    return list(made)


def test_latest_and_prev_name_the_newest_runs(tmp_path):
    """`latest` and `prev` stand for the newest two recordings in perf_compare, perf_diagnose, perf_gate and perf_check;
    with fewer recordings they fail with a message that says so."""
    from metal_gpu_trace import analysis, paths
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        for tool, args in ((analysis.tool_perf_diagnose, ("latest",)), (analysis.tool_perf_gate, ("prev",)),
                           (analysis.tool_perf_compare, ("prev", "latest"))):
            try:
                tool(*args, **({"fps_min": 1} if tool is analysis.tool_perf_gate else {}))
                raise AssertionError("no recordings: it must fail")
            except paths.ToolError as error:
                assert "perf_runs" in str(error) and "0" in str(error), error
        _runs_folder(tmp_path)
        assert analysis.resolve_run("latest") == "pm-d" and analysis.resolve_run("prev") == "xx-c"
        assert analysis.resolve_run("pm-a") == "pm-a"
        got = analysis.tool_perf_compare("prev", "latest")
        assert (got["a"], got["b"]) == ("xx-c", "pm-d"), got
        assert analysis.tool_perf_gate("latest", fps_min=30)["run"] == "pm-d"
        assert analysis.tool_perf_diagnose("prev")["run"] == "xx-c"
        analysis.tool_perf_baseline("ref", ["pm-a", "xx-c"])
        assert analysis.tool_perf_check("latest", "ref")["run"] == "pm-d"
        (tmp_path / "latest.json").write_text((tmp_path / "pm-a.json").read_text())
        assert analysis.resolve_run("latest") == "latest", "a run really named latest wins"
        (tmp_path / "latest.json").unlink()
        for f in tmp_path.glob("*.json"):
            if f.name not in ("pm-d.json", "baselines.json"):
                f.unlink()
        try:
            analysis.resolve_run("prev")
            raise AssertionError("one recording has no prev")
        except paths.ToolError as error:
            assert "prev" in str(error) and "1" in str(error), error
    finally:
        config.OUT, config.BASELINES = saved


def test_perf_runs_filters(tmp_path):
    """perf_runs filters by prefix, layer, tier, min_frames and only_clean, joined by AND, and refuses bad values."""
    from metal_gpu_trace import analysis, paths
    saved, config.OUT = config.OUT, tmp_path
    try:
        _runs_folder(tmp_path)

        def names(**kw):
            return [r["run"] for r in analysis.tool_perf_runs(**kw)["rows"]]
        assert names() == ["pm-d", "xx-c", "pm-b", "pm-a"]
        assert names(prefix="pm-") == ["pm-d", "pm-b", "pm-a"]
        assert names(tier="standard") == ["pm-d", "pm-b"]
        assert names(min_frames=300) == ["pm-d", "xx-c", "pm-a"]
        assert names(only_clean=True) == ["xx-c", "pm-a"]
        assert names(prefix="pm-", tier="standard", min_frames=100) == ["pm-d"]
        assert names(layer="no-such-layer") == []
        for bad in ({"prefix": "../x"}, {"tier": "ultra"}, {"min_frames": -1}, {"min_frames": "5"}, {"only_clean": "yes"},
                    {"layer": ""}):
            try:
                analysis.tool_perf_runs(**bad)
                raise AssertionError(f"{bad} must be refused")
            except paths.ToolError:
                pass
    finally:
        config.OUT = saved


def conforms(value, schema, where="result"):
    """Checks `value` against the small JSON Schema subset the output schemas use (type, properties, items, enum) and
    returns the first mismatch as text, or None."""
    kinds = {"string": str, "boolean": bool, "number": (int, float), "integer": int, "object": dict, "array": list,
             "null": type(None)}
    wanted = schema.get("type")
    if wanted is not None:
        wanted = [wanted] if isinstance(wanted, str) else wanted
        if not any(isinstance(value, kinds[k]) and not (k in ("number", "integer") and isinstance(value, bool))
                   for k in wanted):
            return f"{where}: {type(value).__name__} is not {wanted}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{where}: {value!r} not in {schema['enum']}"
    if isinstance(value, dict):
        for key, sub in schema.get("properties", {}).items():
            if key in value and (problem := conforms(value[key], sub, f"{where}.{key}")):
                return problem
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            if problem := conforms(item, schema["items"], f"{where}[{i}]"):
                return problem
    return None


def test_output_schemas_describe_what_the_tools_return(tmp_path):
    """perf_compare, perf_diagnose, perf_check and perf_gate return only keys their outputSchema lists, with the declared
    types, in the plain case and with the optional keys present (unpresented run, markdown, skip_s); none is required,
    since `fields` can cut any key away."""
    from metal_gpu_trace import analysis, protocol, registry, tool_schemas
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    advertised = {t["name"]: t["outputSchema"] for t in protocol.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        _runs_folder(tmp_path)
        analysis.tool_perf_baseline("ref", ["pm-a", "xx-c"])
        answers = {
            "perf_compare": [analysis.tool_perf_compare("pm-a", "xx-c"), analysis.tool_perf_compare("pm-a", "pm-d", markdown=True),
                             analysis.tool_perf_compare("pm-a", "pm-b", short_us=50)],
            "perf_diagnose": [analysis.tool_perf_diagnose("pm-a"), analysis.tool_perf_diagnose("pm-d")],
            "perf_check": [analysis.tool_perf_check("pm-a", "ref"), analysis.tool_perf_check("pm-d", "ref")],
            "perf_gate": [analysis.tool_perf_gate("pm-a", fps_min=30, hitches_max=1), analysis.tool_perf_gate("pm-d", fps_min=90)]}
    finally:
        config.OUT, config.BASELINES = saved
    for name, results in answers.items():
        pub = registry.DEPRECATED[name][0] if name in registry.DEPRECATED else name
        schema = tool_schemas.OUTPUTS[name]
        assert schema in advertised[pub].get("anyOf", [advertised[pub]]), (name, pub)
        assert schema != tool_schemas.OBJECT and "required" not in schema and schema["properties"], name
        for result in results:
            assert set(result) <= set(schema["properties"]), (name, set(result) - set(schema["properties"]))
            assert conforms(result, schema) is None, (name, conforms(result, schema))
    assert any("unpresented" in r for r in answers["perf_gate"] + answers["perf_diagnose"]), "an optional key was exercised"
    assert any("markdown" in r for r in answers["perf_compare"])
    assert conforms({"pass": "yes"}, tool_schemas.OUTPUTS["perf_gate"]) is not None, "the checker does fail on a wrong type"
    assert conforms({"verdict": "meh"}, tool_schemas.OUTPUTS["perf_check"]) is not None


def test_latest_and_prev_reach_memory_breakdown_and_export_trace(tmp_path):
    """perf_memory_breakdown and perf_export_trace advertise latest and prev, so they resolve them: the error they give
    for these summaries (no allocations, no frames file) names the real run, never `no run latest`."""
    from metal_gpu_trace import analysis, paths, traces
    saved, config.OUT = config.OUT, tmp_path
    try:
        _runs_folder(tmp_path)  # newest xx-c? no: pm-d is the newest, xx-c the one before
        for tool in (analysis.tool_perf_memory_breakdown, traces.tool_perf_export_trace):
            for alias, real in (("latest", "pm-d"), ("prev", "xx-c")):
                try:
                    tool(alias)
                    raise AssertionError("these summaries have nothing to break down or export")
                except paths.ToolError as error:
                    assert real in str(error) and "no run" not in str(error), (tool.__name__, alias, error)
    finally:
        config.OUT = saved



@support.posix_only("it makes symlinks and sets their times without following them")
def test_recordings_order_is_deterministic_and_skips_what_is_not_a_summary(tmp_path):
    """Runs with the same mtime are ordered by name, so latest and prev never flip; a link, a folder named *.json and a
    file that is not a JSON object are not recordings."""
    import os
    from metal_gpu_trace import analysis
    saved, config.OUT = config.OUT, tmp_path
    try:
        for name in ("b", "a", "c"):
            (tmp_path / f"{name}.json").write_text('{"gpu": {"frames": 1}}')
            os.utime(tmp_path / f"{name}.json", (1_700_000_000, 1_700_000_000))
        (tmp_path / "d.json").write_text('{"gpu": {"frames": 1}}')
        os.utime(tmp_path / "d.json", (1_600_000_000, 1_600_000_000))
        assert [p.stem for p in analysis._recordings()] == ["d", "a", "b", "c"]
        assert analysis.resolve_run("latest") == "c" and analysis.resolve_run("prev") == "b"
        link = tmp_path / "z.json"
        link.symlink_to(tmp_path / "a.json")
        (tmp_path / "y.json").write_text("not json")
        (tmp_path / "x.json").write_text("[1, 2]")
        (tmp_path / "w.json").mkdir()
        for i in (1, 2, 3):
            os.utime(tmp_path / f"{'zyx'[i - 1]}.json", (1_800_000_000 + i,) * 2, follow_symlinks=False)
        assert [p.stem for p in analysis._recordings()] == ["d", "a", "b", "c"]
        assert analysis.resolve_run("latest") == "c"
    finally:
        config.OUT = saved


def test_diagnose_memory_is_a_share_of_the_ram_and_gpu_saturation_wins(tmp_path):
    """high_memory is a share of device.memory-size (the old 1500 MiB when it is missing) and never precedes GPU_BOUND when
    the GPU has almost no idle time; the verdict says why, with the limiter and the start latency when they exist."""
    from metal_gpu_trace import analysis, config
    saved, config.OUT = config.OUT, tmp_path
    try:
        def summary(idle, rss, ram=None, **extra):
            gpu = {"frames": 500, "frame_gpu_ms": {"count": 500, "mean": 15.5},
                   "frame_interval_ms": {"count": 499, "mean": 16.6, "p50": 16.0, "p95": 24.0}, "stutter_rate_pct": 3.0,
                   "frame_jitter_ms": 4.0, "start_latency_ms": {"p50": 0.6}}
            enc = {"per_frame": {"p50": 2}, "command_buffers_per_frame": {"p50": 1}, "short_share": {"25": 0.0}, "by_label": []}
            device = {"memory-size": str(ram)} if ram else {}
            return {"gpu": gpu, "encoders": enc, "gpu_idle": {"idle_share": idle}, "process_rss_mib": {"max": rss},
                    "device": device, **extra}
        # (idle, rss MiB, RAM bytes, verdict): 2500 MiB is high on 4 GiB (61 %), not on 64 GiB (4 %); a busy GPU is GPU_BOUND
        for idle, rss, ram, want in ((0.18, 2500.0, 4 << 30, "MEMORY_PRESSURE_SUSPECTED"), (0.18, 2500.0, 64 << 30, "BALANCED"),
                                     (0.18, 2500.0, None, "MEMORY_PRESSURE_SUSPECTED"), (0.18, 1400.0, None, "BALANCED"),
                                     (0.05, 2500.0, 4 << 30, "GPU_BOUND"), (0.05, 2500.0, None, "GPU_BOUND")):
            (tmp_path / "m.json").write_text(json.dumps(summary(idle, rss, ram)))
            assert analysis.tool_perf_diagnose("m")["bottleneck"] == want, (idle, rss, ram, want)
        # what macOS compressed still counts: 200 MiB resident of a 2500 MiB program
        (tmp_path / "z.json").write_text(json.dumps(summary(0.18, 200.0, 4 << 30, process_footprint_mib={"max": 2500.0})))
        assert analysis.tool_perf_diagnose("z")["bottleneck"] == "MEMORY_PRESSURE_SUSPECTED"
        assert analysis.tool_perf_compare("m", "z")["metrics"]["footprint_mib_max"]["b"] == 2500.0
        (tmp_path / "bad.json").write_text(json.dumps(summary(0.18, 2500.0, "lots")))
        assert analysis.tool_perf_diagnose("bad")["bottleneck"] == "MEMORY_PRESSURE_SUSPECTED"  # unreadable RAM: old limit
        limiter = {"name": "Texture Sample Limiter", "mean": 41.2}
        (tmp_path / "l.json").write_text(json.dumps(summary(0.05, 100.0, 4 << 30, gpu_counters={"top_limiter": limiter})))
        got = analysis.tool_perf_diagnose("l")
        assert got["gpu_limiter"] == limiter and got["gpu_start_latency_ms_p50"] == 0.6, got
        assert any("Texture Sample Limiter" in w for w in got["why"]) and any("0.6 ms" in w for w in got["why"]), got
        (tmp_path / "n.json").write_text(json.dumps(summary(0.05, 100.0)))
        got = analysis.tool_perf_diagnose("n")
        assert got["gpu_limiter"] is None and not any("limited most" in w for w in got["why"]), got
        text = " ".join(got["recommendations"])
        assert not any(w in text for w in ("FSR", "shadow", "cascade")), text  # no advice for a game in any program
    finally:
        config.OUT = saved


def test_diagnose_keeps_the_verdict_of_a_saved_drawstress_summary(tmp_path):
    """A real drawstress summary (Metal, 15 s, tier light, recorded on an Apple M1 Pro) keeps its verdict: before this
    change it was CPU_SUBMISSION_BOUND with the instancing advice (idle 41 %, 103 FPS, not display synced)."""
    from metal_gpu_trace import analysis, config
    saved, config.OUT = config.OUT, tmp_path
    try:
        (tmp_path / "ds.json").write_text((pathlib.Path(__file__).parent / "data" / "drawstress-mtl-summary.json").read_text())
        got = analysis.tool_perf_diagnose("ds")
        assert got["bottleneck"] == "CPU_SUBMISSION_BOUND" and not got["too_many_short_encoders"], got
        assert got["encoders_per_frame_p50"] == 2 and got["display_synced_hz"] is None, got
        assert got["recommendations"] == ["Merge draw calls with instancing, or reduce geometry complexity and dynamic objects."]
        assert got["gpu_limiter"] is None and got["why"], got
    finally:
        config.OUT = saved


def _start_times(intervals):
    """Returns frame start times in ms for these frame intervals, the first frame at 0."""
    out, t = [0.0], 0.0
    for gap in intervals:
        t += gap
        out.append(t)
    return out


def test_suggest_skip_s_finds_where_the_interval_settles():
    """The rolling median of the frame interval, within 10 % of the run's second half, gives the whole seconds to skip."""
    from metal_gpu_trace import analysis
    steady = [16.6] * 1000
    assert analysis.suggest_skip_s(_start_times(steady)) == 0, "steady from the start"
    slow_start = [40.0] * 75 + [16.6] * 1000  # 3 s of 40 ms frames
    assert 2 <= analysis.suggest_skip_s(_start_times(slow_start)) <= 3, analysis.suggest_skip_s(_start_times(slow_start))
    assert analysis.suggest_skip_s(_start_times([16.6] * 50)) is None, "too few intervals"
    assert analysis.suggest_skip_s([]) is None and analysis.suggest_skip_s([5.0]) is None
    assert analysis.suggest_skip_s(_start_times([40.0] * 600 + [16.6] * 400)) is None, "settles only after its first half"
    noisy = [16.6 + (i % 7) * 0.2 for i in range(1000)]
    assert analysis.suggest_skip_s(_start_times(noisy)) == 0
    assert analysis.suggest_skip_s([0.0] * 300) is None, "frames with no time between them"


def test_compare_and_diagnose_return_suggested_skip_s(tmp_path):
    """perf_compare and perf_diagnose say when the start-up ends, and the result does not change because of it."""
    from metal_gpu_trace import analysis, config
    _put_table_run(tmp_path, "r", True)
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        got = analysis.tool_perf_diagnose("r")
        assert "suggested_skip_s" in got and got["suggested_skip_s"] in (0, None), got
        compared = analysis.tool_perf_compare("r", "r")
        assert set(compared.get("suggested_skip_s", {})) <= {"a", "b"}, compared
    finally:
        config.OUT, config.BASELINES = saved


def test_ab_and_sweep_fields_do_not_touch_the_verdict(tmp_path):
    """cv_pct, effect_size_pct and drift_detected are informational: the A/B verdict is still min(b) > max(a)."""
    from metal_gpu_trace import experiments
    assert experiments.cv_pct([10.0]) is None and experiments.cv_pct([0.0, 0.0]) is None
    assert experiments.cv_pct([9.0, 11.0]) == 14.14
    assert experiments.effect_size_pct([100.0, 110.0], [150.0]) == 42.86
    assert experiments.effect_size_pct([], [1.0]) is None and experiments.effect_size_pct([0.0], [1.0]) is None
    assert experiments.drift_detected([100.0, 98.0, 95.0], True) is True
    assert experiments.drift_detected([100.0, 98.0, 99.0], True) is False
    assert experiments.drift_detected([4.0, 4.1, 4.5], False) is True and experiments.drift_detected([1.0, 2.0], False) is None
    runs = {"a": ["a1", "a2", "a3"], "b": ["b1"]}
    for name, fps in (("a1", 100.0), ("a2", 98.0), ("a3", 95.0), ("b1", 120.0)):
        (tmp_path / f"{name}.json").write_text(json.dumps({"gpu": {"frames": 300, "fps_estimate": fps}}))
    from metal_gpu_trace import config
    saved, config.OUT = config.OUT, tmp_path
    try:
        fps = experiments.ab_report("t", "", "X=1", runs)["metrics"]["fps_estimate"]
    finally:
        config.OUT = saved
    assert fps["verdict"] == "better" and fps["drift_detected"] == {"a": True, "b": None}, fps
    assert fps["effect_size_pct"] == 22.45 and fps["cv_pct"]["a"] == 2.58 and fps["cv_pct"]["b"] is None, fps


def test_perf_matrix_compares_three_or_more_runs_against_a_reference(tmp_path):
    """perf_matrix gives each run's GPU ms, FPS and encoders per frame with its ratio to the reference (1.00x is the
    reference), takes latest and prev, flags short runs and refuses fewer than 3 runs, duplicates and a stranger reference."""
    from metal_gpu_trace import analysis, config, paths
    saved, config.OUT = config.OUT, tmp_path
    try:
        def put(name, fps, gpu_ms, encoders, frames=500, age=0, extra=None):
            path = tmp_path / f"{name}.json"
            data = {"gpu": {"frames": frames, "fps_estimate": fps, "frame_gpu_ms": {"mean": gpu_ms}},
                    "encoders": {"per_frame": {"p50": encoders}}}
            if extra:
                data.update(extra)
            path.write_text(json.dumps(data))
            os.utime(path, (1_000_000 + age, 1_000_000 + age))
        put("native", 100.0, 4.0, 2, extra={"context": {"env_keys": ["A", "B"]}})
        put("layer", 50.0, 8.0, 7, age=1, extra={"command_buffer_errors": 3,
                                                 "gpu_activity": {"gpu_recovered": True},
                                                 "context": {"env_keys": ["B", "C"]}})
        put("odd", 75.0, 0.0, None, frames=0, age=2,
            extra={"gpu_unattributed": {"longest_submission": {"busy_s": 24, "channel": "Compute"}}})
        got = analysis.tool_perf_matrix(["native", "layer", "odd"])
        assert got["reference"] == "native" and [r["run"] for r in got["runs"]] == ["native", "layer", "odd"], got
        assert got["runs"][0]["x"] == {"gpu_ms_per_frame": "1.00x", "fps": "1.00x", "encoders_per_frame": "1.00x"}, got
        assert got["runs"][1]["x"] == {"gpu_ms_per_frame": "2.00x", "fps": "0.50x", "encoders_per_frame": "3.50x"}, got
        assert got["runs"][2]["x"] == {"gpu_ms_per_frame": "0.00x", "fps": "0.75x", "encoders_per_frame": None}, got
        assert got["runs"][0]["status"] == ["ok"], got["runs"][0]
        assert got["runs"][1]["status"] == ["gpu_recovered", "cmd_errors"], got["runs"][1]
        assert got["runs"][2]["status"] == ["stuck"], got["runs"][2]
        assert got["runs"][0]["env_diff"] == {"only_run": [], "only_reference": []}, got["runs"][0]
        assert got["runs"][1]["env_diff"] == {"only_run": ["C"], "only_reference": ["A"]}, got["runs"][1]
        assert got["runs"][2]["env_diff"] is None, got["runs"][2]
        assert got["too_short"] == ["odd"] and "measure" not in got, got
        by_alias = analysis.tool_perf_matrix(["prev", "latest", "native"], reference="layer")
        assert by_alias["reference"] == "layer" and by_alias["runs"][1]["x"]["fps"] == "1.50x", by_alias
        for bad, words in (({"runs": ["native", "layer"]}, "3 to 8"), ({"runs": "native"}, "3 to 8"),
                           ({"runs": ["native", "layer", "layer"]}, "twice"),
                           ({"runs": ["native", "layer", "odd"], "reference": "other"}, "one of runs"),
                           ({"runs": ["native", "layer", "ghost"]}, "ghost")):
            try:
                analysis.tool_perf_matrix(**bad)
                raise AssertionError(bad)
            except paths.ToolError as error:
                assert words in str(error), (bad, error)
    finally:
        config.OUT = saved


def test_perf_matrix_status_and_env_diff_survive_odd_summaries():
    """A summary written by hand or by an older version must not break the whole table: env_keys keeps only names,
    errors counted across every process are not the run's own, and a hidden window shows as unpresented."""
    from metal_gpu_trace import analysis_compare
    rows = analysis_compare.matrix({
        "ref": {"context": {"env_keys": ["A", None, ["x"]]}},
        "hidden": {"gpu": {"unpresented": 12}, "context": {"env_keys": [1, "B"]}},
        "others": {"command_buffer_errors": 4, "command_buffer_errors_scope": "all_processes"},
        "mine": {"command_buffer_errors": 2, "command_buffer_errors_scope": "program"},
    }, "ref")
    by = {r["run"]: r for r in rows}
    assert by["hidden"]["status"] == ["unpresented"], by["hidden"]
    assert by["hidden"]["env_diff"] == {"only_run": ["B"], "only_reference": ["A"]}, by["hidden"]
    assert by["others"]["status"] == ["ok"] and by["others"]["env_diff"] is None, by["others"]
    assert by["mine"]["status"] == ["cmd_errors"], by["mine"]


def test_numeric_edges_ignore_non_finite_values_and_bool():
    """A bool RAM, a NaN or inf frame time or sample never raises or poisons a number; repeated timestamps keep the seconds
    right."""
    from metal_gpu_trace import analysis, diagnosis, experiments
    nan, inf = float("nan"), float("inf")
    assert diagnosis.ram_mib({"device": {"memory-size": True}}) is None
    assert diagnosis.ram_mib({"device": {"memory-size": "17179869184"}}) == 16384.0
    slow = _start_times([40.0] * 75 + [16.6] * 1000)
    clean = analysis.suggest_skip_s(slow)
    assert analysis.suggest_skip_s([nan] + slow) == clean and analysis.suggest_skip_s(slow + [inf, nan]) == clean
    assert analysis.suggest_skip_s([nan] * 300) is None
    repeated = [t for t in slow for _ in (0, 1)]  # every frame twice: gaps of 0 are dropped, the seconds must not shift
    assert analysis.suggest_skip_s(repeated) == clean, (analysis.suggest_skip_s(repeated), clean)
    assert experiments.cv_pct([9.0, nan, 11.0]) == 14.14 and experiments.cv_pct([nan, inf]) is None
    assert experiments.effect_size_pct([100.0, nan], [150.0, inf]) == 50.0
    assert experiments.effect_size_pct([nan], [1.0]) is None and experiments.effect_size_pct([1.0], [inf]) is None
    assert experiments.drift_detected([100.0, nan, 95.0, 90.0], True) is True


def test_perf_matrix_warns_about_mixed_tiers_and_platforms(tmp_path):
    """perf_matrix puts a warning in `warnings` when its runs differ in tier or platform, and has none when they match."""
    from metal_gpu_trace import analysis, config
    saved, config.OUT = config.OUT, tmp_path
    try:
        def put(name, tier=None, platform=None):
            body = {"gpu": {"frames": 500, "fps_estimate": 60.0, "frame_gpu_ms": {"mean": 4.0}},
                    "encoders": {"per_frame": {"p50": 2}}}
            if tier:
                body["tier"] = tier
            if platform:
                body["device"] = {"platform": platform}
            (tmp_path / f"{name}.json").write_text(json.dumps(body))
        for name in "abc":
            put(name, "standard")
        assert "warnings" not in analysis.tool_perf_matrix(["a", "b", "c"])
        put("c", "light")
        got = analysis.tool_perf_matrix(["a", "b", "c"])
        assert len(got["warnings"]) == 1 and "tier" in got["warnings"][0] and "light" in got["warnings"][0], got
        put("c", "standard", "Windows")
        got = analysis.tool_perf_matrix(["a", "b", "c"])
        assert len(got["warnings"]) == 1 and "Windows" in got["warnings"][0] and "measure" in got, got
        put("c", "light", "Windows")
        assert len(analysis.tool_perf_matrix(["a", "b", "c"])["warnings"]) == 2
    finally:
        config.OUT = saved


def test_compare_summaries_presentmon_block():
    """Windows vs Windows with presentmon includes gpu/cpu busy p50 change and present_mode_share; otherwise omitted."""
    from metal_gpu_trace import analysis
    pm_a = {"gpu_busy_ms": {"count": 3, "p50": 10.0}, "cpu_busy_ms": {"count": 3, "p50": 5.0},
            "present_mode_share": {"Hardware: Independent Flip": 0.75, "Composed: Flip": 0.25}}
    pm_b = {"gpu_busy_ms": {"count": 3, "p50": 8.0}, "cpu_busy_ms": {"count": 3, "p50": 6.0},
            "present_mode_share": {"Hardware: Independent Flip": 1.0}}
    sa = _windows_summary(presentmon=pm_a)
    sb = _windows_summary(presentmon=pm_b)
    res = analysis.compare_summaries(sa, sb, "run_a", "run_b")
    assert "presentmon" in res
    assert res["presentmon"]["gpu_busy_ms_p50"]["change"] == -2.0
    assert res["presentmon"]["cpu_busy_ms_p50"]["change"] == 1.0
    assert res["presentmon"]["present_mode_share"] == {"a": pm_a["present_mode_share"], "b": pm_b["present_mode_share"]}
    assert abs(sum(pm_a["present_mode_share"].values()) - 1.0) <= 0.001

    assert "presentmon" not in analysis.compare_summaries(sa, _mac_summary(), "run_a", "mac_b")
    assert "presentmon" not in analysis.compare_summaries(sa, _windows_summary(), "run_a", "old_b")


def test_diagnose_gpu_stuck_no_present(tmp_path):
    """perf_diagnose flags GPU_STUCK_NO_PRESENT only for one long submission without frames (or unpresented + recovery/long
    submission), never for healthy runs or plain unpresented windows."""
    from metal_gpu_trace import analysis, config
    saved, config.OUT = config.OUT, tmp_path
    try:
        enc = {"per_frame": {"p50": 2}, "command_buffers_per_frame": {"p50": 1}, "short_share": {"25": 0.0}, "by_label": []}
        healthy_gpu = {"frames": 300, "fps_estimate": 60.0,
                       "frame_gpu_ms": {"count": 300, "mean": 10.0},
                       "frame_interval_ms": {"count": 299, "mean": 16.6, "p50": 16.6, "p95": 17.0},
                       "stutter_rate_pct": 0.0, "frame_jitter_ms": 0.5}
        cases = [
            # 1. unattributed 24 s Compute submission and 0 frames -> GPU_STUCK_NO_PRESENT
            ("stuck24", {
                "gpu": {"frames": 0}, "encoders": enc, "gpu_idle": {},
                "gpu_unattributed": {"rows": 12, "busy_s": 24.0, "by_channel_s": {"Compute": 24.0},
                                     "longest_submission": {"busy_s": 24.0, "span_s": 24.1, "rows": 12, "channel": "Compute"}},
            }, "GPU_STUCK_NO_PRESENT", {"channel": "Compute", "busy_s": 24.0, "span_s": 24.1, "attributed": False}),
            # 2. unattributed 2 s submission with 300 healthy frames -> today's verdict, not stuck
            ("healthy_unattr", {
                "gpu": healthy_gpu, "encoders": enc, "gpu_idle": {"idle_share": 0.40},
                "gpu_unattributed": {"rows": 2, "busy_s": 2.0, "by_channel_s": {"Compute": 2.0},
                                     "longest_submission": {"busy_s": 2.0, "span_s": 2.0, "rows": 2, "channel": "Compute"}},
            }, "DISPLAY_SYNCED", None),
            # 3. unpresented without gpu_recovered or long submission -> window-visible advice
            ("unpres_plain", {
                "gpu": {**healthy_gpu, "unpresented": {"from_s": 5.0, "frames": 10, "gpu_ms": 5000.0}},
                "encoders": enc, "gpu_idle": {"idle_share": 0.40},
            }, "DISPLAY_SYNCED", None),
            # 4. healthy summary like octo2 (longest 0.012 s, normal frames) -> today's verdict, stuck None
            ("octo2", {
                "gpu": healthy_gpu, "encoders": enc, "gpu_idle": {"idle_share": 0.40},
                "gpu_unattributed": {"rows": 1, "busy_s": 0.012, "by_channel_s": {"Render": 0.012},
                                     "longest_submission": {"busy_s": 0.012, "span_s": 0.012, "rows": 1, "channel": "Render"}},
            }, "DISPLAY_SYNCED", None),
            # 5. a GPU recovery after it stopped presenting, with no long submission: the verdict without invented numbers
            ("recovered_only", {
                "gpu": {"frames": 0, "unpresented": {"from_s": 1.0}}, "encoders": enc, "gpu_idle": {},
                "gpu_activity": {"gpu_recovered": True, "recoveries": 1},
            }, "GPU_STUCK_NO_PRESENT", {"channel": None, "busy_s": None, "span_s": None, "attributed": False}),
            # 6. same with a short 0.2 s submission: it is not the stuck one, so it is not named
            ("recovered_short", {
                "gpu": {"frames": 0, "unpresented": {"from_s": 1.0}}, "encoders": enc, "gpu_idle": {},
                "gpu_activity": {"gpu_recovered": True, "recoveries": 1},
                "gpu_unattributed": {"rows": 1, "busy_s": 0.2, "by_channel_s": {"Compute": 0.2},
                                     "longest_submission": {"busy_s": 0.2, "span_s": 0.2, "rows": 1, "channel": "Compute"}},
            }, "GPU_STUCK_NO_PRESENT", {"channel": None, "busy_s": None, "span_s": None, "attributed": False}),
            # 7. memory pressure wins over a stuck submission, and the next action follows that verdict
            ("memory_and_stuck", {
                "gpu": {**healthy_gpu, "frame_jitter_ms": 9.0, "unpresented": {"from_s": 5.0}},
                "encoders": enc, "gpu_idle": {"idle_share": 0.40}, "process_rss_mib": {"max": 999999.0},
                "gpu_activity": {"gpu_recovered": True, "recoveries": 1},
            }, "MEMORY_PRESSURE_SUSPECTED", None),
        ]
        for name, summary, want_bottleneck, want_stuck in cases:
            (tmp_path / f"{name}.json").write_text(json.dumps(summary))
            got = analysis.tool_perf_diagnose(name)
            assert got["bottleneck"] == want_bottleneck, (name, got["bottleneck"])
            assert got["stuck"] == want_stuck, (name, got.get("stuck"))
            if name == "stuck24":
                assert any("24.0 s" in w and "Compute" in w for w in got["why"]), got["why"]
                assert any("Compute" in r and "24.0 s" in r and "isolate the translation layer" in r
                           for r in got["recommendations"]), got["recommendations"]
                assert not any("window visible" in r for r in got["recommendations"]), got["recommendations"]
                assert got["suggested_actions"][0] == {**got["suggested_actions"][0], "tool": "perf_experiment", "arguments": {"action": "ab"}}, \
                    got["suggested_actions"]
                assert not any("too short" in a["reason"] for a in got["suggested_actions"]), got["suggested_actions"]
                assert not any(a["tool"] == "perf_record" and "window visible" in a["reason"]
                               for a in got["suggested_actions"]), got["suggested_actions"]
            elif name.startswith("recovered_"):
                assert not any(" 0 s" in t or "0.2 s" in t or "unknown" in t for t in got["why"] + got["recommendations"]), got
                assert got["suggested_actions"][0]["tool"] == "perf_experiment", got["suggested_actions"]
            elif name == "memory_and_stuck":
                assert not any(a["tool"] == "perf_experiment" and a["arguments"] == {"action": "ab"} for a in got["suggested_actions"]), \
                    got["suggested_actions"]
                assert any(a["tool"] == "perf_record" and "window visible" in a["reason"]
                           for a in got["suggested_actions"]), got["suggested_actions"]
            elif name == "unpres_plain":
                assert any("window visible" in r for r in got["recommendations"]), got["recommendations"]
                assert any(a["tool"] == "perf_record" and "window visible" in a["reason"]
                           for a in got["suggested_actions"]), got["suggested_actions"]
    finally:
        config.OUT = saved


def test_perf_compare_mismatch_flags_setup_differences(tmp_path):
    """perf_compare reports mismatch when API, layer or present mode differ on the same platform, puts a setup-mismatch
    action first, skips unknown sides, and omits mismatch when comparing Windows against Metal (measure handles that)."""
    from metal_gpu_trace import analysis, config
    saved, config.OUT = config.OUT, tmp_path
    try:
        def win_summary(runtime, present_mode="Hardware: Independent Flip"):
            return {
                "device": {"platform": "Windows"},
                "gpu": {"frames": 300, "fps_estimate": 60.0, "frame_gpu_ms": {"mean": 8.0, "p95": 10.0},
                        "frame_interval_ms": {"p95": 17.0}},
                "graphics_api": {"runtime": runtime, "translation_layer": "none"},
                "presentmon": {"present_mode_share": {present_mode: 1.0}},
            }
        metal_summary = {
            "device": {"platform": "macOS"},
            "gpu": {"frames": 300, "fps_estimate": 60.0, "frame_gpu_ms": {"mean": 8.0, "p95": 10.0},
                    "frame_interval_ms": {"p95": 17.0}},
            "encoders": {"per_frame": {"p50": 2}, "command_buffers_per_frame": {"p50": 1}, "short_share": {"25": 0.0}},
        }
        for name, data in (
            ("w_d3d11", win_summary("d3d11")),
            ("w_d3d12", win_summary("d3d12")),
            ("w_unknown", win_summary("unknown")),
            ("m_run", metal_summary),
        ):
            (tmp_path / f"{name}.json").write_text(json.dumps(data))

        diff = analysis.tool_perf_compare("w_d3d11", "w_d3d12")
        assert diff["mismatch"] == [{"field": "api.runtime", "a": "d3d11", "b": "d3d12"}], diff
        first = diff["suggested_actions"][0]
        assert first["tool"] == "perf_record" and "api.runtime" in first["reason"] and "two setups" in first["reason"], first

        unk = analysis.tool_perf_compare("w_d3d11", "w_unknown")
        assert "mismatch" not in unk, unk

        cross = analysis.tool_perf_compare("w_d3d11", "m_run")
        assert "measure" in cross and "mismatch" not in cross, cross
    finally:
        config.OUT = saved


# each row: the second run's machine, and the mismatch perf_compare should return against M1_PRO
MACHINE_CASES = [
    ({"chip": "Apple M2", "cpu_cores_p": 4, "cpu_cores_e": 4, "gpu_cores": 10, "ram_gib": 16, "macos": "27.2.1"},
     [{"field": "machine.chip", "a": "Apple M1 Pro", "b": "Apple M2"},
      {"field": "machine.cpu_cores_p", "a": 8, "b": 4}, {"field": "machine.cpu_cores_e", "a": 2, "b": 4},
      {"field": "machine.gpu_cores", "a": 16, "b": 10}]),
    ({"chip": "Apple M1 Pro", "cpu_cores_p": 8, "cpu_cores_e": 2, "gpu_cores": 16, "ram_gib": 32, "macos": "27.3"},
     [{"field": "machine.ram_gib", "a": 16, "b": 32}, {"field": "machine.macos", "a": "27.2.1", "b": "27.3"}]),
    ({"chip": "Apple M1 Pro", "cpu_cores_p": 8, "cpu_cores_e": 2, "gpu_cores": 16, "ram_gib": 16, "macos": "27.2.1"}, None),
    (None, None),  # a run whose machine could not be read says nothing
]
M1_PRO = {"chip": "Apple M1 Pro", "cpu_cores_p": 8, "cpu_cores_e": 2, "gpu_cores": 16, "ram_gib": 16, "macos": "27.2.1",
          "screen_locked": False}


def test_perf_compare_mismatch_flags_a_different_machine(tmp_path):
    """perf_compare names each machine field (chip, core counts, RAM, macOS) that differs between two Metal runs in
    mismatch, and the first suggested action asks for both runs on one Mac; equal or unknown machines add nothing."""
    from metal_gpu_trace import analysis, config
    saved, config.OUT = config.OUT, tmp_path
    try:
        for b_machine, expected in MACHINE_CASES:
            for name, machine in (("m_a", M1_PRO), ("m_b", b_machine)):
                (tmp_path / f"{name}.json").write_text(json.dumps({
                    "device": {"platform": "macOS"}, "machine": machine,
                    "gpu": {"frames": 300, "fps_estimate": 60.0, "frame_gpu_ms": {"mean": 8.0, "p95": 10.0},
                            "frame_interval_ms": {"p95": 17.0}},
                    "encoders": {"per_frame": {"p50": 2}, "command_buffers_per_frame": {"p50": 1},
                                 "short_share": {"25": 0.0}, "by_label": {}}}))
            diff = analysis.tool_perf_compare("m_a", "m_b")
            assert diff.get("mismatch") == expected, (b_machine, diff)
            if expected:
                reason = diff["suggested_actions"][0]["reason"]
                assert "two setups" in reason and "same Mac" in reason, reason
    finally:
        config.OUT = saved


def test_ab_report_equivalence_and_recommended_rounds(tmp_path):
    """ab_report computes TOST equivalence and recommended_rounds over paired A/B rounds, and tool_perf_ab validates
    equivalence_pct."""
    from metal_gpu_trace import config, experiments, paths
    saved, config.OUT = config.OUT, tmp_path
    try:
        cases = [
            # (label, a_vals, b_vals, want_equiv, want_reason)
            ("eq", [100.0, 100.0, 100.0, 100.0, 100.0, 100.0], [100.5, 99.5, 100.2, 99.8, 100.1, 99.9], True, None),
            ("few", [100.0, 100.0], [100.5, 99.5], None, "too_few_rounds"),
            ("diff", [100.0, 100.0, 100.0, 100.0, 100.0, 100.0], [110.0, 110.0, 110.0, 110.0, 110.0, 110.0], False, None),
        ]
        for tag, a_vals, b_vals, want_equiv, want_reason in cases:
            runs = {"a": [], "b": []}
            for side, vals in (("a", a_vals), ("b", b_vals)):
                for i, v in enumerate(vals):
                    name = f"{tag}-{side}{i}"
                    (tmp_path / f"{name}.json").write_text(json.dumps({"gpu": {"frames": 300, "fps_estimate": v}}))
                    runs[side].append(name)
            fps = experiments.ab_report(tag, "", "X=1", runs)["metrics"]["fps_estimate"]
            eq = fps["equivalence"]
            assert eq["bound_pct"] == 3 and eq["equivalent"] is want_equiv, (tag, eq)
            if want_reason is None:
                assert "reason" not in eq and eq["ci90_pct"] is not None, (tag, eq)
            else:
                assert eq["reason"] == want_reason and eq["ci90_pct"] is None, (tag, eq)

        noisy = experiments.recommended_rounds([100.0, 100.0, 100.0, 100.0], [102.0, 98.0, 101.5, 98.5], 3)
        assert isinstance(noisy, int) and noisy >= 1, noisy
        assert experiments.recommended_rounds([100.0, 100.0, 100.0], [100.0, 100.0, 100.0], 3) == 2

        for bad in (0, 100):
            try:
                experiments.tool_perf_ab("t", "", "X=1", equivalence_pct=bad)
                raise AssertionError(f"expected ToolError for {bad}")
            except paths.ToolError as e:
                assert str(e) == "equivalence_pct is a number from 0.5 to 50", e
    finally:
        config.OUT = saved


def _incident_run(tmp_path, name="inc", hitches=None, platform=None):
    """Writes a summary with a hitch list and a frames.csv of 100 frames 10 ms apart, frame 50 ending a 90 ms gap."""
    starts = [i * 10.0 for i in range(50)] + [580.0 + i * 10.0 for i in range(50)]
    rows = "\n".join(f"{i},{t:.3f},{4.0 + (i == 49) * 6:.4f}" for i, t in enumerate(starts))
    (tmp_path / f"{name}.frames.csv").write_text("frame,start_ms,gpu_ms_total\n" + rows + "\n")
    summary = {"gpu": {"frame_interval_ms": {"p50": 10.0}}}
    if platform:
        summary["device"] = {"platform": platform}
    if hitches is not False:
        summary["hitches"] = hitches or {"count": 2, "threshold_ms": 15.0, "causes": {"idle_wait": 1, "gpu_heavy": 1},
                                         "worst": [{"frame": 30, "interval_ms": 20.0, "cause": "gpu_heavy", "gpu_ms": 18.0},
                                                   {"frame": 50, "interval_ms": 90.0, "cause": "idle_wait", "gpu_ms": 10.0,
                                                    "gpu_idle_ms": 80.0, "cpu_pct": 3.0, "encoders": 4,
                                                    "short_encoder_share": 0.5, "system_pressure": "warning",
                                                    "window_state": "covered", "window_ms": [490.0, 580.0]}]}
    (tmp_path / f"{name}.json").write_text(json.dumps(summary))


def test_perf_incidents_lists_the_longest_hitches(tmp_path):
    """perf_incidents returns the longest hitches first with cause, confidence by cause, the summary's signals (no
    window) and the frames around each; top caps them; an old hitch without signals still answers; a run without a
    hitch list (Windows, or broken) and a bad top are refused."""
    from metal_gpu_trace import analysis, config, paths
    _incident_run(tmp_path)
    saved, config.OUT = config.OUT, tmp_path
    try:
        got = analysis.tool_perf_incidents("inc")
        first, second = got["incidents"]
        assert (first["id"], first["frame"], first["cause"], first["confidence"]) == ("inc_001", 50, "idle_wait", "medium")
        assert first["times_median"] == 9.0 and first["baseline_median_ms"] == 10.0 and first["at_s"] == 0.58, first
        assert first["signals"] == {"gpu_ms": 10.0, "gpu_idle_ms": 80.0, "cpu_pct": 3.0, "encoders": 4,
                                    "short_encoder_share": 0.5, "system_pressure": "warning", "window_state": "covered"}, first
        assert [c["offset"] for c in first["context"]] == [-2, -1, 0, 1, 2], first
        assert first["context"][2] == {"offset": 0, "frame": 50, "gpu_ms": 4.0, "interval_ms": 90.0}, first
        assert first["context"][1]["gpu_ms"] == 10.0  # frame 49 ran during the hitch
        assert (second["cause"], second["confidence"], second["signals"]) == ("gpu_heavy", "high", {"gpu_ms": 18.0})
        assert [i["frame"] for i in analysis.tool_perf_incidents("inc", top=1)["incidents"]] == [50]
        assert got["causes"] == {"idle_wait": 1, "gpu_heavy": 1} and got["how_to_read"]
        _incident_run(tmp_path, "edge", {"count": 1, "worst": [{"frame": 0, "interval_ms": 50.0, "cause": "cpu_or_wait"}]})
        edge = analysis.tool_perf_incidents("edge")["incidents"][0]
        assert edge["confidence"] == "low" and edge["signals"] == {} and edge["context"][0]["interval_ms"] is None, edge
        for name, platform, says in (("win", "Windows", "Windows"), ("mac", None, "record it again")):
            _incident_run(tmp_path, name, hitches=False, platform=platform)
            try:
                analysis.tool_perf_incidents(name)
                raise AssertionError(name)
            except paths.ToolError as e:
                assert says in str(e), e
        for bad in (0, 21, 2.5, True, "3"):
            try:
                analysis.tool_perf_incidents("inc", top=bad)
                raise AssertionError(bad)
            except paths.ToolError as e:
                assert "top" in str(e)
    finally:
        config.OUT = saved


def _soak_run(tmp_path, name, minutes, mib_per_min, gpu_per_min=0.0, thermal=None, allocations=None):
    """Writes a run of `minutes` with Metal memory and GPU ms rising linearly (one sample a second, one frame a second)."""
    seconds = int(minutes * 60)
    frames = "\n".join(f"{i},{i * 1000:.3f},{5.0 + gpu_per_min * i / 60:.4f}" for i in range(seconds))
    (tmp_path / f"{name}.frames.csv").write_text("frame,start_ms,gpu_ms_total\n" + frames + "\n")
    memory = "\n".join(f"{i * 1000},{int((100 + mib_per_min * i / 60) * 2**20)}" for i in range(seconds))
    (tmp_path / f"{name}.metal_memory.csv").write_text("time_ms,metal_allocated_bytes\n" + memory + "\n")
    summary = {}
    if thermal is not None:
        summary["thermal_state_share"] = thermal
    if allocations is not None:
        summary["resource_allocations"] = allocations
    (tmp_path / f"{name}.json").write_text(json.dumps(summary))


def test_perf_soak_memory_slope_and_thermal_reading(tmp_path):
    """perf_soak fits Metal memory (MiB/min, r2) and GPU ms per frame after warm-up: steady growth over 2 MiB/min is
    growing, with the largest resource types; a GPU slowdown is thermal when the thermal state left Nominal,
    rising_not_thermal when it stayed Nominal, rising_thermal_unknown without the table; a short run is too_short; a
    run with neither file and a bad warmup_s are refused."""
    from metal_gpu_trace import analysis, config, paths
    saved, config.OUT = config.OUT, tmp_path
    try:
        _soak_run(tmp_path, "leak", 3, 5.0, gpu_per_min=1.0, thermal={"Nominal": 0.6, "Fair": 0.4},
                  allocations={"by_type": {"Texture": {"mib": 900.0}, "Buffer": {"mib": 80.0}},
                               "live": {"by_type": {"Texture": {"mib": 50.0}, "Buffer": {"mib": 80.0}}}})
        got = analysis.tool_perf_soak("leak")
        # the sample held from just before warm-up nudges the slope by 0.001
        assert got["memory"]["growing"] is True and abs(got["memory"]["slope_per_min"] - 5.0) < 0.01, got
        assert got["memory"]["r2"] == 1.0, got
        # live sizes, not allocated: the texture's 900 MiB allocated is churn, not what stays
        assert got["memory"]["live_by_type_mib"] == {"Buffer": 80.0, "Texture": 50.0}, got
        assert got["memory"]["span_s"] == 169.0, got  # 180 s less the 10 s warm-up, last sample at 179 s
        assert got["gpu"]["rising"] is True and got["gpu"]["reading"] == "thermal", got
        assert got["encoders_over_time"]["measured"] is False
        _soak_run(tmp_path, "cool", 3, 0.5, gpu_per_min=1.0, thermal={"Nominal": 1.0})
        cool = analysis.tool_perf_soak("cool", warmup_s=0)
        assert cool["memory"]["growing"] is False and "live_by_type_mib" not in cool["memory"], cool
        assert cool["gpu"]["reading"] == "rising_not_thermal", cool
        _soak_run(tmp_path, "flat", 3, 0.0)
        flat = analysis.tool_perf_soak("flat")
        assert flat["gpu"]["rising"] is False and flat["gpu"]["reading"] == "not_rising", flat
        _soak_run(tmp_path, "warm", 3, 0.0, gpu_per_min=2.0)
        assert analysis.tool_perf_soak("warm")["gpu"]["reading"] == "rising_thermal_unknown"
        _soak_run(tmp_path, "short", 1, 5.0)
        short = analysis.tool_perf_soak("short")
        assert short["memory"]["too_short"] is True and "slope_per_min" not in short["memory"], short
        (tmp_path / "bare.json").write_text("{}")
        for run, warmup, says in (("bare", 10, "record it again"), ("leak", 700, "warmup_s"), ("leak", "x", "warmup_s")):
            try:
                analysis.tool_perf_soak(run, warmup_s=warmup)
                raise AssertionError(run)
            except paths.ToolError as e:
                assert says in str(e), e
    finally:
        config.OUT = saved


def test_perf_soak_steady_program_that_stops_allocating(tmp_path):
    """A long run whose Metal memory stops changing after warm-up (no allocation event, so no new sample) is flat, not
    too_short: its length comes from the frames, and the last sample before warm-up holds until the end."""
    from metal_gpu_trace import analysis, config
    saved, config.OUT = config.OUT, tmp_path
    try:
        frames = "\n".join(f"{i},{i * 1000:.3f},5.0000" for i in range(300))
        (tmp_path / "steady.frames.csv").write_text("frame,start_ms,gpu_ms_total\n" + frames + "\n")
        memory = "\n".join(f"{i * 500},{(100 + i) * 2**20}" for i in range(10))  # allocates in its first 5 s only
        (tmp_path / "steady.metal_memory.csv").write_text("time_ms,metal_allocated_bytes\n" + memory + "\n")
        (tmp_path / "steady.json").write_text("{}")
        got = analysis.tool_perf_soak("steady")["memory"]
        assert got["too_short"] is False and got["growing"] is False and got["slope_per_min"] == 0.0, got
        assert got["span_s"] == 289.0, got
    finally:
        config.OUT = saved


def test_idle_wait_hitches_get_advice():
    """When idle_wait leads the hitch causes, perf_diagnose recommends looking for a lock, readback or sleep, and its
    suggested actions start with perf_diagnose action=incidents on that run."""
    from metal_gpu_trace import analysis_advice
    summary = {"gpu": {"frames": 3000}, "hitches": {"causes": {"idle_wait": 5, "cpu_or_wait": 2}}}
    actions = analysis_advice.suggested_actions(summary, "r", rows=[])
    assert actions[0]["tool"] == "perf_diagnose" and actions[0]["arguments"] == {"action": "incidents", "run": "r"}, actions


def test_incidents_and_soak_refuse_a_broken_summary(tmp_path):
    """perf_incidents and perf_soak answer a summary not in the recorder's form with a ToolError, never an internal
    error: a hitch that is not an object or lacks its interval, a median that is text, thermal shares as a list."""
    from metal_gpu_trace import analysis, config, paths
    _incident_run(tmp_path, "num", {"count": 1, "worst": [1]})
    _incident_run(tmp_path, "nointerval", {"count": 1, "worst": [{"frame": 5, "cause": "cpu_or_wait"}]})
    _incident_run(tmp_path, "median")
    body = json.loads((tmp_path / "median.json").read_text())
    body["gpu"]["frame_interval_ms"]["p50"] = "x"
    (tmp_path / "median.json").write_text(json.dumps(body))
    _soak_run(tmp_path, "thermal", 3, 0.0, gpu_per_min=1.0, thermal=[])
    saved, config.OUT = config.OUT, tmp_path
    try:
        assert analysis.tool_perf_incidents("median")["incidents"][0]["times_median"] is None
        for tool, run in ((analysis.tool_perf_incidents, "num"), (analysis.tool_perf_incidents, "nointerval"),
                          (analysis.tool_perf_soak, "thermal")):
            try:
                tool(run)
                raise AssertionError(run)
            except paths.ToolError as error:
                assert "not in the form" in str(error), (run, str(error))
    finally:
        config.OUT = saved


def _hitch(cpu, ms=2000.0, idle=None, cause="idle_wait", window="onscreen"):
    return {"interval_ms": ms, "window_ms": [5000.0, 5000.0 + ms], "gpu_idle_ms": ms if idle is None else idle,
            "cpu_pct": cpu, "cause": cause, "window_state": window}


def test_pauses_tells_an_idle_program_from_a_busy_one():
    """A second or more with no frame and an idle GPU is a pause, named by the program's CPU use; a short
    one, one with another cause, GPU work or a window nobody could see, and one with no CPU sample are not."""
    from metal_gpu_trace.analysis_advice import pause_advice, pauses
    for hitch, kind in ((_hitch(0.0), "idle"), (_hitch(98.8, cause="cpu_or_wait"), "busy"),
                        (_hitch(310.0, cause="cpu_or_wait"), "busy"), (_hitch(75.1, cause="cpu_or_wait"), "busy"),
                        (_hitch(40.0, cause="cpu_or_wait"), "unclear"),
                        (_hitch(0.0, window="no_window"), "idle"), (_hitch(0.0, window=None), "idle"),
                        (_hitch(0.0, ms=999.0), None), (_hitch(0.0, idle=900.0), None), (_hitch(None), None),
                        (_hitch(98.0, cause="shader_compile"), None), (_hitch(98.0, cause="disk_read"), None),
                        (_hitch(0.0, window="offscreen"), None), (_hitch(0.0, window="covered"), None), (_hitch(0.0, cause="thermal"), "idle")):
        got = pauses({"hitches": {"worst": [hitch]}})
        assert [f["kind"] for f in got] == ([kind] if kind else []), (hitch, got)
    both = pauses({"hitches": {"worst": [_hitch(0.0, ms=9000.0)]}, "last_pause": {"from_s": 20.0, "span_s": 3.0, "cpu_pct": 99.0}})
    assert [f["to_end"] for f in both] == [False, True], both
    for busy_s, kind in ((5.0, "gpu"), (0.4, "idle")):  # GPU work with no owner, long enough to be the pause or not
        got = pauses({"hitches": {"worst": [_hitch(0.0)]}, "gpu_unattributed": {"longest_submission": {"busy_s": busy_s}}})
        assert [f["kind"] for f in got] == [kind], (busy_s, got)
    said = pause_advice(both)
    assert "for 3.0 s from 20.0 s" in said and "had not drawn again" in said and "2 such pauses" in said, said
    for broken in (None, {}, {"hitches": None}, {"hitches": {"worst": [None, {}]}}, {"last_pause": {"from_s": "x"}, "gpu_unattributed": {"longest_submission": None}}):
        assert pauses(broken) == [], broken


def _beat(ends, ms=90.0, idle=75.0, cause="cpu_or_wait", duration=31.0):
    worst = [{"interval_ms": ms, "window_ms": [end - ms, end], "gpu_idle_ms": idle, "cause": cause} for end in ends]
    return {"gpu": {"frames": 1400}, "duration_s": duration, "hitches": {"causes": {cause: len(ends)}, "worst": worst}}


def test_periodic_stalls_need_a_steady_beat():
    """Stalls at a steady beat with the GPU idle are told, in any order and beside ordinary slow frames; uneven, few,
    GPU-bound, explained or bunched ones are not, and neither is a broken summary."""
    from metal_gpu_trace.analysis_advice import periodic_stalls, stall_advice, suggested_actions
    real = [1053.985, 6053.901, 11053.957, 16053.832, 21053.301, 26035.066]  # a game recorded for 31 s
    run = _beat(real[::-1])
    got = periodic_stalls(run)
    assert got == {"count": 6, "every_s": 5.0, "first_s": 1.05, "mean_ms": 90.0}, got
    run["hitches"]["worst"] += _beat([4247.0, 4292.0, 8615.0], ms=37.0, idle=1.0)["hitches"]["worst"]
    assert periodic_stalls(run) == got, "slow frames with the GPU busy are not stalls"
    assert "every 5.0 s" in stall_advice(got)
    (action,) = suggested_actions(run, "r", rows=[])
    assert action["tool"] == "perf_record" and action["arguments"] == {"action": "attach"} and "1.05 s" in action["reason"], action
    for name, other in (("random", _beat([900.0, 4100.0, 11800.0, 13000.0, 22700.0, 29000.0])),
                        ("jittery", _beat([1000.0, 6000.0, 11400.0, 16000.0, 21000.0])),
                        ("three", _beat(real[:3])), ("gpu busy", _beat(real, idle=5.0)),
                        ("shaders", _beat(real, cause="shader_compile")), ("no gpu data", _beat(real, idle=None)),
                        ("bunched", _beat([1000.0, 1200.0, 1400.0, 1600.0])), ("same moment", _beat([1000.0] * 5)),
                        ("no length", _beat(real, duration=None))):
        assert periodic_stalls(other) is None, name
        assert suggested_actions(other, "r", rows=[]) == [] or name == "shaders", name
    for broken in (None, [], {}, {"hitches": []}, {"hitches": {"worst": [None, {}, {"cause": "cpu_or_wait", "window_ms": "xy"}]}}):
        assert periodic_stalls(broken) is None, broken


def test_unowned_work_needs_a_large_share_of_the_gpu_time():
    """GPU work with no process is told from a tenth of the recording's GPU time on, never for a healthy run or a broken one."""
    from metal_gpu_trace.analysis_advice import unowned_advice, unowned_work
    own = {"frames": 682, "channel_busy_s": {"Compute": 1.242, "Fragment": 1.943, "Vertex": 2.368}}  # a game's map menu
    got = unowned_work({"gpu": own, "gpu_unattributed": {"busy_s": 13.707}})
    assert got == {"busy_s": 13.707, "share_pct": 71.2, "ms_per_frame": 20.1}, got
    assert "71.2 %" in unowned_advice(got) and "20.1 ms for each frame" in unowned_advice(got)
    idle = unowned_work({"gpu": {"frames": 0, "channel_busy_s": {}}, "gpu_unattributed": {"busy_s": 0.5}})
    assert idle == {"busy_s": 0.5, "share_pct": 100.0, "ms_per_frame": None} and "each frame" not in unowned_advice(idle), idle
    hidden = unowned_work({"gpu": {**own, "unpresented": {"from_s": 3.0}}, "gpu_unattributed": {"busy_s": 13.707}})
    assert hidden["ms_per_frame"] is None, "the work may be from the part without frames"
    for busy in (0.608, 0.0, -1.0, "13.7", True, None, float("nan")):
        assert unowned_work({"gpu": own, "gpu_unattributed": {"busy_s": busy}}) is None, busy
    for broken in (None, [], {}, {"gpu_unattributed": {"busy_s": 9.0}}, {"gpu": [], "gpu_unattributed": []},
                   {"gpu": {"channel_busy_s": {"Vertex": "1"}}, "gpu_unattributed": {"busy_s": 9.0}}):
        assert unowned_work(broken) is None, broken


def test_perf_diagnose_puts_unowned_work_first(tmp_path):
    """perf_diagnose opens with the work that has no owner, except in a run that hung, which has its own advice."""
    from metal_gpu_trace import analysis

    def diagnose(**gpu):
        body = {"encoders": {"per_frame": {"p50": 7}, "command_buffers_per_frame": {"p50": 5}, "short_share": {"25": 0.1, "50": 0.2},
                             "by_label": []},
                "gpu": {"frames": 300, "channel_busy_s": {"Vertex": 1.0}, **gpu},
                "gpu_unattributed": {"busy_s": 9.0, "longest_submission": {"busy_s": 5.0 if gpu else 0.01}}}
        (tmp_path / "r.json").write_text(json.dumps(body))
        return analysis.tool_perf_diagnose("r")
    saved, config.OUT = config.OUT, tmp_path
    try:
        got = diagnose()
        assert got["unowned"]["share_pct"] == 90.0 and got["recommendations"][0].startswith("The recording has 9.0 s of GPU time"), got
        assert "no owner" in got["why"][-1], got
        hung = diagnose(frames=0)
        assert hung["stuck"] and "unowned" not in hung, hung
    finally:
        config.OUT = saved


def test_last_pause_needs_a_program_that_was_still_running():
    """The pause a recording ends in counts only while the program lived on (its CPU samples go on) with its window in
    sight; one that quit, or drew until the end, did not pause."""
    from metal_gpu_trace.perf_report_frames import last_pause
    cpu = [(float(t), 99.0 if t > 7000 else 10.0) for t in range(0, 14001, 10)]
    assert last_pause([6990.0, 7000.0], cpu) == {"from_s": 7.0, "span_s": 7.0, "cpu_pct": 99.0}
    assert last_pause([13500.0], cpu) is None
    assert last_pause([7000.0], [c for c in cpu if c[0] < 7300]) is None, "it quit"
    assert last_pause([], cpu) is None and last_pause([7000.0], []) is None
    # a moment under another window does not explain a long pause, most of it under one does
    seen = [(t * 1000, "covered" if t == 9 else "onscreen") for t in range(7, 14)]
    assert last_pause([7000.0], cpu, seen) is not None and last_pause([7000.0], cpu, [(t, "offscreen") for t, _ in seen]) is None
    # nor is one with a cause that the trace names: a load that compiles shaders, reads the disk or takes memory
    for known in ({"compiler": [(8000.0, 9000.0)]}, {"disk": [(8000.0, 300.0)]}, {"waits": [(7000.0, 13000.0)]},
                  {"memory": [(6000.0, 0), (9000.0, 64 * 2**20)]}):
        assert last_pause([7000.0], cpu, **known) is None, known
    assert last_pause([7000.0], cpu, compiler=[(100.0, 200.0)], disk=[(8000.0, 1.0)], waits=[]) is not None
    assert last_pause([7000.0], cpu, [(9000, "covered")]) is None and last_pause([7000.0], cpu, [(3000, "covered")]) is not None
