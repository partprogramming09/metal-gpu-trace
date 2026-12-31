"""Tests of perf_report: exports, encoders, pacing, counters, memory, validation and the machine block."""
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from unittest import mock

from support import PKG, golden, unique_program, slow  # also puts src/ on sys.path
from metal_gpu_trace import config, metrics, perf_report, perf_report_frames, perf_report_host, perf_report_tables, traces  # noqa: E402
from test_tabledb import use, xml_table  # noqa: E402


def test_no_memory(tmp_path):
    """summarize() asks for the Metal memory table by default and leaves it out with memory=False."""
    asked = []

    def fake(trace, schemas, optional=()):
        asked.append(schemas)
        raise RuntimeError("stop")

    saved = perf_report.toc_and_tables
    perf_report.toc_and_tables = fake
    try:
        for memory in (True, False):
            try:
                perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, memory=memory)
            except RuntimeError:
                pass
    finally:
        perf_report.toc_and_tables = saved
    assert perf_report.MEMORY in asked[0] and perf_report.MEMORY not in asked[1], asked


def test_export_writes_into_out_tmp(tmp_path):
    """export() places temporary XML files under config.OUT/.tmp and rows() deletes them once read."""
    saved_out = config.OUT
    saved_run = perf_report.subprocess.run
    out_dir = tmp_path / "out"
    trace = tmp_path / "x.trace"
    trace.mkdir()

    def fake_run(cmd, **kw):
        pathlib.Path(cmd[cmd.index("--output") + 1]).write_text(
            "<trace-query-result><node><schema><col><mnemonic>n</mnemonic></col></schema>"
            "<row><n>1</n></row></node></trace-query-result>"
        )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    config.OUT = out_dir
    perf_report.subprocess.run = fake_run
    try:
        exported = perf_report.export(trace, xpath="/x")
        exported_path = pathlib.Path(exported)
        assert exported_path.is_relative_to(out_dir / ".tmp"), exported
        assert exported_path.exists()
        got = list(perf_report.rows(exported))
        assert len(got) == 1 and got[0]["n"].text == "1", got
        assert not exported_path.exists()
    finally:
        config.OUT = saved_out
        perf_report.subprocess.run = saved_run

def test_export_falls_back_to_system_temp_when_out_is_not_writable(tmp_path):
    """A read-only OUT (a file where the folder should be) does not stop a read: the XML goes to the system temp."""
    saved_out = config.OUT
    saved_run = perf_report.subprocess.run
    blocker = tmp_path / "out"
    blocker.write_text("not a folder")
    trace = tmp_path / "x.trace"
    trace.mkdir()

    def fake_run(cmd, **kw):
        pathlib.Path(cmd[cmd.index("--output") + 1]).write_text("<trace-query-result></trace-query-result>")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    config.OUT = blocker
    perf_report.subprocess.run = fake_run
    try:
        exported = pathlib.Path(perf_report.export(trace, xpath="/x"))
        assert exported.exists() and not exported.is_relative_to(blocker), exported
        exported.unlink()
    finally:
        config.OUT = saved_out
        perf_report.subprocess.run = saved_run


def test_export_reports_xctrace_error_when_xctrace_removed_its_output(tmp_path):
    """A broken trace makes xctrace fail and delete its own output; the caller still gets xctrace's reason."""
    saved_out = config.OUT
    saved_run = perf_report.subprocess.run
    trace = tmp_path / "x.trace"
    trace.mkdir()

    def fake_run(cmd, **kw):
        pathlib.Path(cmd[cmd.index("--output") + 1]).unlink()
        return subprocess.CompletedProcess(cmd, 1, "", "Trace is malformed - run data is missing")

    config.OUT = tmp_path / "out"
    perf_report.subprocess.run = fake_run
    try:
        try:
            perf_report.export(trace, xpath="/x")
            raise AssertionError("export did not fail")
        except RuntimeError as e:
            assert "run data is missing" in str(e), e
    finally:
        config.OUT = saved_out
        perf_report.subprocess.run = saved_run

def test_toc_and_tables(tmp_path):
    """At most EXPORT_WORKERS exports run at once; an optional table the trace lacks is dropped and its file
    deleted, and a failing export leaves no file behind."""
    import threading
    import time
    toc = ET.fromstring('<trace-toc><run><data><table schema="a"/></data></run></trace-toc>')
    running, peak, lock = [0], [0], threading.Lock()

    def fake_export(trace, xpath=None, toc=False, timeout=600):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        if "fail" in xpath:
            raise RuntimeError("boom")
        path = tmp_path / (xpath.split('"')[-2] + ".xml")
        path.write_text("<x/>")
        return str(path)

    saved = perf_report.export, perf_report.toc_of
    perf_report.export, perf_report.toc_of = fake_export, lambda trace: toc
    try:
        got_toc, tables = perf_report.toc_and_tables("t", ("a", "c", "d", "e"), optional=("c", "d", "e"))
        assert peak[0] <= perf_report.EXPORT_WORKERS, peak
        for name in ("c", "d", "e"):
            assert not (tmp_path / f"{name}.xml").exists()
        got_toc, tables = perf_report.toc_and_tables("t", ("a",), optional=("b",))
        assert got_toc is toc and set(tables) == {"a"} and pathlib.Path(tables["a"]).exists()
        got_toc, tables = perf_report.toc_and_tables("t", ("a", "b"), optional=("b",))
        assert set(tables) == {"a"} and not (tmp_path / "b.xml").exists(), "the missing optional table's file goes"
        try:
            perf_report.toc_and_tables("t", ("a", "fail"), optional=())
            raise AssertionError("a failing export must raise")
        except RuntimeError:
            assert not (tmp_path / "a.xml").exists(), "the exports that did finish are deleted"
    finally:
        perf_report.export, perf_report.toc_of = saved

def test_report(tmp_path):
    """Exported rows resolve xctrace's refs, the export file goes once read, shared summaries hold no paths, and a
    trace without the GPU intervals table fails with a hint."""
    xml = tmp_path / "table.xml"
    for early in (False, True):
        xml.write_text('<trace-query-result><node><schema><col><mnemonic>process</mnemonic></col>'
                       '<col><mnemonic>duration</mnemonic></col></schema>'
                       '<row><process id="1"><pid>42</pid></process><duration>5</duration></row>'
                       '<row><process ref="1"/><duration>7</duration></row></node></trace-query-result>')
        got = perf_report.rows(str(xml))
        first = next(got)
        assert perf_report_tables.pid_of(first["process"]) == 42
        rest = [] if early else list(got)
        got.close()
        assert early or perf_report_tables.pid_of(rest[0]["process"]) == 42, rest
        assert not xml.exists(), "the exported XML must be deleted once read"
    assert metrics.public_arguments("/opt/games/x/game.exe -w 1") == "game.exe -w 1"
    try:
        perf_report.export(tmp_path / "gone.trace", toc=True)
        raise AssertionError("a missing .trace must fail before xctrace runs")
    except FileNotFoundError as error:
        assert "KEEP_TRACE" in str(error) and str(tmp_path) not in str(error)
    # xctrace may write a table whole and then die with SIGTRAP: a complete file is kept, a cut one is an error
    import subprocess as sp

    def crash_after_writing(cmd, body):
        def run(c, **kw):
            pathlib.Path(c[c.index("--output") + 1]).write_text(body)
            return sp.CompletedProcess(c, 133, "", "")
        return run
    saved_run = perf_report.subprocess.run
    (tmp_path / "x.trace").mkdir()
    try:
        perf_report.subprocess.run = crash_after_writing(None, "<trace-query-result><node/></trace-query-result>")
        kept = perf_report.export(tmp_path / "x.trace", xpath="/x")
        assert pathlib.Path(kept).exists()
        os.unlink(kept)
        # cut right after the last row, as xctrace 27.1 leaves metal-resource-allocations: every row is read
        perf_report.subprocess.run = crash_after_writing(None, '<trace-query-result><node><schema><col><mnemonic>n'
                                                               '</mnemonic></col></schema><row><n>1</n></row>\n')
        cut_rows = list(perf_report.rows(perf_report.export(tmp_path / "x.trace", xpath="/x")))
        assert len(cut_rows) == 1 and cut_rows[0]["n"].text == "1", cut_rows
        # cut right after the schema, as xctrace 27.1 leaves an empty time-profile: zero rows, not an error
        perf_report.subprocess.run = crash_after_writing(None, '<trace-query-result><node><schema><col><mnemonic>n'
                                                               '</mnemonic></col></schema>')
        assert list(perf_report.rows(perf_report.export(tmp_path / "x.trace", xpath="/x"))) == []
        perf_report.subprocess.run = crash_after_writing(None, "<trace-query-result><node>")
        try:
            perf_report.export(tmp_path / "x.trace", xpath="/x")
            raise AssertionError("a cut export must fail")
        except RuntimeError as error:
            assert "exit 133" in str(error), error
        damaged = tmp_path / "damaged.xml"
        damaged.write_text("<trace-query-result><node><row><n>1</n></row><row><n>")
        try:
            list(perf_report.rows(str(damaged)))
            raise AssertionError("a table cut inside a row must fail")
        except RuntimeError as error:
            assert "cut" in str(error) and str(tmp_path) not in str(error) and not damaged.exists(), error

        saved_export, perf_report.export = perf_report.export, lambda *a, **kw: str(damaged)
        damaged.write_text("<trace-toc><run>")
        try:
            perf_report.toc_of(tmp_path / "x.trace")
            raise AssertionError("a cut table of contents must fail")
        except RuntimeError as error:
            assert "cut" in str(error) and str(tmp_path) not in str(error) and not damaged.exists(), error
        finally:
            perf_report.export = saved_export

        def hangs(c, **kw):
            raise sp.TimeoutExpired(c, kw["timeout"])
        before = set((config.OUT / ".tmp").glob("*.xml"))
        perf_report.subprocess.run = hangs
        try:
            perf_report.export(tmp_path / "x.trace", xpath="/x", timeout=7)
            raise AssertionError("an export that never ends must fail")
        except RuntimeError as error:
            assert "7 s" in str(error) and "x.trace" in str(error) and str(tmp_path) not in str(error), error
        assert set((config.OUT / ".tmp").glob("*.xml")) == before, "the unfinished XML must be deleted"
    finally:
        perf_report.subprocess.run = saved_run
    toc = ET.fromstring('<trace-toc><run><data><table schema="metal-gpu-intervals"/></data></run></trace-toc>')
    assert perf_report.missing_tables(toc) == ["ProcessCPUUsage", "device-thermal-state-intervals", "gpu-performance-state-intervals",
                                               "graphics-compiler-activity-intervals", "graphics-compiler-spill-events",
                                               "metal-application-encoders-list",
                                               "metal-command-buffer-error", "metal-current-allocated-size",
                                               "metal-resource-allocations"]
    try:
        perf_report.missing_tables(ET.fromstring("<trace-toc/>"))
        raise AssertionError("a trace without metal-gpu-intervals must fail")
    except ValueError as error:
        assert "trace_query" in str(error), error

def test_encoders(tmp_path):
    """Encoders, command buffers, short encoders, labels and idle gaps come out exact for two hand-made frames."""
    spans = [(1, 0, 5000, "a", "x"), (1, 5000, 5000, "b", "x"), (1, 20000, 100000, "c", "x"),
             (2, 2_000_000, 5000, "d", "y"), (2, 2_005_000, 1_000_000, "e", "z")]
    labels = {"a": "[0] Blit Command 0", "b": "[1] Blit Command 1", "c": "[2] Render Command 2",
              "d": "[0] Blit Command 0", "e": "[1] Render Command 1"}
    got = metrics.encoder_stats(spans, labels)
    assert got["per_frame"]["p50"] == 3 and got["command_buffers_per_frame"]["p50"] == 2, got
    assert got["short_share"] == {"10": 0.6, "25": 0.6, "50": 0.6, "100": 0.6, "250": 0.8, "500": 0.8, "1000": 0.8}
    assert [(g["label"], g["per_frame"], g["total_ms"]) for g in got["by_label"]] == [
        ("Render Command", 1.0, 1.1), ("Blit Command", 1.5, 0.015)], got["by_label"]
    idle = metrics.idle_gaps(spans)
    assert idle["idle_ms_per_frame"]["max"] == 1.88 and idle["gaps_over_1ms"] == 1, idle
    assert idle["idle_share"] == round(1.89 / 3.005, 3), idle

def test_pacing_and_hitches():
    """Pacing numbers come out exact for hand-made frames, and each slow frame gets the cause the trace shows."""
    gaps = [10.0] * 98 + [30.0, 10.0]
    got = perf_report_frames.frame_pacing(gaps, [5.0] * 100)
    assert got["fps_1pct_low"] == 33.3 and got["fps_01pct_low"] is None, got
    # jitter is the population standard deviation of the intervals (statistics.pstdev), not the sample one (2.0)
    assert got["stutter_rate_pct"] == 1.0 and got["frame_jitter_ms"] == 1.99, got
    assert got["throttling_analysis"]["thermal_throttling_detected"] is False, got
    assert perf_report_frames.frame_pacing([], []) == {}
    uncapped = [1.8] * 90 + [3.0] * 9 + [24.0]
    quiet = perf_report_frames.frame_pacing(uncapped, [1.0] * 100)
    assert quiet["stutter_rate_pct"] == 1.0, quiet
    starts = [sum(uncapped[:i]) for i in range(101)]
    noise = perf_report_frames.attribute_hitches(list(range(101)), starts, [1.0] * 101, [], [], [])
    assert noise["count"] == 1 and noise["threshold_ms"] == 8.0 and noise["worst"][0]["interval_ms"] == 24.0, noise
    # five long intervals, one cause each: 20-50 compiler, 60-100 thermal, 110-150 nothing (cpu_or_wait),
    # 160-200 GPU busy for 39 of 40 ms (gpu_heavy), 200-250 Metal memory +20 MiB (memory_growth)
    starts = [0, 10, 20, 50, 60, 100, 110, 150, 160, 200, 250, 260]
    frames = list(range(len(starts)))
    totals = [5] * len(starts)
    totals[8] = 39
    memory = [(0, 0), (200, 0), (250, 20 * 2**20)]
    got = perf_report_frames.attribute_hitches(frames, starts, totals, [(25, 30)], [(70, 80)], memory)
    assert got["count"] == 5 and got["threshold_ms"] == 15.0, got
    assert [h["cause"] for h in sorted(got["worst"], key=lambda h: h["frame"])] == [
        "shader_compile", "thermal", "cpu_or_wait", "gpu_heavy", "memory_growth"], got
    assert perf_report_frames.attribute_hitches([1], [0], [1], [], [], []) == {"count": 0, "per_minute": None, "causes": {},
                                                                        "worst": []}
    assert "cpu_pct" not in got["worst"][0], "no CPU samples, no cpu_pct"
    cpu = [(t, 300.0) for t in range(0, 160, 10)] + [(t, 100.0) for t in range(160, 211, 10)]
    busy = perf_report_frames.attribute_hitches(frames, starts, totals, [(25, 30)], [(70, 80)], memory, cpu=cpu)
    by_frame = {h["frame"]: h["cpu_pct"] for h in busy["worst"]}
    assert by_frame[3] == 300.0 and by_frame[10] == 100.0, by_frame  # the interval before a hitch is where the mean is taken
    assert perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], cpu=[(500, 1.0)])["worst"][0]["cpu_pct"] is None

def test_trace_count(tmp_path):
    """trace_count counts a table's rows in all and per process, names tables the trace lacks, and refuses odd names."""
    from metal_gpu_trace import config, paths, traces
    table = ('<trace-query-result><node><schema><col><mnemonic>process</mnemonic></col><col><mnemonic>n</mnemonic></col>'
             '</schema><row><process id="1" fmt="wine (42)"><pid>42</pid></process><n>1</n></row>'
             '<row><process ref="1"/><n>2</n></row><row><process id="2" fmt="WindowServer (7)"><pid>7</pid></process>'
             '<n>3</n></row></node></trace-query-result>')
    calls = []

    def export(trace, xpath=None, **_):
        calls.append(xpath)
        path = tmp_path / f"t{len(calls)}.xml"
        path.write_text(table)
        return str(path)
    saved = perf_report.export, traces.tool_trace_tables, config.OUT
    perf_report.export, traces.tool_trace_tables, config.OUT = export, lambda t: {"tables": ["spill-events"]}, tmp_path
    try:
        (tmp_path / "r1.trace").mkdir()
        got = traces.tool_trace_count("r1", ["spill-events", "time-profile"])
        assert got["tables"]["spill-events"] == {"rows": 3, "by_process": {"wine (42)": 2, "WindowServer (7)": 1}}, got
        assert got["tables"]["time-profile"]["rows"] is None and len(calls) == 1, got
        try:
            traces.tool_trace_count("r1", ["x;y"])
            raise AssertionError("an odd table name must fail")
        except paths.ToolError:
            pass
    finally:
        perf_report.export, traces.tool_trace_tables, config.OUT = saved

