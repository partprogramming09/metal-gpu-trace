"""Frame pacing of a Metal System Trace summary: unpresented frames, stutters and hitches, the Limiter behind each hitch
and the Metal memory trend. Part of perf_report, which re-exports these names."""
import bisect
import collections
import csv
import itertools
import statistics

from metal_gpu_trace import metrics, window_state

idle_gaps = metrics.idle_gaps  # the same alias perf_report keeps

# a frame number holding this many command buffers, this many times the run's median, over this long was never presented
UNPRESENTED_MIN_BUFFERS = 32
UNPRESENTED_FACTOR = 8
UNPRESENTED_MIN_S = 1.0


def unpresented(spans):
    """Returns the frame numbers that hold work never presented, with when it began, how long it lasted, its command
    buffers and GPU time, or None when every frame presented. Instruments numbers frames by presents, so a program that
    renders without presenting (its window hidden) leaves every later command buffer in its last frame number. spans
    are (frame, start ns, duration ns, encoder id, command buffer id)."""
    buffers, first, last, busy = collections.defaultdict(set), {}, {}, collections.defaultdict(int)
    for frame, start, duration, _, buffer in spans:
        buffers[frame].add(buffer)
        first[frame] = min(first.get(frame, start), start)
        last[frame] = max(last.get(frame, start + duration), start + duration)
        busy[frame] += duration
    if not buffers:
        return None
    usual = statistics.median(len(b) for b in buffers.values())
    stalled = sorted(f for f, b in buffers.items()
                     if len(b) >= max(UNPRESENTED_MIN_BUFFERS, UNPRESENTED_FACTOR * usual)
                     and (last[f] - first[f]) / 1e9 >= UNPRESENTED_MIN_S)
    if not stalled:
        return None
    total = sum(busy.values())
    held = sum(busy[f] for f in stalled)
    return {"frames": stalled, "from_s": round(first[stalled[0]] / 1e9, 3),
            "span_s": round(sum(last[f] - first[f] for f in stalled) / 1e9, 3),
            "command_buffers": sum(len(buffers[f]) for f in stalled), "gpu_ms": round(held / 1e6, 3),
            "share_of_gpu_time": round(held / total, 3) if total else None}


def presented(spans, stall):
    """Returns the spans of presented frames, the GPU's idle time (the unpresented work kept: the GPU ran it, but its
    frame is not counted per frame) and the intervals between presented frames in ms, none across an unpresented
    frame. stall is what unpresented() returned."""
    left_out = set(stall["frames"]) if stall else set()
    first = {}
    for frame, start, _, _, _ in spans:
        if frame not in left_out:
            first[frame] = min(first.get(frame, start), start)
    ordered = sorted(first)
    gaps = [(first[b] - first[a]) / 1e6 for a, b in zip(ordered, ordered[1:])
            if first[b] > first[a] and not any(a < f < b for f in left_out)]
    return {"spans": [s for s in spans if s[0] not in left_out], "idle": idle_gaps(spans, left_out), "gaps": gaps}


# a frame is a stutter or hitch only when it is also this much longer than the median interval: at 500 FPS a 3 ms frame
# is scheduler noise, not a stutter
STUTTER_FLOOR_MS = 8.0


