"""Summarizes an Instruments "Metal System Trace" recording of one launched program: GPU time per frame and memory.

Usage: python3 -I src/metal_gpu_trace/perf_report.py <recording.trace> [--label NAME] [--out DIR] [--no-memory] [--no-tables]
Writes <out>/<label>.json (summary), <label>.frames.csv.gz (one row per GPU frame), <label>.metal_memory.csv.gz (Metal
memory over time) and <label>.tables.sqlite (the tables it read, for trace_query once the .trace is gone). A <recording>.rss.csv beside the trace adds the process's resident memory.
"""
import argparse
import array
import collections
import concurrent.futures
import csv
import datetime
import html
import json
import os
import pathlib
import re
import statistics
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

if __package__ in (None, ""):  # run by path (perf_record.sh does): make the package importable
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from metal_gpu_trace import config, disk_io, graphics_stack, metrics, paths, perf_report_frames, perf_report_host, tabledb, window_state, tables as table_files  # noqa: E402  (summarize has a local named tables)
from metal_gpu_trace import perf_report_tables as trace_tables  # noqa: E402


# the tables a summary reads, one xpath each (a multi-table xpath keeps the first table's columns only)
MEMORY = "metal-current-allocated-size"
TABLES = ("metal-gpu-intervals", MEMORY, "gpu-performance-state-intervals")
# read only when the trace has it: without it encoders go without labels
OPTIONAL = ("metal-application-encoders-list", "graphics-compiler-activity-intervals", "device-thermal-state-intervals",
            "ProcessCPUUsage", "metal-resource-allocations", "metal-command-buffer-error",
            "graphics-compiler-spill-events")
# read only when PERF_INSTRUMENTS names Virtual Memory Trace (perf_record memory_faults): each export of a table the
# trace lacks is one more xctrace call on every run; never listed in missing_tables
VM_INSTRUMENT, VM_TABLES = "Virtual Memory Trace", ("virtual-memory",)
# each xctrace export keeps a temporary store of gigabytes on a big trace: two at a time bound the disk it needs
EXPORT_WORKERS = 2
# Metal GPU Counters (PERF_INSTRUMENTS): about 450 000 samples and 64 MB of XML per recorded second, so its export may take minutes
COUNTER_TABLES = ("gpu-counter-info", "gpu-counter-value")
EXPORT_TIMEOUTS = {"gpu-counter-value": 3600}
COUNTER_TIME = re.compile(r'<event-time (id|ref)="(\d+)"[^>]*?(?:/>|>([^<]*)</)')
COUNTER_BIN_NS = 10_000_000  # the Limiter counters are kept as means per 10 ms
COUNTER_CELL = re.compile(r'<(uint32|fixed-decimal) (id|ref)="(\d+)"[^>]*?(?:/>|>([^<]*)</)')


def _temp_xml():
    """Creates the temporary XML under config.OUT/.tmp, or in the system temp folder when OUT cannot be written (a
    read-only checkout or a mounted volume), so reading an existing recording never fails on permissions."""
    tmp_dir = config.OUT / ".tmp"
    try:
        tmp_dir.mkdir(parents=True, exist_ok=True)
        return tempfile.NamedTemporaryFile(suffix=".xml", dir=tmp_dir, delete=False)
    except OSError:
        return tempfile.NamedTemporaryFile(suffix=".xml", delete=False)


def export(trace, xpath=None, toc=False, timeout=600):
    """Returns the path of a temporary XML file holding the trace's table of contents or the table that `xpath`
    selects; `rows` and `toc_of` delete it once read."""
    if not pathlib.Path(trace).is_dir():
        raise FileNotFoundError(f"no recording at {pathlib.Path(trace).name}: perf_record.sh deletes the .trace once "
                                "its summary is written, unless KEEP_TRACE=1")
    out = _temp_xml()
    out.close()
    cmd = ["xcrun", "xctrace", "export", "--input", str(trace), "--output", out.name]
    cmd += ["--toc"] if toc else ["--xpath", xpath]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:  # its own text carries the command line, with local paths
        pathlib.Path(out.name).unlink(missing_ok=True)
        raise RuntimeError(f"xctrace export of {pathlib.Path(trace).name} did not end in {timeout} s") from None
    if proc.returncode and complete_xml(out.name):
        return out.name  # xctrace 27.1 writes some tables whole and then dies with SIGTRAP (exit 133, or -5 here)
    if proc.returncode:
        pathlib.Path(out.name).unlink(missing_ok=True)  # xctrace deletes its output itself when the trace is malformed
        reason = (proc.stderr.strip().splitlines() or ["no message"])[-1]
        raise RuntimeError(f"xctrace export of {pathlib.Path(trace).name} failed (exit {proc.returncode}): {reason}")
    return out.name


