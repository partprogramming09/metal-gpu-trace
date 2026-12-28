"""Advice from a recording: the display rate its frames lock to, the actions perf_diagnose suggests and the reason
entries of a verdict. Part of analysis, which re-exports these names."""
import math
import statistics

from metal_gpu_trace import paths, perf_report_frames


def reason(metric, value, lo, hi):
    """Returns one verdict reason: the metric, the run's value and the reference's range."""
    return {"metric": metric, "value": value, "range_min": lo, "range_max": hi}


REFRESH_RATES = (24, 30, 48, 50, 60, 72, 75, 90, 100, 120, 144, 165, 240)  # common display rates, in Hz
STUCK_SUBMISSION_S = 1.0  # one unattributed GPU submission at least this long without presenting signals a hang


def stuck_submission(summary):
    """Returns {"channel", "busy_s", "span_s", "attributed": False} when one unattributed GPU submission ran at least
    STUCK_SUBMISSION_S with zero frames, or when the run stopped presenting with a GPU recovery or a long unattributed
    submission; else None. Without a long submission (only gpu_recovered), channel, busy_s and span_s are None."""
    gpu = summary.get("gpu") if isinstance(summary.get("gpu"), dict) else {}
    unattr = summary.get("gpu_unattributed") if isinstance(summary.get("gpu_unattributed"), dict) else {}
    longest = unattr.get("longest_submission") if isinstance(unattr.get("longest_submission"), dict) else None
    busy = _number(longest.get("busy_s")) if longest else None
    activity = summary.get("gpu_activity") if isinstance(summary.get("gpu_activity"), dict) else {}
    long_sub = busy is not None and busy >= STUCK_SUBMISSION_S
    frames = _number(gpu.get("frames"))
    if (long_sub and frames == 0) or (gpu.get("unpresented") and (activity.get("gpu_recovered") is True or long_sub)):
        src = longest if long_sub else {}  # a short submission is not the one that hung
        return {"channel": src.get("channel"), "busy_s": src.get("busy_s"), "span_s": src.get("span_s"),
                "attributed": False}
    return None


PAUSE_S = perf_report_frames.PAUSE_S
PAUSE_BUSY_CPU_PCT = 50.0  # of one core: a program made to spin read 97 to 99 %, 75 % on a loaded Mac, and 0 when it waited
PAUSE_TEXT = {
    "idle": "with the CPU idle: it waited for something (a lock, another process), or had nothing new to draw, as an editor or a "
            "still menu",
    "busy": "with the CPU busy: a loop that does not end, a load that draws nothing, or other threads working while the one "
            "that draws waits",
    "gpu": "while the GPU ran a submission no program is named for: it may be this program's, hung or very long",
    "unclear": "with some CPU use, too little to tell a wait from a load"}


def pauses(summary):
    """Returns the pauses of PAUSE_S or more with no frame and none of its GPU work, by time: {"from_s", "span_s", "cpu_pct",
    "kind", "to_end"}. `kind` is idle (the CPU too), busy (half a core or more), unclear, or gpu when a submission with no
    owner is long enough to be the pause; `to_end` says that the program drew nothing more. They come from the 20 longest
    hitches no other cause explains (heat slows frames, it does not stop them), with the window not seen covered
    or off screen, and from the summary's `last_pause`. Empty on a recording with neither (Windows, or older)."""
    summary = summary if isinstance(summary, dict) else {}
    hitches = summary.get("hitches") if isinstance(summary.get("hitches"), dict) else {}
    unowned = summary.get("gpu_unattributed")
    unowned = (unowned.get("longest_submission") if isinstance(unowned, dict) else None) or {}
    unowned_s = (_number(unowned.get("busy_s")) if isinstance(unowned, dict) else None) or 0.0
    found = []

    def add(from_s, span_s, cpu, to_end):
        if None in (from_s, span_s, cpu) or span_s < PAUSE_S:
            return
        kind = "idle" if cpu < perf_report_frames.IDLE_WAIT_CPU_PCT else "busy" if cpu >= PAUSE_BUSY_CPU_PCT else "unclear"
        if unowned_s >= 0.5 * span_s:
            kind = "gpu"
        found.append({"from_s": round(from_s, 3), "span_s": round(span_s, 3), "cpu_pct": cpu, "kind": kind, "to_end": to_end})
    for hitch in hitches.get("worst") if isinstance(hitches.get("worst"), list) else ():
        if not isinstance(hitch, dict) or hitch.get("cause") not in ("idle_wait", "cpu_or_wait", "thermal") \
                or hitch.get("window_state") in ("covered", "offscreen"):
            continue
        gap, idle, window = _number(hitch.get("interval_ms")), _number(hitch.get("gpu_idle_ms")), hitch.get("window_ms")
        if None not in (gap, idle) and idle >= 0.9 * gap and isinstance(window, list) and window and _number(window[0]) is not None:
            add(window[0] / 1000, gap / 1000, _number(hitch.get("cpu_pct")), False)
    last = summary.get("last_pause")
    if isinstance(last, dict):
        add(*(_number(last.get(k)) for k in ("from_s", "span_s", "cpu_pct")), True)
    return sorted(found, key=lambda f: f["from_s"])