def frame_pacing(gaps, totals):
    """Returns the 1% and 0.1% low FPS, the share of frames longer than 1.5 median intervals and than STUTTER_FLOOR_MS
    (stutter), the interval
    jitter and whether FPS fell over the recording while GPU time rose. `gaps` are frame intervals and `totals` GPU
    times per frame, both in ms; a low needs 100 (1%) or 1000 (0.1%) frames behind it."""
    if not gaps:
        return {}
    med, ordered = statistics.median(gaps), sorted(gaps)

    def low(share, frames):
        worst = ordered[min(len(ordered) - 1, int(len(ordered) * share))]
        return round(1000 / worst, 1) if worst > 0 and len(gaps) >= frames else None

    out = {"fps_1pct_low": low(0.99, 100), "fps_01pct_low": low(0.999, 1000)}
    if len(gaps) > 1:
        out["stutter_rate_pct"] = round(sum(g > max(1.5 * med, STUTTER_FLOOR_MS) for g in gaps) / len(gaps) * 100, 2) if med > 0 else 0.0
        out["frame_jitter_ms"] = round(statistics.pstdev(gaps), 3)
    if len(gaps) >= 5:
        k = max(1, int(len(gaps) * 0.2))
        first, last = statistics.median(gaps[:k]), statistics.median(gaps[-k:])
        fps_first = round(1000 / first, 1) if first > 0 else None
        fps_last = round(1000 / last, 1) if last > 0 else None
        out["throttling_analysis"] = {
            "thermal_throttling_detected": bool(fps_first and fps_last and (fps_first - fps_last) / fps_first * 100 > 10
                                                and statistics.mean(totals[-k:]) > statistics.mean(totals[:k])) if totals else None,
            "fps_initial": fps_first, "fps_final": fps_last,
            "fps_drift_pct": round((fps_first - fps_last) / fps_first * 100, 1) if fps_first and fps_last else 0.0}
    return out


DISK_READ_MIB_S = 50.0  # mean disk read rate in MiB/s around a hitch that attributes it to disk_read
# what sysctl kern.memorystatus_vm_pressure_level answers; a higher number is worse
PRESSURE_LEVELS = {1: "normal", 2: "warning", 4: "critical"}
# share of a hitch's interval the program spent getting memory back from the compressor or swap (summed over threads)
# that names it memory_wait: a chosen bar, not a measured one
MEMORY_WAIT_SHARE = 0.25
# a hitch is idle_wait when the GPU ran none of the program's work for this share of it and the program's CPU use stayed
# under IDLE_WAIT_CPU_PCT (100 = one core): both waited (a lock, a synchronous readback, a sleep). Chosen bars: in 256
# of 275 real cpu_or_wait hitches the GPU idled 40 % or more, so GPU idle alone does not tell causes apart
IDLE_WAIT_GPU_SHARE = 0.40
IDLE_WAIT_CPU_PCT = 25.0
SHORT_ENCODER_US = 25  # perf_diagnose's default short_us


def overlap_ms(spans, lo, hi, first=0):
    """Returns the ms of (lo, hi] covered by at least one of the sorted (start ms, end ms) `spans` from index `first`
    on: spans of several threads that overlap count once, so the answer never exceeds hi - lo."""
    total, reach = 0.0, lo
    for a, b in itertools.islice(spans, first, None):
        if a >= hi:
            break
        a, b = max(a, reach), min(b, hi)
        if b > a:
            total += b - a
            reach = b
    return total


def gpu_signals(spans):
    """Returns the program's GPU work as sorted, merged (start ms, end ms) spans and, per frame number, (encoders, short
    encoders under SHORT_ENCODER_US): what each hitch's gpu_idle_ms, encoders and short_encoder_share come from. `spans`
    are (frame, start ns, duration ns, encoder id, command buffer id), all of the program's work: unpresented work kept
    the GPU busy too, as summary gpu_idle counts it."""
    busy, encoder_ns, frame_of = [], collections.Counter(), {}
    for frame, start, duration, encoder, _ in spans:
        a, b = start / 1e6, (start + duration) / 1e6
        busy.append((a, b))
        if encoder:
            encoder_ns[encoder] += duration
            frame_of.setdefault(encoder, frame)
    busy.sort()
    merged = []
    for a, b in busy:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    per_frame = collections.defaultdict(lambda: [0, 0])
    for encoder, ns in encoder_ns.items():
        counts = per_frame[frame_of[encoder]]
        counts[0] += 1
        counts[1] += ns / 1000 < SHORT_ENCODER_US
    return merged, {frame: tuple(c) for frame, c in per_frame.items()}