def complete_xml(path):
    """Returns whether the file ends with the export's closing tag, at a row boundary or right after the schema of an
    empty table, so a crash after writing the rows loses nothing."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 64))
            tail = f.read().rstrip()
        return tail.endswith((b"</trace-query-result>", b"</trace-toc>", b"</row>", b"</schema>"))
    except OSError:
        return False


def toc_of(trace):
    """Returns the root element of the trace's table of contents."""
    path = export(trace, toc=True)
    try:
        return ET.parse(path).getroot()
    except ET.ParseError as error:
        raise RuntimeError(f"the table of contents exported by xctrace is cut or damaged ({error})") from None
    finally:
        os.unlink(path)


def table_xpath(schema):
    """Returns the xpath that selects one table of the first run."""
    return f'/trace-toc/run[@number="1"]/data/table[@schema="{schema}"]'


def toc_and_tables(trace, schemas, optional=()):
    """Returns the table of contents' root element and one exported file per schema, with at most EXPORT_WORKERS
    xctrace calls in flight: they overlap a little, and each keeps a temporary store of gigabytes on a big trace.
    A schema in `optional` that the table of contents lacks is left out of the files (xctrace fails on a table that is
    not there). The caller owns the table files; nothing is left behind if a call fails."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=EXPORT_WORKERS) as pool:
        toc_future = pool.submit(toc_of, trace)
        futures = {schema: pool.submit(export, trace, table_xpath(schema), False, EXPORT_TIMEOUTS.get(schema, 600))
                   for schema in schemas}
        concurrent.futures.wait([*futures.values(), toc_future])

    def discard():
        for future in futures.values():
            if future.done() and future.exception() is None and os.path.exists(future.result()):
                os.unlink(future.result())

    try:
        toc = toc_future.result()
        present = {t.attrib.get("schema") for t in toc.iter("table")}
        tables = {}
        for schema, future in futures.items():
            if schema in present or schema not in optional:
                tables[schema] = future.result()
            elif future.exception() is None:
                os.unlink(future.result())  # exported even without its table: keep nothing
        return toc, tables
    except Exception:
        discard()
        raise


REF_CHUNK = 1 << 20  # bytes read at a time by referenced_ids; a test shrinks it
REF_TAIL = 64  # bytes kept between chunks so a ref="..." cut by a boundary is found; far more than an id is long
REF_ATTRIBUTE = re.compile(rb'\bref="([^"]*)"')


def referenced_ids(path):
    """Returns every value that a ref="..." in the file names, found by reading it in chunks. A false positive (the text
    ref="x" inside a cell) only keeps one more id."""
    found, tail = set(), b""
    with open(path, "rb") as f:
        while chunk := f.read(REF_CHUNK):
            data = tail + chunk
            found.update(html.unescape(m.decode("utf-8", "replace")) for m in REF_ATTRIBUTE.findall(data))
            tail = data[-REF_TAIL:]
    return found


def rows(path, sink=None, keep=False, until=None):
    """Yields each row of an exported table as {column mnemonic: element}, with xctrace's id/ref values resolved,
    and deletes the file when done or closed early (not with `keep`). Memory follows the values that rows share, not the
    rows: each row is freed after its turn (its elements are valid until the next one) and only the cells that a later ref
    names are kept, found by a first pass over the file. A `sink` (tabledb.TableSink) gets the columns and each row as
    it goes by, so the table is stored without a second read. With `until`, in ns, the rows that start then or later are left
    out of both."""
    ids, columns, node, announced = {}, [], None, False
    try:
        referenced = referenced_ids(path)
        for event, el in ET.iterparse(path, events=("start", "end")):
            if event == "start":
                if node is None and el.tag == "node":
                    node = el  # the parent of the rows
                continue
            if "id" in el.attrib and el.attrib["id"] in referenced:
                ids[el.attrib["id"]] = el
            if el.tag == "col":
                columns.append(el.findtext("mnemonic"))
            elif el.tag == "row":
                values = [ids.get(c.attrib["ref"], c) if "ref" in c.attrib else c for c in el]
                row = dict(zip(columns, values))
                if sink is not None:
                    if not announced:
                        sink.columns(columns)
                        announced = True
                    if not _after(row, until):
                        sink.add(row)
                if not _after(row, until):
                    yield row
                el.clear()  # the row only: a cell in ids stays whole, because later rows refer to it
                if node is not None:  # xctrace always wraps the rows in a <node>
                    del node[:]
    except ET.ParseError as error:
        if not complete_xml(path):  # a file cut at a row boundary by xctrace's crash has every row already
            raise RuntimeError(f"a table exported by xctrace is cut or damaged ({error})") from None
    finally:
        if sink is not None and not announced:
            sink.columns(columns)  # a table of no rows still has its columns
        if not keep:
            os.unlink(path)


def _after(row, until):
    """Whether a table's row starts at `until` (ns on the trace's clock, or None) or later."""
    if until is None:
        return False
    cell = next((row[name] for name in ("start", "timestamp", "time") if row.get(name) is not None), None)
    start = trace_tables.number(cell)
    return start is not None and start >= until


def missing_tables(toc):
    """Returns the optional tables a trace's table of contents lacks; raises ValueError when it lacks the GPU
    intervals every summary needs, as when an Xcode version renames them."""
    schemas = {t.attrib.get("schema") for t in toc.iter("table")}
    if "metal-gpu-intervals" not in schemas:
        raise ValueError("the trace has no metal-gpu-intervals table; this Xcode may name it differently: "
                         "trace_query (action=tables) lists the tables it has")
    return sorted(({"metal-current-allocated-size", "gpu-performance-state-intervals"} | set(OPTIONAL)) - schemas)


def counter_stats(info_path, value_path, info_sink=None, until=None):
    """Returns the GPU counters of a recording as {"samples", "counters": [{name, type, unit, mean, p95, max}], "top_limiter"},
    read from the exported gpu-counter-info and gpu-counter-value files, which it deletes. The value table is read line
    by line: it holds millions of rows whose repeated cells are `ref`s to an earlier `id`, so the tree is never built.
    `top_limiter` is the counter named ... Limiter with the highest mean: the unit the GPU waited on most. Samples taken at
    `until` (ns) or later are left out."""
    info = {}
    for row in rows(info_path, sink=info_sink):
        cid = trace_tables.number(row.get("counter-id"))
        if cid is not None:
            info[cid] = (trace_tables.text(row.get("name")), trace_tables.text(row.get("type")))
    ints, decimals, per, total = {}, array.array("f"), collections.defaultdict(lambda: array.array("f")), 0
    limiters, times, bins = {cid for cid, (name, _) in info.items() if name.endswith("Limiter")}, {}, {}
    try:
        with open(value_path, encoding="utf-8") as f:
            for line in f:
                start = line.find("<row>")  # the first row shares a line with the schema
                if start < 0:
                    continue
                cells = COUNTER_CELL.findall(line, start)
                if len(cells) < 2:
                    continue
                for tag, kind, number_, raw in cells:
                    if kind == "id":
                        if tag == "uint32":
                            if len(raw) < 4:  # a counter id is small; the sample and ring buffer indexes are distinct per row
                                ints[number_] = int(raw)
                        else:
                            index = int(number_)
                            if index >= len(decimals):
                                decimals.extend(array.array("f", [0.0]) * (index + 1 - len(decimals)))
                            decimals[index] = float(raw)
                counter, value = cells[0], cells[1]
                cid = ints.get(counter[2]) if counter[1] == "ref" else int(counter[3])
                number_ = int(value[2])
                stamp = COUNTER_TIME.search(line, start)
                if stamp and stamp[1] == "id" and (stamp[3] or "").strip().isdigit():
                    times[stamp[2]] = int(stamp[3])
                when = times.get(stamp[2]) if stamp else None
                if until is not None and when is not None and when >= until:
                    continue
                per[cid].append(float(value[3]) if value[1] == "id" else decimals[number_])
                total += 1
                if when is not None and cid in limiters:
                    slot = bins.setdefault(when // COUNTER_BIN_NS, {}).setdefault(cid, [0.0, 0])
                    slot[0] += per[cid][-1]
                    slot[1] += 1
    finally:
        os.unlink(value_path)
    counters = []
    for cid, values in sorted(per.items()):
        name, kind = info.get(cid, (f"counter {cid}", ""))
        ordered = sorted(values)
        unit = "%" if kind == "Percentage" else "GB/s" if "Bandwidth" in name else ""
        counters.append({"name": name, "type": kind, "unit": unit, "mean": round(sum(ordered) / len(ordered), 3),
                         "p95": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 3), "max": round(ordered[-1], 3)})
    limiters = [c for c in counters if c["name"].endswith("Limiter")]
    top = max(limiters, key=lambda c: c["mean"]) if limiters else None
    series = {"bin_ms": COUNTER_BIN_NS // 1_000_000,
              "bins": {b: {info[cid][0]: slot for cid, slot in by_counter.items()} for b, by_counter in bins.items()}}
    return {"samples": total, "counters": counters, "top_limiter": {"name": top["name"], "mean": top["mean"]} if top else None,
            "_series": series}


def agx_summary(path):
    """Summarizes a recording's `.agx.csv`, one row per second of the GPU driver's counters, which cover the whole GPU
    and not only the recorded program: utilization of the device, renderer and tiler as stats, `split_scenes` (growth of
    SplitSceneCount), `recoveries` (growth of recoveryCount) with `gpu_recovered` true when the GPU recovered during the
    run, and the driver's in-use memory in MiB. A column that is absent or empty gives None. Returns None when the file
    cannot be read and {"samples": 0} when it has no rows."""
    try:
        with open(path, newline="") as f:
            rows = list(csv.DictReader(f))
    except OSError:
        return None
    if not rows:
        return {"samples": 0}

    def column(name):
        values = []
        for row in rows:
            try:
                values.append(float(row[name]))
            except (KeyError, ValueError, TypeError):
                pass
        return values

    def growth(name):
        values = column(name)
        return int(values[-1] - values[0]) if values else None
    recoveries = growth("recovery_count")
    times = column("time_s")
    span = times[-1] - times[0] if len(times) > 1 else 0

    def per_minute(count):
        return round(count / span * 60, 3) if count is not None and span > 0 else None
    splits = growth("split_scenes")
    return {"samples": len(rows),
            **{key: (metrics.stats(column(name)) if column(name) else None)
               for key, name in (("device_pct", "device_pct"), ("renderer_pct", "renderer_pct"),
                                 ("tiler_pct", "tiler_pct"), ("in_use_mib", "in_use_mib"))},
            "split_scenes": splits, "split_scenes_per_min": per_minute(splits),
            "recoveries": recoveries, "recoveries_per_min": per_minute(recoveries),
            "gpu_recovered": None if recoveries is None else recoveries > 0}


def unattributed(items):
    """Groups pid-less GPU interval rows by submission and summarizes total busy time and longest submission."""
    by_channel = collections.Counter()
    submissions = {}
    total_ns = 0
    rows = 0
    for idx, (submission, channel, start_ns, duration_ns) in enumerate(items):
        if duration_ns is None or duration_ns <= 0:
            continue
        rows += 1
        total_ns += duration_ns
        by_channel[channel] += duration_ns
        # rows with no submission id cannot be linked together, so each stands on its own
        key = submission if submission else (None, idx)
        sub = submissions.get(key)
        if sub is None:
            sub = {"ns": 0, "rows": 0, "channels": collections.Counter(), "start": None, "end": None}
            submissions[key] = sub
        sub["ns"] += duration_ns
        sub["rows"] += 1
        sub["channels"][channel] += duration_ns
        if start_ns is not None:
            end_ns = start_ns + duration_ns
            sub["start"] = start_ns if sub["start"] is None else min(sub["start"], start_ns)
            sub["end"] = end_ns if sub["end"] is None else max(sub["end"], end_ns)
    if not rows:
        return None
    best = max(submissions.values(), key=lambda s: s["ns"])
    span_ns = (best["end"] - best["start"]) if best["start"] is not None and best["end"] is not None else 0
    return {
        "rows": rows,
        "busy_s": round(total_ns / 1e9, 3),
        "by_channel_s": {c: round(ns / 1e9, 3) for c, ns in sorted(by_channel.items())},
        "longest_submission": {
            "busy_s": round(best["ns"] / 1e9, 3),
            "span_s": round(span_ns / 1e9, 3),
            "rows": best["rows"],
            "channel": max(best["channels"], key=best["channels"].get),
        },
    }


def start_date_ms(text):
    """The Unix ms of a trace's <start-date> ("2026-12-02T19:08:54.545-05:00"), or None when it is missing or not a
    date with its UTC offset."""
    if not isinstance(text, str):
        return None
    try:
        when = datetime.datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    return round(when.timestamp() * 1000) if when.tzinfo is not None else None


# tables that hold the target's rows only, unless every process was recorded
TARGET_TABLES = ("metal-application-encoders-list", MEMORY, "ProcessCPUUsage", "metal-resource-allocations")


class _RowsOf:
    """A table sink that keeps the rows of process `pid`: other programs of the Mac stay out of the tables file."""

    def __init__(self, sink, pid):
        self.sink, self.pid, self.columns = sink, pid, sink.columns

    def add(self, row):
        if trace_tables.pid_of(row.get("process")) == self.pid:
            self.sink.add(row)


def busiest(path, pids):
    """Returns which of `pids` did the most GPU work in an exported metal-gpu-intervals table, which is kept: a Wine
    program's group also holds start.exe and helpers of the same name. With no work by any, the first one."""
    work = collections.Counter()
    for row in rows(path, keep=True):
        if (pid := trace_tables.pid_of(row.get("process"))) in pids:
            work[pid] += trace_tables.number(row.get("duration")) or 0
    return work.most_common(1)[0][0] if work else pids[0]