def pause_advice(found):
    """Returns the recommendation for a run's pauses(): the longest one, the one that never ended first."""
    worst = max(found, key=lambda f: (f["to_end"], f["span_s"]))
    others = f" ({len(found)} such pauses in all)" if len(found) > 1 else ""
    end = "; it had not drawn again when the recording ended" if worst["to_end"] else ""
    return (f"The program drew nothing for {worst['span_s']} s from {worst['from_s']} s, {PAUSE_TEXT[worst['kind']]}"
            f"{end}{others}. The frame rate and the stutter rate hardly show it.")


STALLS_MIN = 4  # evenly spaced stalls before calling them periodic: three can fall in step by chance
STALL_SPACING = 0.03  # each gap within 3 % of the median one: three real runs stalled every 5 s and stayed within 1 %


def periodic_stalls(summary):
    """Returns {"count", "every_s", "first_s", "mean_ms"} when the program stalls at a steady beat, else None: STALLS_MIN or
    more of the 20 longest hitches with no known cause and the GPU idle for half of them, each gap between their ends
    within STALL_SPACING of the median gap, over at least half of the recording. One more stall off the beat gives None:
    a missed beat is better than an invented one."""
    summary = summary if isinstance(summary, dict) else {}
    hitches = summary.get("hitches") if isinstance(summary.get("hitches"), dict) else {}
    found = []
    for hitch in hitches.get("worst") if isinstance(hitches.get("worst"), list) else ():
        if not isinstance(hitch, dict) or hitch.get("cause") not in ("idle_wait", "cpu_or_wait"):
            continue
        gap, idle, window = _number(hitch.get("interval_ms")), _number(hitch.get("gpu_idle_ms")), hitch.get("window_ms")
        end = _number(window[1]) if isinstance(window, list) and len(window) == 2 else None
        if None not in (gap, idle, end) and gap > 0 and idle >= 0.5 * gap:
            found.append((end, gap))
    duration = _number(summary.get("duration_s"))
    if len(found) < STALLS_MIN or not duration:
        return None
    ends = [end for end, _ in sorted(found)]
    gaps = [b - a for a, b in zip(ends, ends[1:])]
    every = statistics.median(gaps)
    if every <= 0 or max(abs(g - every) for g in gaps) > STALL_SPACING * every or ends[-1] - ends[0] < 500 * duration:
        return None
    return {"count": len(found), "every_s": round(every / 1000, 2), "first_s": round(ends[0] / 1000, 2),
            "mean_ms": round(statistics.fmean(gap for _, gap in found), 1)}


def stall_advice(beat):
    """Returns the recommendation for a run's periodic_stalls()."""
    return (f"The program stalls every {beat['every_s']} s ({beat['count']} times, {beat['mean_ms']} ms on average, the first at "
            f"{beat['first_s']} s) with the GPU mostly idle. It may be a timer of the program or the recording itself: Metal System "
            "Trace has stalled a large game this way. Do not call it the program's stutter before a second recording.")


UNOWNED_PCT = 10.0  # of the program's GPU time and this: 13 real runs had 0 to 1.9 %, one that hid its costliest work 71 %


def unowned_work(summary):
    """Returns {"busy_s", "share_pct", "ms_per_frame"} when the GPU time with no process to its name is at least
    UNOWNED_PCT of that time plus the program's own, else None; also None when the summary lacks either. ms_per_frame is
    None without frames, and when the program stopped presenting: that work may be from the part without frames."""
    summary = summary if isinstance(summary, dict) else {}
    unowned, gpu = (summary.get(k) if isinstance(summary.get(k), dict) else {} for k in ("gpu_unattributed", "gpu"))
    channels = gpu.get("channel_busy_s")
    own = [_number(v) for v in channels.values()] if isinstance(channels, dict) else [None]
    busy, frames = _number(unowned.get("busy_s")), _number(gpu.get("frames"))
    if busy is None or busy <= 0 or any(v is None or v < 0 for v in own):
        return None
    share = 100 * busy / (busy + sum(own))
    if share < UNOWNED_PCT:
        return None
    return {"busy_s": busy, "share_pct": round(share, 1),
            "ms_per_frame": round(1000 * busy / frames, 2) if frames and frames > 0 and not gpu.get("unpresented") else None}


def unowned_advice(found):
    """Returns the recommendation for a run's unowned_work()."""
    each = f" ({found['ms_per_frame']} ms for each frame)" if found["ms_per_frame"] is not None else ""
    return (f"The recording has {found['busy_s']} s of GPU time{each} with no program to its name, {found['share_pct']} % of that "
            "and this program's together. It is another program's, or this one's: then its GPU ms per frame, its passes and the "
            "bottleneck leave that work out. Close other GPU users and record again; if it is still there, it is probably this "
            "program's: compare with the GPU time the Metal HUD shows.")


