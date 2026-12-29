"""The once-a-second sampler of a macOS recording, one process for all of it: the program's memory, disk reads and window,
the GPU driver's counters and the system's memory pressure. perf_record.sh runs it as
`python -I sampler.py <runs folder>/<run> <seconds> <exe> [pid | wine <prefix> <file>]`; with `wine` it also writes to
`file` the pid of each program that starts in that prefix."""
import os
import pathlib
import re
import subprocess
import sys
import threading
import time

if __package__ in (None, ""):  # run by path (perf_record.sh does): make the package importable
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from metal_gpu_trace import disk_io, graphics_stack, mac_probes, window_state  # noqa: E402

HEADERS = {
    "rss": "time_s,rss_kib,footprint_kib",
    "agx": "time_s,device_pct,renderer_pct,tiler_pct,split_scenes,recovery_count,in_use_mib",
    # stamped with the wall clock and not the tick: the summary subtracts started_unix_ms to match them to hitches
    "disk": "time_s,read_bytes,unix_ms",
    "pressure": "unix_ms,level",
    "window": "unix_ms,state,covered_share",
}


class Programs:
    """Finds the pids whose command line holds a name, reading only the command lines that may have changed: reading all
    of them is most of what a second of sampling costs."""

    REREAD_S = 5  # a process changes its command line when it becomes another program (exec), as a shell launcher does
    YOUNG_S = 10  # and most do so just after they start

    def __init__(self, exe):
        self.exe, self.helpers = exe, re.compile(disk_io.HELPERS)
        self.known, self.read_at = {}, None  # pid: (second it was first seen in, whether it is the program)
        self.hidden = []  # the pids of a program of another user: only ps, which runs as root, reads its command line

    def _is_program(self, pid):
        line = mac_probes.command_line(pid)
        return line is not None and self.exe in line and not self.helpers.search(f"{pid} {line}")

    def matching(self, t):
        """Returns the program's pids in second `t`, or None when the processes could not be listed."""
        listed = mac_probes.pids()
        if listed is None:
            return disk_io.matching_pids(self.exe)
        everything = self.read_at is None or t - self.read_at >= self.REREAD_S
        known = {}
        for pid in listed:
            # those already running at the first second are not young
            seen, program = self.known.get(pid, (t if self.read_at is not None else t - self.YOUNG_S, None))
            if program is None or everything or t - seen < self.YOUNG_S:
                program = self._is_program(pid)
            known[pid] = (seen, program)
        self.known = known
        if everything:
            self.read_at = t
        found = [pid for pid, (_, program) in known.items() if program]
        if everything:
            self.hidden = [] if found else disk_io.matching_pids(self.exe)
        if found or self.hidden is None:
            return found or None
        return [pid for pid in self.hidden if pid in known]


class WinePrograms:
    """Finds the programs that start in one Wine prefix, whoever starts them. Wine gives each a process group of its own and
    launchd as its parent, and writes its command line over its environment; what tells one prefix from another is the
    folder of its wineserver, which holds files that every process of the prefix maps."""

    TRIES = 5  # a process maps them a moment after it starts
    SERVICES = "c:\\windows\\"  # Wine's own processes, which outlive the program

    def __init__(self, prefix):
        self.prefix = prefix
        self.left = dict.fromkeys(mac_probes.pids() or [], 0)  # pid: tries left; what already ran is not the program
        self.found = []

    def folder(self):
        """Returns the folder of the prefix's wineserver (server_dir in Wine's own sources) by its real path, as mapped files
        are listed; None while Wine has not created the prefix."""
        try:
            at = os.stat(self.prefix)
        except OSError:
            return None
        return f"{os.path.realpath('/tmp')}/.wine-{os.getuid()}/server-{at.st_dev:x}-{at.st_ino:x}"

    def look(self):
        """Returns the programs found since the last call."""
        new = []
        listed, folder = mac_probes.pids(), self.folder()
        if listed is None or folder is None:
            return new
        self.left = {pid: self.left.get(pid, self.TRIES) for pid in listed}
        for pid, left in self.left.items():
            if not left:
                continue
            self.left[pid] = left - 1
            if mac_probes.maps_file_under(pid, folder):
                self.left[pid] = 0
                if not (mac_probes.command_line(pid) or "").lower().startswith(self.SERVICES):
                    new.append(pid)
        self.found += new
        return new


