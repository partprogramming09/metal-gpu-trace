"""perf_runs_delete: removes recordings from the runs folder, only the files each run owns, never through a link."""
import os
import shutil
import stat

from metal_gpu_trace import config, paths, retention

MAX_RUNS = 50


def shown(value):
    """Returns `value` as short text for an error message."""
    return repr(value)[:60]


def baseline_users():
    """Returns {run: the name of the first baseline that lists it}."""
    if not os.path.lexists(config.BASELINES):
        return {}
    users = {}
    for name, entry in paths.read_object(config.BASELINES, config.BASELINES.name).items():
        for run in entry.get("runs", ()) if isinstance(entry, dict) and isinstance(entry.get("runs"), list) else ():
            users.setdefault(run, name)
    return users


def files_of(run, present, out):
    """Returns [(name, path, is_dir)] for the files of `run` that exist in the runs folder; `present` is its exact listing,
    so a case-insensitive disk never matches another run's file. A link, a special file or a path that resolves outside the
    folder raises ToolError."""
    found = []
    for suffix in retention.RUN_SUFFIXES:
        name = run + suffix
        if name not in present:
            continue
        path = out / name
        mode = os.lstat(path).st_mode
        if stat.S_ISLNK(mode):
            raise paths.ToolError(f"{name} is a link; perf_runs_delete does not follow links, remove it yourself")
        if not (stat.S_ISREG(mode) or (stat.S_ISDIR(mode) and suffix == ".trace")) or path.resolve().parent != out:
            raise paths.ToolError(f"{name} is not a file of the recording; nothing was deleted")
        found.append((name, path, stat.S_ISDIR(mode)))
    return found


def tool_perf_runs_delete(runs, dry_run=True):
    """Deletes recordings you no longer need from the runs folder: each run's summary, kept .trace, tables, Chrome trace
    and samplers (the files named <run>.<known suffix>; a run "a" never touches "a_2" or "a.b"). Use it after perf_runs
    has shown what is there; keep every run a reference (perf_baseline) lists. It changes disk only when dry_run is
    false; the default true changes nothing and lists what would go. All names are checked first: one unknown,
    invalid, linked or reference-bound run, or a recording in progress, refuses the whole call and deletes nothing.
    Returns {"dry_run", "deleted": the runs (those that would go on a dry run), "files": their file names, "bytes": the
    size of those files}."""
    if not isinstance(dry_run, bool):
        raise paths.ToolError("dry_run is true or false")
    if not isinstance(runs, list) or not 1 <= len(runs) <= MAX_RUNS:
        raise paths.ToolError(f"runs is a list of 1 to {MAX_RUNS} run names from perf_runs")
    if os.path.lexists(config.LOCK):
        raise paths.ToolError("a recording is running: wait for it to end, then delete")
    out = config.OUT.resolve()
    present = set(os.listdir(out)) if out.is_dir() else set()
    users = baseline_users()
    plan = []
    for run in dict.fromkeys(runs):
        try:
            paths.run_path(run)
        except paths.ToolError as error:
            raise paths.ToolError(f"{shown(run)}: {error}") from None
        if run + ".json" not in present:
            raise paths.ToolError(f"no run {shown(run)}; perf_runs lists them")
        if run in users:
            raise paths.ToolError(f"{run} is part of the reference {users[run]}; drop that reference first "
                                  "(perf_baseline with another set of runs replaces it)")
        plan.append((run, files_of(run, present, out)))
    names = [name for _, files in plan for name, _, _ in files]
    size = sum(retention.size_of(path) for _, files in plan for _, path, _ in files)
    if not dry_run:
        for _, files in plan:
            for name, path, is_dir in reversed(files):  # the summary goes last, so a failed run is still listed
                try:
                    shutil.rmtree(path) if is_dir else path.unlink()
                except OSError as error:
                    raise paths.ToolError(f"could not delete {name} ({type(error).__name__}); the runs before it are gone") from None
    return {"dry_run": dry_run, "deleted": [run for run, _ in plan], "files": names, "bytes": size}
