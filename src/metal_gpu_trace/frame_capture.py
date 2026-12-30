"""Capturing two frames in a row of a program into a .gputrace with Apple's gpucapture (macOS 27), from outside the program.

Entrance: a program to launch. Exit: <label>_YYYYMMDD-HHMMSS.gputrace in the runs folder, which capture_read reads.
The variable that lets gpucapture in loads Apple's capture layer into the program, so a captured run is never a timed
one: this module records no times."""
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from metal_gpu_trace import call_context, config, metrics, paths, perf_report_host, preflight, recording, retention, run_delete, run_identity, traces

ALLOW = "MTL_CAPTURE_ENABLED=1"
MARK = "METAL_TRACE_CAPTURE_ID"  # in the environment of the launched program and what it starts, to tell them from others
START_S = 90   # for the first frame: a new Wine prefix takes most of a minute
# a frame starts and ends when a window shows a picture: a layer that shows it from another queue (D3D12) has by then
# sent the work of the next one, so one frame alone may hold no draw of the scene; two always hold one whole
FRAMES = 2
CAPTURE_S = 180  # writing them; 1.7 GB took 2 s on an M1 Pro
MIN_FREE_GB = 5  # a frame of a small D3D11 test program took 1.7 GB
STOP_FREE_GB = 3  # it writes about 1 GB a second, and one GPTK capture in eight grew to 13 GB instead of 2
STEP_S = 0.5
SAMPLE_S = 1  # how long the windows are watched to tell which one draws
SAMPLES = 3  # tries, for a program that pauses or a question gpucapture leaves unanswered
SURFACE = re.compile(r"\s*(\d+)\s+Layer\s+(.*?)\s+(?:nan|[\d.]+)\s+(\d+)\s*")
TEMPORARY = re.compile(r".+_\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d-\d+_p(\d{1,10})\.gputrace")
USER_TEMP = 65537  # _CS_DARWIN_USER_TEMP_DIR, which os.confstr_names lacks
CAPTURABLE = re.compile(r"\s*(\d+)\s+\d+\s+.*?\s+(?:nan|[\d.]+)\s*")  # a row that ends in [non-debuggable] does not match