def test_counter_windows(tmp_path):
    """counter_stats keeps each Limiter's mean per 10 ms bin, and limiter_in names the Limiter with the highest mean over a
    window; a hitch window with no samples gets None, and attribute_hitches records each hitch's window."""
    info = tmp_path / "info.xml"
    info.write_text("<trace-query-result><node xpath='x'><schema name=\"gpu-counter-info\"><col><mnemonic>counter-id</mnemonic></col>"
                    "<col><mnemonic>name</mnemonic></col><col><mnemonic>type</mnemonic></col></schema>"
                    "<row><uint32 id=\"1\" fmt=\"0\">0</uint32><string id=\"2\" fmt=\"ALU Limiter\">ALU Limiter</string><string id=\"3\" fmt=\"Percentage\">Percentage</string></row>\n"
                    "<row><uint32 id=\"4\" fmt=\"1\">1</uint32><string id=\"5\" fmt=\"Cache Limiter\">Cache Limiter</string><string ref=\"3\"/></row>\n"
                    "<row><uint32 id=\"6\" fmt=\"2\">2</uint32><string id=\"7\" fmt=\"GPU Read Bandwidth\">GPU Read Bandwidth</string><string id=\"8\" fmt=\"Value\">Value</string></row>\n"
                    "</node></trace-query-result>\n")
    values = tmp_path / "values.xml"
    values.write_text("<?xml version=\"1.0\"?>\n<trace-query-result>\n<node xpath='x'><schema name=\"gpu-counter-value\"></schema>"
                      "<row><event-time id=\"1\" fmt=\"a\">100000000</event-time><uint32 id=\"2\" fmt=\"0\">0</uint32><fixed-decimal id=\"3\" fmt=\"10\">10.0</fixed-decimal><uint64 id=\"4\" fmt=\"7\">7</uint64></row>\n"
                      "<row><event-time ref=\"1\"/><uint32 id=\"5\" fmt=\"1\">1</uint32><fixed-decimal id=\"6\" fmt=\"50\">50.0</fixed-decimal><uint64 ref=\"4\"/></row>\n"
                      "<row><event-time ref=\"1\"/><uint32 id=\"7\" fmt=\"2\">2</uint32><fixed-decimal id=\"8\" fmt=\"99\">99.0</fixed-decimal><uint64 ref=\"4\"/></row>\n"
                      "<row><event-time id=\"9\" fmt=\"b\">200000000</event-time><uint32 ref=\"2\"/><fixed-decimal id=\"10\" fmt=\"80\">80.0</fixed-decimal><uint64 ref=\"4\"/></row>\n"
                      "<row><event-time ref=\"9\"/><uint32 ref=\"5\"/><fixed-decimal id=\"11\" fmt=\"20\">20.0</fixed-decimal><uint64 ref=\"4\"/></row>\n"
                      "</node></trace-query-result>\n")
    got = perf_report.counter_stats(info, values)
    series = got.pop("_series")
    assert series["bins"][10]["ALU Limiter"] == [10.0, 1] and "GPU Read Bandwidth" not in series["bins"][10], series
    assert perf_report_frames.limiter_in(series, 90, 110) == {"name": "Cache Limiter", "mean": 50.0}
    assert perf_report_frames.limiter_in(series, 190, 210) == {"name": "ALU Limiter", "mean": 80.0}
    assert perf_report_frames.limiter_in(series, 90, 210) == {"name": "ALU Limiter", "mean": 45.0}, "mean of 10 and 80 against 35 of 50 and 20"
    assert perf_report_frames.limiter_in(series, 500, 600) is None
    edge = {"bin_ms": 10, "bins": {9: {"A": [100.0, 10]}, 10: {"B": [900.0, 10]}}}
    assert perf_report_frames.limiter_in(edge, 0, 100.0) == {"name": "A", "mean": 10.0}, "a window ending on a bin edge leaves that bin out"
    assert perf_report_frames.limiter_in(edge, 0, 99.999) == {"name": "A", "mean": 10.0}
    assert perf_report_frames.limiter_in(edge, 0, 100.001) == {"name": "B", "mean": 90.0}, "a hair past the edge reads the next bin"
    assert perf_report_frames.limiter_in(edge, 95, 95) == {"name": "A", "mean": 10.0}, "a window of zero width reads the bin that holds it"
    worst = [{"window_ms": [90, 110]}, {"window_ms": [500, 600]}]
    perf_report_frames.attach_limiters(worst, series)
    assert worst[0]["top_limiter"] == {"name": "Cache Limiter", "mean": 50.0} and worst[1]["top_limiter"] is None, worst
    odd = tmp_path / "odd.xml"
    info.write_text(info.read_text() if info.exists() else "")
    odd.write_text("<?xml version=\"1.0\"?>\n<trace-query-result>\n<node xpath='x'><schema name=\"gpu-counter-value\"></schema>"
                   "<row><event-time id=\"1\" fmt=\"empty\"/><uint32 id=\"2\" fmt=\"0\">0</uint32><fixed-decimal id=\"3\" fmt=\"10\">10.0</fixed-decimal><uint64 id=\"4\" fmt=\"7\">7</uint64></row>\n"
                   "<row><event-time ref=\"1\"/><uint32 id=\"5\" fmt=\"1\">1</uint32><fixed-decimal id=\"6\" fmt=\"50\">50.0</fixed-decimal><uint64 ref=\"4\"/></row>\n"
                   "</node></trace-query-result>\n")
    info.write_text("<trace-query-result><node xpath='x'><schema name=\"gpu-counter-info\"><col><mnemonic>counter-id</mnemonic></col>"
                    "<col><mnemonic>name</mnemonic></col><col><mnemonic>type</mnemonic></col></schema>"
                    "<row><uint32 id=\"1\" fmt=\"0\">0</uint32><string id=\"2\" fmt=\"ALU Limiter\">ALU Limiter</string><string id=\"3\" fmt=\"Percentage\">Percentage</string></row>\n"
                    "<row><uint32 id=\"4\" fmt=\"1\">1</uint32><string id=\"5\" fmt=\"Cache Limiter\">Cache Limiter</string><string ref=\"3\"/></row>\n"
                    "</node></trace-query-result>\n")
    got = perf_report.counter_stats(info, odd)
    assert got["samples"] == 2 and got["_series"]["bins"] == {}, "a time cell with no value keeps the counters and leaves the series empty"
    starts = [0.0, 16.0, 32.0, 100.0, 116.0]
    found = perf_report_frames.attribute_hitches([1, 2, 3, 4, 5], starts, [4.0] * 5, [], [], [])
    assert found["worst"][0]["window_ms"] == [32.0, 100.0] and found["worst"][0]["interval_ms"] == 68.0, found

def test_resource_summary(tmp_path):
    """resource_summary() counts one process's allocation events: total and per frame, by type, per second and after the
    first 3 s, and ignores other processes and events that are not allocations."""
    def cell(text, fmt=None):
        el = ET.Element("v", {"fmt": fmt} if fmt else {})
        el.text = text
        return el

    def process(pid):
        el = ET.Element("process")
        ET.SubElement(el, "pid", {"fmt": str(pid)})
        return el

    def row(pid, t_ms, size, kind="Buffer", event="Allocation"):
        return {"process": process(pid), "timestamp": cell(str(t_ms * 1_000_000)), "resource-size": cell(str(size)),
                "resource-type": cell(kind), "event-type": cell(event)}
    rows = [row(7, 100, 1 << 20), row(7, 900, 1 << 20), row(7, 1500, 2 << 20, "Texture"), row(7, 3200, 1 << 20),
            row(7, 3300, 512 << 10, event="Deallocation"), row(8, 200, 1 << 30), row(7, 5900, 1 << 20)]
    got = perf_report_tables.resource_summary(rows, 7, frames=50)
    assert got["events"] == 5 and got["mib"] == 6.0 and got["per_frame"] == 0.1, got
    assert got["by_type"] == {"Buffer": {"count": 4, "mib": 4.0}, "Texture": {"count": 1, "mib": 2.0}}, got
    assert got["after_3s"] == {"count": 2, "mib": 2.0} and got["per_second"] == [2, 1, 0, 1, 0, 1], got
    assert perf_report_tables.resource_summary(rows, 99, frames=50) == {"events": 0}
    assert perf_report_tables.resource_summary(rows, 7, frames=0)["per_frame"] is None

def test_resource_summary_live_and_freed():
    """resource_allocations says what is still allocated at the end, by mode and type, what was freed and how many
    deallocations had no allocation in the recording; an empty resource-id is ignored, a repeated id replaces the
    earlier one, and other processes do not count."""
    def cell(text):
        el = ET.Element("v")
        el.text = text
        return el

    def row(pid, t_ms, size, rid, kind="Buffer", event="Allocation", label=""):
        process = ET.Element("process")
        ET.SubElement(process, "pid", {"fmt": str(pid)})
        return {"process": process, "timestamp": cell(str(t_ms * 1_000_000)), "resource-size": cell(str(size)),
                "resource-type": cell(kind), "event-type": cell(event), "resource-id": cell(rid),
                "event-label": cell(label)}
    mib = 1 << 20
    rows = [row(7, 10, mib, "1", label="Shared"), row(7, 20, 2 * mib, "2", "Texture"),
            row(7, 30, mib, "3", label="Private"), row(7, 40, mib, "3", event="Deallocation"),
            row(7, 50, mib, "99", event="Deallocation"), row(7, 60, mib, "4", label="Shared"),
            row(7, 70, 2 * mib, "4", label="Managed"), row(7, 80, mib, ""), row(8, 90, 1 << 30, "5", label="Shared"),
            row(8, 95, mib, "1", event="Deallocation"), row(7, 99, mib, "", event="Deallocation")]
    got = perf_report_tables.resource_summary(rows, 7, frames=10)
    assert got["live"] == {"count": 3, "mib": 5.0,
                           "by_mode": {"Managed": {"count": 1, "mib": 2.0}, "Shared": {"count": 1, "mib": 1.0},
                                       "unknown": {"count": 1, "mib": 2.0}},
                           "by_type": {"Buffer": {"count": 2, "mib": 3.0}, "Texture": {"count": 1, "mib": 2.0}}}, got["live"]
    assert got["freed"] == {"count": 1, "mib": 1.0} and got["freed_before_recording"] == 1, got
    assert perf_report_tables.resource_summary([r for r in rows if r["event-type"].text == "Deallocation"], 7, 10) == {"events": 0}
    assert perf_report_tables.resource_summary([], 7, 10) == {"events": 0}
    pairs = [row(7, t, mib, str(t), event=e) for t in range(2000) for e in ("Allocation", "Deallocation")]
    pairs.append(row(7, 5000, mib, "m", label="Memoryless"))
    got = perf_report_tables.resource_summary(pairs, 7, 10)
    assert got["live"]["count"] == 1 and got["live"]["by_mode"] == {"Memoryless": {"count": 1, "mib": 1.0}}, got["live"]
    assert got["freed"]["count"] == 2000, got["freed"]


def test_command_buffer_errors_count_the_program_by_error_code():
    """command_buffer_errors keeps the errors of the recorded program's command buffers (the error table has no process
    column: they are matched through the program's `cmdbuffer-id`s), by `error-code`; rows of other processes
    and of unknown buffers do not count, and with no encoders table nothing can be matched."""
    def cell(text):
        el = ET.Element("v")
        el.text = text
        return el

    errors = [{"cmdbuffer-id": cell(b), "error-code": cell(c)} for b, c in
              (("1", "Timeout"), ("1", "Timeout"), ("2", "Hang"), ("9", "Timeout"), ("3", "Hang"))]
    mine = {"1", "2"}
    assert perf_report_tables.command_buffer_errors(errors, mine) == {"count": 3, "by_code": {"Timeout": 2, "Hang": 1}}
    assert perf_report_tables.command_buffer_errors(errors, set()) == {"count": 0, "by_code": {}}
    assert perf_report_tables.command_buffer_errors([], mine) == {"count": 0, "by_code": {}}
    assert perf_report_tables.command_buffer_errors([{"cmdbuffer-id": cell("1")}], mine) == {"count": 1, "by_code": {"unknown": 1}}
    assert perf_report_tables.command_buffer_errors(errors, None) is None  # no encoders table: cannot tell whose they are


def test_compiler_summary_has_percentiles():
    """graphics_compiler keeps intervals and busy_ms and adds the spread of one compile: p50, p95 and max in ms."""
    assert perf_report_tables.compiler_summary([]) == {"intervals": 0, "busy_ms": 0.0}
    one = perf_report_tables.compiler_summary([(0.0, 4.0)])
    assert one == {"intervals": 1, "busy_ms": 4.0, "duration_ms": {"count": 1, "mean": 4.0, "p50": 4.0, "p95": 4.0, "max": 4.0}}, one
    split = perf_report_tables.compiler_summary([(1.0, 2.0), (5.0, 6.0), (50.0, 53.0)], startup_until_ms=10.0)
    assert split["startup"] == {"intervals": 2, "busy_ms": 2.0} and split["in_flight"] == {"intervals": 1, "busy_ms": 3.0}, split
    assert "startup" not in perf_report_tables.compiler_summary([(1.0, 2.0)])  # no cut-off known: no split
    many = perf_report_tables.compiler_summary([(i, i + d) for i, d in enumerate([1, 2, 3, 4, 100])])
    assert many["intervals"] == 5 and many["busy_ms"] == 110.0 and many["duration_ms"]["max"] == 100.0, many


def test_spill_summary():
    """shader_spills counts the spill events of the recorded program, their bytes and the distinct encoders; rows of
    other processes do not count, and a table with no row of the program gives {"events": 0}."""
    def cell(text):
        el = ET.Element("v")
        el.text = text
        return el

    def row(pid, encoder, size):
        process = ET.Element("process")
        ET.SubElement(process, "pid", {"fmt": str(pid)})
        return {"process": process, "encoder-id": cell(encoder), "spilled-bytes": cell(str(size))}
    rows = [row(7, "a", 4096), row(7, "a", 1024), row(7, "b", 512), row(8, "c", 1 << 20), row(7, "", "x")]
    assert perf_report_tables.spill_summary(rows, 7) == {"events": 4, "bytes": 5632, "encoders": 2}
    assert perf_report_tables.spill_summary(rows, 9) == {"events": 0}
    assert perf_report_tables.spill_summary([], 7) == {"events": 0}


def test_gpu_activity(tmp_path):
    """agx_summary() reads the per-second AGX sample: utilization stats, the growth of split scenes and of the recovery
    count, and it tolerates empty cells and a missing column."""
    csv_path = tmp_path / "r.agx.csv"
    csv_path.write_text("time_s,device_pct,renderer_pct,tiler_pct,split_scenes,recovery_count,in_use_mib\n"
                        "0,10,8,6,0,1,700\n1,50,40,30,2,1,710\n2,,,,5,2,720\n3,90,80,70,9,2,730\n")
    got = perf_report.agx_summary(csv_path)
    assert got["samples"] == 4 and got["device_pct"]["max"] == 90 and got["device_pct"]["count"] == 3, got
    assert got["split_scenes"] == 9 and got["recoveries"] == 1 and got["gpu_recovered"] is True, got
    assert got["in_use_mib"]["max"] == 730, got
    assert got["split_scenes_per_min"] == 180.0 and got["recoveries_per_min"] == 20.0, got  # 9 and 1 over 3 s
    csv_path.write_text("time_s,device_pct,split_scenes,recovery_count\n0,10,0,0\n")  # one sample: no span, no rate
    assert perf_report.agx_summary(csv_path)["split_scenes_per_min"] is None
    csv_path.write_text("time_s,device_pct\n0,10\n1,20\n")
    got = perf_report.agx_summary(csv_path)
    assert got["device_pct"]["mean"] == 15 and got["split_scenes"] is None and got["gpu_recovered"] is None, got
    csv_path.write_text("time_s,device_pct,renderer_pct,tiler_pct,split_scenes,recovery_count,in_use_mib\n")
    assert perf_report.agx_summary(csv_path) == {"samples": 0}
    assert perf_report.agx_summary(tmp_path / "none.csv") is None

