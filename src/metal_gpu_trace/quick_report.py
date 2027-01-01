"""The summary of a quick recording (`tier` quick): the frame rate and GPU time macOS 27 keeps of every Metal layer, read with
its own metalperftrace once the program has ended
(or, for perf_attach, while it goes on running). No Instruments: nothing records beside the program but sampler.py.
perf_record.sh runs it as `python -I quick_report.py <runs folder>/<run> --pids 1,2 --name <program>`."""
import argparse
import csv
import datetime
import json
import pathlib
import subprocess
import sys
import tempfile
import time

if __package__ in (None, ""):  # run by path (perf_record.sh does): make the package importable
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from metal_gpu_trace import crash_reports, graphics_stack, metrics, paths, perf_report, perf_report_host  # noqa: E402

TOOL = "/usr/bin/metalperftrace"
SOURCE = "metalperftrace"
KINDS = ("Presented Frame Stats", "Skipped Frame Stats")  # frames that reached the display, and those that did not
TRIES, WAIT_S = 2, 1.5  # the system writes a layer's last numbers a moment after its program ends


def collect(since_ms):
    """Returns the sessions (one per process) that macOS kept since `since_ms`. The files hold every program that drew, so
    they never leave a temporary folder."""
    with tempfile.TemporaryDirectory(prefix="mgt-quick-") as folder:
        ask = lambda *argv: subprocess.run([TOOL, *argv], capture_output=True, text=True, timeout=120)
        done = ask("collect", "--start", f"@{since_ms // 1000}", "--json", folder)
        if done.returncode:
            raise RuntimeError(f"metalperftrace collect failed: {(done.stderr.strip().splitlines() or ['no reason given'])[-1]}")
        sessions = []
        for path in sorted(pathlib.Path(folder).glob("*.atrc")):
            try:
                found = json.loads(ask("overview", "--json", str(path)).stdout)
            except ValueError:
                raise RuntimeError("metalperftrace overview answered no JSON") from None
            sessions += found if isinstance(found, list) else []  # {"error": "No session found"}: nothing drew
        return sessions


def frames_of(layer):
    return sum(layer["Total Session Stats"][kind]["Frame Count"] for kind in KINDS)


def layer_of(sessions, pids):
    """Returns (pid, stats) of the layer of `pids` with the most frames, or None when none of them drew a frame."""
    found = [(session["PID"], layer["Total Session Stats"], frames_of(layer))
             for session in sessions if session.get("PID") in pids for layer in session.get("Layers") or []]
    pid, stats, frames = max(found, key=lambda f: f[2], default=(None, None, 0))
    return (pid, stats) if frames else None


def merged(stats, *path):
    """Returns {"count", "mean", "max"} in ms over the presented and the skipped frames together. There is no median nor
    percentile: macOS keeps none."""
    parts = []
    for kind in KINDS:
        block = stats[kind]
        for key in path:
            block = block.get(key) or {}
        if block.get("Count"):
            parts.append(block)
    count = sum(p["Count"] for p in parts)
    if not count:
        return {"count": 0}
    return {"count": count, "mean": round(sum(p["Total (ms)"] for p in parts) / count, 3),
            "max": round(max(p["Max (ms)"] for p in parts), 3)}


def gpu_block(stats):
    """Returns the summary's `gpu` for the statistics of a layer. What needs each frame's own time (lows, stutter, jitter,
    percentiles, intervals between frames) is absent or null, never estimated."""
    shown, skipped = (stats[kind]["Frame Count"] for kind in KINDS)
    active = stats["Time Active (sec)"]
    glass = stats["Frame-On-Glass Interval Stats"]
    return {"source": SOURCE, "frames": shown + skipped, "on_glass_frames": shown, "measured_s": round(active, 3),
            "fps_estimate": round((shown + skipped) / active, 1) if active > 0 else None,
            "frame_gpu_ms": merged(stats, "On-GPU Walltime Stats"), "frame_interval_ms": {"count": 0},
            "on_glass_interval_ms": {"count": glass["Count"], "mean": round(glass["Average (ms)"], 3),
                                     "max": round(glass["Max (ms)"], 3)} if glass["Count"] else {"count": 0},
            "drawable_wait_ms": merged(stats, "Next Drawable Wait Walltime Stats"),
            "command_buffers": sum(stats[kind]["Command Buffer Count"] for kind in KINDS),
            **{key: None for key in metrics.PACING_KEYS if key != "fps_estimate"}}


