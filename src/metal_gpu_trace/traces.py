"""Reading .trace and .gputrace files, and the Apple GPU family facts."""
import collections
import contextlib
import csv
import json
import os
import re
import sqlite3
import subprocess

from metal_gpu_trace import analysis, analysis_advice, config, gputrace_read, metrics, paths, perf_report, perf_report_tables, tabledb, tables as table_files  # tool_trace_count has a `tables` argument


def tool_perf_export_trace(run):
    """Writes a recording's GPU frames as `<run>.chrome-trace` in the runs directory, for ui.perfetto.dev and
    chrome://tracing: one slice per GPU frame. Use it to look at frame timing on a timeline; for numbers use perf_compare
    or perf_diagnose, and for the raw Instruments rows trace_query. It writes one file and records nothing; a run with no
    per-frame file is an error (record it again). Returns the file name and the number of frames."""
    run = analysis.resolve_run(run)
    paths.run_path(run)
    source = table_files.find(config.OUT, f"{run}.frames")
    if source is None:
        raise paths.ToolError(f"{run} has no per-frame file; record it again")
    events = []
    try:
        with table_files.open_text(source) as f:
            for row in csv.DictReader(f):
                events.append({"name": "GPU frame", "ph": "X", "pid": 1, "tid": 1, "ts": float(row["start_ms"]) * 1000,
                               "dur": float(row["gpu_ms_total"]) * 1000,
                               "args": {"frame": int(row["frame"]), **{k[7:]: float(v) for k, v in row.items()
                                                                      if k.startswith("gpu_ms_") and k != "gpu_ms_total"}}})
    except (*table_files.UNREADABLE, KeyError, TypeError, ValueError):
        raise paths.ToolError(f"{source.name} cannot be read; record it again") from None
    target = config.OUT / f"{run}.chrome-trace"
    paths.write_file(target, json.dumps({"traceEvents": events, "displayTimeUnit": "ms"}))
    return {"file": target.name, "frames": len(events)}


def source_of(trace, filtering=False):
    """Returns (the .trace path, the tables file path or None) to read for `trace`: the .trace when it is there, else
    the tables file the recording left. A run with neither gets the .trace path, whose export says so (`missing`). With
    `filtering` (where, columns, order_by, group_by, aggregates) only the tables file can answer."""
    path = paths.trace_path(trace)
    db = tabledb.path_for(path)
    if filtering and not os.path.lexists(db):
        raise paths.ToolError(f"where, columns, order_by, descending, group_by and aggregates read the tables file, and "
                              f"{db.name} is not there (a recording made before it existed, or one with --no-tables): "
                              "leave them out, or record the run again")
    if filtering or (not path.exists() and os.path.lexists(db)):
        return path, db
    return path, None


def missing(path):
    """Returns the error for a run that has neither a .trace nor a tables file."""
    return paths.ToolError(f"no recording at {path.name} and no {tabledb.path_for(path).name}: the .trace is deleted once "
                           "its summary is written unless KEEP_TRACE=1, and the tables file is written at every recording "
                           "(not with --no-tables); record the run again")


@contextlib.contextmanager
def tables_file(db):
    """Opens the tables file `db` read-only; its errors (a link, a damaged file) are ToolErrors that never name a path."""
    try:
        conn = tabledb.connect(db)
    except ValueError as error:
        raise paths.ToolError(str(error)) from None
    try:
        yield conn
    except sqlite3.Error:
        raise paths.ToolError(f"{db.name} cannot be read; record the run again") from None
    finally:
        conn.close()


PASS_OWNER = re.compile(r"\s*(\([^()]*\(\d+\)\)\s*)?0x[0-9a-fA-F]+\s*$")  # "   (Game (42)) 0x27a1" after a pass's own name


NUMBERED_BUFFER = re.compile(r"Command Buffer \d+")  # the names Instruments gives what the program did not name
NUMBERED_ENCODER = re.compile(r"(\w+ )+Command \d+")
STEADY_BUFFER = 0.1  # of the frames: a command buffer seen in fewer is not followed from one frame to the next
KINDS_MAX = 200  # kinds of command buffer that others are compared with, so a run where every frame differs stays quick