def attribute_hitches(frames, starts, totals, compiler, thermal, memory, growth_mib=8, cpu=(), disk=(), waits=None,
                      spans=None, pressure=(), window=()):
    """Names a cause for each frame whose interval exceeds 1.5 median intervals and STUTTER_FLOOR_MS, by what the trace shows in the
    interval before it: the graphics compiler running (shader_compile), a thermal state other than Nominal (thermal),
    Metal memory growing by `growth_mib` or more (memory_growth), the GPU busy for 80% of it (gpu_heavy), the process
    reading at least DISK_READ_MIB_S MiB/s from disk (disk_read) or none of these (cpu_or_wait). `frames`, `starts` (ms)
    and `totals` (GPU ms) go in frame order; `compiler` and `thermal` hold (start ms, end ms) spans and `memory`
    (ms, bytes) samples, sorted. `cpu` holds (ms, percent) samples of the process's CPU use; each hitch then carries
    `cpu_pct`, their mean over the interval before it (None with no sample): high means the program was busy, low that
    it waited. `disk` holds (ms, MiB/s) samples of the process's disk reads; each hitch then carries `disk_read_mib_s`,
    their mean over (lo - 1000, hi + 1000] (None with no sample). `waits` holds sorted (start ms, end ms) spans of the
    program's threads getting memory back from the compressor or swap (Virtual Memory Trace), or None when the recording
    has none; each hitch then carries `memory_wait_ms`, the time inside it when at least one thread waited, and is named memory_wait when that reaches
    MEMORY_WAIT_SHARE of the interval and no cause above applies. Each hitch carries `gpu_ms`, the GPU time of the frame
    that ran during it (the one before `frame`, as gpu_heavy reads). `spans` (as in gpu_signals) adds `gpu_idle_ms`, the
    time inside the interval the GPU ran none of the program's work, and that frame's `encoders` and
    `short_encoder_share`; with `cpu` too, a hitch no cause above explains is idle_wait when gpu_idle_ms reaches
    IDLE_WAIT_GPU_SHARE of it and cpu_pct stays under IDLE_WAIT_CPU_PCT. `pressure` holds (ms, level) samples of the
    system's memory pressure level (PRESSURE_LEVELS); each hitch then carries `system_pressure`, the worst level over
    (lo - 1000, hi + 1000] (None with no sample), a label that names no cause. `window` holds (ms, state) samples of
    the program's window (window_state.WINDOW_STATES); each hitch then carries `window_state`, the worst state over the same
    span (None with no sample), also a label only. The 20 longest hitches are listed."""
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    if not gaps:
        return {"count": 0, "per_minute": None, "causes": {}, "worst": []}
    limit, causes, found = max(1.5 * statistics.median(gaps), STUTTER_FLOOR_MS), collections.Counter(), []
    wait_starts = [a for a, _ in waits or ()]
    longest_wait = max((b - a for a, b in waits or ()), default=0.0)
    busy, encoders = gpu_signals(spans) if spans is not None else (None, {})
    busy_starts = [a for a, _ in busy or ()]
    for i, gap in enumerate(gaps, 1):
        if gap <= limit:
            continue
        lo, hi = starts[i - 1], starts[i]
        before = [size for t, size in memory if t <= lo][-1:] or [None]
        after = [size for t, size in memory if t <= hi][-1:] or [None]
        disk_mean = None
        if disk:
            disk_in = [rate for t, rate in disk if lo - 1000 < t <= hi + 1000]
            if disk_in:
                disk_mean = statistics.fmean(disk_in)
        # a run holds 100 000 faults or more: start at the first span that can still reach lo
        wait_ms = overlap_ms(waits, lo, hi, bisect.bisect_left(wait_starts, lo - longest_wait)) if waits is not None else None
        # merged spans never overlap, so the one that can reach lo is the last starting at or before it
        idle_ms = gap - overlap_ms(busy, lo, hi, max(bisect.bisect_right(busy_starts, lo) - 1, 0)) if busy is not None else None
        levels = [level for t, level in pressure if lo - 1000 < t <= hi + 1000]
        states = [window_state.WINDOW_STATES.index(state) for t, state in window if lo - 1000 < t <= hi + 1000]
        cpu_in = [pct for t, pct in cpu if lo < t <= hi]
        cpu_mean = statistics.fmean(cpu_in) if cpu_in else None
        if any(a < hi and b > lo for a, b in compiler):
            cause = "shader_compile"
        elif any(a < hi and b > lo for a, b in thermal):
            cause = "thermal"
        elif None not in (before[0], after[0]) and after[0] - before[0] >= growth_mib * 2**20:
            cause = "memory_growth"
        elif totals[i - 1] >= 0.8 * gap:
            cause = "gpu_heavy"
        elif disk_mean is not None and disk_mean >= DISK_READ_MIB_S:
            cause = "disk_read"
        elif wait_ms is not None and wait_ms >= MEMORY_WAIT_SHARE * gap:
            cause = "memory_wait"
        elif idle_ms is not None and cpu_mean is not None and idle_ms >= IDLE_WAIT_GPU_SHARE * gap and cpu_mean < IDLE_WAIT_CPU_PCT:
            cause = "idle_wait"
        else:
            cause = "cpu_or_wait"
        causes[cause] += 1
        entry = {"frame": frames[i], "interval_ms": round(gap, 3), "cause": cause, "window_ms": [round(lo, 3), round(hi, 3)],
                 "gpu_ms": round(totals[i - 1], 3)}
        if cpu:
            entry["cpu_pct"] = round(cpu_mean, 1) if cpu_mean is not None else None
        if busy is not None:
            entry["gpu_idle_ms"] = round(idle_ms, 3)
            count, short = encoders.get(frames[i - 1], (0, 0))
            entry["encoders"] = count
            entry["short_encoder_share"] = round(short / count, 3) if count else None
        if disk:
            entry["disk_read_mib_s"] = round(disk_mean, 1) if disk_mean is not None else None
        if wait_ms is not None:
            entry["memory_wait_ms"] = round(wait_ms, 3)
        if pressure:
            entry["system_pressure"] = PRESSURE_LEVELS[max(levels)] if levels else None
        if window:
            entry["window_state"] = window_state.WINDOW_STATES[max(states)] if states else None
        found.append(entry)
    minutes = (starts[-1] - starts[0]) / 60000
    return {"count": len(found), "per_minute": round(len(found) / minutes, 2) if minutes > 0 else None,
            "threshold_ms": round(limit, 3), "causes": dict(causes.most_common()),
            "worst": sorted(found, key=lambda h: -h["interval_ms"])[:20]}


