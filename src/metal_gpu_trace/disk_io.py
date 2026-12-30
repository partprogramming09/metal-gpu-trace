"""A program's disk reads: cumulative bytes per process (libproc on macOS, GetProcessIoCounters on Windows), their total over
its processes and MiB/s between readings; also the clock of the samplers and how a program's processes are found."""
import csv
import re
import subprocess
import sys
import time

from metal_gpu_trace import mac_probes

MIN_INTERVAL_S = 0.5
MAX_FILLED_S = 60  # a longer gap is the clock being set, not missed readings
# the recorder's own processes in `ps -axo pid=,command=` lines: their arguments hold the program's name too. A helper's
# name counts only as the command itself, bare or from a bin folder (Blackhawk.exe holds "awk", a folder may be called
# "ps games"), or where a shell runs the recorder. A client whose command names the tool and the program is not the
# program either. perf_record.sh has the same text for awk
HELPERS = "^ *[0-9]+ +-?([^ ]*/bin/)?(xctrace|xcrun|awk|zsh|ps)( |$)|[ /](xctrace record|perf_record[.]sh) |[^A-Za-z0-9_/](tool_)?perf_(record|attach)([^A-Za-z0-9_/.]|$)|metal_gpu_trace[/.](sampler|perf_report|quick_report|program_group)"


def read_bytes(pid):
    """Returns cumulative bytes `pid` has read from disk, or None when unavailable or unsupported."""
    if sys.platform == "darwin":
        return mac_probes.read_bytes(pid)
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


def read_samples(path):
    """Returns the rows of a .disk.csv as (time_s, unix_ms, cumulative_bytes), skipping malformed ones. unix_ms is None in
    a file written by 0.43.0 or earlier, which has only the whole second since the sampler started."""
    with open(path, encoding="utf-8", errors="replace") as f:
        return [(int(r["time_s"]), int(r["unix_ms"]) if (r.get("unix_ms") or "").isdigit() else None, int(r["read_bytes"]))
                for r in csv.DictReader(f)
                if (r.get("time_s") or "").isdigit() and (r.get("read_bytes") or "").isdigit()]


def on_trace_clock(samples, started_unix_ms, sampler_unix_ms):
    """Returns `read_samples` rows as (seconds since `started_unix_ms`, cumulative_bytes), the clock of the hitch windows.
    A row without unix_ms counts from `sampler_unix_ms`, when the sampler started (<run>.t0 is stamped right after); with
    neither, its place in the trace is unknown and it is left out. A reading less than MIN_INTERVAL_S after the last kept
    one is left out too (its bytes stay in the next total): after a late tick the next one runs at once, and a few MiB over
    30 ms would pass for a burst. Seconds without a reading get their even share of what was read across them, so a hitch
    there finds a rate."""
    if started_unix_ms is None:
        return []
    walls = [(unix_ms if unix_ms is not None else sampler_unix_ms + t * 1000 if sampler_unix_ms is not None else None, total)
             for t, unix_ms, total in samples]
    kept = []
    for wall, total in walls:
        if wall is None or (kept and 0 <= wall - kept[-1][0] < MIN_INTERVAL_S * 1000):
            continue
        if kept:
            (wall0, total0), missing = kept[-1], round((wall - kept[-1][0]) / 1000)
            if missing <= MAX_FILLED_S:
                kept += [(wall0 + (wall - wall0) * i / missing, total0 + (total - total0) * i / missing) for i in range(1, missing)]
        kept.append((wall, total))
    return [((wall - started_unix_ms) / 1000, total) for wall, total in kept]


class ReadTotal:
    """The bytes a program's processes have read from disk, a total that never falls: a process that ended keeps its last
    count. Summing only the live ones turned a failed reading into a drop to 0 and then a false burst of everything read
    so far, and hid what the others read in the second a helper ended."""

    def __init__(self):
        self.total, self.known, self.last, self.unread = 0, False, {}, set()

    def add(self, pids):
        """Returns the total after reading `pids`, or None for a second that could not be read: ps failed (`pids` is None), a
        process could not be read for the first time in a row (from the second on it counts as ended, as a zombie ps
        still lists) or none has been read yet. A process first read after a failure, or readable again after two or more,
        adds nothing until its next reading: when it read what it had is unknown."""
        if pids is None:
            return None
        failed = False
        for pid in pids:
            count = read_bytes(pid)
            if count is None:
                if pid in self.unread:
                    self.last.pop(pid, None)  # its later reads would all land in the second it is readable again
                else:
                    failed = True
                self.unread.add(pid)
                continue
            if pid in self.last:
                self.total += count - self.last[pid] if count >= self.last[pid] else count  # lower: the pid was reused
            elif pid not in self.unread:
                self.total += count
            self.last[pid], self.known = count, True
            self.unread.discard(pid)
        # a pid ps no longer lists may come back as another process
        self.last = {pid: count for pid, count in self.last.items() if pid in pids}
        self.unread &= set(pids)
        return None if failed or (pids and not self.known) else self.total


def matching_pids(exe):
    """Returns PIDs whose command line contains `exe`, excluding the recorder and shell helpers, or None when ps failed: the
    program may well be running."""
    try:
        raw = subprocess.check_output(["ps", "-axo", "pid=,command="], text=True, errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    pids, helpers = [], re.compile(HELPERS)
    for line in raw.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        cmd = parts[1]
        if exe in cmd and not helpers.search(line):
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