def test_memory_trend(tmp_path):
    """memory_trend is the MiB-per-minute slope of the second half of the samples, and None with too few or too close."""
    mib = 2**20
    flat_then_growing = [(t * 1000.0, (100 if t < 10 else 100 + (t - 10) * 2) * mib) for t in range(21)]
    assert perf_report_frames.memory_trend(flat_then_growing) == 120.0, perf_report_frames.memory_trend(flat_then_growing)
    assert perf_report_frames.memory_trend([(t * 1000.0, 50 * mib) for t in range(21)]) == 0.0
    assert perf_report_frames.memory_trend([(t * 1000.0, 50 * mib) for t in range(6)]) is None
    assert perf_report_frames.memory_trend([(t * 100.0, 50 * mib) for t in range(40)]) is None
    assert perf_report_frames.memory_trend([]) is None
    burst = [(i * 5.0, (100 + i) * mib) for i in range(1000)] + [(5000.0 + t * 1000.0, 1100 * mib) for t in range(1, 36)]
    assert perf_report_frames.memory_trend(burst) == 0.0, perf_report_frames.memory_trend(burst)

def test_validation(tmp_path):
    """validation_summary counts the shader and API validation messages of a program's output by kind, whatever the offset."""
    from metal_gpu_trace import perf_report_tables
    lines = ["Metal GPU Validation Enabled", "",
             "Invalid Metal usage: Invalid store in 'device' or 'constant' address space at offset 4000000, executing compute function: \"k\" ",
             "Invalid Metal usage: Invalid store in 'device' or 'constant' address space at offset 8, executing compute function: \"k\"",
             "Invalid Metal usage: Invalid load in 'constant' address space at offset 12, executing fragment function: \"f\"",
             "-[MTLDebugComputeCommandEncoder dispatch]:1: failed assertion `Dispatch Threads Validation'"]
    found = perf_report_tables.validation_summary(lines)
    assert found["messages"] == 4 and found["by_kind"]["Invalid store in 'device' or 'constant' address space"] == 2, found
    assert "Dispatch Threads Validation'" in " ".join(found["by_kind"]), found
    assert len(found["examples"]) == 3, found
    assert perf_report_tables.validation_summary(["Metal API Validation Enabled"]) is None
    assert perf_report_tables.validation_summary(["my failed assertion: foo", "/Users/bob/a.c:12: failed assertion `x'"]) is None
    leak = perf_report_tables.validation_summary(["Invalid Metal usage: bad store at 0x10 in /Users/bob/x/y.metal"])
    assert "/Users" not in json.dumps(leak) and "<path>" in json.dumps(leak), leak
    many = perf_report_tables.validation_summary(f"Invalid Metal usage: kind {i}" for i in range(100))
    assert len(many["by_kind"]) == perf_report_tables.VALIDATION_KINDS + 1 and many["by_kind"]["other"] == 80, many
    assert len(many["examples"]) == 5
    stubs, out = tmp_path / "stubs", tmp_path / "runs"
    stubs.mkdir()
    out.mkdir()
    xcrun = stubs / "xcrun"  # an xctrace that records its arguments and fails
    xcrun.write_text(f'#!/bin/zsh\nprint -r -- "$@" > {stubs}/args\nexit 1\n')
    xcrun.chmod(0o755)
    program = unique_program(tmp_path)

    def launched(perf_env):
        env = dict(os.environ, PERF_OUT=str(out), PERF_MIN_FREE_GB="0", PERF_ENV=perf_env, PATH=f"{stubs}:{os.environ['PATH']}")
        proc = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "f", "2", "native", "-", str(tmp_path), str(program)],
                              capture_output=True, text=True, env=env, timeout=60)
        return (stubs / "args").read_text(), proc.stderr
    for on in ("MTL_SHADER_VALIDATION=1", "A=1 MTL_DEBUG_LAYER=2"):
        assert "--target-stdout" in launched(on)[0], on
    for off in ("", "MTL_SHADER_VALIDATION=0", "MY_MTL_DEBUG_LAYER=1", "NOT_MTL_SHADER_VALIDATION=1", "MTL_DEBUG_LAYER="):
        assert "--target-stdout" not in launched(off)[0], off
    args, warning = launched("MTL_SHADER_VALIDATION=1 DYLD_LIBRARY_PATH=/x")
    assert "--target-stdout" not in args and "DYLD_" in warning, (args, warning)
    assert not list(out.iterdir())

def test_skip_start_up(tmp_path):
    """skip_s recomputes FPS, lows, hitches and Metal memory from the per-frame files without the first seconds, keeps
    the whole-run numbers it cannot recompute, reaches perf_compare and perf_gate, and refuses a bad value."""
    from metal_gpu_trace import analysis, config, experiments, paths, recording

    starts, t = [], 0.0
    for i in range(400):  # 10 ms frames; three 40 ms hitches in the first second and one at frame 300
        t += 40.0 if i in (20, 50, 80, 300) else 10.0
        starts.append(round(t, 3))
    frames = "frame,start_ms,gpu_ms_total\n" + "".join(f"{i + 1},{s},4.0\n" for i, s in enumerate(starts))
    worst = [{"frame": f, "interval_ms": 40.0, "cause": "shader_compile", "cpu_pct": 100.0} for f in (21, 51, 81, 301)]
    summary = {"gpu": {"frames": 400, "fps_estimate": 90.0, "frame_gpu_ms": {"mean": 4.0, "p50": 4.0, "p95": 4.0, "max": 4.0},
                       "frame_interval_ms": {"p95": 10.0}, "per_channel_ms": {"x": 1}},
               "hitches": {"count": 4, "threshold_ms": 15.0, "causes": {"shader_compile": 4}, "worst": worst},
               "cpu": {"mean": 300.0}, "metal_memory_mib": {"peak": 90.0}, "thermal_state_share": {"Nominal": 1.0},
               "encoders": {"per_frame": {"p50": 2}, "command_buffers_per_frame": {"p50": 1}, "short_share": {"25": 0.1}, "by_label": []},
               "gpu_idle": {"idle_share": 0.1, "idle_ms_per_frame": {"p50": 1}}}
    memory = "time_ms,metal_allocated_bytes\n" + "".join(f"{s},{(90 if s < 1500 else 60) * 2**20}\n" for s in starts[::10])
    for run in ("s1", "s2"):
        (tmp_path / f"{run}.json").write_text(json.dumps(summary))
        (tmp_path / f"{run}.frames.csv").write_text(frames)
        (tmp_path / f"{run}.metal_memory.csv").write_text(memory)
    saved, (config.OUT, config.BASELINES) = (config.OUT, config.BASELINES), (tmp_path, tmp_path / "baselines.json")
    try:
        assert analysis.steady_summary("s1") == summary, "no skip, the summary as saved"
        s = analysis.steady_summary("s1", 1.5)  # the first frame is at 10 ms: frames from 1510 ms on
        assert s["gpu"]["frames"] < 400 and s["hitches"]["count"] == 1, s["hitches"]
        assert [h["frame"] for h in s["hitches"]["worst"]] == [301] and s["hitches"]["causes"] == {"shader_compile": 1}
        assert "cpu" not in s and s["metal_memory_mib"]["peak"] == 60.0 and "per_channel_ms" not in s["gpu"]
        assert s["gpu"]["fps_estimate"] == 100.0 and s["steady"]["skip_s"] == 1.5 and "thermal_state_share" in s["steady"]["whole_run"] and "gpu.start_latency_ms" in s["steady"]["whole_run"]
        win = dict(summary, device={"platform": "Windows"})
        win.pop("metal_memory_mib"), win.pop("cpu")
        (tmp_path / "w1.json").write_text(json.dumps(win))
        (tmp_path / "w1.frames.csv").write_text(frames)  # a Windows run has no Metal memory: skip_s must still compare
        mixed = analysis.tool_perf_compare("s1", "w1", skip_s=1.5)
        assert mixed["measure"]["b"] == "windows" and mixed["metrics"]["metal_mib_peak"]["b"] is None, mixed["metrics"]["metal_mib_peak"]
        both = analysis.tool_perf_compare("s1", "s2", skip_s=1.5)
        assert both["skipped_s"] == 1.5 and both["metrics"]["fps"]["a"] == 100.0, both["metrics"]["fps"]
        assert "skipped_s" not in analysis.tool_perf_compare("s1", "s2")
        gate = analysis.tool_perf_gate("s1", hitches_max=1, metal_mib_max=70, skip_s=1.5)
        assert gate["pass"] and gate["skipped_s"] == 1.5, gate
        assert not analysis.tool_perf_gate("s1", hitches_max=1, metal_mib_max=70)["pass"], "the whole run has 4 hitches and 90 MiB"
        ref = analysis.tool_perf_baseline("bs", ["s1", "s2"], skip_s=1.5)
        assert ref["skip_s"] == 1.5 and ref["range"]["fps"] == {"min": 100.0, "max": 100.0}, ref
        check = analysis.tool_perf_check("s1", "bs")  # the whole run reads 90 FPS: judged without its start-up it is 100, the reference
        assert check["verdict"] == "same" and check["skipped_s"] == 1.5, check
        whole = analysis.tool_perf_baseline("bw", ["s1", "s2"])
        assert "skip_s" not in whole and whole["range"]["fps"]["min"] == 90.0 and "skipped_s" not in analysis.tool_perf_check("s1", "bw")
        seen = []
        saved_baseline, saved_record = analysis.tool_perf_baseline, recording.tool_perf_record
        analysis.tool_perf_baseline = lambda name, runs, skip_s=0: seen.append((name, skip_s)) or {}
        recording.tool_perf_record = lambda label, **kw: (tmp_path / f"{label}_x.json").write_text("{}")
        try:
            experiments.tool_perf_baseline_record("rec", count=1, skip_s=2)
        finally:
            analysis.tool_perf_baseline, recording.tool_perf_record = saved_baseline, saved_record
        assert seen == [("rec", 2)], seen
        hist = analysis.tool_perf_history("s", skip_s=1.5)
        assert [r["hitches"] for r in hist["runs"]] == [1, 1] and analysis.tool_perf_history("s")["runs"][0]["hitches"] == 4, hist
        ab = experiments.ab_report("x", "", "A=1", {"a": ["s1"], "b": ["s2"]}, skip_s=1.5)
        assert ab["skipped_s"] == 1.5 and ab["metrics"]["fps_estimate"]["a"] == [100.0], ab
        assert "skipped_s" not in experiments.ab_report("x", "", "A=1", {"a": ["s1"], "b": ["s2"]})
        try:
            experiments.tool_perf_ab("x", "", "A=1", skip_s=-1)
            raise AssertionError("a bad skip_s must fail before recording")
        except paths.ToolError:
            pass
        for bad in (-1, 601, "x"):
            try:
                analysis.steady_summary("s1", bad)
                raise AssertionError(f"{bad} must fail")
            except paths.ToolError:
                pass
        try:
            analysis.steady_summary("s1", 500)
            raise AssertionError("a skip past the last frame must fail")
        except paths.ToolError as error:
            assert "under 2 frames" in str(error)
    finally:
        config.OUT, config.BASELINES = saved

def test_gpu_counters(tmp_path):
    """counter_stats reads the line-per-row GPU counter table whose cells are refs to earlier ids (the first row shares a
    line with the schema, and a counter id may be a ref to an id first written as a sample index), summarizes each counter
    and names the top limiter; summarize asks for the counter tables only when told; perf_record passes counters on."""
    from metal_gpu_trace import recording, tool_schemas

    info = tmp_path / "info.xml"
    info.write_text("<trace-query-result><node xpath='x'><schema name=\"gpu-counter-info\"><col><mnemonic>counter-id</mnemonic></col>"
                    "<col><mnemonic>name</mnemonic></col><col><mnemonic>type</mnemonic></col></schema>"
                    "<row><uint32 id=\"1\" fmt=\"0\">0</uint32><string id=\"2\" fmt=\"ALU Limiter\">ALU Limiter</string><string id=\"3\" fmt=\"Percentage\">Percentage</string></row>\n"
                    "<row><uint32 id=\"4\" fmt=\"1\">1</uint32><string id=\"5\" fmt=\"Cache Limiter\">Cache Limiter</string><string ref=\"3\"/></row>\n"
                    "<row><uint32 id=\"6\" fmt=\"2\">2</uint32><string id=\"7\" fmt=\"GPU Read Bandwidth\">GPU Read Bandwidth</string><string id=\"8\" fmt=\"Value\">Value</string></row>\n"
                    "</node></trace-query-result>\n")
    values = tmp_path / "values.xml"
    # sample 0 of ring buffer 1: counters 0 (10.0), 1 (30.0) and 2 (2.5); counter 1 is a ref to id 5, first written as the ring buffer index
    values.write_text("<?xml version=\"1.0\"?>\n<trace-query-result>\n<node xpath='x'><schema name=\"gpu-counter-value\"></schema>"
                      "<row><event-time id=\"1\" fmt=\"00:00.910.037\">910037000</event-time><uint32 id=\"2\" fmt=\"0\">0</uint32>"
                      "<fixed-decimal id=\"3\" fmt=\"10,0\">10.0</fixed-decimal><uint64 id=\"4\" fmt=\"7\">7</uint64><uint32 ref=\"2\"/>"
                      "<uint32 id=\"5\" fmt=\"1\">1</uint32></row>\n"
                      "<row><event-time ref=\"1\"/><uint32 ref=\"5\"/><fixed-decimal id=\"6\" fmt=\"30,0\">30.0</fixed-decimal><uint64 ref=\"4\"/>"
                      "<uint32 ref=\"2\"/><uint32 ref=\"5\"/></row>\n"
                      "<row><event-time ref=\"1\"/><uint32 id=\"7\" fmt=\"2\">2</uint32><fixed-decimal id=\"8\" fmt=\"2,5\">2.5</fixed-decimal>"
                      "<uint64 ref=\"4\"/><uint32 ref=\"2\"/><uint32 ref=\"5\"/></row>\n"
                      "<row><event-time id=\"9\" fmt=\"x\">910038000</event-time><uint32 ref=\"2\"/><fixed-decimal ref=\"6\"/><uint64 ref=\"4\"/>"
                      "<uint32 id=\"10\" fmt=\"1\">1</uint32><uint32 ref=\"5\"/></row>\n"
                      "</node></trace-query-result>\n")
    texts = info.read_text(), values.read_text()
    got = perf_report.counter_stats(info, values)
    by = {c["name"]: c for c in got["counters"]}
    assert got["samples"] == 4 and not info.exists() and not values.exists(), "both files are read and deleted"
    assert by["ALU Limiter"]["mean"] == 20.0 and by["ALU Limiter"]["max"] == 30.0, by  # 10.0 and a ref to 30.0
    assert by["Cache Limiter"]["mean"] == 30.0 and by["GPU Read Bandwidth"]["unit"] == "GB/s" and by["ALU Limiter"]["unit"] == "%", by
    assert got["top_limiter"] == {"name": "Cache Limiter", "mean": 30.0}, got["top_limiter"]

    info.write_text(texts[0])
    values.write_text(texts[1])
    assert perf_report.counter_stats(info, values, until=910_038_000)["samples"] == 3, "the last sample came after"

    asked = []

    def fake(trace, schemas, optional=()):
        asked.append(schemas)
        raise RuntimeError("stop")
    saved, env = perf_report.toc_and_tables, os.environ.get("PERF_INSTRUMENTS")
    perf_report.toc_and_tables = fake
    try:
        for counters, instruments in ((None, ""), (True, ""), (None, "Time Profiler;Metal GPU Counters")):
            os.environ["PERF_INSTRUMENTS"] = instruments
            try:
                perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, counters=counters)
            except RuntimeError:
                pass
    finally:
        perf_report.toc_and_tables = saved
        os.environ.pop("PERF_INSTRUMENTS", None) if env is None else os.environ.__setitem__("PERF_INSTRUMENTS", env)
    wants = ["gpu-counter-value" in s for s in asked]
    assert wants == [False, True, True], wants

    seen = []
    saved_record = recording.record
    recording.record = lambda *args, **kw: seen.append(kw.get("counters")) or {}
    program = tmp_path / "prog"
    program.write_text("")
    try:
        recording.tool_perf_record("m", str(program), wine="native")
        recording.tool_perf_record("m", str(program), wine="native", counters=True)
    finally:
        recording.record = saved_record
    assert seen == [False, True] and tool_schemas.RECORD_PROPS["counters"]["type"] == "boolean", seen
    assert recording.deadline(10, True) > recording.deadline(10) and recording.deadline(10) == 330