class Modules:
    """Writes the graphics files each process of the program maps, for graphics_stack.py. A program loads them at some moment
    of its start, and walking its memory takes tens of milliseconds: it is asked at a few ages and not every second."""

    AGES = (2, 4, 7, 10, 13, 16, 20, 25, 40, 90)
    LATER = 60  # and every so many seconds after the last one

    def __init__(self, path):
        self.file = open(path, "w", encoding="utf-8")
        self.first, self.due, self.written = {}, {}, set()

    def look(self, t, pids):
        for pid in pids or ():
            age = t - self.first.setdefault(pid, t)
            if age < self.due.get(pid, self.AGES[0]):  # a late tick skips seconds: an age that passed is asked now
                continue
            self.due[pid] = next((later for later in self.AGES if later > age), age + self.LATER)
            maps = set(mac_probes.mapped_files(pid))
            if not maps:  # it ended or is another user's: nobody could look, which is not "no such file"
                continue
            # the program's name goes too: a native program that draws with Metal has no such file, and Wine's log names it
            program = graphics_stack.PROGRAM.search(mac_probes.command_line(pid) or "")
            rows = {path for path in maps if graphics_stack.GRAPHICS_FILE.search(path)} | {program[0].strip() if program else ""}
            new = {(pid, row) for row in rows} - self.written
            self.written |= new
            self.file.write("".join(f"{who}\t{row}\n" for who, row in sorted(new)))
            self.file.flush()


def resident_kib(pid):
    """Returns the resident memory of `pid` in KiB, None when it ended."""
    size = mac_probes.resident_bytes(pid)
    if size is not None:
        return size // 1024
    try:
        return int(subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout)
    except (OSError, ValueError):
        return None


def memory_kib(pids, attached):
    """Returns the resident memory of the program's processes together, or None for a second that could not be read: 0 is a
    program that is not running, and an attached one that ended has no more rows."""
    if pids is None:
        return None
    sizes = [size for size in map(resident_kib, pids) if size is not None]
    return None if attached and not sizes else sum(sizes)


def footprint_kib(pids):
    """Returns the footprint of the program's processes together, or None when one of them could not be read (it ended, or
    is another user's): a sum without it would pass for a program that shrank."""
    sizes = [mac_probes.footprint_bytes(pid) for pid in pids]
    return None if None in sizes else sum(sizes) // 1024


def now_ms():
    return int(time.time() * 1000)


def text(value):
    return "" if value is None else str(value)


def window_row(pids):
    """Returns the row of the program's window now, or None when nobody could say."""
    found = window_state.snapshot(pids) if pids else {"on": [], "own": []}
    if found is None:
        return None
    state, share = window_state.classify(found, set(pids))
    return f"{now_ms()},{state},{text(share)}"


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) < 3:
        print("usage: sampler <runs folder>/<run> <seconds> <exe> [pid | wine <prefix> <file>]", file=sys.stderr)
        return 2
    run, seconds, exe = args[0], int(args[1]), args[2]
    attached = [int(args[3])] if len(args) > 3 and args[3].isdigit() else None
    wine = WinePrograms(args[4]) if args[3:4] == ["wine"] else None
    if wine is not None:
        open(args[5], "a").close()  # perf_record.sh waits for it to start the program
    files = {kind: open(f"{run}.{kind}.csv", "w", encoding="utf-8") for kind in HEADERS}

    def write(kind, row):
        files[kind].write(row + "\n")
        files[kind].flush()  # whole rows only: the recording ends this process with a signal
    for kind, header in HEADERS.items():
        write(kind, header)
    modules = Modules(f"{run}{graphics_stack.MODULES_SUFFIX}")
    programs, reads, watching = Programs(exe), disk_io.ReadTotal(), None

    def watch_window(pids):
        row = window_row(pids)
        if row is not None:
            write("window", row)
    for t in disk_io.ticks(seconds + 5):
        pids = attached or programs.matching(t)
        if wine is not None:
            if new := wine.look():
                with open(args[5], "a", encoding="utf-8") as list_file:
                    list_file.write("".join(f"{pid}\n" for pid in new))
            pids = None if pids is None else sorted({*pids, *(pid for pid in wine.found if pid in wine.left)})
        modules.look(t, pids)
        rss = memory_kib(pids, attached)
        if rss is not None:
            write("rss", f"{t},{rss},{text(footprint_kib(pids))}")
        *counters, in_use = mac_probes.gpu_counters()
        write("agx", ",".join(map(text, (t, *counters, None if in_use is None else in_use // 2**20))))
        total = reads.add(pids)
        if total is not None:  # no row: the next interval spans this second too, instead of a made-up 0
            write("disk", f"{t},{total},{now_ms()}")
        write("pressure", f"{now_ms()},{text(mac_probes.pressure_level())}")
        # a hung GPU can stop the window server, and the other numbers matter most then: they do not wait for its answer
        if pids is not None and (watching is None or not watching.is_alive()):
            watching = threading.Thread(target=watch_window, args=(pids,), daemon=True)
            watching.start()
    if watching is not None:
        watching.join(5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
