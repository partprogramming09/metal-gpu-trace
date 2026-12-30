"""What perf_diagnose concludes from one summary: the verdict (what limits the run, and the numbers behind it) and,
apart from it, the advice. Each reads the summary it is given and nothing else."""
import dataclasses

from metal_gpu_trace import analysis_advice

MEMORY_RAM_SHARE = 0.35  # a working set above this share of the RAM counts as high memory
MEMORY_FALLBACK_MIB = 1500.0  # the old fixed limit, kept when the summary does not say the RAM
HITCH_ADVICE = {  # by the most common cause of the hitches
    "shader_compile": (
        "The hitches coincide with the graphics shader compiler: precompile or warm up the shader cache."),
    "memory_growth": (
        "The hitches coincide with Metal memory growth: check for resources loaded in the middle of play."),
    "thermal": (
        "The hitches coincide with a thermal state other than Nominal."),
    "idle_wait": (
        "The hitches happen while both the GPU and the program's CPU sit idle: look for a lock, a "
        "synchronous GPU readback or a sleep on the render thread (perf_diagnose action=incidents lists "
        "them)."),
    "memory_wait": (
        "The hitches coincide with the program waiting for memory macOS had compressed or swapped out: "
        "lower its working set (textures, resolution, caches) or close other programs, then record again."),
}


def ram_mib(summary):
    """Returns the machine's RAM in MiB from the summary's `device.memory-size` (bytes), or None when it is missing or not a
    positive whole number."""
    raw = (summary.get("device") or {}).get("memory-size")
    if isinstance(raw, bool):  # int(True) is 1: not a size
        return None
    try:
        size = int(raw)
    except (TypeError, ValueError):
        return None
    return size / 1048576 if size > 0 else None


@dataclasses.dataclass(frozen=True)
class Verdict:
    """What the numbers say, before any advice."""
    bottleneck: str
    stutter: str
    too_many_short: bool
    per_frame: float  # encoders per frame, the median
    short_share: float | None  # None without encoder spans (PresentMon, DWM)
    stutter_rate: float
    worst_spike: float
    idle_share: float | None
    gpu_ms: float
    interval_ms: float
    working_set_mib: float
    memory_limit_mib: float
    ram_known: bool
    stuck: dict | None  # only when it is the verdict


def judge(summary, min_encoders, short_us, short_share):
    """Returns the Verdict of a summary that has encoder numbers."""
    encoders = summary["encoders"]
    share = encoders["short_share"].get(str(int(short_us)))
    per_frame = encoders["per_frame"].get("p50", 0)
    too_many_short = per_frame >= min_encoders and share is not None and share >= short_share
    gpu = summary.get("gpu") or {}
    frame_gpu_ms, frame_interval_ms = gpu.get("frame_gpu_ms") or {}, gpu.get("frame_interval_ms") or {}
    idle_share = (summary.get("gpu_idle") or {}).get("idle_share")
    gpu_ms, interval_ms = frame_gpu_ms.get("mean") or 0.0, frame_interval_ms.get("mean") or 0.0
    uneven = (gpu.get("frame_jitter_ms") or 0.0) >= 3.0 or (
        (frame_interval_ms.get("p95") or 0.0) - (frame_interval_ms.get("p50") or 0.0)) >= 5.0
    working_set = max((summary.get("process_rss_mib") or {}).get("max") or 0.0,
                      (summary.get("process_footprint_mib") or {}).get("max") or 0.0,
                      (summary.get("metal_memory_mib") or {}).get("peak") or 0.0)
    ram = ram_mib(summary)
    memory_limit = MEMORY_RAM_SHARE * ram if ram else MEMORY_FALLBACK_MIB  # a share of the machine's RAM
    gpu_saturated = idle_share is not None and idle_share <= 0.15  # the GPU has almost no idle time: it is the limit
    has_frame_data = bool(frame_gpu_ms.get("count", 0) > 0 or frame_interval_ms.get("count", 0) > 0)
    stuck = analysis_advice.stuck_submission(summary)
    if has_frame_data and uneven and working_set >= memory_limit and not gpu_saturated:
        # Inferred from a large working set plus uneven frame times; memory bandwidth itself is not measured.
        bottleneck = "MEMORY_PRESSURE_SUSPECTED"
    elif stuck:
        bottleneck = "GPU_STUCK_NO_PRESENT"
    elif idle_share is None:
        bottleneck = "UNKNOWN"
    elif has_frame_data and (idle_share >= 0.25 or (too_many_short and idle_share >= 0.20)):
        # A program locked to the display waits for it, so its GPU idle time says nothing about the CPU.
        bottleneck = "DISPLAY_SYNCED" if analysis_advice.display_synced_hz(gpu) else "CPU_SUBMISSION_BOUND"
    elif has_frame_data and gpu_saturated and gpu_ms > 0 and (gpu_ms >= 0.80 * interval_ms if interval_ms > 0 else True):
        bottleneck = "GPU_BOUND"
    else:
        bottleneck = "BALANCED"
    return Verdict(bottleneck=bottleneck, stutter=stutter_of(gpu), too_many_short=too_many_short, per_frame=per_frame,
                   short_share=share, stutter_rate=gpu.get("stutter_rate_pct") or 0.0,
                   worst_spike=frame_interval_ms.get("max") or frame_gpu_ms.get("max") or 0.0, idle_share=idle_share,
                   gpu_ms=gpu_ms, interval_ms=interval_ms, working_set_mib=working_set, memory_limit_mib=memory_limit,
                   ram_known=ram is not None, stuck=stuck if bottleneck == "GPU_STUCK_NO_PRESENT" else None)