def buffer_kinds(frames_of):
    """Returns {contents: contents it counts as} from {contents: the frames that have it}. A command buffer that gains or
    loses passes at its end is still the same one: it counts as the most common contents that begin as it does, share more
    than half of the passes and are not in the same frames, since two in one frame are two buffers."""
    kinds, kind_of = {}, {}
    for shape, frames in sorted(frames_of.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        for kind, taken in kinds.items():
            short, long = sorted((shape, kind), key=len)
            if (long[:len(short)] == short and 2 * (len(short) - 1) > len(long) - 1  # the first item is the buffer's name
                    and len(taken & frames) <= 0.1 * len(frames)):
                kind_of[shape] = kind
                taken |= frames
                break
        else:
            kind_of[shape] = shape
            if len(kinds) < KINDS_MAX:
                kinds[shape] = set(frames)
    return kind_of


def pass_places(encoders, left_out):
    """Returns {encoder id: (place, passes in its command buffer)} for the encoders Instruments names by number. The number
    of a command buffer moves when another one appears before it, so a place is the kind of buffer (`buffer_kinds`), which
    of that kind in the frame it is, and the encoder's position in it. A kind in fewer than STEADY_BUFFER of the frames is
    left out."""
    buffers, seen = {}, set()
    for frame, buffer, buffer_label, encoder, label in encoders:
        if all(type(v) is int for v in (frame, buffer, encoder)) and frame not in left_out and encoder not in seen:
            seen.add(encoder)
            buffers.setdefault((frame, buffer), []).append((encoder, label or "", buffer_label or ""))
    shapes, frames_of = {}, collections.defaultdict(set)
    for (frame, buffer), held in buffers.items():
        shape = (NUMBERED_BUFFER.sub("Command Buffer", held[0][2]), *(label for _, label, _ in held))
        shapes[frame, buffer] = shape
        frames_of[shape].add(frame)
    kind_of, kind_frames = buffer_kinds(frames_of), collections.defaultdict(set)
    for shape, frames in frames_of.items():
        kind_frames[kind_of[shape]] |= frames
    total, before, places = len({frame for frame, _ in buffers}), collections.Counter(), {}
    for (frame, buffer), held in buffers.items():  # in the order the program made them
        kind = kind_of[shapes[frame, buffer]]
        nth = before[frame, kind]
        before[frame, kind] += 1
        if len(kind_frames[kind]) < STEADY_BUFFER * total:
            continue
        for position, (encoder, label, buffer_label) in enumerate(held):
            if NUMBERED_BUFFER.fullmatch(buffer_label) or NUMBERED_ENCODER.fullmatch(label):
                places[encoder] = (kind, nth, position), len(kind) - 1
    return places


def tool_perf_passes(run, top=10):
    """Returns the `top` (1-100, default 10) passes of a saved macOS recording with the most GPU time, one per pass and
    channel (vertex, fragment, compute): GPU ms per frame, share of the program's GPU time and in how many frames each
    runs. A pass the program did not name is followed by its place in its command buffer (`pass_places`). `unowned` is
    there when much of the GPU time has no program to its name. Reads the run's tables file; needs no capture and changes
    nothing."""
    if type(top) is not int or not 1 <= top <= 100:
        raise paths.ToolError("top is a whole number from 1 to 100")
    run = analysis.resolve_run(run)
    summary = paths.read_object(paths.run_path(run), f"{run}.json")
    process, gpu = (summary.get(k) if isinstance(summary.get(k), dict) else {} for k in ("process", "gpu"))
    pid = str(process.get("pid"))
    db = tabledb.path_for(paths.trace_path(run))
    if not os.path.lexists(db):
        raise paths.ToolError(f"{db.name} is not there: passes come from the tables file, which a macOS recording leaves "
                              "(not a Windows one, one made with --no-tables or one older than that file); record it again")
    if not (pid.isascii() and pid.isdigit()):
        raise paths.ToolError(f"{run} does not say which process it recorded; record it again")
    stalled = gpu.get("unpresented") if isinstance(gpu.get("unpresented"), dict) else {}
    left_out = {f for f in stalled.get("frames") or () if type(f) is int} if isinstance(stalled.get("frames"), list) else set()
    found, names, frames = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter), set()
    with tables_file(db) as conn:
        try:
            places = pass_places(tabledb.encoders(conn, int(pid)), left_out)
            for frame, label, channel, ns, encoder in tabledb.gpu_work(conn, int(pid)):
                if type(frame) is int and type(ns) is int and frame not in left_out:
                    frames.add(frame)
                    name = PASS_OWNER.sub("", label or "") or "?"
                    place = places.get(encoder, (name, None))
                    names[place][name] += 1
                    found[place, channel or "?"][frame] += ns
        except (ValueError, OverflowError) as error:
            raise paths.ToolError(f"{run}: {error}") from None
    total = sum(sum(per.values()) for per in found.values())
    if not total:
        raise paths.ToolError(f"{run} has no GPU work of its program in {db.name}")
    called = {place: min(seen, key=lambda name: (-seen[name], name)) for place, seen in names.items()}  # its usual name
    ranked = sorted(found.items(), key=lambda kv: (-sum(kv[1].values()), called[kv[0][0]], kv[0][1]))
    listed = [{"pass": called[place], **({"buffer_passes": place[1]} if place[1] else {}), "channel": channel,
               "ms_per_frame": round(sum(per.values()) / len(frames) / 1e6, 3),
               "share_pct": round(100 * sum(per.values()) / total, 1), "p95_ms": metrics.stats([ns / 1e6 for ns in per.values()])["p95"],
               "frames_pct": round(100 * len(per) / len(frames), 1)} for (place, channel), per in ranked[:top]]
    unowned = None if analysis_advice.stuck_submission(summary) else analysis_advice.unowned_work(summary)
    return {"run": run, "frames": len(frames), "gpu_ms_per_frame": round(total / len(frames) / 1e6, 3), "passes_total": len(ranked),
            "listed_share_pct": round(100 * sum(sum(per.values()) for _, per in ranked[:top]) / total, 1), "passes": listed,
            **({"unowned": {**unowned, "note": analysis_advice.unowned_advice(unowned)}} if unowned else {}),
            "how_to_read": ("ms_per_frame is over every frame, p95_ms over the frames that run the pass. Vertex and fragment work "
                            "overlap, so the sum can exceed the frame's time. `Command Buffer 6:Render Command 3` is a position, "
                            "for a pass the program did not name. With buffer_passes (how many passes its command buffer usually "
                            "holds) it was followed by its place in that kind of command buffer, under its most usual number; "
                            "the number can differ in another recording, so match passes by buffer_passes and the last number. "
                            "Without buffer_passes, such a name can mix different passes, or be what is left of a listed one in "
                            "frames whose command buffers were unusual. Command buffers that hold the same are told apart by the "
                            "order they were made in, which can vary in a program that builds them on several threads. "
                            "To see what a pass draws, capture a frame (perf_record action=capture) and read it with "
                            "capture_read action=passes")}


