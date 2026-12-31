"""What the exported tables of a Metal System Trace, and the logs beside it, say about one program: each function reads one
of them. Part of perf_report, which exports the tables and puts the answers together."""
import array
import collections
import re
import statistics
import types

from metal_gpu_trace import crash_reports, metrics, perf_report_frames


# the Virtual Memory Trace operations that mean a thread waited for memory macOS had compressed or swapped out; File
# Backed Page In is the program reading its own files (disk_read covers it) and stays in the per-operation counts only
MEMORY_WAIT_OPS = ("Decompress Memory", "Decompress Memory from Swap", "Anonymous Memory Page In")


def text(el):
    """Returns an exported cell's formatted value, or "" for a missing cell."""
    return (el.attrib.get("fmt") or el.text or "").strip() if el is not None else ""


def number(el):
    return int(el.text) if el is not None and el.text and el.text.strip().lstrip("-").isdigit() else None


def pid_of(process):
    """Returns the pid of a <process> value, whose <pid> child may itself be a reference."""
    if process is None:
        return None
    pid = process.find("pid")
    return int(pid.attrib.get("fmt") or pid.text) if pid is not None and (pid.text or pid.attrib.get("fmt")) else None


VALIDATION_MESSAGE = re.compile(r"^(?:Invalid Metal usage:|-\[MTL.*?\]:\d+: failed assertion)\s*(.*)$")
PATH_TEXT = re.compile(r"/(?:[\w.@+-]+/)+[\w.@+-]*")
VALIDATION_KINDS = 20


def validation_summary(lines):
    """Counts Metal validation messages in a program's output by kind (the message without its offset and function, paths
    replaced by <path>) and returns {"messages", "by_kind" (at most VALIDATION_KINDS, the rest under "other"), "examples" (the
    first full line of up to five kinds)}, or None when there are none. `lines` is read once. The shader validation layer prints
    "Invalid Metal usage: <kind> at offset N, executing compute function: "name"" and the API layer a "-[MTL...]:N: failed
    assertion" line."""
    kinds, examples = collections.Counter(), {}
    for line in lines:
        found = VALIDATION_MESSAGE.match(line.strip())
        if found:
            text = PATH_TEXT.sub("<path>", line.strip())
            kind = re.sub(r" at offset \d+.*$", "", PATH_TEXT.sub("<path>", found[1])).strip()
            kinds[kind] += 1
            if len(examples) < 5:
                examples.setdefault(kind, text)
    if not kinds:
        return None
    top = kinds.most_common(VALIDATION_KINDS)
    by_kind = dict(top)
    if len(kinds) > len(top):
        by_kind["other"] = sum(kinds.values()) - sum(n for _, n in top)
    return {"messages": sum(kinds.values()), "by_kind": by_kind, "examples": list(examples.values())}


# the memory modes a resource allocation's label can name
RESOURCE_MODES = ("Shared", "Private", "Managed", "Memoryless")