def test_power_state_reads_low_power_mode_and_thermal_warning():
    """power_state() says whether low power mode is on and whether the Mac warns of heat or limits its CPU; a fact it cannot
    read is None, never a guess (no pmset, empty output, text it does not know, a Mac with no battery)."""
    def state(power, therm):
        facts = {("pmset", "-g"): power, ("pmset", "-g", "therm"): therm}
        return perf_report_host.power_state(facts.__getitem__)
    calm = "Note: No thermal warning level has been recorded\nNote: No performance warning level has been recorded\n"
    assert state(" sleep 0\n lowpowermode         0\n", calm) == {"low_power_mode": False, "thermal_warning": False}
    assert state(" lowpowermode 1\n", "CPU_Speed_Limit \t= 80\n") == {"low_power_mode": True, "thermal_warning": True}
    assert state(" lowpowermode 0\n", "CPU_Speed_Limit \t= 100\n")["thermal_warning"] is False
    assert state(" lowpowermode 0\n", "Note: Thermal warning level has been recorded (2)\n")["thermal_warning"] is True
    assert state(" sleep 0\n", "") == {"low_power_mode": None, "thermal_warning": None}  # a desktop Mac: no key, no text
    assert state("modo raro\n", "algo que no conozco\n") == {"low_power_mode": None, "thermal_warning": None}
    assert perf_report_host.power_state({}.__getitem__) == {"low_power_mode": None, "thermal_warning": None}  # no pmset
    def broken(argv):
        raise subprocess.TimeoutExpired(argv, 10)
    assert perf_report_host.power_state(broken) == {"low_power_mode": None, "thermal_warning": None}


def test_power_block_marks_what_changed_during_the_recording():
    """power_block(start, end) keeps both readings and says `changed` only when a fact known at both ends differs."""
    off, on = {"low_power_mode": False, "thermal_warning": False}, {"low_power_mode": True, "thermal_warning": False}
    assert perf_report_host.power_block(off, off) == {"start": off, "end": off, "changed": False}
    assert perf_report_host.power_block(off, on)["changed"] is True
    unknown = {"low_power_mode": None, "thermal_warning": None}
    assert perf_report_host.power_block(off, unknown)["changed"] is False  # nothing known at the end: nothing to say changed


def test_machine(tmp_path):
    """machine_info() names the chip, cores, RAM and macOS without host name or UUID, and gives None when the machine
    is not the one that recorded the trace or its facts cannot be read."""
    facts = {
        ("sysctl", "-n", "machdep.cpu.brand_string"): "Apple M1 Pro\n",
        ("sysctl", "-n", "hw.perflevel0.logicalcpu"): "8\n",
        ("sysctl", "-n", "hw.perflevel1.logicalcpu"): "2\n",
        ("sysctl", "-n", "hw.memsize"): "17179869184\n",
        ("sw_vers", "-productVersion"): "27.0.1\n",
        ("ioreg", "-c", "AGXAccelerator", "-r", "-d", "1"): '"gpu-core-count" = 16\n"IOClass" = "AGXAcceleratorG13X"\n',
        ("ioreg", "-n", "Root", "-d1", "-a"): "<key>CGSSessionScreenIsLocked</key><true/>",
    }
    device = {"memory-size": "17179869184", "os-version": "27.0.1 (26A434)"}
    got = perf_report_host.machine_info(device, facts.__getitem__)
    assert got == {"chip": "Apple M1 Pro", "cpu_cores_p": 8, "cpu_cores_e": 2, "gpu_cores": 16,
                   "gpu_class": "AGXAcceleratorG13X", "ram_gib": 16, "macos": "27.0.1", "screen_locked": True}, got
    facts[("ioreg", "-n", "Root", "-d1", "-a")] = "<key>IOConsoleUsers</key>"
    assert perf_report_host.machine_info(device, facts.__getitem__)["screen_locked"] is False
    del facts[("ioreg", "-n", "Root", "-d1", "-a")]
    assert perf_report_host.machine_info(device, facts.__getitem__)["screen_locked"] is None
    assert perf_report_host.machine_info(dict(device, **{"memory-size": "8589934592"}), facts.__getitem__) is None
    assert perf_report_host.machine_info(dict(device, **{"os-version": "26.4 (25E1)"}), facts.__getitem__) is None
    assert perf_report_host.machine_info({}, facts.__getitem__) is None
    assert perf_report_host.machine_info(device, {}.__getitem__) is None

def test_golden_metrics(tmp_path):
    """The numbers macOS (metrics) and perf_record_windows compute from fixed inputs stay as recorded in
    tests/golden/metrics.json: proof that a refactor leaves the measurements alone."""
    from metal_gpu_trace import perf_record_windows
    spans = [(0, 0, 10_000, 1, 1), (0, 12_000, 8_000, 2, 1), (1, 40_000, 1_000, 3, 2)]
    labels = {1: "[0] Shadow 1", 2: "[1] Main", 3: "[2] Shadow 2"}
    shared = {}
    for side, module in (("mac", metrics), ("windows", perf_record_windows)):
        shared[side] = {
            "stats": module.stats([1.0, 2.0, 3.0, 10.0]),
            "encoder_stats_empty": module.encoder_stats([], {}),
            "encoder_stats": module.encoder_stats(spans, labels),
            "idle_gaps_empty": module.idle_gaps([]),
            "idle_gaps": module.idle_gaps(spans),
            "label_name": module.label_name("[3] Shadow 12"),
            "public_arguments": module.public_arguments("/opt/x/game.exe -w 1"),
            "public_arguments_windows": module.public_arguments(r"C:\Games\x\game.exe -w 1"),
        }
    gaps = [10.0] * 98 + [30.0, 10.0]
    starts = [0, 10, 20, 50, 60, 100, 110, 150, 160, 200, 250, 260]
    totals = [5] * len(starts)
    totals[8] = 39
    shared["mac_only"] = {
        "frame_pacing": perf_report_frames.frame_pacing(gaps, [5.0] * 100),
        "attribute_hitches": perf_report_frames.attribute_hitches(list(range(len(starts))), starts, totals, [(25, 30)],
                                                           [(70, 80)], [(0, 0), (200, 0), (250, 20 * 2**20)]),
    }
    golden("metrics", shared)


def test_metrics_schema_is_shared():
    """Mac and Windows summaries come from one copy of the shared numbers, so their schema cannot drift apart again,
    and public_arguments cuts Windows paths (a Wine program's C:\\ arguments) on every platform."""
    from metal_gpu_trace import metrics, perf_record_windows
    for name in ("SHORT_US", "stats", "encoder_stats", "idle_gaps", "label_name", "public_arguments"):
        assert not hasattr(perf_report, name), f"perf_report has a copy of its own of {name}"
        assert getattr(perf_record_windows, name) is getattr(metrics, name), name
    assert metrics.public_arguments(r"C:\Games\x\game.exe -w D:/saves/s1.dat /opt/a/b") == "game.exe -w s1.dat b"


def test_perf_report_runs_by_path():
    """perf_record.sh runs perf_report.py by its path with -I: it must find the package (metrics) on its own."""
    proc = subprocess.run([sys.executable, "-I", str(PKG / "perf_report.py"), "--help"], text=True, capture_output=True)
    assert proc.returncode == 0 and "usage: perf_report.py" in proc.stdout, proc.stderr


def test_public_arguments_spaces_in_paths():
    """A path with spaces in its folders leaves no folder name behind: a path runs from its first word to the next
    argument that starts with '-', and only its file name stays."""
    from metal_gpu_trace import metrics
    assert metrics.public_arguments(r"C:\Users\Ann Lee\save.dat") == "save.dat"
    assert metrics.public_arguments("/Users/Ann Lee/x") == "x"
    assert metrics.public_arguments(r"C:\Program Files\x\game.exe -w 1") == "game.exe -w 1"


def test_public_arguments_forms():
    """Quoted paths, --option=path, UNC paths, two paths in a row and a path that names a folder are cut to file names
    too, and arguments that are not absolute paths are kept as they are."""
    from metal_gpu_trace import metrics
    cut = metrics.public_arguments
    assert cut(r'"C:\Users\Ann Lee\save.dat" -w 1') == "save.dat -w 1"
    assert cut("'/Users/Ann Lee/x' -w 1") == "x -w 1"
    assert cut("--save=/Users/Ann Lee/x --fast") == "--save=x --fast"
    assert cut(r'--save="C:\Users\Ann Lee\x" -w') == "--save=x -w"
    assert cut(r"\\server\Ann Lee\share\x.dat -w 1") == "x.dat -w 1"
    assert cut("/Users/Ann Lee/a.dat /Users/Bo Li/b.dat") == "a.dat b.dat"
    assert cut("/Users/Ann Lee/ -w 1") == "-w 1", "a path that ends in a separator names a folder: nothing stays"
    assert cut("-w 1 --name=Ann level.one") == "-w 1 --name=Ann level.one"
    assert cut("") == cut(None) == ""


def test_public_arguments_paths_inside_words():
    """A path inside a quoted value, after a short flag, after `name=` or `name:`, or in a file URL is cut too; a POSIX
    path whose name holds a Windows path keeps only the last part."""
    from metal_gpu_trace import metrics
    cut = metrics.public_arguments
    assert cut('-exec "load /Users/ann/cfg/x.cfg"') == '-exec "load x.cfg"'
    assert cut("-exec 'load /Users/ann/x' -w") == "-exec 'load x' -w"
    assert cut("-I/Users/ann/inc -w") == "-Iinc -w"
    assert cut("savedir=/Users/ann/x") == "savedir=x"
    assert cut(r"/out:C:\Users\ann\x.log") == "x.log"
    assert cut("file:///Users/ann/x.html") == "file:x.html"
    assert cut("-w 1 http://example.com/a") == "-w 1 http://example.com/a", "a URL with a host is not a local path"


def stalled_spans(presented=200, stalled_cbs=1000):
    """Spans (frame, start ns, duration ns, encoder, command buffer) as a recording whose program stops presenting:
    `presented` frames of one command buffer every 4.5 ms, then Instruments keeps every later command buffer in the
    last frame number, as it did for drawstress behind another window."""
    spans, t = [], 0
    for i in range(presented):
        spans.append((i + 1, t, 2_000_000, f"e{i}", f"c{i}"))
        t += 4_500_000
    for j in range(stalled_cbs):
        spans.append((presented, t, 2_000_000, f"s{j}", f"d{j}"))
        t += 4_500_000
    return spans


def test_unpresented_tail():
    """A frame number that holds thousands of command buffers over seconds is work that never reached the display: it
    is reported with when it began and how much it held, and not counted as a frame."""
    got = perf_report_frames.unpresented(stalled_spans())
    assert got["frames"] == [200], got
    assert got["from_s"] == round(199 * 0.0045, 3) and got["command_buffers"] == 1001, got
    assert got["span_s"] == round(1000 * 0.0045 + 0.002, 3), got
    assert got["gpu_ms"] == round(1001 * 2.0, 3) and got["share_of_gpu_time"] == round(1001 / 1200, 3), got
    assert perf_report_frames.unpresented(stalled_spans(stalled_cbs=0)) is None, "a run that presents throughout has none"


def test_unpresented_spares_heavy_frames():
    """Frames with many command buffers each (a D3D12 game under Wine) or a short burst are not mistaken for a stalled
    display: only a frame far above the run's own command buffers per frame and lasting a second counts, so a load of
    a second or more that presents nothing is reported too."""
    many = [(f, f * 16_000_000 + k * 1_000_000, 500_000, f"e{f}.{k}", f"c{f}.{k}") for f in range(1, 300) for k in range(12)]
    assert perf_report_frames.unpresented(many) is None
    loading = [(1, k * 1_000_000, 900_000, f"l{k}", f"l{k}") for k in range(40)]  # 40 command buffers in 40 ms
    loading += [(f, 40_000_000 + f * 16_000_000, 4_000_000, f"e{f}", f"c{f}") for f in range(2, 300)]
    assert perf_report_frames.unpresented(loading) is None, "a short burst is a heavy frame, not a stall"
    long_load = [(1, k * 40_000_000, 30_000_000, f"l{k}", f"l{k}") for k in range(40)]  # 40 command buffers over 1.6 s
    long_load += [(f, 1_600_000_000 + f * 16_000_000, 4_000_000, f"e{f}", f"c{f}") for f in range(2, 300)]
    assert perf_report_frames.unpresented(long_load)["frames"] == [1], "work of a second or more that presents nothing counts"


def test_summary_leaves_out_unpresented(tmp_path):
    """summarize() computes frames, GPU ms, encoders and idle time only from presented frames and says what it left
    out in gpu.unpresented, so the stalled tail does not become one frame of seconds."""
    def table(columns, body):
        cols = "".join(f"<col><mnemonic>{c}</mnemonic></col>" for c in columns)
        return f"<trace-query-result><node><schema>{cols}</schema>{body}</node></trace-query-result>"

    body = "".join(f'<row><start-time>{s}</start-time><duration>{d}</duration><gpu-channel-name>Vertex</gpu-channel-name>'
                   f'<gpu-frame-number>{f}</gpu-frame-number><process><pid>7</pid></process>'
                   f'<id>{c}</id><id>{e}</id></row>' for f, s, d, e, c in stalled_spans())
    paths = {"metal-gpu-intervals": table(("start", "duration", "channel-name", "frame-number", "process",
                                           "cmdbuffer-id", "encoder-id"), body),
             "gpu-performance-state-intervals": table(("start",), ""),
             perf_report.MEMORY: table(("start", "current-allocated-size", "process"),
                                       "".join(f"<row><start>{t * 1_000_000}</start><current-allocated-size>{2**20 * (t + 1)}"
                                               "</current-allocated-size><process><pid>7</pid></process></row>"
                                               for t in range(3)))}
    toc = ET.fromstring('<trace-toc><run><info><target><process type="launched" pid="7" name="x"/></target>'
                        '</info><data><table schema="metal-gpu-intervals"/></data></run></trace-toc>')

    def fake(trace, schemas, optional=()):
        files = {}
        for name, xml in paths.items():
            files[name] = str(tmp_path / f"{name}.xml")
            pathlib.Path(files[name]).write_text(xml)
        return toc, files

    saved = perf_report.toc_and_tables
    perf_report.toc_and_tables = fake
    try:
        s = perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, memory=False)
        assert not list(tmp_path.glob("x.metal_memory*")), "memory=False writes no memory table"
        with_memory = perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, memory=True)
    finally:
        perf_report.toc_and_tables = saved
    assert with_memory["metal_memory_mib"]["samples"] == 3 and with_memory["metal_memory_mib"]["peak"] == 3.0, with_memory
    assert [p.name for p in tmp_path.glob("x.metal_memory*")] == ["x.metal_memory.csv.gz"], list(tmp_path.iterdir())
    assert list(s)[0] == "schema_version" and s["schema_version"] == 3, list(s)[:2]
    assert s["common"]["frame_pacing"]["source"] == "xctrace" and s["common"]["api"]["runtime"] == "metal", s["common"]
    gpu = s["gpu"]
    assert gpu["frames"] == 199 and gpu["frame_gpu_ms"]["max"] == 2.0, gpu
    assert gpu["unpresented"]["frames"] == [200] and gpu["unpresented"]["command_buffers"] == 1001, gpu["unpresented"]
    assert s["encoders"]["command_buffers_per_frame"]["max"] == 1, s["encoders"]
    from metal_gpu_trace import tables
    assert not (tmp_path / "x.frames.csv").exists(), "a new recording writes the table compressed only"
    with tables.open_text(tmp_path / "x.frames.csv.gz") as f:
        csv_rows = f.read().splitlines()
    assert len(csv_rows) == 200 and not csv_rows[-1].startswith("200,"), csv_rows[-1]


def test_unpresented_mid_run():
    """A stall that ends (the window shown again) leaves the presented frames on both sides: the GPU stays busy over
    the stall in gpu_idle, and the time across it is not a frame interval."""
    before = stalled_spans(presented=200, stalled_cbs=400)
    t = before[-1][1] + 4_500_000
    after = [(201 + i, t + i * 4_500_000, 2_000_000, f"a{i}", f"b{i}") for i in range(200)]
    spans = before + after
    stall = perf_report_frames.unpresented(spans)
    assert stall["frames"] == [200], stall
    kept = perf_report_frames.presented(spans, stall)
    assert {s[0] for s in kept["spans"]} == set(range(1, 200)) | set(range(201, 401)), "only the stalled frame goes"
    assert kept["idle"]["idle_share"] == metrics.idle_gaps(spans)["idle_share"], kept["idle"]
    assert kept["idle"]["idle_ms_per_frame"]["count"] == 399, "the unpresented frame is not a frame of idle time"
    assert max(kept["gaps"]) < 5.0, "the stall is not a frame interval"