def tool_trace_tables(trace):
    """Lists the data tables of one recording, read-only: from its .trace when KEEP_TRACE=1 kept it, else from its
    tables file. Use it first to learn table names; then trace_count says how many rows each holds and trace_query reads
    them."""
    path, db = source_of(trace)
    if db is not None:
        with tables_file(db) as conn:
            return {"tables": tabledb.tables(conn)}
    try:
        toc = perf_report.toc_of(path)
    except FileNotFoundError:
        raise missing(path) from None
    return {"tables": sorted({t.attrib["schema"] for t in toc.iter("table") if "schema" in t.attrib})}


TIME_COLUMNS = ("start", "time")  # the GPU tables name their time column `start`, time-profile names it `time`; both in ns


def check_window(window_ms):
    """Returns `window_ms` as a whole number of milliseconds from 1 to 3600000 (10.0 counts as 10), or None when it is
    None."""
    if window_ms is None:
        return None
    if isinstance(window_ms, float) and window_ms.is_integer():
        window_ms = int(window_ms)
    if isinstance(window_ms, bool) or not isinstance(window_ms, int) or not 1 <= window_ms <= 3_600_000:
        raise paths.ToolError("window_ms is a whole number of milliseconds from 1 to 3600000")
    return window_ms


def windows_of(rows, window_ms):
    """Groups `rows` ({column: element}) by `window_ms` of their time column: returns (windows, skipped), the windows
    as {"start_ms", "count"} plus "duration_ms" when the table has a duration column, and `skipped` the rows whose time
    is not a number of ns from 0 (or whose time column is missing: the first row decides which column the table has).
    Only windows that hold a row are listed."""
    found, skipped, key, has_duration = {}, 0, None, False
    for number, row in enumerate(rows):
        if number == 0:
            key = next((k for k in TIME_COLUMNS if k in row), None)
            has_duration = "duration" in row
            if key is None:
                raise paths.ToolError("window_ms needs a table with a time column (start or time); trace_tables lists "
                                      "the tables and trace_query without window_ms shows the columns")
        try:
            ns = int(row[key].text)
            if ns < 0:
                raise ValueError
        except (KeyError, AttributeError, TypeError, ValueError):
            skipped += 1
            continue
        index = ns // (window_ms * 1_000_000)
        window = found.setdefault(index, {"start_ms": index * window_ms, "count": 0, "duration_ns": 0})
        window["count"] += 1
        if has_duration:
            try:
                window["duration_ns"] += int(row["duration"].text)
            except (KeyError, AttributeError, TypeError, ValueError):
                pass
    out = []
    for index in sorted(found):
        window = found[index]
        ns = window.pop("duration_ns")
        if has_duration:
            window["duration_ms"] = round(ns / 1_000_000, 3)
        out.append(window)
    return out, skipped


