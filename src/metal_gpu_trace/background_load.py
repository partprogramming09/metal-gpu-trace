"""Loads the machine on purpose while a recording runs: busy children (cpu, memory, disk) that die with their parent."""
import json
import os
import subprocess
import sys
import threading
import time

KINDS = ("cpu", "memory", "disk")
STOP_WAIT_S = 5
MAX_SECONDS = 86400  # the child refuses longer; a recording is at most 3600 s
MIB = 1 << 20
DISK_MIB_ENV = "METAL_TRACE_LOAD_DISK_MIB"  # a test hook: the size of the disk child's file, default 1024


def check(value):
    """Returns `value` (None or a list of 1 to 3 distinct kinds) as a list sorted in KINDS order, or raises ToolError."""
    from metal_gpu_trace import paths
    if value is None or value == []:
        return []
    if (not isinstance(value, list) or not 1 <= len(value) <= len(KINDS) or len(set(map(str, value))) != len(value)
            or any(kind not in KINDS for kind in value)):
        raise paths.ToolError("background_load is a list of distinct kinds: cpu, memory, disk")
    return sorted(value, key=KINDS.index)


class Handle:
    """The children started for one recording and, once stopped, what they reported."""

    def __init__(self):
        self.children = []  # (kind, Popen)
        self.job = None  # Windows Job Object handle
        self.result = None


def _job_object():
    """Returns a Windows Job Object that kills its processes when its last handle closes, or None when ctypes fails."""
    try:
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in ("a", "b", "c", "d", "e", "f")]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # 9: extended limits
            kernel32.CloseHandle(job)
            return None
        return job
    except (ImportError, AttributeError, OSError):
        return None


def _assign(job, proc):
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.windll.kernel32
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle)))


def start(kinds, seconds=None):
    """Starts one child per kind (cpu: one busy loop per core but two, at least one) and returns a Handle for `stop`.
    A child holds its stdin pipe open to us and exits when it closes, so none outlives this process, even on SIGKILL.
    With `seconds` a child stops loading when they are up and waits idle for `stop`, so the read-back after a recording
    runs unloaded."""
    from metal_gpu_trace import paths
    kinds = check(kinds)
    if seconds is not None and (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                                or not 0 < seconds < MAX_SECONDS):  # NaN fails the range test too
        raise paths.ToolError(f"background_load seconds is a number above 0 and below {MAX_SECONDS}")
    handle, plan = Handle(), []
    for kind in kinds:
        plan += [kind] * (max(1, (os.cpu_count() or 1) - 2) if kind == "cpu" else 1)
    windows = sys.platform == "win32"
    if windows:
        handle.job = _job_object()
    try:
        for kind in plan:
            extra = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if windows else {"start_new_session": True})
            proc = subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), kind, *([str(float(seconds))] if seconds is not None else [])], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **extra)
            handle.children.append((kind, proc))
            if handle.job:
                try:
                    _assign(handle.job, proc)
                except (ImportError, AttributeError, OSError, ValueError):
                    pass  # the stdin pipe still ends the child; the job is the second line
    except OSError as error:
        stop(handle)
        raise paths.ToolError("the background load could not start") from error
    except BaseException:  # any other failure (or ^C) midway must not leave the started children loading
        stop(handle)
        raise
    return handle


def _reap(proc):
    """Closes the child's stdin (communicate does) so it reports and exits; kills its group if it does not within STOP_WAIT_S."""
    try:
        out, _ = proc.communicate(timeout=STOP_WAIT_S)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        out = b""
    try:
        if proc.returncode is not None:
            pass  # reaped: its pid may already belong to another process
        elif sys.platform == "win32":
            proc.kill()
        else:
            os.killpg(proc.pid, 9)  # also any stray of its group
    except (OSError, ProcessLookupError):
        pass
    try:
        proc.wait(timeout=STOP_WAIT_S)
    except (OSError, subprocess.TimeoutExpired):
        pass
    for line in reversed((out or b"").decode(errors="replace").splitlines()):
        try:
            found = json.loads(line)
        except ValueError:
            continue
        if isinstance(found, dict):
            return found
    return {}