def write_table(path, n, ids_on_every_cell):
    """Writes an exported table of n + 1 rows: the first defines id 2 (a process whose <pid> has id 3), the rest refer to it.
    With ids_on_every_cell the other cells carry a unique id too, the shape xctrace gives a table whose values are all new."""
    uid = iter(range(10, 10**9))
    with open(path, "w") as f:
        f.write('<trace-query-result><node xpath="x"><schema name="s">'
                + "".join(f"<col><mnemonic>{m}</mnemonic></col>" for m in ("start", "process", "frame-number", "duration"))
                + "</schema>")
        for i in range(n + 1):
            def cell(tag, value):
                return f'<{tag} id="{next(uid)}">{value}</{tag}>' if ids_on_every_cell else f"<{tag}>{value}</{tag}>"
            process = '<process id="2" fmt="p"><pid id="3">42</pid></process>' if i == 0 else '<process ref="2"/>'
            f.write(f"<row>{cell('start', i)}{process}{cell('frame-number', i)}{cell('duration', 100)}</row>")
        f.write("</node></trace-query-result>")


def peak_mib(path):
    """Returns (rows read, peak MiB allocated while reading them)."""
    import tracemalloc
    tracemalloc.start()
    try:
        count = sum(1 for _ in perf_report.rows(path))
        return count, tracemalloc.get_traced_memory()[1] / 2**20
    finally:
        tracemalloc.stop()


@slow
def test_rows_constant_memory(tmp_path):
    """The peak does not grow with the rows, even when every cell carries an id: 80 000 rows stay under 50 MiB
    (142 MiB before rows were freed, measured with this table) and near the peak of 20 000."""
    write_table(tmp_path / "s.xml", 20_000, ids_on_every_cell=True)
    write_table(tmp_path / "l.xml", 80_000, ids_on_every_cell=True)
    _, peak_small = peak_mib(tmp_path / "s.xml")
    count, peak_large = peak_mib(tmp_path / "l.xml")
    assert count == 80_001
    assert peak_large < 50, peak_large
    assert peak_large < 1.5 * peak_small + 1, (peak_small, peak_large)


def test_rows_resolve_refs_after_freeing(tmp_path):
    """A ref still gets the cell it names after the row that defined it was freed."""
    write_table(tmp_path / "t.xml", 3, ids_on_every_cell=True)
    got = [perf_report_tables.pid_of(row["process"]) for row in perf_report.rows(tmp_path / "t.xml")]
    assert got == [42, 42, 42, 42], got


def test_referenced_ids_across_chunk_boundaries(tmp_path):
    """referenced_ids finds every ref value, also one that a chunk boundary cuts, and ignores ids and `xref`."""
    path = tmp_path / "t.xml"
    path.write_text('<a><b ref="alpha"/><c id="x"/><b ref="12"/><d xref="no"/><e ref="a&amp;b"/></a>')
    saved = perf_report.REF_CHUNK
    perf_report.REF_CHUNK = 7
    try:
        assert perf_report.referenced_ids(path) == {"alpha", "12", "a&b"}
    finally:
        perf_report.REF_CHUNK = saved


def test_rows_deletes_file_on_early_close_and_on_failure(tmp_path):
    """The exported file goes when the consumer stops early and when the first pass over it fails."""
    write_table(tmp_path / "a.xml", 10, ids_on_every_cell=False)
    gen = perf_report.rows(tmp_path / "a.xml")
    next(gen)
    gen.close()
    assert not (tmp_path / "a.xml").exists()
    write_table(tmp_path / "b.xml", 10, ids_on_every_cell=False)
    saved = perf_report.referenced_ids

    def broken(path):
        raise OSError("disk read failed")

    perf_report.referenced_ids = broken
    try:
        try:
            next(perf_report.rows(tmp_path / "b.xml"))
        except OSError:
            pass
        else:
            raise AssertionError("the failure was swallowed")
    finally:
        perf_report.referenced_ids = saved
    assert not (tmp_path / "b.xml").exists()


def test_rows_ref_to_unknown_id_yields_the_ref_element(tmp_path):
    """Pins today's behaviour (not blessing it): a ref to an id no cell defines yields the <ref> element itself."""
    path = tmp_path / "t.xml"
    path.write_text('<trace-query-result><node><schema><col><mnemonic>process</mnemonic></col></schema>'
                    '<row><process ref="99"/></row></node></trace-query-result>')
    (row,) = list(perf_report.rows(path))
    assert row["process"].attrib == {"ref": "99"}, row["process"].attrib


def test_rows_truncated_table_keeps_rows_that_use_refs(tmp_path):
    """A file cut at a row boundary still yields every row, including those that refer to an id of the first one."""
    path = tmp_path / "t.xml"
    write_table(path, 3, ids_on_every_cell=True)
    text = path.read_text()
    path.write_text(text[:text.rindex("</row>") + len("</row>")])  # no closing </node></trace-query-result>
    got = [perf_report_tables.pid_of(row["process"]) for row in perf_report.rows(path)]
    assert got == [42, 42, 42, 42], got


def test_rows_without_a_node_still_reads_every_row(tmp_path):
    """A table whose rows are not inside a <node> reads correctly (its rows are only not released)."""
    path = tmp_path / "t.xml"
    path.write_text("<r><schema><col><mnemonic>a</mnemonic></col></schema><row><a>1</a></row><row><a>2</a></row></r>")
    assert [row["a"].text for row in perf_report.rows(path)] == ["1", "2"]


def test_noisy_flag_above_threshold():
    """The GPU's total use minus the program's own share of its busy window, in points: 20 or more is noisy."""
    noisy = perf_report_host.noisy_environment({"samples": 5, "device_pct": {"mean": 80.0}}, {"idle_share": 0.5})
    assert noisy == {"flag": True, "gpu_device_pct_mean": 80.0, "process_busy_pct": 50.0, "external_pct": 30.0}, noisy
    assert perf_report_host.NOISY_EXTERNAL_PCT == 20.0


def test_noisy_flag_below():
    quiet = perf_report_host.noisy_environment({"device_pct": {"mean": 55.0}}, {"idle_share": 0.5})
    assert quiet["flag"] is False and quiet["external_pct"] == 5.0, quiet
    below_zero = perf_report_host.noisy_environment({"device_pct": {"mean": 30.0}}, {"idle_share": 0.1})
    assert below_zero["flag"] is False and below_zero["external_pct"] == -60.0, below_zero


def test_noisy_boundary_is_inclusive():
    assert perf_report_host.noisy_environment({"device_pct": {"mean": 70.0}}, {"idle_share": 0.5})["flag"] is True  # exactly 20.0
    assert perf_report_host.noisy_environment({"device_pct": {"mean": 69.9}}, {"idle_share": 0.5})["flag"] is False


def test_noisy_missing_inputs_return_none():
    good_activity, good_idle = {"device_pct": {"mean": 80.0}}, {"idle_share": 0.5}
    for activity in (None, {"samples": 0}, {"device_pct": None}, {"device_pct": {}}, {"device_pct": {"mean": "x"}},
                     {"device_pct": {"mean": float("nan")}}, {"device_pct": "x"}, "x", [], {"device_pct": {"mean": True}}):
        assert perf_report_host.noisy_environment(activity, good_idle) is None, activity
    for idle in (None, {}, {"idle_share": None}, {"idle_share": "x"}, {"idle_ms_per_frame": {"count": 0}}, "x",
                 {"idle_share": float("inf")}, {"idle_share": True}):
        assert perf_report_host.noisy_environment(good_activity, idle) is None, idle


def test_summary_has_flag_and_basis_only_when_true(tmp_path):
    def table(columns, body):
        cols = "".join(f"<col><mnemonic>{c}</mnemonic></col>" for c in columns)
        return f"<trace-query-result><node><schema>{cols}</schema>{body}</node></trace-query-result>"
    body = "".join(f"<row><start>{i * 10_000_000}</start><duration>4000000</duration><channel-name>Vertex</channel-name>"
                   f"<frame-number>{i + 1}</frame-number><process><pid>7</pid></process><cmdbuffer-id>c{i}</cmdbuffer-id>"
                   f"<encoder-id>e{i}</encoder-id></row>" for i in range(60))
    xml = {"metal-gpu-intervals": table(("start", "duration", "channel-name", "frame-number", "process", "cmdbuffer-id",
                                         "encoder-id"), body),
           "gpu-performance-state-intervals": table(("start",), "")}
    toc = ET.fromstring('<trace-toc><run><info><target><process type="launched" pid="7" name="x"/></target>'
                        '</info><data><table schema="metal-gpu-intervals"/></data></run></trace-toc>')

    def fake(trace, schemas, optional=()):
        files = {}
        for name, text in xml.items():
            files[name] = str(tmp_path / f"{name}.xml")
            pathlib.Path(files[name]).write_text(text)
        return toc, files
    saved = perf_report.toc_and_tables
    perf_report.toc_and_tables = fake
    try:
        plain = perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, memory=False)
        assert "noisy_environment" not in plain and "noisy_basis" not in plain, "no sampler file: no flag"
        idle = plain["gpu_idle"]["idle_share"]
        process_busy = round(100 * (1 - idle), 1)
        for device, flag in ((process_busy + 40, True), (process_busy + 5, False)):
            (tmp_path / "x.agx.csv").write_text("device_pct,renderer_pct,tiler_pct\n" + f"{device},1,1\n" * 3)
            s = perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, memory=False)
            assert s["noisy_environment"] is flag, (device, s.get("noisy_environment"))
            if flag:
                assert s["noisy_basis"] == {"gpu_device_pct_mean": device, "process_busy_pct": process_busy,
                                            "external_pct": round(device - process_busy, 1),
                                            "other_processes": {"count": 0, "gpu_ms": 0.0, "share": 0.0}}, s["noisy_basis"]
            else:
                assert "noisy_basis" not in s
    finally:
        perf_report.toc_and_tables = saved


def _summary_with_latency(tmp_path, rows):
    """summarize() over a fake trace whose rows are (frame, start ns, start-latency text or None, pid)."""
    def table(columns, body):
        cols = "".join(f"<col><mnemonic>{c}</mnemonic></col>" for c in columns)
        return f"<trace-query-result><node><schema>{cols}</schema>{body}</node></trace-query-result>"

    body = "".join(f"<row><start-time>{s}</start-time><duration>2000000</duration>"
                   "<gpu-channel-name>Vertex</gpu-channel-name>"
                   f"<gpu-frame-number>{f}</gpu-frame-number><process><pid>{p}</pid></process>"
                   + (f"<start-latency>{lat}</start-latency>" if lat is not None else "")
                   + f"<id>c{i}</id><id>e{i}</id></row>" for i, (f, s, lat, p) in enumerate(rows))
    paths = {"metal-gpu-intervals": table(("start", "duration", "channel-name", "frame-number", "process",
                                           "start-latency", "cmdbuffer-id", "encoder-id"), body),
             "gpu-performance-state-intervals": table(("start",), ""),
             perf_report.MEMORY: table(("start", "current-allocated-size", "process"), "")}
    toc = ET.fromstring('<trace-toc><run><info><target><process type="launched" pid="7" name="x"/></target>'
                        '</info><data><table schema="metal-gpu-intervals"/></data></run></trace-toc>')

    def fake(trace, schemas, optional=()):
        files = {}
        for name, xml in paths.items():
            files[name] = str(tmp_path / f"{name}.xml")
            pathlib.Path(files[name]).write_text(xml)
        return toc, files

    saved = perf_report.toc_and_tables
    perf_report.toc_and_tables = fake
    try:
        return perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, memory=False)
    finally:
        perf_report.toc_and_tables = saved


def test_start_latency_is_summarized_in_ms(tmp_path):
    """gpu.start_latency_ms has the shape of stats() in ms; a row without the field, one of another process and one of
    work that was never presented are left out; no rows at all give {"count": 0}."""
    rows = [(1, 0, 1_000_000, 7), (2, 4_500_000, 2_000_000, 7), (3, 9_000_000, 3_000_000, 7),
            (4, 13_500_000, None, 7), (5, 18_000_000, "", 7), (6, 22_500_000, 9_000_000, 8),
            (7, 27_000_000, -1, 7), (8, 31_500_000, 2**70, 7)]
    got = _summary_with_latency(tmp_path, rows)["gpu"]["start_latency_ms"]
    assert got == {"count": 3, "mean": 2.0, "p50": 2.0, "p95": 3.0, "max": 3.0}, got
    none = _summary_with_latency(tmp_path, [(1, 0, None, 7)])["gpu"]["start_latency_ms"]
    assert none == {"count": 0}, none
    stalled = [(f, st, 9_999_000_000 if f == 200 else 1_000_000, 7) for f, st, _, _, _ in stalled_spans()]
    got = _summary_with_latency(tmp_path, stalled)
    assert got["gpu"]["unpresented"]["frames"] == [200] and got["gpu"]["start_latency_ms"]["max"] == 1.0, got["gpu"]


def test_noisy_basis_counts_the_other_processes(tmp_path):
    """With noisy_environment true, noisy_basis.other_processes says how many other processes used the GPU, their GPU ms
    and their share of all GPU time, and never a name: the program itself, a row without a process and a zero duration
    are left out, and a flag without other processes gives zeros."""
    def table(columns, body):
        cols = "".join(f"<col><mnemonic>{c}</mnemonic></col>" for c in columns)
        return f"<trace-query-result><node><schema>{cols}</schema>{body}</node></trace-query-result>"

    def row(i, ms, process):
        return (f"<row><start>{i * 10_000_000}</start><duration>{ms * 1_000_000}</duration>"
                f"<channel-name>Vertex</channel-name><frame-number>{i + 1}</frame-number>{process}"
                f"<cmdbuffer-id>c{i}</cmdbuffer-id><encoder-id>e{i}</encoder-id><start-latency>1000</start-latency></row>")

    def proc(pid, name):
        return f'<process fmt="{name}"><pid>{pid}</pid></process>'

    own = [row(i, 4, proc(7, "x (7)")) for i in range(60)]
    others = [row(100, 10, proc(8, "Google Chrome Helper (Aperitif) (80813)")),
              row(101, 10, proc(9, "Google Chrome Helper (80814)")), row(102, 40, proc(10, "WindowServer (160)")),
              row(103, 30, proc(11, "Zed (11)")), row(104, 5, proc(12, "Tiny (12)")), row(105, 50, "<sentinel/>"),
              row(106, 0, proc(13, "Idle (13)"))]
    toc = ET.fromstring('<trace-toc><run><info><target><process type="launched" pid="7" name="x"/></target>'
                        '</info><data><table schema="metal-gpu-intervals"/></data></run></trace-toc>')
    (tmp_path / "x.agx.csv").write_text("device_pct,renderer_pct,tiler_pct\n" + "100,1,1\n" * 3)

    def run(body):
        xml = {"metal-gpu-intervals": table(("start", "duration", "channel-name", "frame-number", "process",
                                             "cmdbuffer-id", "encoder-id", "start-latency"), "".join(body)),
               "gpu-performance-state-intervals": table(("start",), "")}

        def fake(trace, schemas, optional=()):
            files = {}
            for name, text in xml.items():
                files[name] = str(tmp_path / f"{name}.xml")
                pathlib.Path(files[name]).write_text(text)
            return toc, files
        saved = perf_report.toc_and_tables
        perf_report.toc_and_tables = fake
        try:
            return perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, memory=False)
        finally:
            perf_report.toc_and_tables = saved

    total = 60 * 4 + 10 + 10 + 40 + 30 + 5  # the row without a process and the one with no duration are not counted
    got = run(own + others)
    assert got["noisy_environment"] is True, got.get("noisy_environment")
    assert got["noisy_basis"]["other_processes"] == {"count": 5, "gpu_ms": 95.0, "share": round(95 / total, 3)}, got["noisy_basis"]
    assert "Chrome" not in json.dumps(got) and "WindowServer" not in json.dumps(got), "no process name reaches a summary"
    assert run(own)["noisy_basis"]["other_processes"] == {"count": 0, "gpu_ms": 0.0, "share": 0.0}
    assert run(own + [row(2 ** 63, 5, proc(7, "x (7)"))])["gpu"]["start_latency_ms"]["count"] == 60, "a sentinel frame number must not abort the summary"


