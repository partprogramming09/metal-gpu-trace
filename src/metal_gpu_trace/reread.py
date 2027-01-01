"""Reading again a recording that perf_record.sh kept because its reading failed (`metal-gpu-trace reread RUN`)."""
import os
import shutil
import subprocess
import sys

from metal_gpu_trace import config, paths, retention, run_delete


def what_to_read(run, note):
    """Returns (keep, env, options) from <run>.reread. A runs folder may come from a clone or a download, so
    only the options perf_record.sh writes reach perf_report.py (never another --out or --label)."""
    fields = paths.read_text(note).split("\0")
    if len(fields) >= 6 and fields[-1] == "":
        wine, prefix, keep, instruments, dlls, *options = fields[:-1]
        known = all(o in ("--no-memory", "--no-tables") or o.startswith("--arguments=")
                    or (o.startswith("--pids=") and all(p.isdigit() for p in o[7:].split(","))) and (not o.startswith("--pids=") or o.isascii()) for o in options)
        if keep in ("0", "1") and known:
            env = {"PERF_WINE_DIR": wine, "PERF_WINE_PREFIX": prefix, "PERF_INSTRUMENTS": instruments}
            return keep, env | ({"WINEDLLPATH": dlls} if dlls else {}), options
    raise paths.ToolError(f"{run}.reread is not as a recording writes it; nothing was read")


def reread(run):
    """Reads <run>.trace again with what <run>.reread says and writes its summary; returns {"run", "summary"}. As after
    a recording, the .trace then goes unless KEEP_TRACE=1 was set. The summary lacks what only a live recording knows:
    the layer, tier and context. When the reading fails, everything stays and ToolError says why."""
    if not paths.name_ok(run) or paths.reserved(run):
        raise paths.ToolError("a run name holds only letters, digits, '.', '_' and '-'; take it from the message that kept it")
    trace, note = config.OUT / f"{run}.trace", config.OUT / f"{run}.reread"
    if not trace.is_dir() or trace.is_symlink() or not note.is_file() or note.is_symlink():
        raise paths.ToolError(f"no kept recording {run}: reread takes one whose reading failed")
    if (config.OUT / f"{run}.json").exists():  # a failed reading would delete it
        raise paths.ToolError(f"{run}.json is already there; move it away to read {run}.trace again")
    run_delete.take_lock("read this one", "nothing was read")  # neither a recording nor perf_runs_delete meanwhile
    try:
        keep, env, options = what_to_read(run, note)
        done = subprocess.run([sys.executable, "-I", str(config.PACKAGE_DIR / "perf_report.py"), str(trace), "--label", run,
                               "--out", str(config.OUT), *options], capture_output=True, text=True,
                              env=dict(os.environ, **env))
        if done.returncode:
            for suffix in retention.READ_OUTPUTS:
                (config.OUT / f"{run}{suffix}").unlink(missing_ok=True)
            lines = done.stderr.strip().splitlines()
            raise paths.ToolError(f"{run}.trace could not be read and stays: {lines[-1] if lines else done.returncode}")
        for suffix in (".reread", ".validation.log", ".wine.log", ".modules.txt", ".closing"):
            (config.OUT / f"{run}{suffix}").unlink(missing_ok=True)
        if keep != "1" and os.environ.get("KEEP_TRACE") != "1":
            shutil.rmtree(trace)
    finally:
        shutil.rmtree(config.LOCK, ignore_errors=True)
    return {"run": run, "summary": f"{run}.json"}
