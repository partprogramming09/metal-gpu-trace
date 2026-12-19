"""Per-process disk read sampler: reads cumulative disk-read bytes via libproc on macOS or GetProcessIoCounters on
Windows, computes MiB/s interval rates, and runs as `python -I -m metal_gpu_trace.disk_io <out_csv> <seconds> <exe> [pid]`."""
import ctypes
import pathlib
import re
import signal
import struct
import subprocess
import sys
import time

if __package__ in (None, ""):  # run by path (perf_record.sh does): make the package importable
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

RUSAGE_INFO_V2 = 2
RI_DISKIO_BYTESREAD_OFFSET = 144  # 16-byte uuid + 16 uint64 fields before ri_diskio_bytesread in rusage_info_v2
_RUSAGE_BUF_SIZE = 512
_SKIP_CMD = re.compile(r"xctrace|awk|zsh|perf_record|ps -axo|disk_io|window_state")
_LIBPROC = None


def _mac_read_bytes(pid):
    """Returns cumulative disk-read bytes for `pid` on macOS via libproc.proc_pid_rusage, or None on error."""
    global _LIBPROC
    if pid <= 0:
        return None
    try:
        if _LIBPROC is None:
            _LIBPROC = ctypes.CDLL("/usr/lib/libproc.dylib")
        buf = ctypes.create_string_buffer(_RUSAGE_BUF_SIZE)
        if _LIBPROC.proc_pid_rusage(ctypes.c_int(pid), ctypes.c_int(RUSAGE_INFO_V2), buf) != 0:
            return None
        return struct.unpack_from("=Q", buf.raw, RI_DISKIO_BYTESREAD_OFFSET)[0]
    except OSError:
        return None


def read_bytes(pid):
    """Returns cumulative bytes `pid` has read from disk, or None when unavailable or unsupported."""
    if sys.platform == "darwin":
        return _mac_read_bytes(pid)
    if sys.platform == "win32":
        from metal_gpu_trace import perf_record_windows_processes
        return perf_record_windows_processes.get_process_read_bytes(pid)
    return None


def rates(samples):
    """Converts `(time_s, cumulative_bytes)` rows into `[(t_ms, mib_per_s), ...]` at each interval's end time,
    skipping intervals with non-positive duration or a negative byte delta (such as a process exiting)."""
    out = []
    for (t0, b0), (t1, b1) in zip(samples, samples[1:]):
        dt = t1 - t0
        db = b1 - b0
        if dt <= 0 or db < 0:
            continue
        out.append((t1 * 1000.0, db / (2**20 * dt)))
    return out


def matching_pids(exe):
    """Returns PIDs whose command line contains `exe`, excluding the recorder and shell helpers."""
    try:
        raw = subprocess.check_output(["ps", "-axo", "pid=,command="], text=True, errors="replace")
    except (OSError, subprocess.SubprocessError):
        return []
    pids = []
    for line in raw.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        cmd = parts[1]
        if exe in cmd and not _SKIP_CMD.search(cmd):
            pids.append(int(parts[0]))
    return pids


def ticks(last_s, stopped=lambda: False, clock=time.monotonic, sleep=time.sleep):
    """Yields the whole seconds since the first tick, from 0 to `last_s`, one per second of `clock`. A tick whose work
    ran past its second is stamped with the second it starts in (skipping one), never with its count: a count drifts
    from the clock by each tick's own cost (66 ticks took 70 s), and the samples are matched to hitches by time."""
    start, t = clock(), 0
    while t <= last_s and not stopped():
        yield t
        if t >= last_s:
            return
        sleep(max(0.0, start + t + 1 - clock()))
        t = max(int(clock() - start), t + 1)


def main(argv=None):
    """Samples cumulative disk-read bytes once per second for `seconds + 5` seconds into `out_csv`."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) < 3:
        print("usage: disk_io <out_csv> <seconds> <exe> [pid]", file=sys.stderr)
        return 2
    out_csv, seconds, exe = args[0], int(args[1]), args[2]
    fixed_pid = int(args[3]) if len(args) >= 4 and args[3].isdigit() else None
    stop = False

    def _on_term(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    with open(out_csv, "w", encoding="utf-8") as handle:
        handle.write("time_s,read_bytes\n")
        handle.flush()
        for t in ticks(seconds + 5, lambda: stop):
            pids = [fixed_pid] if fixed_pid is not None else matching_pids(exe)
            total = 0
            for pid in pids:
                val = read_bytes(pid)
                if val is not None:
                    total += val
            handle.write(f"{t},{total}\n")
            handle.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