def add_samples(summary, trace, launched):
    """Adds what sampler.py wrote beside `trace` (which may not exist: a quick recording has none) to the summary, and
    returns the disk rates, memory pressure levels and window states on the trace's clock, for its hitches. `launched` is
    the recording's .t0."""
    # the process's memory, sampled by sampler.py beside the trace; recordings up to 0.43.12 have no footprint
    rss_csv = trace.with_suffix(".rss.csv")
    if rss_csv.exists():
        with open(rss_csv) as f:
            rows = csv.DictReader(f)
            samples, columns = list(rows), rows.fieldnames or ()
        for key, column in (("process_rss_mib", "rss_kib"), ("process_footprint_mib", "footprint_kib")):
            if key == "process_rss_mib" or column in columns:
                sizes = [int(r[column]) / 1024 for r in samples if (r[column] or "").isdigit()]
                summary[key] = metrics.stats(sizes) if sizes else {"count": 0}
    disk_rates = []
    disk_csv = trace.with_suffix(".disk.csv")
    if disk_csv.is_file():
        disk_rows = disk_io.read_samples(disk_csv)
        per_second = disk_io.rates([(t, total) for t, _, total in disk_rows])
        summary["process_disk_read_mib_s"] = metrics.stats([rate for _, rate in per_second]) if per_second else {"count": 0}
        disk_rates = disk_io.rates(disk_io.on_trace_clock(disk_rows, summary.get("started_unix_ms"), launched))
    # the pressure and window samplers stamp the wall clock too; hitches are matched to them from started_unix_ms, as app_events are
    pressure_csv, window_csv = trace.with_suffix(".pressure.csv"), trace.with_suffix(".window.csv")
    pressure, window = perf_report_frames.read_pressure(pressure_csv), window_state.read_samples(window_csv)
    if pressure_csv.is_file():
        summary["system_memory_pressure"] = perf_report_frames.pressure_summary(pressure)
    if window_csv.is_file():
        summary["window_visibility"] = window_state.summary(window)
    if found := graphics_stack.read(trace.with_suffix(""), (summary.get("process") or {}).get("pid")):
        summary["graphics_api"] = found
    t0 = summary.get("started_unix_ms")
    pressure, window = perf_report_frames.since(t0, pressure), perf_report_frames.since(t0, window)
    activity = agx_summary(trace.with_suffix(".agx.csv"))
    if activity:
        summary["gpu_activity"] = activity
    return disk_rates, pressure, window


