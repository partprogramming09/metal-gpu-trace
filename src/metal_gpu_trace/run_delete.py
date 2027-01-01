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
    """Returns {run name, casefolded: the name of the first baseline that lists it}; casefolded because a case-insensitive
    disk holds RunA.json and runa.json as one file."""
    if not os.path.lexists(config.BASELINES):
        return {}
    users = {}
    for name, entry in paths.read_object(config.BASELINES, config.BASELINES.name).items():
        for run in entry.get("runs", ()) if isinstance(entry, dict) and isinstance(entry.get("runs"), list) else ():
            if isinstance(run, str):  # a hand-edited file may hold anything; only names can match a run
                users.setdefault(run.casefold(), name)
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
        try:
            mode = os.lstat(path).st_mode
        except OSError as error:
            raise paths.ToolError(f"could not read {name} ({type(error).__name__}); try again") from None
        if stat.S_ISLNK(mode):
            raise paths.ToolError(f"{name} is a link; perf_runs_delete does not follow links, remove it yourself")
        if not (stat.S_ISREG(mode) or (stat.S_ISDIR(mode) and suffix in (".trace", ".shots", retention.CAPTURE_SUFFIX))) or path.resolve().parent != out:
            raise paths.ToolError(f"{name} is not a file of the recording; nothing was deleted")
        found.append((name, path, stat.S_ISDIR(mode)))
    return found


def take_lock(then="delete", undone="nothing was deleted"):
    """Holds the recording lock the way perf_record.sh takes it (an atomic mkdir holding the owner's pid), so no recording
    starts meanwhile; a recording that holds it first, or a lock left by a killed one, raises ToolError, which names what
    to do `then` and what was left `undone`."""
    try:
        config.LOCK.parent.mkdir(parents=True, exist_ok=True)
        os.mkdir(config.LOCK)
    except OSError:
        raise paths.ToolError(f"a recording is running: wait for it to end, then {then}") from None
    try:
        (config.LOCK / "pid").write_text(str(os.getpid()))
    except OSError as error:  # a full disk must not leave an empty lock that blocks every recording after it
        shutil.rmtree(config.LOCK, ignore_errors=True)
        raise paths.ToolError(f"could not take the recording lock ({type(error).__name__}); {undone}") from None


def tool_perf_runs_delete(runs, dry_run=True):
    """Deletes recordings you no longer need from the runs folder: each run's summary, kept .trace, tables, Chrome trace
    and samplers, or a captured .gputrace (the files named <run>.<known suffix>; a run "a" never touches "a_2" or "a.b"). Use it after perf_runs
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
    runs = [run.removesuffix(retention.CAPTURE_SUFFIX) if isinstance(run, str) and retention.is_our_capture(run, present) else run
            for run in runs]  # a capture is also taken by the file name perf_record answers with
    for run in runs:
        if not isinstance(run, str) or not paths.name_ok(run):
            raise paths.ToolError(f"{shown(run)}: a run name holds only letters, digits, '.', '_' and '-'; take it from perf_runs")
    for run in dict.fromkeys(runs):
        # a captured frame and a recording kept unread have no summary
        kept = run + ".reread" in present and not paths.reserved(run)
        if not kept and not retention.is_our_capture(run + retention.CAPTURE_SUFFIX, present):
            try:
                paths.run_path(run)
            except paths.ToolError as error:
                raise paths.ToolError(f"{shown(run)}: {error}") from None
        if run + ".json" not in present and not kept and not retention.is_our_capture(run + retention.CAPTURE_SUFFIX, present):
            raise paths.ToolError(f"no run {shown(run)}; perf_runs lists them")
        if run.casefold() in users:
            raise paths.ToolError(f"{run} is part of the reference {users[run.casefold()]}; drop that reference first "
                                  "(perf_baseline with another set of runs replaces it)")
        plan.append((run, files_of(run, present, out)))
    names = [name for _, files in plan for name, _, _ in files]
    size = sum(retention.size_of(path) for _, files in plan for _, path, _ in files)
    if not dry_run:
        take_lock()
        try:
            for _, files in plan:
                for name, path, is_dir in reversed(files):  # the summary goes last, so a failed run is still listed
                    try:
                        shutil.rmtree(path) if is_dir else path.unlink()
                    except OSError as error:
                        raise paths.ToolError(f"could not delete {name} ({type(error).__name__}); the runs before it are gone") from None
        finally:
            shutil.rmtree(config.LOCK, ignore_errors=True)
    return {"dry_run": dry_run, "deleted": [run for run, _ in plan], "files": names, "bytes": size}