def stutter_of(gpu):
    """Returns how even the frames were, from the share of them that stuttered."""
    rate = gpu.get("stutter_rate_pct")
    if rate is None:
        return "UNKNOWN"
    return "SEVERE_STUTTER" if rate > 7.0 else "MICRO_STUTTER" if rate >= 2.0 else "SMOOTH"


def why(verdict, limiter, start_latency, unowned):
    """Returns the sentences that explain a verdict with the numbers behind it, and the counter, the start latency and the
    GPU work with no owner when the recording has them."""
    out = []
    if verdict.idle_share is not None:
        out.append(f"GPU idle share {verdict.idle_share:.0%}; GPU {verdict.gpu_ms:.1f} ms against {verdict.interval_ms:.1f} ms between frames.")
    if verdict.stuck:
        busy = verdict.stuck.get("busy_s")
        out.append(f"The GPU was busy {busy} s in a single {verdict.stuck.get('channel') or 'GPU'} submission and the program did not "
                   "present." if busy is not None else "The GPU had to be recovered and the program did not present.")
    if verdict.bottleneck == "MEMORY_PRESSURE_SUSPECTED":
        basis = f"{MEMORY_RAM_SHARE:.0%} of the RAM" if verdict.ram_known else "the fixed limit"
        out.append(f"Working set {verdict.working_set_mib:.0f} MiB is above {verdict.memory_limit_mib:.0f} MiB ({basis}) with uneven frame times.")
    if isinstance(limiter, dict) and limiter.get("name"):
        out.append(f"The GPU counter that limited most was {limiter['name']} (mean {limiter.get('mean')}).")
    if isinstance(start_latency, (int, float)) and not isinstance(start_latency, bool):
        out.append(f"The GPU took a median {start_latency} ms to start a frame after it was submitted.")
    if unowned:
        out.append(f"{unowned['busy_s']} s of GPU work with no owner are not in this verdict: if they are the program's, the GPU "
                   "works more than it says")
    return out