def summary_files(tmp_path, tag):
    """Fresh exported files for a summary of three presented frames and three memory samples."""
    stalled = [(f, f * 16_000_000, 500_000, f"e{f}", f"c{f}") for f in range(1, 4)]
    cols = ("start", "duration", "channel-name", "frame-number", "process", "cmdbuffer-id", "encoder-id")
    body = [[f"<start>{s}</start>", f"<duration>{d}</duration>", "<channel-name>Vertex</channel-name>",
             f"<frame-number>{f}</frame-number>", '<process fmt="x (7)"><pid>7</pid></process>',
             f"<id>{c}</id>", f"<id>{e}</id>"] for f, s, d, e, c in stalled]
    files = {"metal-gpu-intervals": xml_table(tmp_path, cols, body, f"{tag}a.xml"),
             "gpu-performance-state-intervals": xml_table(tmp_path, ("start",), [], f"{tag}b.xml"),
             perf_report.MEMORY: xml_table(tmp_path, ("start", "current-allocated-size", "process"),
                                          [[f"<start>{t * 1_000_000}</start>", f"<current-allocated-size>{2**20 * (t + 1)}</current-allocated-size>",
                                            '<process fmt="x (7)"><pid>7</pid></process>'] for t in range(3)], f"{tag}c.xml")}
    return files


def test_summarize_writes_the_tables_file_before_the_trace_goes(tmp_path):
    """summarize() stores every table it reads, cleaned, and the shared summary has no path or machine name."""
    files = summary_files(tmp_path, "1")
    toc = ET.fromstring('<trace-toc><run><info><target><process type="launched" pid="7" name="x" '
                        'arguments="/Users/ann/g.exe --x"/></target></info><data><table schema="metal-gpu-intervals"/></data></run></trace-toc>')
    saved = perf_report.toc_and_tables
    perf_report.toc_and_tables = lambda trace, schemas, optional=(): (toc, files)
    try:
        out = tmp_path / "out"
        summary = perf_report.summarize(tmp_path / "x.trace", "x", out, memory=True)
    finally:
        perf_report.toc_and_tables = saved
    db = out / "x.tables.sqlite"
    assert db.is_file() and b"/Users/" not in db.read_bytes() and "/Users/" not in (out / "x.json").read_text()
    assert summary["process"]["arguments"] == "g.exe --x", summary["process"]
    saved = use(out)
    try:
        assert traces.tool_trace_tables("x")["tables"] == ["gpu-performance-state-intervals", "metal-current-allocated-size",
                                                          "metal-gpu-intervals"]
        assert traces.tool_trace_query("x", "metal-gpu-intervals")["total"] == 3
        assert traces.tool_trace_query("x", perf_report.MEMORY, where=[{"column": "start", "op": ">=", "value": 1_000_000}])["total"] == 2
    finally:
        config.OUT = saved
    assert not list(out.glob("*.part")) and not list(tmp_path.glob("*.xml.tmp"))
    # an opt-out writes no file
    again = summary_files(tmp_path, "2")
    perf_report.toc_and_tables = lambda trace, schemas, optional=(): (toc, again)
    try:
        perf_report.summarize(tmp_path / "x.trace", "y", out, memory=True, tables_db=False)
    finally:
        perf_report.toc_and_tables = saved
    assert not (out / "y.tables.sqlite").exists()


def test_tables_file_keeps_the_counter_info_but_not_the_counter_samples(tmp_path):
    """Found on a real 6 s recording with counters: gpu-counter-value had 2 955 137 rows and made 229 MB of a 233 MB file
    (the .trace was 90 MB); the summary already keeps each counter's mean, p95 and max, so the samples are not stored."""
    import sqlite3

    def table(columns, body):
        cols = "".join(f"<col><mnemonic>{c}</mnemonic></col>" for c in columns)
        return f"<trace-query-result><node xpath='x'><schema>{cols}</schema>{body}</node></trace-query-result>\n"

    spans = "".join(f"<row><start-time>{s}</start-time><duration>{d}</duration><gpu-channel-name>Vertex</gpu-channel-name>"
                    f"<gpu-frame-number>{f}</gpu-frame-number><process><pid>7</pid></process><id>{c}</id><id>{e}</id></row>"
                    for f, s, d, e, c in stalled_spans())
    info = ("<trace-query-result><node xpath='x'><schema name=\"gpu-counter-info\"><col><mnemonic>counter-id</mnemonic></col>"
            "<col><mnemonic>name</mnemonic></col><col><mnemonic>type</mnemonic></col></schema>"
            "<row><uint32 id=\"1\" fmt=\"0\">0</uint32><string id=\"2\" fmt=\"ALU Limiter\">ALU Limiter</string>"
            "<string id=\"3\" fmt=\"Percentage\">Percentage</string></row></node></trace-query-result>\n")
    values = ("<?xml version=\"1.0\"?>\n<trace-query-result>\n<node xpath='x'><schema name=\"gpu-counter-value\"></schema>"
              "<row><event-time id=\"1\" fmt=\"00:00.910.037\">910037000</event-time><uint32 id=\"2\" fmt=\"0\">0</uint32>"
              "<fixed-decimal id=\"3\" fmt=\"10,0\">10.0</fixed-decimal><uint64 id=\"4\" fmt=\"7\">7</uint64><uint32 ref=\"2\"/>"
              "<uint32 id=\"5\" fmt=\"1\">1</uint32></row>\n</node></trace-query-result>\n")
    paths = {"metal-gpu-intervals": table(("start", "duration", "channel-name", "frame-number", "process", "cmdbuffer-id",
                                           "encoder-id"), spans),
             "gpu-performance-state-intervals": table(("start",), ""),
             "gpu-counter-info": info, "gpu-counter-value": values}
    toc = ET.fromstring('<trace-toc><run><info><target><process type="launched" pid="7" name="x"/></target>'
                        '</info><data><table schema="metal-gpu-intervals"/></data></run></trace-toc>')

    def fake(trace, schemas, optional=()):
        files = {}
        for name, xml in paths.items():
            files[name] = str(tmp_path / f"{name}.xml")
            pathlib.Path(files[name]).write_text(xml)
        return toc, files

    saved = perf_report.toc_and_tables
    perf_report.toc_and_tables = fake
    try:
        summary = perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, memory=False, counters=True)
    finally:
        perf_report.toc_and_tables = saved
    assert summary["gpu_counters"]["samples"] == 1, summary.get("gpu_counters")
    con = sqlite3.connect(f"file:{tmp_path / 'x.tables.sqlite'}?mode=ro", uri=True)
    stored = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    assert "gpu-counter-info" in stored and "gpu-counter-value" not in stored, stored


def _summarize_spans(tmp_path, spans, channel, run="", states=""):
    """Returns the summary of a trace whose launched process (pid 7) has these spans, all on one GPU channel. `run` is the
    XML of what the trace says of the recording and `states` the rows of the GPU's clock states."""
    def table(columns, body):
        cols = "".join(f"<col><mnemonic>{c}</mnemonic></col>" for c in columns)
        return f"<trace-query-result><node><schema>{cols}</schema>{body}</node></trace-query-result>"

    body = "".join(f'<row><start-time>{s}</start-time><duration>{d}</duration><gpu-channel-name>{channel}</gpu-channel-name>'
                   f'<gpu-frame-number>{f}</gpu-frame-number><process><pid>7</pid></process>'
                   f'<id>{c}</id><id>{e}</id></row>' for f, s, d, e, c in spans)
    xml = {"metal-gpu-intervals": table(("start", "duration", "channel-name", "frame-number", "process",
                                         "cmdbuffer-id", "encoder-id"), body),
           "gpu-performance-state-intervals": table(("start", "duration", "gpu-performance-state"), states)}
    toc = ET.fromstring('<trace-toc><run><info><target><process type="launched" pid="7" name="x"/></target>'
                        f'{run}</info><data><table schema="metal-gpu-intervals"/></data></run></trace-toc>')

    def fake(trace, schemas, optional=()):
        files = {}
        for name, text in xml.items():
            files[name] = str(tmp_path / f"{name}.xml")
            pathlib.Path(files[name]).write_text(text)
        return toc, files

    saved = perf_report.toc_and_tables
    perf_report.toc_and_tables = fake
    try:
        return perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, memory=False)
    finally:
        perf_report.toc_and_tables = saved


def test_what_came_after_the_program_was_asked_to_close_is_left_out(tmp_path):
    """perf_record.sh notes when it asked the program to close: the frames it drew while it closed are in no number and not in
    the tables file, `duration_s` ends there and the program was stopped at the time limit, however it closed. A moment
    after the end of the trace, before its start or that is no number changes nothing."""
    spans = [(i + 1, i * 100_000_000, 4_000_000, f"e{i}", f"c{i}") for i in range(80)]  # 8 s, 10 frames a second
    run = ("<summary><start-date>2026-12-30T12:00:00.000+00:00</start-date><duration>8.0</duration></summary>")
    states = "".join(f"<row><start>{a}000000000</start><duration>{b}000000000</duration><state>{name}</state></row>"
                     for a, b, name in ((0, 4, "Maximum"), (4, 4, "Minimum")))
    start = perf_report.start_date_ms("2026-12-30T12:00:00.000+00:00")
    for noted, frames, seconds in ((None, 80, 8.0), (start + 5000, 50, 5.0), (start + 8000, 80, 8.0), (start - 1, 80, 8.0),
                                   ("soon", 80, 8.0)):
        folder = tmp_path / str(noted)
        folder.mkdir()
        if noted is not None:
            (folder / "x.closing").write_text(f"{noted}\n")
        got = _summarize_spans(folder, spans, "Vertex", run, states)
        assert (got["gpu"]["frames"], got["duration_s"]) == (frames, seconds), (noted, got["gpu"]["frames"], got["duration_s"])
        assert (got["process"]["termination-reason"] == "stopped at the time limit") == (frames == 50), (noted, got["process"])
        # the second state outlasts what is measured: only its first second counts
        assert got["gpu_performance_state_share"]["Maximum"] == (0.8 if frames == 50 else 0.5), (noted, got["gpu_performance_state_share"])
        with sqlite3.connect(folder / "x.tables.sqlite") as stored:
            assert stored.execute('SELECT count(*) FROM "metal-gpu-intervals"').fetchone() == (frames,), noted


def test_workload_profile_never_changes_unpresented(tmp_path):
    """gpu.unpresented is computed as before the profile existed: a render load with two presented frames is still reported
    and is never `headless`; a compute load that stalls is reported too; `headless` needs 0 presented frames and no render
    channel, and is low confidence."""
    one = _summarize_spans(tmp_path, stalled_spans(presented=3), "Fragment")  # 2 frames presented, then the stall
    assert one["gpu"]["unpresented"], one["gpu"]
    assert one["detected"]["workload_profile"]["value"] == "render", one["detected"]
    assert one["detected"]["workload_profile"]["confidence"] == "low", one["detected"]
    render = _summarize_spans(tmp_path, stalled_spans(), "Vertex")
    assert render["detected"]["workload_profile"]["value"] == "render" and render["gpu"]["unpresented"], render["detected"]
    compute = _summarize_spans(tmp_path, stalled_spans(), "Compute")
    assert compute["detected"]["workload_profile"]["value"] == "compute" and compute["gpu"]["unpresented"], compute["gpu"]


def test_profile_and_layer_kind_functions():
    """workload_profile and layer_kind answer a value with its confidence and basis, and say None when they cannot tell."""
    from metal_gpu_trace import metrics
    profile = metrics.workload_profile
    assert profile({}, 10) is None and profile({"Vertex": 0}, 10) is None
    assert profile({"Blit": 5}, 0) == {"value": "headless", "confidence": "low", "basis": {"compute_share": 0.0, "frames": 0}}
    assert profile({"Vertex": 5}, 0)["value"] == "render" and profile({"Vertex": 5}, 0)["confidence"] == "low"
    assert profile({"Vertex": 5}, 2)["confidence"] == "low" and profile({"Blit": 5}, 1)["value"] == "render"
    assert profile({"Vertex": 90, "Compute": 10}, 100)["value"] == "render"
    assert profile({"Vertex": 90, "Compute": 10}, 100)["confidence"] == "high"
    assert profile({"Vertex": 50, "Compute": 50}, 100) == {"value": "compute", "confidence": "medium",
                                                           "basis": {"compute_share": 0.5, "frames": 100}}
    kind = metrics.layer_kind
    assert kind({"layer": {"none": "x"}}) == {"value": "native", "confidence": "high", "basis": ["layer.none"]}
    assert kind({"layer": {"moltenvk": "x"}})["value"] == "moltenvk"
    assert kind({"layer": {"none": "x"}, "graphics_api": {"translation_layer": "dxvk"}})["value"] == "dxvk"
    assert kind({"layer": {"none": "x"}, "graphics_api": {"translation_layer": "vkd3d-proton"}})["value"] == "vkd3d"
    wine = {"wine": "w", "overrides": {"environment": "mscoree=;mshtml=", "registry": {}}, "dlls": {}}
    for names, want in ((["MULLION_DIAG"], "mullion"), (["DXMT_LOG_LEVEL"], "dxmt"), (["D3DM_ENABLE_METALFX"], "d3dmetal"),
                        (["DXVK_HUD"], "dxvk"), (["VKD3D_CONFIG"], "vkd3d"), ([], None)):
        got = kind({"layer": wine, "context": {"env_keys": names}})
        assert got["value"] == want and (got["confidence"] == "low") == (want is None), (names, got)
    assert kind({"layer": {**wine, "overrides": {"environment": "d3d11=n,b", "registry": {}}}})["basis"] == ["override:d3d11"]
    differs = {"layer": {**wine, "dlls": {"d3d11": {"builtin": {"sha256": "a"}, "prefix": {"sha256": "b"}}}}}
    assert kind(differs)["basis"] == ["prefix_dll_differs"]
    assert kind({}) == {"value": None, "confidence": "low", "basis": []} and kind(None)["value"] is None


def test_encoder_kind_switches_and_unlabeled_share():
    """encoder_switches counts the changes of kind (render, compute, blit) between neighbouring encoders of a frame, and
    unlabeled_encoder_share the share of encoder GPU time with no label."""
    from metal_gpu_trace import metrics
    assert [metrics.encoder_kind(c) for c in ("Vertex", "Fragment", "Compute", "Blit", "Tile Shading", "?", "")] == [
        "render", "render", "compute", "blit", "render", None, None]
    kinds = {"e1": "render", "e2": "compute", "e3": "render", "e4": "blit", "e5": "render"}
    # frame 1: render, compute, render, blit = 3 changes; frame 2: render, render (two ids) = 0; e2 arrives out of order
    spans = [(1, 30, 5, "e3", "c"), (1, 10, 5, "e1", "c"), (1, 20, 5, "e2", "c"), (1, 40, 5, "e4", "c"),
             (2, 100, 5, "e1", "c"), (2, 110, 5, "e5", "c"), (2, 111, 5, "e5", "c"), (2, 120, 5, "", "c"), (2, 130, 5, "zz", "c")]
    got = metrics.encoder_switches(spans, kinds)
    assert got["count"] == 2 and got["max"] == 3 and got["mean"] == 1.5, got
    assert metrics.encoder_switches([(1, 0, 5, "x", "c")], kinds) is None and metrics.encoder_switches([], kinds) is None
    # two encoders: "[1] Shadow 3" with 30 ns and an unlabeled one with 10 ns
    only = [(1, 0, 30, "a", "c"), (1, 40, 10, "b", "c")]
    assert metrics.unlabeled_encoder_share(only, {"a": "[1] Shadow 3", "b": ""}) == 0.25
    assert metrics.unlabeled_encoder_share(only, {"a": "Render Command", "b": "[2] Blit Command 4"}) == 1.0
    assert metrics.unlabeled_encoder_share(only, {}) == 1.0 and metrics.unlabeled_encoder_share([], {}) is None


def test_layer_kind_trusts_the_recorded_layer_over_an_inherited_variable():
    """A variable such as DXMT_LOG inherited by a native program does not make it dxmt: layer.none, layer.moltenvk and the
    Windows engine's modules decide first; the variable names only decide when none of them does."""
    from metal_gpu_trace import metrics
    env = {"context": {"env_keys": ["DXMT_LOG"]}}
    assert metrics.layer_kind({"layer": {"none": "x"}, **env}) == {"value": "native", "confidence": "high", "basis": ["layer.none"]}
    assert metrics.layer_kind({"layer": {"moltenvk": "x"}, **env})["value"] == "moltenvk"
    assert metrics.layer_kind({"layer": {"none": "x"}, "graphics_api": {"translation_layer": "dxvk"}, **env})["value"] == "dxvk"
    assert metrics.layer_kind({"layer": {"wine": "w"}, **env})["value"] == "dxmt"