PAUSE_S = 1.0  # seconds with no frame from which a hitch is a pause, as STUCK_SUBMISSION_S


def last_pause(frame_ends, cpu, window=(), compiler=(), memory=(), disk=(), waits=None):
    """Returns the pause a recording ends in, or None: {"from_s", "span_s", "cpu_pct"} when the program was still
    sampled PAUSE_S or more after its last frame ended. `frame_ends` holds the ends (ms) of all its GPU work, `cpu` its
    sorted (ms, percent) samples, which stop when it exits: a program that quit does not count. hitches cannot show
    this one, as no frame follows it. It is None when most window samples around it say covered or off screen (macOS
    stops the frames of such a window), or when attribute_hitches, given the same signals, names its cause."""
    if not frame_ends or not cpu:
        return None
    lo, hi = max(frame_ends), cpu[-1][0]
    states = [state in ("covered", "offscreen") for t, state in window if lo - 1000 < t <= hi + 1000]
    if hi - lo < PAUSE_S * 1000 or states and sum(states) * 2 > len(states):
        return None
    starts = [lo - 3, lo - 2, lo - 1, lo, hi]  # made-up 1 ms frames, so that the pause is the one hitch
    hitch = attribute_hitches(range(5), starts, [0.0] * 5, compiler, (), memory, cpu=cpu, disk=disk, waits=waits)["worst"][0]
    if hitch["cause"] != "cpu_or_wait" or hitch["cpu_pct"] is None:
        return None
    return {"from_s": round(lo / 1000, 3), "span_s": round((hi - lo) / 1000, 3), "cpu_pct": hitch["cpu_pct"]}