def stop(handle):
    """Stops every child and returns {kind: {"mib_s": x} or {"workers": n}}; it can be called again and never raises."""
    if not isinstance(handle, Handle):
        return {}
    if handle.result is not None:
        return handle.result
    result = {}
    try:
        for kind, proc in handle.children:
            stats = _reap(proc)
            if kind == "cpu":
                result["cpu"] = {"workers": result.get("cpu", {}).get("workers", 0) + (1 if stats else 0)}
            elif "mib_s" in stats:
                result[kind] = {"mib_s": stats["mib_s"]}
            else:
                result[kind] = {}
        if handle.job and sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.CloseHandle(handle.job)
    except Exception:  # noqa: BLE001 - stopping the load must never mask the recording's own outcome
        pass
    handle.result = result
    return result


# ---- the child ----

_state = {"bytes": 0, "kind": None, "started": 0.0, "until": float("inf"), "ended": None, "done": False}
_lock = threading.Lock()


def _report_and_exit(*_):
    with _lock:
        if _state["done"]:
            return
        _state["done"] = True
    kind = _state["kind"]
    if kind == "cpu":
        line = {"kind": kind, "workers": 1}
    else:
        elapsed = max((_state["ended"] or time.monotonic()) - _state["started"], 1e-6)
        line = {"kind": kind, "mib_s": round(_state["bytes"] / MIB / elapsed, 1)}
    try:
        sys.stdout.write(json.dumps(line) + "\n")
        sys.stdout.flush()
    finally:
        os._exit(0)


def _until_eof():
    try:
        while sys.stdin.buffer.read(4096):
            pass
    except (OSError, ValueError):
        pass
    _report_and_exit()


def _loading():
    return time.monotonic() < _state["until"]


def _work(kind):
    """Loads until _state["until"]; a disk pass that started finishes first, at most one file's write and read."""
    if kind == "cpu":
        while _loading():
            sum(range(10000))
        return
    if kind == "memory":
        src, dst = memoryview(bytearray(128 * MIB)), memoryview(bytearray(128 * MIB))
        step = 8 * MIB  # counted per slice: a slow machine stopped mid-pass still reports what it copied
        while _loading():
            for at in range(0, len(src), step):
                dst[at:at + step] = src[at:at + step]
                _state["bytes"] += step
        return
    total = int(os.environ.get(DISK_MIB_ENV, "1024")) * MIB
    chunk = bytes(8 * MIB)
    import tempfile
    with tempfile.TemporaryFile() as file:  # no name on macOS; deleted on close on Windows
        while _loading():
            file.seek(0)
            for _ in range(max(1, total // len(chunk))):
                file.write(chunk)
                _state["bytes"] += len(chunk)
            file.flush()
            os.fsync(file.fileno())
            file.seek(0)
            while block := file.read(len(chunk)):
                _state["bytes"] += len(block)


def main(argv):
    import signal
    try:
        seconds = float(argv[2]) if len(argv) == 3 else None
    except ValueError:
        seconds = -1.0
    if len(argv) not in (2, 3) or argv[1] not in KINDS or (seconds is not None and not 0 < seconds < MAX_SECONDS):
        sys.stderr.write("usage: background_load.py cpu|memory|disk [seconds]\n")
        return 2
    started = time.monotonic()
    _state.update(kind=argv[1], started=started, until=started + seconds if seconds else float("inf"))
    signal.signal(signal.SIGTERM, _report_and_exit)
    eof = threading.Thread(target=_until_eof, daemon=True)
    eof.start()
    _work(argv[1])
    _state["ended"] = time.monotonic()
    eof.join()  # idle until the parent stops us; _until_eof reports and exits
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