def device_pct(agx, stats, launched):
    """Returns the mean GPU use while the layer drew, from the sampler's file: a program that takes long to start (Wine)
    would otherwise hide what another one used. None without the file, the layer's dates or a sample between them."""
    try:
        first, last = (datetime.datetime.fromisoformat(stats[key]).timestamp() - launched / 1000 for key in ("Start Date", "End Date"))
        with open(agx, encoding="utf-8") as lines:
            used = [float(row["device_pct"]) for row in csv.DictReader(lines) if row["device_pct"] and first <= float(row["time_s"]) <= last]
    except (OSError, KeyError, TypeError, ValueError):
        return None
    return sum(used) / len(used) if used else None


def why_no_frame(run, name):
    """What is known of a program under Wine that left no frame, for the error."""
    if name != "wine":
        return ""
    found = graphics_stack.read(run)
    said = f"; it went {' > '.join(found['chain'])}" if found else ""
    if not found or "opengl" in found["chain"]:
        said += "; under Wine the layer must draw with Metal, as DXMT does: Wine's own Direct3D draws with OpenGL"
    log = run.with_name(f"{run.name}.wine.log")
    caught = crash_reports.wine_unhandled(log.read_text(errors="replace").splitlines()) if log.is_file() else None
    return said + (f"; Wine caught an unhandled {caught['reports'][0]['exception']}" if caught else "")


def summarize(run, pids, name, arguments="", duration_s=0.0, ended=None, sleep=time.sleep):
    """Writes the summary of the recording whose sampler files are `run`.*.csv and returns it. Raises RuntimeError when
    macOS kept no frame of `pids`."""
    run = pathlib.Path(run)
    launched = int(run.with_name(f"{run.name}.t0").read_text())
    for left in range(TRIES - 1, -1, -1):
        found = layer_of(collect(launched), set(pids))
        if found or not left:
            break
        sleep(WAIT_S)
    if not found:
        raise RuntimeError("macOS kept no frame of the program: it drew none with Metal, ended within a second, or stopped "
                           "drawing because its window was hidden or the screen locked"
                           f" (how it ended: {ended or 'unknown'}){why_no_frame(run, name)}")
    pid, stats = found
    device = {"platform": "macOS", **perf_report_host.this_mac()}
    summary = {"schema_version": metrics.SCHEMA_VERSION, "label": run.name,
               "process": {"name": name, "pid": str(pid), "termination-reason": ended,
                           "arguments": metrics.public_arguments(arguments)},
               "device": device, "template": None, "duration_s": round(duration_s, 3),
               "machine": perf_report_host.machine_info(device), "started_unix_ms": launched, "gpu": gpu_block(stats)}
    perf_report.add_samples(summary, run.with_name(f"{run.name}.trace"), launched)
    gpu = summary["gpu"]
    # the program's share of the time, as gpu_idle gives it to an Instruments run
    timed = gpu["frame_gpu_ms"]
    idle = {"idle_share": max(0.0, 1 - timed["mean"] * timed["count"] / 1000 / gpu["measured_s"])} if timed["count"] and gpu["measured_s"] else None
    used = device_pct(run.with_name(f"{run.name}.agx.csv"), stats, launched)
    noisy = perf_report_host.noisy_environment(summary.get("gpu_activity") if used is None else {"device_pct": {"mean": used}}, idle)
    if noisy:
        summary["noisy_environment"] = noisy["flag"]
        if noisy["flag"]:
            summary["noisy_basis"] = {k: v for k, v in noisy.items() if k != "flag"}
    log = run.with_name(f"{run.name}.wine.log")
    if log.is_file() and (caught := crash_reports.wine_unhandled(log.read_text(errors="replace").splitlines())):
        summary["wine_crash"] = caught
    summary["common"] = metrics.common_block(summary)
    paths.write_file(run.with_name(f"{run.name}.json"), json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run")
    parser.add_argument("--pids", type=lambda text: [int(pid) for pid in text.split(",") if pid], required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--arguments", default="")
    parser.add_argument("--duration", type=float, default=0.0)
    parser.add_argument("--ended")
    args = parser.parse_args()
    try:
        summary = summarize(args.run, args.pids, args.name, args.arguments, args.duration, args.ended)
    except (paths.ToolError, ValueError, KeyError, TypeError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"metalperftrace's answer lacks {error}" if isinstance(error, (KeyError, TypeError)) else str(error))
    print(json.dumps({k: summary.get(k) for k in ("gpu", "process_rss_mib", "process_footprint_mib")}, indent=2))


if __name__ == "__main__":
    main()