def launched_process(toc, tables, pids, arguments):
    """Returns (attributes, pid, name, arguments) of the program summarized: the one the trace launched or attached to, or, with
    `pids`, the one of them with the most GPU work."""
    if pids:
        pid = busiest(tables["metal-gpu-intervals"], pids)
        launched = {"pid": str(pid), "recorded": "all_processes"}
        name, arguments = "wine", metrics.public_arguments(arguments)
    else:
        process = next((p for p in toc.iter("process") if p.attrib.get("type") in ("launched", "attached")), None)
        if process is None:
            raise ValueError("the trace has no launched or attached process; record it with xctrace --launch or --attach")
        launched, pid = process.attrib, int(process.attrib["pid"])
        name, arguments = metrics.launched_program(launched.get("name"), launched.get("arguments"))
    return launched, pid, name, arguments


def run_facts(toc, label, trace, process):
    """Returns the first keys of a summary: what was recorded, on which kind of Mac, and the tables the trace lacks."""
    return {
        "schema_version": metrics.SCHEMA_VERSION,
        "label": label,
        "trace": trace,
        "process": process,
        # the machine's name and UUID stay out: these summaries are meant to be shared
        "device": {
            k: v
            for k, v in (toc.find(".//device").attrib.items() if toc.find(".//device") is not None else [])
            if k in ("platform", "model", "memory-size", "os-version")
        },
        "template": toc.findtext(".//template-name"),
        "duration_s": float(toc.findtext(".//summary/duration") or 0),
        "machine": perf_report_host.machine_info({k: v for k, v in (toc.find(".//device").attrib.items()
                                                 if toc.find(".//device") is not None else [])}),
        # their numbers come out empty
        "missing_tables": missing_tables(toc),
    }