def tool_trace_query(trace, schema, offset=0, limit=50, pid=None, window_ms=None, where=None, columns=None,
                     order_by=None, descending=None, group_by=None, aggregates=None):
    """Returns one page of rows of one table of a recording as {column: value}, optionally one process's. With window_ms the
    page holds time windows instead ({start_ms, count}, plus duration_ms when the table has a duration column). Rows come
    from the .trace when kept, else from the tables file; where, columns, order_by with descending, and group_by with
    aggregates filter and summarize the tables file (never SQL) and need it."""
    window = check_window(window_ms)
    if not schema.replace("-", "").isalnum():
        raise paths.ToolError("schema holds only letters, digits and '-'; trace_query (action=tables) lists them")
    declarative = {"where": where, "columns": columns, "order_by": order_by, "descending": descending,
                   "group_by": group_by, "aggregates": aggregates}
    filtering = any(v is not None for v in declarative.values())
    if window is not None and any(declarative[k] is not None for k in ("columns", "order_by", "descending", "group_by", "aggregates")):
        raise paths.ToolError("window_ms combines only with where and pid")
    path, db = source_of(trace, filtering)
    if db is not None:
        return query_tables_file(db, schema, window, pid, offset, limit, declarative)
    xpath = f'/trace-toc/run[@number="1"]/data/table[@schema="{schema}"]'
    try:
        exported = perf_report.rows(perf_report.export(path, xpath=xpath))
    except FileNotFoundError:
        raise missing(path) from None
    selected = (row for row in exported
                if pid is None or "process" not in row or perf_report_tables.pid_of(row["process"]) == int(pid))
    try:
        if window is not None:
            windows, skipped = windows_of(selected, window)
            got = {**paths.page(windows, offset, limit), "window_ms": window}
            if skipped:
                got["skipped_rows"] = skipped
            return got
        return paths.page([{k: (v.attrib.get("fmt") or v.text) if v is not None else None for k, v in row.items()}
                           for row in selected], offset, limit)
    finally:
        exported.close()  # deletes the exported file now, also when windows_of raised


def query_tables_file(db, schema, window, pid, offset, limit, declarative):
    """trace_query over the tables file `db`: the same rows and windows as the export gives, plus the declarative filters."""
    with tables_file(db) as conn:
        if schema not in tabledb.tables(conn):
            raise paths.ToolError(f"{schema} is not in {db.name}; trace_query (action=tables) lists the tables it holds")
        try:
            if window is not None:
                windows, skipped = windows_of(tabledb.time_rows(conn, schema, (*TIME_COLUMNS, "duration"), pid, declarative["where"]), window)
                got = {**paths.page(windows, offset, limit), "window_ms": window}
                if skipped:
                    got["skipped_rows"] = skipped
                return got
            return tabledb.select(conn, schema, declarative["where"], declarative["columns"], declarative["order_by"],
                                  declarative["descending"], declarative["group_by"], declarative["aggregates"], pid, offset, limit)
        except (ValueError, OverflowError) as error:  # OverflowError: a number beyond SQLite's 64 bits
            raise paths.ToolError(str(error)) from None


# the tables of a kept .trace that say most about a translation layer, counted by trace_count when none are named
COUNTED_TABLES = ["metal-gpu-intervals", "metal-application-encoders-list", "metal-command-buffer-completed",
                  "graphics-compiler-spill-events", "graphics-compiler-activity-intervals",
                  "metal-shader-profiler-shader-list", "metal-resource-allocations", "metal-gpu-counter-intervals",
                  "gpu-shader-profiler-sample", "time-profile"]