def resource_summary(table_rows, pid, frames):
    """Summarizes the Metal resource allocation events of process `pid` from the rows of `metal-resource-allocations`:
    `events` and `mib` allocated (a running total, not memory in use: a drawable's texture each frame counts), `per_frame`, `by_type` (buffer, texture...), `after_3s` (events after the first 3 s of
    the trace, the start-up) and `per_second` counts from second 0. `live` is what was allocated and not freed by the
    end (a lower bound: what was allocated before the recording does not show), by `by_mode` (Shared, Private...,
    "unknown" when the label has none) and `by_type`; `freed` what was allocated here and freed, and
    `freed_before_recording` the deallocations whose allocation is not in the recording. Pairs by resource-id; an empty
    id is ignored and a repeated one replaces the earlier. Other processes are left out; {"events": 0} when there are
    no allocations."""
    events, total, after, after_bytes, by_type, per_second = 0, 0, 0, 0, {}, collections.Counter()
    live, freed, freed_bytes, early = {}, 0, 0, 0  # resource-id -> (mode, type, size)
    for row in table_rows:
        when, size = number(row.get("timestamp")), number(row.get("resource-size")) or 0
        if pid_of(row.get("process")) != pid or when is None:
            continue
        event, rid, kind_name = text(row.get("event-type")), text(row.get("resource-id")), text(row.get("resource-type")) or "other"
        if event == "Deallocation" and rid:
            gone = live.pop(rid, None)
            if gone:
                freed, freed_bytes = freed + 1, freed_bytes + gone[2]
            else:
                early += 1
        if event != "Allocation":
            continue
        if rid:
            label = text(row.get("event-label"))
            live[rid] = (next((m for m in RESOURCE_MODES if m in label), "unknown"), kind_name, size)
        events += 1
        total += size
        kind = by_type.setdefault(kind_name, [0, 0])
        kind[0] += 1
        kind[1] += size
        per_second[when // 1_000_000_000] += 1
        if when >= 3_000_000_000:
            after += 1
            after_bytes += size
    if not events:
        return {"events": 0}
    mib = lambda n: round(n / 2 ** 20, 1)
    groups = {"by_mode": collections.defaultdict(lambda: [0, 0]), "by_type": collections.defaultdict(lambda: [0, 0])}
    for mode, kind_name, size in live.values():
        for group, key in (("by_mode", mode), ("by_type", kind_name)):
            groups[group][key][0] += 1
            groups[group][key][1] += size
    return {"events": events,
            "live": {"count": len(live), "mib": mib(sum(v[2] for v in live.values())),
                     **{g: {k: {"count": v[0], "mib": mib(v[1])} for k, v in sorted(d.items())} for g, d in groups.items()}},
            "freed": {"count": freed, "mib": mib(freed_bytes)}, "freed_before_recording": early, "mib": mib(total), "per_frame": round(events / frames, 2) if frames else None,
            "by_type": {k: {"count": v[0], "mib": mib(v[1])} for k, v in sorted(by_type.items())},
            "after_3s": {"count": after, "mib": mib(after_bytes)},
            "per_second": [per_second[s] for s in range(max(per_second) + 1)]}


def spill_summary(table_rows, pid):
    """Counts the shader register spills of process `pid` from the rows of `graphics-compiler-spill-events`: `events`,
    `bytes` spilled and the distinct `encoders` (rows without an encoder-id are not counted as one). {"events": 0}
    when the program has no row."""
    events, spilled, encoders = 0, 0, set()
    for row in table_rows:
        if pid_of(row.get("process")) != pid:
            continue
        events += 1
        spilled += number(row.get("spilled-bytes")) or 0
        if text(row.get("encoder-id")):
            encoders.add(text(row.get("encoder-id")))
    return {"events": events, "bytes": spilled, "encoders": len(encoders)} if events else {"events": 0}


def memory_fault_summary(table_rows, pid):
    """Returns ({faults, memory_wait_ms, by_operation: {operation: {count, ms}}}, wait spans) for the virtual-memory rows
    of process `pid`: wait spans are the sorted (start ms, end ms) of the MEMORY_WAIT_OPS rows. Rows without a start, a
    duration or an operation are skipped."""
    count, ns, waits = collections.Counter(), collections.Counter(), []
    for row in table_rows:
        start, duration, operation = number(row.get("start")), number(row.get("duration")), text(row.get("operation"))
        if pid_of(row.get("process")) != pid or start is None or duration is None or not operation:
            continue
        count[operation] += 1
        ns[operation] += duration
        if operation in MEMORY_WAIT_OPS:
            waits.append((start / 1e6, (start + duration) / 1e6))
    waits.sort()
    return ({"faults": sum(count.values()),
             "memory_wait_ms": round(sum(ns[op] for op in MEMORY_WAIT_OPS) / 1e6, 3),
             "by_operation": {op: {"count": count[op], "ms": round(ns[op] / 1e6, 3)} for op, _ in ns.most_common()}},
            waits)


def command_buffer_errors(error_rows, program_buffers):
    """Returns {"count", "by_code"}: the errors of the program's command buffers in `metal-command-buffer-error`, by
    `error-code` ("unknown" when a row has none). That table has no process column, so a buffer is the program's when
    its `cmdbuffer-id` is in `program_buffers` (those `metal-application-encoders-list` names under the program's pid);
    errors of other or unknown buffers do not count. None when `program_buffers` is None (no encoders table): whose
    errors they are cannot be told."""
    if program_buffers is None:
        return None
    by_code = collections.Counter(text(row.get("error-code")) or "unknown"
                                  for row in error_rows if text(row.get("cmdbuffer-id")) in program_buffers)
    return {"count": sum(by_code.values()), "by_code": dict(by_code.most_common())}


def compiler_summary(intervals, startup_until_ms=None):
    """Returns the graphics compiler's work of the program from its (start, end) intervals in ms: `intervals`, `busy_ms`,
    and `duration_ms` (count, mean, p50, p95, max of one compile) when there is any. With `startup_until_ms` (when the
    10th frame begins), `startup` and `in_flight` split the intervals by their start: compiles in the start-up are
    expected, those in flight can cause a hitch."""
    out = {"intervals": len(intervals), "busy_ms": round(sum(b - a for a, b in intervals), 3)}
    if intervals:
        out["duration_ms"] = metrics.stats([b - a for a, b in intervals])
    if startup_until_ms is not None:
        early = [i for i in intervals if i[0] < startup_until_ms]
        late = [i for i in intervals if i[0] >= startup_until_ms]
        out["startup"] = {"intervals": len(early), "busy_ms": round(sum(b - a for a, b in early), 3)}
        out["in_flight"] = {"intervals": len(late), "busy_ms": round(sum(b - a for a, b in late), 3)}
    return out


def gpu_work(table, pid):
    """Returns the GPU work of the program, per frame and per channel (vertex, fragment, compute), and what else the table of GPU
    intervals says: `latencies` holds (frame, ns) in two arrays, `by_process` the GPU ns of every other process by pid."""
    frames = collections.defaultdict(lambda: collections.defaultdict(float))
    first_start = {}
    intervals = 0
    spans = []
    latency_frames, latency_ns = array.array("q"), array.array("q")  # start-latency of each row that has one
    kinds = {}  # encoder id -> render, compute or blit, from the channel of its intervals
    by_process, own_ns = collections.Counter(), 0  # GPU ns of every other process, by pid, and of the program
    unattributed_rows = []
    for row in table:
        if pid_of(row.get("process")) != pid:
            other_pid, other = pid_of(row.get("process")), number(row.get("duration"))
            if other_pid is not None and other and other > 0:
                by_process[other_pid] += other
            elif other_pid is None:
                channel = (row.get("channel-name").text or "?").strip() if row.get("channel-name") is not None else "?"
                unattributed_rows.append((text(row.get("gpu-submission-id")), channel, number(row.get("start")), other))
            continue
        own_ns += number(row.get("duration")) or 0
        frame, start, duration = number(row.get("frame-number")), number(row.get("start")), number(row.get("duration"))
        if frame is None or duration is None:
            continue
        channel = (row.get("channel-name").text or "?").strip() if row.get("channel-name") is not None else "?"
        frames[frame][channel] += duration / 1e6
        latency = number(row.get("start-latency"))
        if latency is not None and 0 <= latency < 2**62 and abs(frame) < 2**62:  # a sentinel is not a latency
            latency_frames.append(frame)
            latency_ns.append(latency)
        first_start[frame] = min(first_start.get(frame, start), start)
        intervals += 1
        if start is not None:
            spans.append((frame, start, duration, text(row.get("encoder-id")), text(row.get("cmdbuffer-id"))))
            if (kind := metrics.encoder_kind(channel)) and spans[-1][3]:
                kinds.setdefault(spans[-1][3], kind)
    return types.SimpleNamespace(frames=frames, first_start=first_start, intervals=intervals, spans=spans, kinds=kinds,
                                 latencies=(latency_frames, latency_ns), by_process=by_process, own_ns=own_ns,
                                 unattributed_rows=unattributed_rows)


def memory_block(table, pid):
    """Returns the summary's `metal_memory_mib` and the (ms, bytes) samples of the Metal memory the program holds."""
    allocated = []
    for row in table:
        size, start = number(row.get("current-allocated-size")), number(row.get("start"))
        if pid_of(row.get("process")) == pid and size is not None and start is not None:
            allocated.append((start / 1e6, size))
    allocated.sort()
    mib = [size / 2**20 for _, size in allocated]
    block = (
        {"samples": len(mib), "peak": round(max(mib), 2), "final": round(mib[-1], 2), "mean": round(statistics.fmean(mib), 2),
         "trend_mib_per_min": perf_report_frames.memory_trend(allocated)}
        if mib else {"samples": 0}
    )
    return block, allocated


def _within(row, until):
    """Returns a state row's duration in ns, counted up to `until` (ns, or None): a state may outlast what is measured."""
    start, duration = number(row.get("start")), number(row.get("duration"))
    return min(duration, until - start) if None not in (start, duration, until) else duration


def clock_state_share(table, until=None):
    """Returns the GPU's clock states over the recording (up to `until`, in ns), as a share of time."""
    states = collections.Counter()
    for row in table:
        state, duration = row.get("gpu-performance-state"), _within(row, until)
        if state is not None and duration:
            states[(state.attrib.get("fmt") or state.text or "?").strip()] += duration
    total_state = sum(states.values())
    return {k: round(v / total_state, 3) for k, v in states.most_common()} if total_state else {}


def compiler_intervals(table, pid):
    """Returns the (start, end) in ms of each time the graphics compiler worked for the program."""
    compiler = []
    for row in table:
        start, duration = number(row.get("start")), number(row.get("duration"))
        if pid_of(row.get("process")) == pid and start is not None and duration is not None:
            compiler.append((start / 1e6, (start + duration) / 1e6))
    return compiler


def thermal_states(table, until=None):
    """Returns the share of time (up to `until`, in ns) in each of the device's thermal states and the (start, end) in ms of those above Nominal."""
    thermal, thermal_time = [], collections.Counter()
    for row in table:
        start, duration, state = number(row.get("start")), _within(row, until), text(row.get("thermal-state"))
        if start is not None and duration:
            thermal_time[state] += duration
            if state != "Nominal":
                thermal.append((start / 1e6, (start + duration) / 1e6))
    total_thermal = sum(thermal_time.values())
    share = {k: round(v / total_thermal, 3) for k, v in thermal_time.most_common()}
    return share, thermal


def cpu_samples(table, pid):
    """Returns the (ms, percent) samples of the program's CPU use."""
    cpu = []
    for row in table:
        start, pct = number(row.get("start")), text(row.get("cpu-usage")).rstrip("%")
        if pid_of(row.get("process")) == pid and start is not None and pct.replace(".", "", 1).isdigit():
            cpu.append((start / 1e6, float(pct)))
    return cpu


def buffer_error_block(errors, program_buffers):
    """Returns the summary's keys about command buffer errors: the program's, or every process's when the trace does not say
    whose each buffer is (`program_buffers` None)."""
    mine = command_buffer_errors(errors, program_buffers)
    if mine is None:  # no encoders table: every process's errors, said in `command_buffer_errors_scope`
        return {"command_buffer_errors": len(errors), "command_buffer_errors_scope": "all_processes"}
    # scope "program" (summaries without this key counted every process)
    return {"command_buffer_errors": mine["count"], "command_buffer_errors_scope": "program",
            **({"command_buffer_error_codes": mine["by_code"]} if mine["by_code"] else {})}


def log_findings(out, label):
    """Returns what the logs beside the summary say: `validation` (Metal's own checks) and `wine_crash`."""
    found_in_logs = {}
    log = out / f"{label}.validation.log"
    if log.is_file():
        with log.open(errors="replace") as handle:
            found = validation_summary(handle)
        found_in_logs["validation"] = found or {"messages": 0}
    for log in (out / f"{label}.wine.log", out / f"{label}.validation.log"):  # perf_record.sh writes one at most
        if log.is_file():
            with log.open(errors="replace") as handle:
                if caught := crash_reports.wine_unhandled(crash_reports.last_of_lines(handle)):
                    found_in_logs["wine_crash"] = caught
    return found_in_logs