def display_synced_hz(gpu):
    """Returns the display rate a run's FPS sits on, or None: the FPS within 1 % of a common rate and the 95th percentile
    frame interval within 30 % above the median, which is what a run paced by the display looks like (not proof; a real
    D3D11 run under Wine at 118.9 FPS had 17 %)."""
    fps, interval = gpu.get("fps_estimate"), gpu.get("frame_interval_ms") or {}
    p50, p95 = interval.get("p50"), interval.get("p95")
    if not fps or not p50 or not p95 or p95 > p50 * 1.3:
        return None
    return next((hz for hz in REFRESH_RATES if abs(fps - hz) <= hz * 0.01), None)


def _number(value):
    """Returns `value` when it is a finite number (not a bool), else None."""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def suggested_actions(summary, run, skip_s=0, rows=None, stuck=...):
    """Returns what to call next for a run, as [{"tool", "arguments", "reason"}] (empty when nothing applies): `tool` is one
    of this server's, `arguments` only what the rule knows (the program's own arguments are not known, and the reason says
    so). `rows` is the run's frames from read_frames, None when it has no per-frame file; a function that returns them is
    called only when a rule needs them. `stuck` is perf_diagnose's stuck_submission once it chose its verdict (a memory
    verdict leaves it None); left out, it is worked out from the summary."""
    summary = summary if isinstance(summary, dict) else {}
    gpu, hitches = (summary.get(k) if isinstance(summary.get(k), dict) else {} for k in ("gpu", "hitches"))
    causes = hitches.get("causes") if isinstance(hitches.get("causes"), dict) else {}
    first_cause = next(iter(causes), None)
    actions = []

    def add(tool, arguments, reason):
        actions.append({"tool": tool, "arguments": arguments, "reason": f"{run}: {reason}"})
    if first_cause == "shader_compile":
        label = summary.get("label")
        base = label if isinstance(label, str) and label and paths.name_ok(label) else run
        # perf_cold_warm names its runs <name>-first and <name>-second, and a recording's label is 100 characters at most
        name = f"{base[:90]}-cw"
        add("perf_experiment", {"action": "cold_warm", "name": name}, "the hitches come from compiling shaders: a cold and a warm run tell first-run "
            "compilation from steady state (use the same program arguments)")
        skip = _startup_skip_s(hitches, summary, rows() if callable(rows) else rows)
        if skip is not None and skip > skip_s:
            add("perf_compare", {"skip_s": skip}, f"every shader hitch among the 20 longest ends within the first {skip} s: "
                "compare without that start-up (this reads only the 20 longest hitches)")
    stuck = stuck_submission(summary) if stuck is ... else stuck
    if stuck:
        add("perf_experiment", {"action": "ab"}, "a single GPU submission did not finish and the program stopped presenting: choose the "
            "translation-layer switch to compare")
    frames = _number(gpu.get("frames"))
    # a hung run has few frames because it hung, and recording it longer would not add any
    if not stuck and frames is not None and frames < 100:
        add("perf_record", {"seconds": 30}, f"only {int(frames)} frames: too short to trust; record 30 s or more "
            "(with the same program arguments)")
    if summary.get("noisy_environment") is True:
        add("perf_record", {}, "another process was loading the GPU while it recorded: close other GPU users first and "
            "record again (with the same program arguments)")
    if not stuck and gpu.get("unpresented"):
        add("perf_record", {}, "the program stopped presenting: keep its window visible and record again (with the same "
            "program arguments)")
    throttling = gpu.get("throttling_analysis") if isinstance(gpu.get("throttling_analysis"), dict) else {}
    if throttling.get("thermal_throttling_detected") is True or first_cause == "thermal":
        add("perf_experiment", {"action": "ab", "cooldown_s": 60}, "the Mac throttled: rest between recordings; 60 s is a starting value, not a "
            "measurement (with the same program arguments)")
    if first_cause == "idle_wait":
        add("perf_diagnose", {"action": "incidents", "run": run}, "most hitches happen while the GPU and the program's CPU both "
            "sit idle: list the worst ones with the frames around them")
    beat = None if stuck else periodic_stalls(summary)
    if beat:
        add("perf_record", {"action": "attach"}, f"it stalls every {beat['every_s']} s, first at {beat['first_s']} s: attach to the "
            "program while it is already running, at any moment. If the first stall comes at the same second again, the recording "
            "causes the stalls; if it moves, the program does")
    return actions


def _startup_skip_s(hitches, summary, rows):
    """Returns the whole seconds that cover the shader-compile hitches among the 20 longest, when that is at most a quarter
    of the run (start-up compilation), else None."""
    duration = _number(summary.get("duration_s"))
    if not rows or not duration or duration <= 0 or not isinstance(hitches.get("worst"), list):
        return None
    ends = []
    for hitch in hitches["worst"]:
        try:
            if hitch["cause"] == "shader_compile":
                ends.append(_number(hitch["window_ms"][1]))
        except (KeyError, TypeError, IndexError):
            continue
    try:
        first = _number(rows[0][1])
    except (IndexError, TypeError, KeyError):
        return None
    if not ends or None in ends or first is None:
        return None
    span = (max(ends) - first) / 1000
    return math.ceil(span) if 0 < span <= 0.25 * duration else None