def tool_trace_count(trace, tables=None):
    """Counts the rows of tables of a recording, in all and per process: a table with 0 rows needs another instrument or
    Xcode, not a bigger page. Reads the .trace when kept, else the tables file."""
    tables = tables or COUNTED_TABLES
    for schema in tables:
        if not isinstance(schema, str) or not schema.replace("-", "").isalnum():
            raise paths.ToolError("a table name holds only letters, digits and '-'; trace_query (action=tables) lists them")
    path, db = source_of(trace)
    out = {}
    if db is not None:
        with tables_file(db) as conn:
            known = set(tabledb.tables(conn))
            for schema in tables:
                if schema not in known:
                    out[schema] = {"rows": None, "note": "not in this trace's tables file"}
                    continue
                total, per = tabledb.process_counts(conn, schema)
                out[schema] = {"rows": total, "by_process": per}
        return {"trace": trace, "tables": out}
    known = set(tool_trace_tables(trace)["tables"])
    for schema in tables:
        if schema not in known:
            out[schema] = {"rows": None, "note": "not in this trace"}
            continue
        xpath = f'/trace-toc/run[@number="1"]/data/table[@schema="{schema}"]'
        total, per = 0, {}
        try:
            for row in perf_report.rows(perf_report.export(paths.trace_path(trace), xpath=xpath)):
                total += 1
                if "process" in row and row["process"] is not None:
                    name = row["process"].attrib.get("fmt") or str(perf_report_tables.pid_of(row["process"]))
                    per[name] = per.get(name, 0) + 1
        except (RuntimeError, subprocess.TimeoutExpired) as error:  # one table's export failing leaves the others
            out[schema] = {"rows": None, "note": str(error)}
            continue
        out[schema] = {"rows": total, "by_process": dict(sorted(per.items(), key=lambda kv: -kv[1])[:10])}
    return {"trace": trace, "tables": out}


def tool_capture_summary(capture):
    """Reads a Metal .gputrace capture without Xcode: command buffers, encoders, draws, debug groups, and the 100
    most frequent call ids out of calls_total."""
    summary = gputrace_read.summarize(paths.run_file(capture))
    summary["calls_total"] = len(summary["calls"])
    summary["calls"] = summary["calls"][:100]
    return summary


def tool_capture_diff(a, b):
    """Compares two Metal .gputrace captures without Xcode, read-only: totals per Metal call (a, b, delta) and the 100
    debug groups that changed most. Use it to see what a change did inside one frame; for one capture use
    capture_summary, for recordings of many frames perf_compare."""
    result = gputrace_read.diff(paths.run_file(a), paths.run_file(b))
    result["groups_total"] = len(result["groups"])
    result["groups"] = result["groups"][:100]
    if "group_paths" in result:  # only the kept groups, 20 paths each
        kept = {g["name"] for g in result["groups"]}
        result["group_paths"] = {n: p[:20] for n, p in result["group_paths"].items() if n in kept}
    return result


def tool_capture_records(capture, offset=0, limit=100):
    """Returns one page of the raw records of a .gputrace command stream, read-only, with their Metal call names when
    known (offset, size, id, signature, name, strings). Use it after capture_summary, to find where a call sits in the
    stream; page with offset and limit."""
    out = [{"offset": off, "size": size, "id": call, "signature": signature,
            "name": gputrace_read.CALLS.get(call, (None,))[0], "strings": strings[:3]}
           for off, size, call, signature, strings in gputrace_read.records(gputrace_read.stream_of(paths.run_file(capture))[1])]
    return paths.page(out, offset, limit)


def family_of(name):
    """Returns the Metal family key for a family ("apple7") or chip name ("M1 Pro", "A15"), or None."""
    wanted = name.strip().lower().replace(" ", "")
    for key, family in config.FAMILIES["families"].items():
        chips = [c.lower().replace(" ", "").removesuffix("series") for c in family["mac_chips"] + family["other_chips"]]
        base = wanted.removesuffix("ultra").removesuffix("max").removesuffix("pro")
        if wanted == key.lower() or wanted in chips or base in chips:
            return key
    return None


def tool_gpu_family(name):
    """Apple's published facts for one GPU family ("Apple7") or chip ("M1 Pro"): its chips, what it adds, its limits, the
    limits shared by all families, footnotes and source URLs."""
    key = family_of(name)
    if key is None:
        raise paths.ToolError(f"unknown family or chip {name!r}; try one of {', '.join(config.FAMILIES['families'])} or a chip "
                        "such as M1 Pro, M2, M3 Max, A17 Pro")
    return {"family": key, **config.FAMILIES["families"][key], "same_on_all": config.FAMILIES["same_on_all"],
            "footnotes": config.FAMILIES["footnotes"], "guards": config.FAMILIES["guards"], "sources": config.FAMILIES["sources"]}