def test_summarize_from_a_real_export_fixture(tmp_path, monkeypatch=None):
    """summarize() over the real Metal System Trace export in tests/data/mac_trace, trimmed to three tables and
    anonymized: no xcrun and no GPU; toc_and_tables is faked because rows() deletes each table it reads."""
    fixture = pathlib.Path(__file__).parent / "data" / "mac_trace"

    def fake(trace, schemas, optional=()):
        copied = {}
        for schema in schemas:
            if (source := fixture / f"{schema}.xml").is_file():
                shutil.copyfile(source, copied.setdefault(schema, tmp_path / source.name))
        return ET.parse(fixture / "toc.xml").getroot(), copied

    if monkeypatch is None:  # tests/run.py hands its tests no fixtures: patched and restored by hand
        saved = perf_report.toc_and_tables
        perf_report.toc_and_tables = fake
    else:
        monkeypatch.setattr(perf_report, "toc_and_tables", fake)
    try:
        summary = perf_report.summarize(tmp_path / "drawstress.trace", "drawstress", tmp_path, tables_db=False)
    finally:
        if monkeypatch is None:
            perf_report.toc_and_tables = saved

    assert summary["process"]["name"] == "drawstress" and summary["process"]["pid"] == "56402"
    assert summary["gpu"]["intervals"] == 150 and summary["gpu"]["frames"] == 50
    assert summary["gpu"]["frame_gpu_ms"]["count"] == 50
    assert set(summary["gpu"]["per_channel_ms"]) == {"Compute", "Fragment", "Vertex"}
    assert set(summary["gpu"]["channel_busy_s"]) == {"Compute", "Fragment", "Vertex"}
    per_channel_total_s = sum(s["count"] * s["mean"] for s in summary["gpu"]["per_channel_ms"].values()) / 1000
    assert sum(summary["gpu"]["channel_busy_s"].values()) >= per_channel_total_s - 0.002
    assert summary["common"]["memory_pressure"]["peak_mib"] == 27.55
    assert summary["schema_version"] == metrics.SCHEMA_VERSION
    shared = json.dumps(summary)
    assert "/Users" not in shared and "admin" not in shared
    uuids = re.findall(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", shared)
    assert all(set(uuid) == {"0", "-"} for uuid in uuids), uuids  # the device's UUID is zeroed


def test_memory_faults_from_a_real_virtual_memory_export(tmp_path):
    """summarize() reads tests/data/mac_trace/virtual-memory.xml (40 real rows of Virtual Memory Trace, with the ref
    and sentinel cells xctrace writes) when PERF_INSTRUMENTS asks for it; a row whose duration is empty is skipped."""
    fixture = pathlib.Path(__file__).parent / "data" / "mac_trace"

    def run(break_first_row):
        def fake(trace, schemas, optional=()):
            copied = {}
            for schema in schemas:
                if (source := fixture / f"{schema}.xml").is_file():
                    dest = copied.setdefault(schema, tmp_path / source.name)
                    tree = ET.parse(source)
                    if schema == "virtual-memory" and break_first_row:
                        row = tree.findall(".//row")[-1]  # the last row: no later row refers to its cells
                        row[list(row).index(row.find("duration"))] = ET.Element("sentinel")  # xctrace's empty cell
                    tree.write(dest, encoding="unicode")
            return ET.parse(fixture / "toc.xml").getroot(), copied

        saved, before = perf_report.toc_and_tables, os.environ.get("PERF_INSTRUMENTS")
        perf_report.toc_and_tables = fake
        os.environ["PERF_INSTRUMENTS"] = "Virtual Memory Trace"
        try:
            return perf_report.summarize(tmp_path / "drawstress.trace", "drawstress", tmp_path, tables_db=False)
        finally:
            perf_report.toc_and_tables = saved
            if before is None:
                os.environ.pop("PERF_INSTRUMENTS")
            else:
                os.environ["PERF_INSTRUMENTS"] = before

    whole, broken = run(False), run(True)
    assert whole["memory_faults"] == {"faults": 40, "memory_wait_ms": 0.0, "by_operation": {
        "Page Cache Hit": {"count": 33, "ms": 0.034}, "Copy On Write": {"count": 6, "ms": 0.018},
        "Zero Fill": {"count": 1, "ms": 0.001}}}, whole["memory_faults"]
    assert "virtual-memory" not in whole.get("missing_tables", [])
    assert all("memory_wait_ms" in w for w in whole["hitches"]["worst"])
    assert broken["memory_faults"]["faults"] == 39 and broken["memory_faults"]["by_operation"]["Page Cache Hit"]["count"] == 32


def test_summarize_processless_rows(tmp_path, monkeypatch=None):
    """summarize() routes process-less metal-gpu-intervals rows into gpu_unattributed."""
    fixture = pathlib.Path(__file__).parent / "data" / "mac_trace"

    def fake(trace, schemas, optional=()):
        copied = {}
        for schema in schemas:
            if (source := fixture / f"{schema}.xml").is_file():
                dest = copied.setdefault(schema, tmp_path / source.name)
                if schema == "metal-gpu-intervals":
                    tree = ET.parse(source)
                    for row in tree.findall(".//row")[:3]:
                        proc = row.find("process")
                        if proc is not None:
                            proc.clear()
                        row[1].text = "10000000"
                        row[-1].set("fmt", "999999")
                        row[-1].text = "999999"
                    tree.write(dest, encoding="unicode")
                else:
                    shutil.copyfile(source, dest)
        return ET.parse(fixture / "toc.xml").getroot(), copied

    if monkeypatch is None:  # tests/run.py hands its tests no fixtures: patched and restored by hand
        saved = perf_report.toc_and_tables
        perf_report.toc_and_tables = fake
    else:
        monkeypatch.setattr(perf_report, "toc_and_tables", fake)
    try:
        summary = perf_report.summarize(tmp_path / "drawstress.trace", "drawstress", tmp_path, tables_db=False)
    finally:
        if monkeypatch is None:
            perf_report.toc_and_tables = saved

    assert summary["gpu_unattributed"]["rows"] == 3
    assert summary["gpu_unattributed"]["longest_submission"]["rows"] == 3, summary["gpu_unattributed"]
    assert summary["gpu_unattributed"]["busy_s"] > 0
    assert summary["gpu"]["intervals"] == 147


def test_unattributed():
    """unattributed() groups pid-less GPU rows by submission and finds the longest one."""
    cases = [
        (
            "many_compute_rows_one_submission",
            [("sub-1", "Compute", i * 1_000_000_000, 1_000_000_000) for i in range(3)],
            lambda got: (
                got is not None
                and got["rows"] == 3
                and got["busy_s"] == 3.0
                and got["by_channel_s"] == {"Compute": 3.0}
                and got["longest_submission"]["rows"] > 1
                and got["longest_submission"]["busy_s"] == 3.0
                and got["longest_submission"]["span_s"] == 3.0
                and got["longest_submission"]["channel"] == "Compute"
            ),
        ),
        (
            "healthy_short_submissions",
            [("sub-a", "Compute", 0, 5_000_000), ("sub-b", "Fragment", 10_000_000, 11_000_000)],
            lambda got: got is not None and got["longest_submission"]["busy_s"] < 0.02,
        ),
        (
            "empty",
            [],
            lambda got: got is None,
        ),
        (
            "none_submission_splits_rows",
            [(None, "Compute", 0, 1_000_000_000), (None, "Compute", 1_000_000_000, 1_000_000_000)],
            lambda got: (
                got is not None
                and got["rows"] == 2
                and got["busy_s"] == 2.0
                and got["longest_submission"]["rows"] == 1
                and got["longest_submission"]["busy_s"] == 1.0
            ),
        ),
    ]
    for name, items, check in cases:
        got = perf_report.unattributed(items)
        assert check(got), f"{name}: {got}"


def test_attribute_hitches_disk_read_and_rates():
    """attribute_hitches attributes a hitch with >= 50 MiB/s disk reads to disk_read with disk_read_mib_s, leaves
    low disk reads as cpu_or_wait, omits disk_read_mib_s when disk is empty, and disk_io.rates skips negative deltas."""
    from metal_gpu_trace import disk_io
    mib = 2**20
    assert disk_io.rates([(0, 0), (1, 100 * mib), (2, 50 * mib), (3, 150 * mib)]) == [
        (1000.0, 100.0), (3000.0, 100.0)
    ]
    starts = [0.0, 10.0, 20.0, 30.0, 100.0, 110.0]  # frame 4 has a 70 ms hitch in [30, 100]
    frames = list(range(len(starts)))
    totals = [4.0] * len(starts)
    high = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], disk=[(500.0, 200.0)])
    assert high["causes"] == {"disk_read": 1} and high["worst"][0]["disk_read_mib_s"] == 200.0, high
    low = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], disk=[(500.0, 1.0)])
    assert low["causes"] == {"cpu_or_wait": 1} and low["worst"][0]["disk_read_mib_s"] == 1.0, low
    none = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [])
    assert none["causes"] == {"cpu_or_wait": 1} and "disk_read_mib_s" not in none["worst"][0], none


def test_disk_samples_reach_hitches_on_the_trace_clock(tmp_path):
    """summarize() hands attribute_hitches the disk rates on the clock of the hitch windows, the trace's own start, not
    the sampler's (3 184 ms earlier in a real run on 2026-12-21): a burst read at 5 s of the trace is the cause of the hitch
    there and never of a healthy pause 3 s later. A file without unix_ms counts from <run>.t0, and with no .t0 either
    it names no hitch, while the run's own stats stay."""
    fixture, mib, early = pathlib.Path(__file__).parent / "data" / "mac_trace", 2**20, 3184
    start_ms = 1796256534545  # the fixture's <start-date>
    toc_text = (fixture / "toc.xml").read_text()
    undated = re.sub(r"<start-date>[^<]*</start-date>", "", toc_text)
    totals = [0 if t < 9 else 1000 * mib for t in range(16)]  # all read between the sampler's seconds 8 and 9
    old = "time_s,read_bytes\n" + "".join(f"{t},{b}\n" for t, b in enumerate(totals))
    new = "time_s,read_bytes,unix_ms\n" + "".join(f"{t},{b},{start_ms - early + t * 1000}\n" for t, b in enumerate(totals))
    starts = [0.0, 10.0, 20.0, 5200.0, 5700.0, 5710.0, 8700.0, 9300.0, 9310.0]  # the burst's window and a later pause
    for name, toc, rows, t0, at_ms in (("new", toc_text, new, start_ms - early, 9000 - early),
                                       ("new, no .t0", toc_text, new, None, 9000 - early),
                                       ("old", toc_text, old, start_ms - early, 9000 - early),
                                       ("old, no .t0", toc_text, old, None, None),
                                       ("old, no start date", undated, old, start_ms - early, 9000)):
        folder = tmp_path / re.sub(r"\W+", "_", name)
        folder.mkdir()
        (folder / "drawstress.disk.csv").write_text(rows)
        if t0 is not None:
            (folder / "drawstress.t0").write_text(f"{t0}\n")

        def fake(trace, schemas, optional=(), toc=toc, folder=folder):
            copied = {}
            for schema in schemas:
                if (source := fixture / f"{schema}.xml").is_file():
                    shutil.copyfile(source, copied.setdefault(schema, folder / source.name))
            return ET.fromstring(toc), copied

        with (mock.patch.object(perf_report, "toc_and_tables", fake),
              mock.patch.object(perf_report_frames, "attribute_hitches", wraps=perf_report_frames.attribute_hitches) as attribute):
            summary = perf_report.summarize(folder / "drawstress.trace", "drawstress", folder, tables_db=False)
        disk = attribute.call_args.kwargs["disk"]
        assert [t for t, rate in disk if rate] == ([] if at_ms is None else [at_ms]), (name, disk)
        assert summary["process_disk_read_mib_s"]["max"] == 1000, (name, summary["process_disk_read_mib_s"])
        if at_ms == 9000 - early:
            found = perf_report_frames.attribute_hitches(list(range(len(starts))), starts, [4.0] * len(starts), [], [], [], disk=disk)
            causes = {round(h["window_ms"][0]): h["cause"] for h in found["worst"] if h["interval_ms"] < 1000}
            assert causes == {5200: "disk_read", 8700: "cpu_or_wait"}, (name, causes)


def test_attribute_hitches_system_pressure_and_reading(tmp_path):
    """attribute_hitches labels each hitch with the worst memory pressure level over (lo - 1000, hi + 1000] without
    changing its cause, None when no sample falls there, and omits the field with no samples; read_pressure keeps the
    rows sysctl answered with a known level, since puts their wall clock on the started_unix_ms clock and pressure_summary shares
    them out."""
    from metal_gpu_trace import perf_report_frames
    starts = [0.0, 10.0, 20.0, 30.0, 100.0, 110.0]  # frame 4 has a 70 ms hitch in [30, 100]
    frames, totals = list(range(len(starts))), [4.0] * len(starts)
    for samples, label in (
        ([(0.0, 1), (1000.0, 4), (2000.0, 2)], "critical"),  # 1000 ms is inside (30 - 1000, 100 + 1000]
        ([(0.0, 1), (1000.0, 2)], "warning"),
        ([(0.0, 1)], "normal"),
        ([(5000.0, 4)], None),  # past hi + 1000
    ):
        found = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], pressure=samples)
        assert found["causes"] == {"cpu_or_wait": 1} and found["worst"][0]["system_pressure"] == label, (samples, found)
    none = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [])
    assert "system_pressure" not in none["worst"][0], none
    csv_path = tmp_path / "run.pressure.csv"
    csv_path.write_text("unix_ms,level\n5000,1\n6000,\n7000,4\n8000,3\nx,1\n9000,1\n")
    samples = perf_report_frames.read_pressure(csv_path)
    assert samples == [(5000, 1), (7000, 4), (9000, 1)], samples
    assert perf_report_frames.since(5000, samples) == [(0, 1), (2000, 4), (4000, 1)]
    assert perf_report_frames.since(None, samples) == []  # no .t0: nothing to match hitches against
    assert perf_report_frames.pressure_summary(samples) == {
        "samples": 3, "share": {"normal": 0.667, "warning": 0.0, "critical": 0.333}, "worst": "critical",
        "source": "sysctl kern.memorystatus_vm_pressure_level"}
    assert perf_report_frames.read_pressure(tmp_path / "missing.pressure.csv") == []
    assert perf_report_frames.pressure_summary([]) == {"samples": 0}


def test_attribute_hitches_memory_wait():
    """attribute_hitches sums the program's memory-wait spans inside each hitch (clipped to it, summed over threads) as
    memory_wait_ms, names memory_wait when they reach MEMORY_WAIT_SHARE of the interval, leaves less as cpu_or_wait,
    and omits the field when no virtual-memory table was read (waits=None)."""
    starts = [0.0, 10.0, 20.0, 30.0, 100.0, 110.0]  # frame 4 has a 70 ms hitch in [30, 100]
    frames, totals = list(range(len(starts))), [4.0] * len(starts)
    for waits, cause, wait_ms in (
        ([(20.0, 40.0), (50.0, 60.0)], "memory_wait", 20.0),  # 10 ms clipped + 10 ms = 20 ms >= 25 % of 70 ms
        ([(40.0, 45.0), (40.0, 45.0)], "cpu_or_wait", 5.0),  # two threads waiting at once count once: 7 % of it
        ([(30.0, 60.0), (35.0, 50.0), (55.0, 70.0)], "memory_wait", 40.0),  # overlapping spans merge into 30..70
        ([], "cpu_or_wait", 0.0),
    ):
        found = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], waits=waits)
        assert found["causes"] == {cause: 1} and found["worst"][0]["memory_wait_ms"] == wait_ms, (waits, found)
    none = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [])
    assert "memory_wait_ms" not in none["worst"][0], none