def closing_s(trace, toc, duration):
    """Returns the second of the trace at which perf_record.sh asked the program to close (its .closing file), or None: what
    comes after is the program closing, not what was to be measured. One past the end of the trace says nothing."""
    path, start = trace.with_suffix(".closing"), start_date_ms(toc.findtext(".//summary/start-date"))
    if start is None or not path.is_file():
        return None
    asked = path.read_text(encoding="utf-8", errors="replace").strip()
    second = (int(asked) - start) / 1000 if asked.isascii() and asked.isdigit() else 0
    return second if 0 < second < duration else None


def launched_ms(trace):
    """Returns when perf_record.sh started xctrace (the trace's .t0 file), in Unix ms, or None."""
    t0_path, launched = trace.with_suffix(".t0"), None
    if t0_path.is_file():
        t0_text = t0_path.read_text(encoding="utf-8", errors="replace").strip()
        if t0_text.isascii() and t0_text.isdigit():
            launched = int(t0_text)
    return launched


def summarize(trace, label=None, out=None, memory=True, counters=None, tables_db=True, pids=None, arguments=""):
    """Summarizes `trace`, writes the JSON and CSV files into `out` (default: beside it) and returns the summary.
    With `memory` false the Metal memory table, the slowest to read, is skipped: no metal_memory_mib and no CSV.
    With `counters` true, or None when PERF_INSTRUMENTS names Metal GPU Counters, the counter tables are read too
    (`gpu_counters`): minutes more on a long recording. With `tables_db` (the default) every table it reads is also stored,
    cleaned of home folders, in `<label>.tables.sqlite` (tabledb) before the exports are deleted. `pids`, for a trace of
    every process, are the program's own: the one with the most GPU work is summarized, with `arguments` as its command line."""
    if counters is None:
        counters = "Metal GPU Counters" in os.environ.get("PERF_INSTRUMENTS", "").split(";")
    trace = pathlib.Path(trace)
    label = label or trace.stem
    out = pathlib.Path(out) if out else trace.parent
    out.mkdir(parents=True, exist_ok=True)

    schemas = [t for t in TABLES if memory or t != MEMORY]
    extra = COUNTER_TABLES if counters else ()
    vm_asked = VM_INSTRUMENT in [i.strip() for i in os.environ.get("PERF_INSTRUMENTS", "").split(";")]
    if vm_asked:
        extra += VM_TABLES
    toc, tables = toc_and_tables(trace, tuple(schemas) + OPTIONAL + extra, optional=OPTIONAL + extra)
    writer = tabledb.Writer(out / f"{label}{tabledb.SUFFIX}") if tables_db else None
    stored, until = None, None

    def read(schema):
        sink = writer.table(schema) if writer is not None else None
        if not pids or schema not in TARGET_TABLES:
            return rows(tables[schema], sink=sink, until=until)
        return (row for row in rows(tables[schema], sink=sink and _RowsOf(sink, pid), until=until) if trace_tables.pid_of(row.get("process")) == pid)

    try:
        launched, pid, name, arguments = launched_process(toc, tables, pids, arguments)
        summary = run_facts(toc, label, trace.name, {"name": name} | {k: launched.get(k) for k in ("pid", "termination-reason")}
                            | {"arguments": arguments} | ({"recorded": launched["recorded"]} if pids else {}))
        if (asked := closing_s(trace, toc, summary["duration_s"])) is not None:
            until, summary["duration_s"] = int(asked * 1e9), asked
            summary["process"]["termination-reason"] = "stopped at the time limit"  # how it closed is not the recording's

        # GPU work of the launched process, per frame and per channel (vertex, fragment, compute)
        work = trace_tables.gpu_work(read("metal-gpu-intervals"), pid)
        frames, first_start, spans = work.frames, work.first_start, work.spans

        # work the program never presented is not a frame: it is left out and reported in gpu.unpresented
        channel_busy_s = {
            c: round(sum(f.get(c, 0.0) for f in frames.values()) / 1e3, 3)
            for c in sorted({c for f in frames.values() for c in f})
        }
        stalled = perf_report_frames.unpresented(spans)
        left = set(stalled["frames"]) if stalled else set()
        profile = metrics.workload_profile({c: sum(f.get(c, 0.0) for f in frames.values())
                                            for c in {c for f in frames.values() for c in f}}, len(set(frames) - left))
        kept = perf_report_frames.presented(spans, stalled)
        if stalled:
            work.intervals -= len(spans) - len(kept["spans"])
            for frame in stalled["frames"]:
                del frames[frame], first_start[frame]

        ordered = sorted(frames)
        channels = sorted({c for f in frames.values() for c in f})
        totals = [sum(frames[f].values()) for f in ordered]
        starts = [first_start[f] / 1e6 for f in ordered]
        gaps = kept["gaps"]
        left_out = set(stalled["frames"]) if stalled else set()
        summary["gpu"] = {
            "intervals": work.intervals,
            "frames": len(ordered),
            "frame_gpu_ms": metrics.stats(totals),
            "per_channel_ms": {c: metrics.stats([frames[f].get(c, 0.0) for f in ordered]) for c in channels},
            "channel_busy_s": channel_busy_s,
            "frame_interval_ms": metrics.stats(gaps),
            # how long the GPU takes to start work once it is sent; the whole run, as frames.csv does not keep it
            "start_latency_ms": metrics.stats([ns / 1e6 for f, ns in zip(*work.latencies)
                                       if f not in left_out]),
            "fps_estimate": round(1000 / statistics.median(gaps), 1) if gaps else None,
        }
        if stalled:
            summary["gpu"]["unpresented"] = stalled
        if (unattributed_summary := unattributed(work.unattributed_rows)) is not None:
            summary["gpu_unattributed"] = unattributed_summary
        if profile:
            summary["detected"] = {"workload_profile": profile}

        # how the work splits into encoders, and when the GPU waits for it
        labels, program_buffers = {}, None  # the table is read once: its file is deleted as it is read
        if "metal-application-encoders-list" in tables:
            program_buffers = set()
            for row in read("metal-application-encoders-list"):
                labels[trace_tables.text(row.get("encoder-id"))] = trace_tables.text(row.get("encoder-label-indexed"))
                if trace_tables.pid_of(row.get("process")) == pid:
                    program_buffers.add(trace_tables.text(row.get("cmdbuffer-id")))
            program_buffers -= {None, ""}
        summary["encoders"] = metrics.encoder_stats(kept["spans"], labels)
        if switches := metrics.encoder_switches(kept["spans"], work.kinds):
            summary["encoder_switches_per_frame"] = switches  # macOS only: Metal says what each encoder is
        if "metal-application-encoders-list" in tables and (share := metrics.unlabeled_encoder_share(kept["spans"], labels)) is not None:
            summary["unlabeled_encoder_share"] = share
        summary["gpu_idle"] = kept["idle"]

        # Metal memory the launched process holds over time
        allocated = []
        if memory:
            summary["metal_memory_mib"], allocated = trace_tables.memory_block(read(MEMORY), pid)
            table_files.write(out, f"{label}.metal_memory", ["time_ms", "metal_allocated_bytes"],
                              ((round(t, 3), size) for t, size in allocated))

        # the trace's own start is the zero of its timestamps; .t0 is stamped before xctrace starts (about 2 s earlier)
        trace_start = start_date_ms(toc.findtext(".//summary/start-date"))
        launched = launched_ms(trace)
        if trace_start is not None or launched is not None:
            summary["started_unix_ms"] = trace_start if trace_start is not None else launched
        disk_rates, pressure, window = add_samples(summary, trace, launched)
        activity = summary.get("gpu_activity")
        noisy = perf_report_host.noisy_environment(activity, summary.get("gpu_idle"))
        if noisy:
            summary["noisy_environment"] = noisy["flag"]
            if noisy["flag"]:
                summary["noisy_basis"] = {k: noisy[k] for k in ("gpu_device_pct_mean", "process_busy_pct", "external_pct")}
                summary["noisy_basis"]["other_processes"] = perf_report_host.other_processes(work.by_process, work.own_ns)

        # the GPU's clock states over the recording, as a share of time
        summary["gpu_performance_state_share"] = trace_tables.clock_state_share(read("gpu-performance-state-intervals"), until)

        # the graphics compiler's activity for the process and the device's thermal state, in ms
        compiler, thermal = [], []
        if "graphics-compiler-activity-intervals" in tables:
            compiler = trace_tables.compiler_intervals(read("graphics-compiler-activity-intervals"), pid)
            frame_starts = sorted(first_start.values())
            summary["graphics_compiler"] = trace_tables.compiler_summary(
                compiler, frame_starts[9] / 1e6 if len(frame_starts) > 9 else None)
        if "device-thermal-state-intervals" in tables:
            summary["thermal_state_share"], thermal = trace_tables.thermal_states(read("device-thermal-state-intervals"), until)
        cpu = []
        if "ProcessCPUUsage" in tables:
            cpu = trace_tables.cpu_samples(read("ProcessCPUUsage"), pid)
            if cpu:
                summary["cpu"] = metrics.stats([pct for _, pct in cpu])
        if "metal-resource-allocations" in tables:
            allocations = trace_tables.resource_summary(read("metal-resource-allocations"), pid, len(frames))
            if allocations["events"]:
                summary["resource_allocations"] = allocations
        waits = None
        if vm_asked and "virtual-memory" not in tables:  # asked for, and Instruments left it out: say so
            summary["missing_tables"] = sorted(summary["missing_tables"] + ["virtual-memory"])
        if "virtual-memory" in tables:
            # read, not stored in the tables file: about 1 000 rows a second, each with the program's stack and addresses
            summary["memory_faults"], waits = trace_tables.memory_fault_summary(rows(tables["virtual-memory"], until=until), pid)
        if "graphics-compiler-spill-events" in tables:
            summary["shader_spills"] = trace_tables.spill_summary(read("graphics-compiler-spill-events"), pid)
        if "metal-command-buffer-error" in tables:
            summary.update(trace_tables.buffer_error_block(list(read("metal-command-buffer-error")), program_buffers))
        summary.update(trace_tables.log_findings(out, label))
        counter_series = None
        if all(schema in tables for schema in COUNTER_TABLES):
            # the tables file keeps gpu-counter-info only: the samples are millions of rows (229 MB of a 233 MB file for 6 s,
            # the .trace was 90 MB) and the summary already holds each counter's mean, p95 and max
            found = counter_stats(tables[COUNTER_TABLES[0]], tables[COUNTER_TABLES[1]],
                                  writer.table(COUNTER_TABLES[0]) if writer is not None else None, until)
            counter_series = found.pop("_series")
            if found["samples"]:
                summary["gpu_counters"] = found
        pacing = perf_report_frames.frame_pacing(gaps, totals)
        if "thermal_state_share" in summary and "throttling_analysis" in pacing:
            pacing["throttling_analysis"]["thermal_throttling_detected"] = bool(thermal)
        summary["gpu"].update(pacing)
        summary["hitches"] = perf_report_frames.attribute_hitches(ordered, starts, totals, sorted(compiler), sorted(thermal), allocated, cpu=sorted(cpu), disk=disk_rates, pressure=pressure, window=window, waits=waits,
                                           spans=spans)
        if (paused := perf_report_frames.last_pause([(start + duration) / 1e6 for _, start, duration, *_ in spans], sorted(cpu), window, sorted(compiler),
                                 allocated, disk_rates, waits)):
            summary["last_pause"] = paused
        if counter_series and counter_series["bins"]:
            perf_report_frames.attach_limiters(summary["hitches"]["worst"], counter_series)
        if writer is not None:
            stored = writer.commit()
            if not stored:
                print(f"{label}{tabledb.SUFFIX} was not written ({writer.failed}); the summary is complete", file=sys.stderr)
    finally:
        if writer is not None and stored is None:
            writer.abort()
        # rows() deletes each table's file once read; one left unread by a failure is removed here
        for path in tables.values():
            if os.path.exists(path):
                os.unlink(path)

    table_files.write(
        out, f"{label}.frames", ["frame", "start_ms"] + [f"gpu_ms_{c.lower()}" for c in channels] + ["gpu_ms_total"],
        ([frame, round(start, 3)] + [round(frames[frame].get(c, 0.0), 4) for c in channels] + [round(total, 4)]
         for frame, start, total in zip(ordered, starts, totals)))
    summary["common"] = metrics.common_block(summary)
    paths.write_file(out / f"{label}.json", json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("trace", type=pathlib.Path)
    parser.add_argument("--label", help="name of the output files; defaults to the trace's name")
    parser.add_argument("--out", type=pathlib.Path, help="output directory; defaults to the trace's directory")
    parser.add_argument("--no-memory", action="store_true", help="skip the Metal memory table, the slowest to read")
    parser.add_argument("--no-tables", action="store_true", help="do not store the tables in <label>.tables.sqlite")
    parser.add_argument("--counters", action="store_true", help="read the GPU counter tables of a trace recorded with PERF_INSTRUMENTS='Metal GPU Counters'")
    parser.add_argument("--pids", type=lambda text: [int(pid) for pid in text.split(",") if pid],
                        help="the program's pids, comma-separated, in a trace of every process")
    parser.add_argument("--arguments", default="", help="with --pids, the program's command line")
    args = parser.parse_args()
    if args.pids == []:
        sys.exit("the program never started, so the recording holds none of its work")
    try:
        summary = summarize(args.trace, args.label, args.out, memory=not args.no_memory, counters=True if args.counters else None,
                            tables_db=not args.no_tables, pids=args.pids, arguments=args.arguments)
    except (paths.ToolError, ValueError, FileNotFoundError, RuntimeError) as error:
        sys.exit(str(error))
    print(json.dumps({k: summary.get(k) for k in ("gpu", "metal_memory_mib", "process_rss_mib", "process_footprint_mib")}, indent=2))


if __name__ == "__main__":
    main()