def recommend(summary, verdict, stalled, paused, unowned):
    """Returns the advice for a verdict, what makes the diagnosis itself doubtful first: `stalled` (work that was never
    presented), `paused` (analysis_advice.pauses) and `unowned` (analysis_advice.unowned_work)."""
    windows = summary.get("template") == "Windows Native Trace"
    gpu = summary.get("gpu") or {}
    advice = _limit_advice(verdict, windows)
    if verdict.too_many_short:
        advice.append("Merge render passes and reduce short encoders to cut the overhead of the translation layer.")
    if verdict.stutter in ("MICRO_STUTTER", "SEVERE_STUTTER"):
        advice.append("Turn on a frame rate cap or vertical sync/VRR to steady the presentation intervals.")
    throttling = gpu.get("throttling_analysis") or {}
    if throttling.get("thermal_throttling_detected"):
        drift_pct = throttling.get("fps_drift_pct", 0)
        advice.append(f"Thermal throttling detected ({drift_pct}% FPS drop): check the fan curves and the cooling of the APU/GPU.")
    advice += _hitch_advice(summary)
    spills = summary.get("shader_spills") or {}
    if spills.get("events"):
        where = f" in {spills['encoders']} encoders" if spills.get("encoders") else ""
        advice.append(f"There are {spills['events']} shader register spills ({spills.get('bytes', 0)} bytes{where}): "
                      "simplify or split the shader that causes them.")
    synced = analysis_advice.display_synced_hz(gpu)
    if synced:
        advice.append(f"The FPS ({gpu['fps_estimate']}) matches a {synced} Hz display and the intervals are regular: "
                      "probably vsync; the GPU has headroom and drops to a lower performance state, so its ms per frame "
                      "rise: compare only runs with the same pace.")
    activity = summary.get("gpu_activity") or {}
    if activity.get("gpu_recovered"):
        n = activity["recoveries"]
        advice.append(f"The GPU recovered {n} {'time' if n == 1 else 'times'} during the recording (the driver's "
                      "recoveryCount): a hang or a command that timed out; the numbers of this recording are not reliable.")
    if (activity.get("split_scenes") or 0) > 0:
        advice.append(f"The driver's SplitSceneCount counter grew by {activity['split_scenes']}: the GPU split "
                      f"{activity['split_scenes']} scenes; the cause is not measured here, compare it between recordings.")
    if verdict.bottleneck == "GPU_STUCK_NO_PRESENT":
        what = (f"A single {verdict.stuck['channel'] or 'GPU'} submission ran {verdict.stuck['busy_s']} s without finishing (probably the "
                "program's: Metal does not attribute it)" if verdict.stuck["busy_s"] is not None else "The GPU had to be recovered")
        advice.insert(0, f"{what} and the program did not present: isolate the translation layer and record 10 s.")
    elif stalled:
        advice.insert(0, f"The program stopped presenting at {gpu['unpresented']['from_s']} s (window covered or "
                         "minimized, or a load that presented nothing): that work does not count as frames and this "
                         "diagnosis only covers the presented frames; record again with the window visible.")
    if paused:
        advice.insert(0, analysis_advice.pause_advice(paused))
    beat = None if verdict.stuck else analysis_advice.periodic_stalls(summary)
    if beat:
        advice.append(analysis_advice.stall_advice(beat))
    if unowned:
        advice.insert(0, analysis_advice.unowned_advice(unowned))
    if verdict.bottleneck == "UNKNOWN":
        advice.append("No GPU activity data in this recording: there is no bottleneck verdict.")
    elif not advice:
        advice.append("Balanced performance; no critical bottlenecks detected.")
    return advice


def _limit_advice(verdict, windows):
    """Returns what to try against the part that limits the run."""
    advice = []
    if verdict.bottleneck == "GPU_BOUND":
        advice.append("The GPU is the limit: lower the render resolution or use dynamic resolution scaling.")
        advice.append("Lower the cost of the heaviest passes, such as post-processing or heavy shaders, and compare again" +
                      ("." if windows else " (perf_diagnose action=passes lists them)."))
    elif verdict.bottleneck == "CPU_SUBMISSION_BOUND":
        if windows:
            advice.append("Reduce how many frames the CPU queues ahead of the GPU (the driver's or the game's pre-render queue) to smooth out the submission.")
        advice.append("Merge draw calls with instancing, or reduce geometry complexity and dynamic objects.")
    elif verdict.bottleneck == "MEMORY_PRESSURE_SUSPECTED":
        advice.append("Hypothesis (bandwidth is not measured): shrink the largest render targets or textures to ease the unified memory.")
        advice.append("Hypothesis: check what the program loads or allocates while it runs (perf_diagnose action=memory on a recording above tier light).")
    return advice


def _hitch_advice(summary):
    """Returns what the most common cause of the hitches asks for, as a list of one sentence or none."""
    top_cause = next(iter((summary.get("hitches") or {}).get("causes") or {}), None)
    return [HITCH_ADVICE[top_cause]] if top_cause in HITCH_ADVICE else []
