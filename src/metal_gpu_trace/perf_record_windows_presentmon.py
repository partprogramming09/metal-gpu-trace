"""PresentMon for the Windows recording engine: where it is installed, reading its CSV, and the pacing numbers from its
frame intervals. Part of perf_record_windows, which re-exports these names."""
import csv
import math
import os
import pathlib
import shutil
import statistics

from metal_gpu_trace import metrics, perf_report_frames


def presentmon_dir(environ=None):
    """Returns the directory presentmon_install saves PresentMon in: %LOCALAPPDATA%\\metal-gpu-trace, read from
    `environ` (the caller's environment) and not from the process's own."""
    environ = os.environ if environ is None else environ
    return pathlib.Path(environ.get("LOCALAPPDATA", "~")).expanduser() / "metal-gpu-trace"


def find_presentmon(environ=None, which=None):
    """Returns the path of Intel's PresentMon console application, or None: $PRESENTMON_EXE, then
    %LOCALAPPDATA%\\metal-gpu-trace\\PresentMon*.exe, then PATH. `environ` and `which` default to the process's own,
    so a caller that passes its own environment (preflight's report, a test) is obeyed."""
    environ = os.environ if environ is None else environ
    which = shutil.which if which is None else which
    explicit = environ.get("PRESENTMON_EXE")
    if explicit:
        return explicit if pathlib.Path(explicit).is_file() else None
    cache = presentmon_dir(environ)
    for candidate in sorted(cache.glob("PresentMon*.exe"), reverse=True):
        return str(candidate)
    return which("PresentMon") or which("PresentMon-x64")


def read_presentmon_csv(path):
    """Returns (intervals_ms, gpu_ms) from a PresentMon CSV: MsBetweenPresents per frame, and MsGPUTime when the
    column exists and is positive (None for a frame without it)."""
    intervals, gpu = [], []
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                try:
                    interval = float(row["MsBetweenPresents"])
                except (KeyError, TypeError, ValueError):
                    continue
                if interval <= 0:
                    continue
                intervals.append(interval)
                try:
                    value = float(row.get("MsGPUTime") or 0)
                except ValueError:
                    value = 0.0
                gpu.append(value if value > 0 else None)
    except OSError:
        pass
    return intervals, gpu


def _finite_float(raw):
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def read_presentmon_extras(path):
    """Returns GPU/CPU busy and wait lists (ms) and PresentMode strings from a PresentMon CSV."""
    out = {"gpu_busy_ms": [], "gpu_wait_ms": [], "cpu_busy_ms": [], "cpu_wait_ms": [], "present_modes": []}
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                interval = _finite_float(row.get("MsBetweenPresents"))
                if interval is None or interval <= 0:
                    continue
                for busy_col, wait_col, busy_key, wait_key in (
                    ("MsGPUBusy", "MsGPUWait", "gpu_busy_ms", "gpu_wait_ms"),
                    ("MsCPUBusy", "MsCPUWait", "cpu_busy_ms", "cpu_wait_ms"),
                ):
                    busy = _finite_float(row.get(busy_col))
                    if busy is not None and busy > 0:
                        out[busy_key].append(busy)
                        wait = _finite_float(row.get(wait_col))
                        # PresentMon writes 0 when it did not measure, so wait=0 is only real if busy is real.
                        if wait is not None and wait >= 0:
                            out[wait_key].append(wait)
                mode = (row.get("PresentMode") or "").strip()
                out["present_modes"].append(mode or "unknown")
    except OSError:
        pass
    return out


def presentmon_block(extras):
    """Returns the summary's `presentmon` block from read_presentmon_extras, or None when no frame was read. It stays
    beside `gpu_noise`, never in `common`: Metal System Trace has no equal for busy, wait or present mode."""
    modes = extras["present_modes"]
    if not modes:
        return None
    return {
        **{key: metrics.stats(extras[key]) for key in ("gpu_busy_ms", "gpu_wait_ms", "cpu_busy_ms", "cpu_wait_ms")},
        "present_mode_share": {m: round(modes.count(m) / len(modes), 4) for m in dict.fromkeys(modes)},
        "source": "presentmon-csv",
    }


def compute_precision_telemetry(gaps, totals):
    """Returns FPS, 1% and 0.1% lows, stutter rate, jitter and throttling drift from frame intervals (ms, start to
    start) and GPU ms per frame, as perf_report_frames.frame_pacing computes them, with None for what cannot be judged."""
    pacing = perf_report_frames.frame_pacing(gaps, totals)
    med = statistics.median(gaps) if gaps else 0
    fps = round(1000.0 / med, 1) if med > 0 else None
    return {
        "fps_estimate": fps,
        "fps_1pct_low": pacing.get("fps_1pct_low"),
        "fps_01pct_low": pacing.get("fps_01pct_low"),
        "stutter_rate_pct": pacing.get("stutter_rate_pct"),
        "frame_jitter_ms": pacing.get("frame_jitter_ms"),
        "throttling_analysis": pacing.get("throttling_analysis") or {
            "thermal_throttling_detected": None, "fps_initial": fps, "fps_final": fps, "fps_drift_pct": None},
    }