def test_memory_fault_summary(tmp_path):
    """memory_fault_summary counts the program's virtual-memory faults and their ms per operation, sums memory_wait_ms
    over the decompress and swap operations only, returns those as (start ms, end ms) spans, and skips other processes
    and rows without a start or duration."""
    def cells(start, duration, op, pid=7):
        return [f"<start>{start}</start>", f"<operation>{op}</operation>", f"<duration>{duration}</duration>",
                f'<process fmt="Game ({pid})"><pid>{pid}</pid></process>']
    path = xml_table(tmp_path, ("start", "operation", "duration", "process"), [
        cells(1_000_000, 2_000_000, "Decompress Memory"),
        cells(5_000_000, 1_000_000, "Decompress Memory from Swap"),
        cells(6_000_000, 500_000, "File Backed Page In"),
        cells(7_000_000, 250_000, "Zero Fill"),
        cells(8_000_000, 9_000_000, "Decompress Memory", pid=8),  # another process
        ["<start>9</start>", "<operation>Zero Fill</operation>", "<duration/>", '<process><pid>7</pid></process>'],
        ["<start>9</start>", "<operation/>", "<duration>5</duration>", '<process><pid>7</pid></process>'],  # no operation
    ])
    summary, waits = perf_report_tables.memory_fault_summary(perf_report.rows(path), 7)
    assert summary == {"faults": 4, "memory_wait_ms": 3.0, "by_operation": {
        "Decompress Memory": {"count": 1, "ms": 2.0}, "Decompress Memory from Swap": {"count": 1, "ms": 1.0},
        "File Backed Page In": {"count": 1, "ms": 0.5}, "Zero Fill": {"count": 1, "ms": 0.25}}}, summary
    assert waits == [(1.0, 3.0), (5.0, 6.0)], waits


def test_virtual_memory_table_only_when_asked(tmp_path):
    """summarize() asks for the virtual-memory table only when PERF_INSTRUMENTS names Virtual Memory Trace."""
    asked = []

    def fake(trace, schemas, optional=()):
        asked.append(set(schemas) & set(optional))
        raise RuntimeError("stop")

    saved, saved_env = perf_report.toc_and_tables, os.environ.get("PERF_INSTRUMENTS")
    perf_report.toc_and_tables = fake
    try:
        for value in ("", "Time Profiler;Virtual Memory Trace", "Time Profiler; Virtual Memory Trace "):
            os.environ["PERF_INSTRUMENTS"] = value
            try:
                perf_report.summarize(tmp_path / "x.trace", "x", tmp_path)
            except RuntimeError:
                pass
    finally:
        perf_report.toc_and_tables = saved
        if saved_env is None:
            os.environ.pop("PERF_INSTRUMENTS", None)
        else:
            os.environ["PERF_INSTRUMENTS"] = saved_env
    assert "virtual-memory" not in asked[0] and "virtual-memory" in asked[1], asked
    assert "virtual-memory" in asked[2], asked  # a stray space around the name still asks for it


def test_missing_virtual_memory_table_is_named_when_asked(tmp_path):
    """A run that asked for Virtual Memory Trace but whose trace lacks the table lists virtual-memory in missing_tables
    and has no memory_faults block; a run that did not ask does not list it."""
    rows = [(f, f * 16_000_000, None, 7) for f in range(1, 6)]
    saved = os.environ.get("PERF_INSTRUMENTS")
    try:
        os.environ["PERF_INSTRUMENTS"] = "Virtual Memory Trace"
        asked = _summary_with_latency(tmp_path, rows)
        os.environ["PERF_INSTRUMENTS"] = ""
        plain = _summary_with_latency(tmp_path, rows)
    finally:
        if saved is None:
            os.environ.pop("PERF_INSTRUMENTS", None)
        else:
            os.environ["PERF_INSTRUMENTS"] = saved
    assert "virtual-memory" in asked["missing_tables"] and "memory_faults" not in asked, asked["missing_tables"]
    assert "virtual-memory" not in plain["missing_tables"], plain["missing_tables"]


def test_attribute_hitches_gpu_signals_and_idle_wait():
    """With the GPU spans, each hitch carries gpu_idle_ms (the interval minus the GPU busy time inside it, overlapping
    spans counted once), and the encoders and short-encoder share of the frame that ran during it; with cpu too, a
    hitch with the GPU idle for 40 % of it and CPU under 25 % is idle_wait. Busy CPU, a busy GPU or no cpu samples keep
    cpu_or_wait, and without spans none of these keys appear."""
    starts = [0.0, 10.0, 20.0, 30.0, 100.0, 110.0]  # frame 4 has a 70 ms hitch in [30, 100], run by frame 3
    frames, totals = list(range(len(starts))), [4.0] * len(starts)
    ms = 1_000_000

    def span(frame, start_ms, dur_ms, encoder):
        return (frame, int(start_ms * ms), int(dur_ms * ms), encoder, f"cb{frame}")
    spans = [span(f, starts[f], 4.0, f"e{f}") for f in frames]
    spans += [span(3, 35.0, 0.01, "short1"), span(3, 34.0, 10.0, "long1"), span(3, 36.0, 2.0, "long2")]
    for cpu, cause in (([(50.0, 5.0)], "idle_wait"), ([(50.0, 150.0)], "cpu_or_wait"), ([], "cpu_or_wait")):
        found = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], cpu=cpu, spans=spans)
        worst = found["worst"][0]
        assert found["causes"] == {cause: 1}, (cpu, found)
        # busy in (30, 100]: 30-34 (frame 3's own span) and 34-44 merged with the others: 14 ms, idle 56 ms
        assert worst["gpu_idle_ms"] == 56.0 and worst["gpu_ms"] == 4.0, worst
        assert worst["encoders"] == 4 and worst["short_encoder_share"] == 0.25, worst
    heavy = [span(f, starts[f], 4.0, f"e{f}") for f in frames] + [span(3, 30.0, 60.0, "big")]
    found = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], cpu=[(50.0, 5.0)], spans=heavy)
    assert found["causes"] == {"cpu_or_wait": 1} and found["worst"][0]["gpu_idle_ms"] == 10.0, found  # GPU busy 60 of 70
    # work of a frame never presented (number 99, not in frames) still kept the GPU busy: not idle, not idle_wait
    stalled = [span(f, starts[f], 4.0, f"e{f}") for f in frames] + [span(99, 32.0, 66.0, "stalled")]
    found = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], cpu=[(50.0, 5.0)], spans=stalled)
    assert found["causes"] == {"cpu_or_wait": 1} and found["worst"][0]["gpu_idle_ms"] == 2.0, found
    none = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], cpu=[(50.0, 5.0)])
    assert none["causes"] == {"cpu_or_wait": 1}, none
    assert not {"gpu_idle_ms", "encoders", "short_encoder_share"} & set(none["worst"][0]), none
    empty = perf_report_frames.attribute_hitches(frames, starts, totals, [], [], [], cpu=[(50.0, 5.0)], spans=[])
    assert empty["worst"][0]["gpu_idle_ms"] == 70.0 and empty["worst"][0]["encoders"] == 0, empty
    assert empty["worst"][0]["short_encoder_share"] is None and empty["causes"] == {"idle_wait": 1}, empty


def test_launched_program_names_the_program_the_shell_ran():
    """perf_record.sh launches the program through /bin/sh, which execs it: the summary names the program and its
    shareable arguments, as it did when xctrace launched the program itself; any other process is left as it is."""
    from metal_gpu_trace import metrics
    cases = [
        ("sh", '-c exec "$@" sh /opt/x/drawstress --mtl', ("drawstress", "--mtl")),
        ("sh", '-c exec "$@" 2>&1 sh /opt/x/drawstress', ("drawstress", "")),
        ("sh", '-c exec "$@" sh /opt/w/bin/wine /home/a/game.exe -w 1', ("wine", "game.exe -w 1")),
        ("sh", '-c exec "$@" sh /usr/sbin/taskpolicy -b /opt/x/prog', ("taskpolicy", "-b prog")),
        ("sh", '-c exec "$@" sh /opt/My Game/my game --x', ("my game", "--x")),
        ("sh", '-c exec "$@" 2>"$0" /r/a_1.stderr /opt/w/bin/wine /home/a/game.exe -w 1', ("wine", "game.exe -w 1")),
        ("sh", '-c exec "$@" 2>"$0" /my runs/a_1.stderr /opt/w/bin/wine /home/a/game.exe', ("wine", "game.exe")),
        ("sh", '-c exec "$@" 2>"$0" /r/a_1.log /opt/x/p', ("sh", '-c exec "$@" 2>"$0" a_1.log p')),
        ("drawstress", "--mtl", ("drawstress", "--mtl")),
        ("sh", "-c true", ("sh", "-c true")),
        ("zsh", '-c exec "$@" sh /opt/x/p', ("zsh", '-c exec "$@" sh p')),
        ("game", None, ("game", "")),
    ]
    for name, arguments, want in cases:
        got = metrics.launched_program(name, arguments)
        assert got == want, (name, arguments, got)


def test_started_unix_ms_is_the_traces_own_start(tmp_path):
    """started_unix_ms is the trace's <start-date>, the zero of every trace timestamp hitches use, not <run>.t0, which
    perf_record.sh writes before xctrace starts (1 889 ms to 2 517 ms earlier in four real runs on 2026-12-21):
    matched on .t0, app events and samples landed seconds off their hitch. Without a start date, .t0 is still used."""
    fixture = pathlib.Path(__file__).parent / "data" / "mac_trace"
    start_ms = 1796256534545  # 2026-12-02T19:08:54.545-05:00, the fixture's <start-date>
    toc_text = (fixture / "toc.xml").read_text()
    for name, toc, expected in (("start date", toc_text, start_ms),
                                ("no start date", re.sub(r"<start-date>[^<]*</start-date>", "", toc_text), start_ms - 1979)):
        folder = tmp_path / name.replace(" ", "_")
        folder.mkdir()
        (folder / "drawstress.t0").write_text(f"{start_ms - 1979}\n")

        def fake(trace, schemas, optional=(), toc=toc, folder=folder):
            copied = {}
            for schema in schemas:
                if (source := fixture / f"{schema}.xml").is_file():
                    shutil.copyfile(source, copied.setdefault(schema, folder / source.name))
            return ET.fromstring(toc), copied

        saved = perf_report.toc_and_tables
        perf_report.toc_and_tables = fake
        try:
            summary = perf_report.summarize(folder / "drawstress.trace", "drawstress", folder, tables_db=False)
        finally:
            perf_report.toc_and_tables = saved
        assert summary["started_unix_ms"] == expected, (name, summary.get("started_unix_ms"))


def test_start_date_ms_reads_only_a_date_with_its_offset():
    """start_date_ms reads xctrace's <start-date> with its UTC offset (also `Z`) and gives None for a date without one
    (it would be read in the Mac's time zone, hours off), a malformed or empty one and a missing tag."""
    for text, expected in (("2026-12-02T19:08:54.545-05:00", 1796256534545), ("2026-12-03T00:08:54.545Z", 1796256534545),
                           (" 2026-12-02T19:08:54.545-05:00\n", 1796256534545), ("2026-12-02T19:08:54.545", None),
                           ("yesterday", None), ("", None), ("   ", None), (None, None)):
        assert perf_report.start_date_ms(text) == expected, (text, perf_report.start_date_ms(text))


def test_wine_crash_is_read_from_the_programs_output(tmp_path):
    """summarize() reads what Wine caught from <run>.wine.log (or <run>.validation.log in a validation run), even when
    the program crashed before any GPU work, and writes no wine_crash without such a line."""
    from metal_gpu_trace import crash_reports

    def table(columns):
        cols = "".join(f"<col><mnemonic>{c}</mnemonic></col>" for c in columns)
        return f"<trace-query-result><node><schema>{cols}</schema></node></trace-query-result>"

    toc = ET.fromstring('<trace-toc><run><info><target><process type="launched" pid="7" name="x"/></target>'
                        '</info><data><table schema="metal-gpu-intervals"/></data></run></trace-toc>')

    def fake(trace, schemas, optional=()):
        files = {}
        for name, columns in (("metal-gpu-intervals", ("start", "duration", "process")), ("gpu-performance-state-intervals", ("start",))):
            files[name] = str(tmp_path / f"{name}.xml")
            pathlib.Path(files[name]).write_text(table(columns))
        return toc, files

    crashed = ("before\nwine: Unhandled page fault on write access to 0000000000000010 at address 00000001400014D5 "
               "(thread 0024), starting debugger...\nWineDbg attached to pid 0020\n")
    saved = perf_report.toc_and_tables
    perf_report.toc_and_tables = fake
    try:
        found = {}
        # a program's text with no newline before Wine's message, longer than one piece of the read
        joined = "a" * (crash_reports.MAX_LINE - 50) + crashed.split("\n")[1]
        for log, text in (("wine", crashed), ("validation", crashed), ("wine", joined), ("wine", "before\nafter\n")):
            for old in tmp_path.glob("x.*.log"):
                old.unlink()
            (tmp_path / f"x.{log}.log").write_text(text)
            found[log, text] = perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, memory=False).get("wine_crash")
    finally:
        perf_report.toc_and_tables = saved
    caught = {"source": "wine_log", "count": 1, "reports": [{"exception": "page fault", "access": "write"}]}
    assert found == {("wine", crashed): caught, ("validation", crashed): caught, ("wine", joined): caught,
                     ("wine", "before\nafter\n"): None}, found


def test_a_trace_of_every_process_is_read_for_the_program_that_draws(tmp_path):
    """Among the program's pids the busiest on the GPU is summarized, and the rows of other programs of the Mac stay out of
    its numbers and of the tables file; a program busier than it that is not one of its pids is never picked."""
    import sqlite3

    def table(columns, body):
        cols = "".join(f"<col><mnemonic>{c}</mnemonic></col>" for c in columns)
        return f"<trace-query-result><node><schema>{cols}</schema>{body}</node></trace-query-result>"

    def work(pid, count, ns):
        return "".join(f"<row><start>{i * 10_000_000}</start><duration>{ns}</duration><channel-name>Vertex</channel-name>"
                       f"<frame-number>{i + 1}</frame-number><process><pid>{pid}</pid></process><cmdbuffer-id>c{pid}-{i}</cmdbuffer-id>"
                       f"<encoder-id>e{pid}-{i}</encoder-id></row>" for i in range(count))

    start, helper, game, other = 7, 8, 9, 168
    memory = "".join(f"<row><start>{i}000000</start><current-allocated-size>{size}</current-allocated-size>"
                     f"<process><pid>{pid}</pid></process></row>" for i, (pid, size) in enumerate(((game, 2 << 20), (other, 900 << 20))))
    xml = {"metal-gpu-intervals": table(("start", "duration", "channel-name", "frame-number", "process", "cmdbuffer-id", "encoder-id"),
                                        work(helper, 2, 1000) + work(other, 60, 9_000_000) + work(game, 60, 4_000_000)),
           perf_report.MEMORY: table(("start", "current-allocated-size", "process"), memory),
           "gpu-performance-state-intervals": table(("start",), "")}
    toc = ET.fromstring('<trace-toc><run><info/><data><table schema="metal-gpu-intervals"/></data></run></trace-toc>')

    def fake(trace, schemas, optional=()):
        for name, text in xml.items():
            (tmp_path / f"{name}.xml").write_text(text)
        return toc, {name: str(tmp_path / f"{name}.xml") for name in xml}
    saved = perf_report.toc_and_tables
    perf_report.toc_and_tables = fake
    try:
        s = perf_report.summarize(tmp_path / "x.trace", "x", tmp_path, pids=[start, helper, game], arguments="/games/Game.exe -x")
        assert s["process"] == {"name": "wine", "pid": str(game), "termination-reason": None, "arguments": "Game.exe -x",
                                "recorded": "all_processes"}
        assert s["gpu"]["frames"] == 60 and s["gpu"]["frame_gpu_ms"]["max"] == 4.0 and s["metal_memory_mib"]["peak"] == 2.0
        with sqlite3.connect(tmp_path / "x.tables.sqlite") as db:
            assert db.execute(f'SELECT DISTINCT process__pid FROM "{perf_report.MEMORY}"').fetchall() == [(game,)]
        idle = perf_report.summarize(tmp_path / "x.trace", "y", tmp_path, pids=[start])
        assert idle["gpu"]["intervals"] == 0 and idle["process"]["pid"] == str(start), "no work: nobody else's is taken"
    finally:
        perf_report.toc_and_tables = saved


def test_the_script_reads_the_pids_of_a_wine_recording(tmp_path):
    """perf_record.sh passes --pids=1,2 for a trace of every process: they reach summarize as numbers, and an empty list, a
    program that never started, ends with a message instead of a summary."""
    from metal_gpu_trace import perf_report
    calls, saved = [], (perf_report.summarize, sys.argv)
    perf_report.summarize = lambda trace, label, out, **options: calls.append(options["pids"]) or {}
    try:
        sys.argv = ["perf_report.py", str(tmp_path / "x.trace"), "--pids=12,34"]
        perf_report.main()
        sys.argv[-1] = "--pids="
        try:
            perf_report.main()
            raise AssertionError("a program that never started was summarized")
        except SystemExit as stop:
            assert "never started" in str(stop)
    finally:
        perf_report.summarize, sys.argv = saved
    assert calls == [[12, 34]], calls