def read_pressure(path):
    """Returns the (Unix ms, level) samples of the .pressure.csv perf_record.sh writes beside a trace, keeping the rows
    whose level is one of PRESSURE_LEVELS (sysctl answers nothing on a Mac without it), and [] with no file."""
    if not path.is_file():
        return []
    with open(path, encoding="utf-8", errors="replace") as f:
        return [(int(r["unix_ms"]), int(r["level"])) for r in csv.DictReader(f)
                if (r.get("unix_ms") or "").isdigit() and (r.get("level") or "").isdigit()
                and int(r["level"]) in PRESSURE_LEVELS]


def since(t0, samples):
    """Returns (Unix ms, value) samples as (ms since `t0`, value), the clock of the hitch windows, or [] without t0."""
    return [(unix_ms - t0, value) for unix_ms, value in samples] if t0 is not None else []


def pressure_summary(samples):
    """Returns the share of `samples` at each memory pressure level, the worst level seen and the source, or
    {"samples": 0} with none."""
    if not samples:
        return {"samples": 0}
    counts = collections.Counter(level for _, level in samples)
    return {"samples": len(samples),
            "share": {name: round(counts[level] / len(samples), 3) for level, name in PRESSURE_LEVELS.items()},
            "worst": PRESSURE_LEVELS[max(counts)], "source": "sysctl kern.memorystatus_vm_pressure_level"}


def attach_limiters(hitches, series):
    """Sets `top_limiter` on each hitch of a summary's `worst` list: the Limiter that led in its `window_ms`, or None
    when no counter sample falls in it."""
    for hitch in hitches:
        hitch["top_limiter"] = limiter_in(series, *hitch["window_ms"])


def limiter_in(series, lo_ms, hi_ms):
    """Returns the Limiter counter with the highest mean over [lo_ms, hi_ms) in a counter_stats `_series`, as
    {"name", "mean"}, or None when no sample falls in the window. The series holds whole 10 ms bins, so a window is read
    at that resolution: the bins it touches, the one that starts at hi_ms left out."""
    totals, width = {}, series["bin_ms"]
    first = int(lo_ms // width)
    for index in range(first, max(first, int(-(-hi_ms // width)) - 1) + 1):  # the bin that starts at hi_ms is left out
        for name, (total, count) in series["bins"].get(index, {}).items():
            slot = totals.setdefault(name, [0.0, 0])
            slot[0] += total
            slot[1] += count
    if not totals:
        return None
    name, (total, count) = max(totals.items(), key=lambda item: item[1][0] / item[1][1])
    return {"name": name, "mean": round(total / count, 3)}


def memory_trend(allocated):
    """Returns the slope, in MiB per minute, of the least-squares line through the Metal memory samples of the second half of
    the recorded time (`allocated` holds (ms, bytes) sorted by time; a burst of samples while loading does not move the cut):
    what the program keeps growing by once it has warmed up. None with under 5 samples in that half or under 5 s between them."""
    if not allocated:
        return None
    cut = (allocated[0][0] + allocated[-1][0]) / 2
    half = [sample for sample in allocated if sample[0] >= cut]
    if len(half) < 5 or half[-1][0] - half[0][0] < 5000:
        return None
    mx, my = statistics.fmean(t for t, _ in half), statistics.fmean(s for _, s in half)
    sxx = sum((t - mx) ** 2 for t, _ in half)
    return round(sum((t - mx) * (s - my) for t, s in half) / sxx * 60000 / 2**20, 2) if sxx else None