def ask(*args, timeout=20):
    """Runs gpucapture and returns what it printed, None when it gave no answer in time."""
    try:
        return subprocess.run(["gpucapture", *args], capture_output=True, text=True, errors="replace",
                              timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return None


def started_by(group, mark):
    """Returns the pids of the live processes the launch started: those of its process group (Wine's loader wipes the
    environment ps shows) and those with `mark` in their environment (a child that left the group keeps it). None when
    ps fails three times: launchd (pid 1) always runs, so a list without it is a failure and not "none left"."""
    for _ in range(3):
        try:
            listed = subprocess.run(["ps", "-Axww", "-E", "-o", "pid=,pgid=,stat=,command="], capture_output=True,
                                    text=True, errors="replace", timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            listed = ""
        rows = [(row, f"{MARK}={mark}" in line) for line in listed.splitlines() if len(row := line.split(None, 3)) > 2]
        if any(row[0] == "1" for row, _ in rows):
            return {int(row[0]) for row, has_mark in rows
                    if (has_mark or row[1] == str(group)) and not row[2].startswith("Z")}
        time.sleep(0.2)
    return None


def in_prefix(pid, prefix):
    """Returns whether process `pid` runs in the Wine prefix `prefix`: each process of a prefix maps files of its
    wineserver's folder, named after the disk and inode of the prefix. A game its launcher starts in a new console has
    a process group of its own and is told only by this."""
    try:
        prefix = os.stat(prefix)
        opened = subprocess.run(["/usr/sbin/lsof", "-a", "-d", "txt", "-Fn", "-p", str(pid)], capture_output=True, text=True,
                                errors="replace", timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return f"/server-{prefix.st_dev:x}-{prefix.st_ino:x}/" in opened


def ended(proc, mark, wine, env):
    """Returns whether the program and all it started are gone; under Wine, whether its prefix's wineserver is too."""
    if proc.poll() is None or started_by(proc.pid, mark) != set():
        return False
    if wine == "native":
        return True
    try:  # signal 0 stops nothing: the exit status says whether a wineserver runs
        return subprocess.run([str(pathlib.Path(wine) / "bin" / "wineserver"), "-k0"], env=env, capture_output=True,
                              timeout=10).returncode != 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def surfaces(group, mark, prefix):
    """Returns {(pid, boundary id): (label, frames so far)} of the windows the launched processes draw to with Metal, None
    when a question went unanswered; `prefix` is None for a native program."""
    ours, listed, found = started_by(group, mark), ask("list"), {}
    if ours is None or listed is None:
        return None
    for pid in {int(row[1]) for line in listed.splitlines() if (row := CAPTURABLE.fullmatch(line))}:
        if pid in ours or (prefix and in_prefix(pid, prefix)):
            boundaries = ask("boundaries", "--pid", str(pid))
            if boundaries is None:
                return None
            for line in boundaries.splitlines():
                if layer := SURFACE.fullmatch(line):
                    found[pid, int(layer[1])] = (layer[2], int(layer[3]))
    return found


def rest(seconds):
    """Sleeps `seconds`, or raises ToolError as soon as the call is cancelled."""
    end = time.monotonic() + seconds
    while True:
        if call_context.cancelled():
            raise paths.ToolError("the capture was cancelled; nothing was saved")
        if (left := end - time.monotonic()) <= 0:
            return
        time.sleep(min(STEP_S, left))


def drawing(proc, mark, seconds, wine, env):
    """Waits for the program's first frame, lets it draw for `seconds` and returns (pid, boundary id, label) of the
    window that drew the most frames in the last second: a launcher's window that stays behind draws none."""
    end = time.monotonic() + START_S
    prefix = None if wine == "native" else env["WINEPREFIX"]
    call_context.progress(0, seconds + 2, "waiting for the program's first frame")
    while not any(count for _, count in (surfaces(proc.pid, mark, prefix) or {}).values()):
        if ended(proc, mark, wine, env):
            raise paths.ToolError(f"the program ended (exit {proc.returncode}) before it drew a frame with Metal; check "
                                  "that it starts (under Wine: the Wine build, the prefix and the program's own log)")
        if time.monotonic() > end:
            raise paths.ToolError(f"no Metal frame in {START_S} s: the program shows no window, draws with something "
                                  "else (OpenGL, the CPU), or is signed so that macOS lets nobody capture it")
        rest(STEP_S)
    call_context.progress(1, seconds + 2, f"drawing for {seconds} s before the capture")
    rest(seconds)
    before = surfaces(proc.pid, mark, prefix)
    for _ in range(SAMPLES):
        rest(SAMPLE_S)
        after = surfaces(proc.pid, mark, prefix)
        # only a window seen both times: the total of one that a failed question hid would pass for a second's work
        drew = {key: after[key][1] - before[key][1] for key in after if key in before} if before and after else {}
        best = max(drew, key=drew.get, default=None)
        if best and drew[best] > 0:
            return (*best, after[best][0])
        before = after
    raise paths.ToolError(f"the program ended or stopped drawing within {seconds} s of its first frame; "
                          "keep its window visible, or pass fewer seconds")


def capture(pid, boundary, out):
    """Captures the next FRAMES frames of `boundary` into `out`, or raises ToolError."""
    with tempfile.TemporaryFile("w+") as log:
        proc = subprocess.Popen(["gpucapture", "start", "--pid", str(pid), "--boundary", str(boundary), "--count",
                                 str(FRAMES), "--output", str(out)], stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        end, why = time.monotonic() + CAPTURE_S, None
        try:
            while proc.poll() is None:
                rest(STEP_S)
                if time.monotonic() > end:
                    why = f"the frames were not captured in {CAPTURE_S} s; keep the program's window visible"
                elif preflight.free_gb(config.OUT) < STOP_FREE_GB:
                    why = f"the capture was stopped with less than {STOP_FREE_GB} GB of disk free; nothing was saved"
                if why:
                    raise paths.ToolError(why)
        finally:
            if proc.poll() is None:
                ask("stop", "--pid", str(pid))
                proc.kill()
                proc.wait()
        if proc.returncode or not out.exists():
            log.seek(0)
            said = [line.strip() for line in log.read().replace("\r", "\n").splitlines() if line.strip()]
            errors = [line for line in said if "error" in line.lower()] or said or ["it said nothing"]
            raise paths.ToolError(f"gpucapture saved no frame: {errors[-1].replace(str(out), out.name)[:200]}")


def temporary(pid, env):
    """Returns the captures of process `pid` in the temporary folder: Apple's layer writes there, gpucapture copies the
    file to where it was asked and leaves the first one for good. Named <program>_<date>_<time>_p<pid>.gputrace."""
    folders = {pathlib.Path(folder).resolve() for folder in (env.get("TMPDIR"), os.confstr(USER_TEMP)) if folder}
    return {path for folder in folders if folder.is_dir() for path in folder.iterdir()
            if (name := TEMPORARY.fullmatch(path.name)) and int(name[1]) == pid and not path.is_symlink()}


def stop(proc, mark, wine, env):
    """Stops the program and everything it started; under Wine, every program of its prefix, as a recording does."""
    if wine != "native":
        try:
            subprocess.run([str(pathlib.Path(wine) / "bin" / "wineserver"), "-k"], env=env, capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass  # what is left is stopped below
    for sent in (signal.SIGTERM, signal.SIGKILL):
        left = started_by(proc.pid, mark)
        # without an answer from ps the group (a negative number) is all that is known
        for pid in (-proc.pid,) if left is None else left:
            try:
                os.kill(pid, sent)
            except (ProcessLookupError, PermissionError):
                pass
        end = time.monotonic() + 3
        while (left := started_by(proc.pid, mark)) != set() and time.monotonic() < end:
            time.sleep(0.2)
            proc.poll()  # takes in the launched process once it ends
        if left == set():
            break
    proc.poll()


# stops the program when the server dies before `stop` runs: $1 the server, $2 the program's group, $3 wineserver or "".
# It leaves as soon as the group is gone: a fixed sleep outlived it, and by then the number could be another program's
GUARD = """while kill -0 "$1" 2>/dev/null; do sleep 1; done
[ -z "$3" ] || "$3" -k
kill -TERM -"$2" 2>/dev/null || exit 0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do sleep 0.2; kill -0 -"$2" 2>/dev/null || exit 0; done
kill -KILL -"$2" 2>/dev/null"""


def guard(group, wine, env):
    """Starts the process that stops the program should this server be killed, and returns it. It goes without MARK: where
    ps shows the environment of system programs (SIP off) it would pass for a program that never ends."""
    server = "" if wine == "native" else str(pathlib.Path(wine) / "bin" / "wineserver")
    return subprocess.Popen(["/bin/sh", "-c", GUARD, "guard", str(os.getpid()), str(group), server],
                            env={name: value for name, value in env.items() if name != MARK}, start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def owner_is_dead():
    """Returns True when the recording lock names a process that is gone; a lock without a pid may be just being taken."""
    try:
        owner = (config.LOCK / "pid").read_text().strip()
    except OSError:
        return False
    return owner.isascii() and owner.isdigit() and len(owner) <= 10 and not preflight.process_alive(int(owner))


def clear_dead_lock():
    """Removes the recording lock of a killed recording, under the same second lock as perf_record.sh, so that two
    recordings that find it cannot both take it."""
    if not owner_is_dead():
        return
    takeover = config.LOCK.with_name(config.LOCK.name + ".takeover")
    try:
        os.mkdir(takeover)
    except OSError:
        return
    try:
        if owner_is_dead():
            shutil.rmtree(config.LOCK, ignore_errors=True)
    finally:
        os.rmdir(takeover)


def check_ready(wine, command, workdir):
    """Raises ToolError, with what to do, at the first thing that would make the capture fail."""
    if sys.platform == "win32" or not shutil.which("gpucapture"):
        raise paths.ToolError("action=capture needs Apple's gpucapture, part of macOS 27 and later")
    if problem := preflight.program_problem(wine, command):
        raise paths.ToolError(problem)
    if not os.path.isdir(workdir):
        raise paths.ToolError(f"workdir is not a folder: {pathlib.Path(workdir).name}")
    try:
        recording.check_env(os.environ.get("PERF_ENV", ""))
    except paths.ToolError as error:
        raise paths.ToolError(f"PERF_ENV, in the server's environment: {error}") from None
    if os.environ.get("METAL_TRACE_ALLOW_LOCKED") != "1" and perf_report_host.screen_locked() is True:
        raise paths.ToolError(preflight.SCREEN_LOCKED)
    given = (os.environ.get("PERF_MIN_FREE_GB") or "").strip()
    need = int(given) if given.isascii() and given.isdigit() else MIN_FREE_GB
    if (free := preflight.free_gb(config.OUT)) < need:
        raise paths.ToolError(f"not enough free disk on the runs folder: {free} GB free, {need} GB needed "
                              "(PERF_MIN_FREE_GB overrides)")


def environment(wine, prefix, program_env, mark):
    """Returns the environment of the program: the one a recording gives it, the capture permission and the mark."""
    env = dict(os.environ)
    if wine != "native":
        own = env.get("WINEDLLOVERRIDES")
        env.update(WINEPREFIX=str(prefix), WINEDEBUG="-all", WINEDLLOVERRIDES=f"{own + ';' if own else ''}mscoree=;mshtml=")
    pairs = f"{os.environ.get('PERF_ENV', '')} {program_env} {ALLOW} {MARK}={mark}".split()
    return env | dict(pair.split("=", 1) for pair in pairs)


def tool_perf_capture(label, program=None, seconds=5, wine=None, prefix=None, workdir=None, args="", workload=None,
                      api=None, dim=None, env="", example=None, size=None):
    """Launches a program, lets it draw for `seconds`, captures two frames in a row into <label>_YYYYMMDD-HHMMSS.gputrace and stops
    the program (under Wine, every program of the prefix). Measures no times: Apple's capture layer slows the program."""
    if not paths.name_ok(label, 100):
        raise paths.ToolError("label holds up to 100 letters, digits, '.', '_' and '-'")
    wait = preflight.whole_seconds(seconds)
    if wait is None or not 1 <= wait <= 600:
        raise paths.ToolError("seconds is a whole number from 1 to 600 with action=capture")
    command, wine, prefix, workdir, program_env, layer = recording.program_of(
        program, wine, prefix, workdir, args, env, workload, api, dim, example, size)
    if wine != "native":  # the program starts in `workdir`, where a relative path would name something else
        wine, prefix = os.path.abspath(os.path.expanduser(wine)), os.path.abspath(prefix)
    check_ready(wine, command, workdir)
    config.OUT.mkdir(parents=True, exist_ok=True)
    clear_dead_lock()
    run_delete.take_lock("capture", "nothing was captured")
    proc = watcher = out = pid = None
    before = set()
    saved = False
    mark = uuid.uuid4().hex
    try:
        layer = layer or run_identity.layer_of(wine, prefix, program_env, pathlib.Path(workdir, command[0]))
        env = environment(wine, prefix, program_env, mark)
        launch = command if wine == "native" else [str(pathlib.Path(wine) / "bin" / "wine"), *command]
        try:
            proc = subprocess.Popen(launch, cwd=workdir, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            raise paths.ToolError(f"{pathlib.Path(command[0]).name} did not start ({error.strerror})") from None
        watcher = guard(proc.pid, wine, env)
        pid, boundary, surface = drawing(proc, mark, wait, wine, env)
        before = temporary(pid, env)  # of a process that had this number before
        out = config.OUT / f"{label}_{time.strftime('%Y%m%d-%H%M%S')}.gputrace"
        call_context.progress(wait + 1, wait + 2, "capturing two frames")
        capture(pid, boundary, out)
        read = traces.tool_capture_summary(out)
        saved = True
    finally:
        if proc:
            stop(proc, mark, wine, env)
        if out and not saved:  # once the program is gone: Apple's layer writes the file from inside it
            shutil.rmtree(out, ignore_errors=True)
        for path in temporary(pid, env) - before if pid else ():
            shutil.rmtree(path, ignore_errors=True)
        if watcher:
            watcher.kill()
            watcher.wait()
        recording.free_lock(os.getpid())
    answer = {"capture": out.name, "mib": round(retention.size_of(out) / 2**20, 1),
              "layer": metrics.layer_label(layer), "surface": None if surface == "(null)" else surface,
              "records": read["records"],  # no counts of draws or buffers: the reader misses several of their call ids
              "hint": "read it with capture_read: action=summary, or action=passes for the pass and draw of a fault"}
    if config.MAX_DISK_MB and not preflight.recording_running():
        removed = retention.prune_to_quota(config.OUT, config.MAX_DISK_MB, out.stem)
        if removed["removed"]:
            answer["retention"] = removed
    return answer
