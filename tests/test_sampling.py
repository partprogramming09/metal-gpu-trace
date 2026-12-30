"""The samplers' seconds keep to the clock, whatever each tick's own work costs: disk_io.ticks, sampler.py and perf_record.sh."""
import mmap
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from support import PKG, darwin_only, hang_stubs, pids_named, posix_only, slow, stubborn_program  # also puts src/ on sys.path

from metal_gpu_trace import disk_io, mac_probes, sampler


def run_ticks(last_s, work_s):
    """Returns [(tick, whole seconds elapsed when it was yielded)] with a fake clock where each tick's work takes
    work_s."""
    now = [100.0]

    def sleep(s):
        assert s >= 0, s
        now[0] += s
    seen = []
    for t in disk_io.ticks(last_s, clock=lambda: now[0], sleep=sleep):
        seen.append((t, int(now[0] - 100.0)))
        now[0] += work_s
    return seen, now[0] - 100.0


def test_each_tick_is_the_second_it_ran_in():
    for work_s, expected in ((0.2, [0, 1, 2, 3, 4, 5]), (1.4, [0, 1, 2, 4, 5])):
        seen, _ = run_ticks(5, work_s)
        assert [t for t, _ in seen] == expected, (work_s, seen)
        assert all(t == elapsed for t, elapsed in seen), (work_s, seen)


def test_no_sleep_after_the_last_tick_and_none_when_stopped():
    _, spent = run_ticks(3, 0.2)
    assert abs(spent - 3.2) < 1e-9, spent  # ticks at 0, 1, 2, 3 and that last one's work: no extra second
    assert list(disk_io.ticks(5, stopped=lambda: True, clock=lambda: 0.0, sleep=lambda s: None)) == []


def sample(tmp_path, ticks, pids, args=("game",), **probes):
    """Runs the sampler over the seconds of `ticks` with pids(second) as the program's processes, and returns the rows of
    each of its files. `probes` replaces functions of mac_probes."""
    now = [0]

    def each_second(*_):
        for now[0] in ticks:
            yield now[0]
    fakes = {"gpu_counters": lambda: [None] * 6, "pressure_level": lambda: None, "windows": lambda *_: None,
             "resident_bytes": lambda _: 1024, "footprint_bytes": lambda _: 4096, **probes}
    with (mock.patch.object(disk_io, "ticks", each_second), mock.patch.multiple(mac_probes, **fakes),
          mock.patch.object(disk_io, "read_bytes", fakes.get("read_bytes", lambda _: 0)),
          mock.patch.object(sampler.Programs, "matching", lambda _, t: pids(t))):
        assert sampler.main([str(tmp_path / "run"), "1", *args]) == 0
    return {kind: (tmp_path / f"run.{kind}.csv").read_text().splitlines()[1:] for kind in sampler.HEADERS}


def test_the_disk_sampler_stamps_each_reading_with_the_wall_clock(tmp_path):
    """disk.csv keeps time_s and read_bytes and adds the wall clock of each reading, taken after it: a slow reading is
    stamped when its number was true, not when its tick began."""
    now = [1000.0]

    def slow_read(_pid):
        now[0] += 0.75
        return 4096
    with mock.patch.object(sampler.time, "time", lambda: now[0]):
        sample(tmp_path, [0, 1], None, ("game", "42"), read_bytes=slow_read)
    out = tmp_path / "run.disk.csv"
    assert out.read_text() == "time_s,read_bytes,unix_ms\n0,4096,1000750\n1,4096,1001500\n"
    assert disk_io.read_samples(out) == [(0, 1000750, 4096), (1, 1001500, 4096)]
    out.write_text("time_s,read_bytes,unix_ms\n0,1,x\n1,,5\nz,1,5\n2,3\n")  # a cut or malformed row is left out
    assert disk_io.read_samples(out) == [(0, None, 1), (2, None, 3)]


def test_each_number_that_cannot_be_read_costs_only_itself(tmp_path):
    """A second whose processes could not be listed has no memory, disk or window row and keeps the GPU's and the memory
    pressure's; one with no program running has 0 KiB and no_window; an attached program that ended has no more memory
    rows; a footprint that one process hides, and a counter the driver lacks, are empty."""
    gpu = {"gpu_counters": lambda: [51, 50, None, 7, 0, 3 * 2**20 + 5], "pressure_level": lambda: 2}
    with mock.patch.object(sampler.time, "time", lambda: 9.0):
        rows = sample(tmp_path, [0, 1, 3], lambda t: {0: [], 1: None, 3: [5, 6]}[t], **gpu)
        ended = sample(tmp_path, [0, 1], None, ("game", "999999999"), resident_bytes=lambda _: None)
        part = sample(tmp_path, [0], lambda _: [5, 6], footprint_bytes={5: 4096, 6: None}.get)
    assert rows["rss"] == ["0,0,0", "3,2,8"], rows
    assert part["rss"] == ["0,2,"], part
    assert rows["agx"] == ["0,51,50,,7,0,3", "1,51,50,,7,0,3", "3,51,50,,7,0,3"], rows
    assert rows["pressure"] == ["9000,2"] * 3 and rows["window"] == ["9000,no_window,"], rows
    assert ended["rss"] == [] and len(ended["agx"]) == 2, ended
    assert sampler.main([str(tmp_path / "run")]) == 2


def test_a_window_server_that_hangs_holds_back_only_its_own_rows(tmp_path):
    gate = threading.Event()

    def windows(*_):
        gate.wait(10)
        return None

    def pids(t):
        if t == 3:
            gate.set()
        return [5]
    rows = sample(tmp_path, [0, 1, 2, 3], pids, windows=windows)
    assert len(rows["agx"]) == len(rows["rss"]) == len(rows["pressure"]) == 4 and rows["window"] == [], rows


def test_a_window_server_that_does_not_answer_is_asked_once(tmp_path):
    """windows() gives up after ANSWER_S and, while that question waits, answers None at once; then it asks again."""
    gate, asked = threading.Event(), []

    def stuck(option):
        asked.append(option)
        gate.wait(10)
        return [option]
    with mock.patch.multiple(mac_probes, _windows=stuck, ANSWER_S=0.05):
        assert mac_probes.windows() is None and mac_probes.windows() is None and len(asked) == 1, asked
        gate.set()
        mac_probes._asking[0].join(5)
        assert mac_probes.windows(0) == [0], asked


def test_the_program_is_found_without_reading_every_process_again():
    """Every command line is read at first and each REREAD_S; between them only those of processes that just started, which
    may still become the program. A pid that ended leaves the list."""
    lines, read = {1: "/sbin/launchd", 2: "/x/game.exe -w", 3: "zsh perf_record.sh game.exe"}, []

    def command_line(pid):
        read.append(pid)
        return lines[pid]

    def second(t):
        read.clear()
        return programs.matching(t), sorted(read)
    programs = sampler.Programs("game.exe")
    with mock.patch.multiple(mac_probes, pids=lambda: list(lines), command_line=command_line):
        assert second(0) == ([2], [1, 2, 3])
        lines[4] = "sh -c launch"
        assert second(1) == ([2], [4])
        lines[4] = "/x/game.exe child"  # sh became the program
        assert second(2) == ([2, 4], [4])
        lines[1] = "/x/game.exe late"
        assert second(4) == ([2, 4], [4])
        assert second(5) == ([1, 2, 4], [1, 2, 3, 4])
        del lines[2]
        assert second(6) == ([1, 4], [4])


def test_a_program_of_another_user_is_found_through_ps():
    """macOS hides its command line from this process; ps, asked every REREAD_S, tells it, and a ps that fails is not a
    program that ended."""
    answers = iter([[7], None, []])
    programs = sampler.Programs("game.exe")
    with (mock.patch.multiple(mac_probes, pids=lambda: [1, 7], command_line=lambda _: None),
          mock.patch.object(disk_io, "matching_pids", lambda _: next(answers))):
        assert [programs.matching(t) for t in (0, 1, 5, 6, 10, 11)] == [[7], [7], None, None, [], []]


def test_the_probes_say_what_the_commands_say():
    """The numbers read in this process are those of ps, sysctl and ioreg, on the Mac that runs the test."""
    if sys.platform != "darwin":
        assert (mac_probes.pids(), mac_probes.command_line(os.getpid()), mac_probes.resident_bytes(os.getpid()),
                mac_probes.windows(), mac_probes.pressure_level(), mac_probes.gpu_counters()) == (None,) * 5 + ([None] * 6,)
        raise unittest.SkipTest("the numbers need macOS")

    def ask(*argv):
        return subprocess.run(argv, capture_output=True, text=True).stdout.strip()
    with subprocess.Popen(["/bin/sh", "-c", "sleep 30; :", "two words", "ñ"]) as program:
        try:
            time.sleep(0.3)
            assert program.pid in mac_probes.pids()
            assert mac_probes.command_line(program.pid) == ask("ps", "-ww", "-o", "command=", "-p", str(program.pid))
            listed = int(ask("ps", "-o", "rss=", "-p", str(program.pid)))
            assert abs(mac_probes.resident_bytes(program.pid) // 1024 - listed) <= max(64, listed // 10)
            told = re.search(r"phys_footprint: (\d+) KB", ask("footprint", "-p", str(program.pid)))
            assert told and abs(mac_probes.footprint_bytes(program.pid) // 1024 - int(told[1])) <= 64, told
        finally:
            subprocess.run(["pkill", "-P", str(program.pid)])
            program.kill()
    assert mac_probes.pressure_level() == int(ask("sysctl", "-n", "kern.memorystatus_vm_pressure_level"))
    assert mac_probes.command_line(999999) is None and mac_probes.resident_bytes(999999) is None
    assert mac_probes.footprint_bytes(999999) is None
    if '"SplitSceneCount"=' in ask("ioreg", "-c", "AGXAccelerator", "-r", "-d", "1"):
        counters = mac_probes.gpu_counters()
        assert None not in counters and all(0 <= pct <= 100 for pct in counters[:3]) and counters[5] > 0, counters


def test_a_late_reading_does_not_turn_a_few_bytes_into_a_burst():
    """Two readings 30 ms apart (the first one's tick overran) count as one, so 6 MiB between them stay near 6 MiB/s and
    not 200; a real burst read over that same stretch is kept whole, and a clock set back drops one interval, not the rest."""
    mib, zero = 2**20, 1_000_000

    def rates(*rows):
        return [(t, round(rate)) for t, rate in disk_io.rates(disk_io.on_trace_clock(
            [(i, zero + ms, total * mib) for i, (ms, total) in enumerate(rows)], zero, None))]
    assert rates((1950, 0), (1980, 6), (2950, 6), (3950, 6)) == [(2950.0, 6), (3950.0, 0)]
    assert rates((1950, 0), (1980, 100), (2950, 900), (3950, 900)) == [(2950.0, 900), (3950.0, 0)]
    assert rates((5000, 0), (3000, 10), (4000, 20)) == [(4000.0, 10)]


def sampled_rates(tmp_path, ticks, args=("game",)):
    """Runs the sampler over `ticks`, one {pid: bytes read or None} per second (None: ps failed), and returns its rows'
    seconds and the MiB/s between them."""
    now, out = [0], tmp_path / "run.disk.csv"

    def pids(t):
        now[0] = t
        return None if ticks[t] is None else list(ticks[t])

    def count(pid):
        value = (ticks[now[0]] or {}).get(pid)
        return None if value is None else value * 2**20
    if len(args) > 1:  # attached: nobody asks for the pids, so the readings count the seconds
        turns = iter(ticks)
        sample(tmp_path, range(len(ticks)), pids, args, read_bytes=lambda pid: None if (v := (next(turns) or {}).get(pid)) is None else v * 2**20)
    else:
        sample(tmp_path, range(len(ticks)), pids, args, read_bytes=count)
    rows = disk_io.read_samples(out)
    return [t for t, _, _ in rows], [round(rate) for _, rate in disk_io.rates([(t, total) for t, _, total in rows])]


def test_a_failed_disk_reading_is_no_burst(tmp_path):
    """A second whose reading failed adds no reads: 516 MiB/s were reported of an idle program when ps failed once. Reads
    that did happen stay, also in the second a helper process ends."""
    for name, ticks, args, expected in (
        ("ps failed", [{1: 500}, None, {1: 500}, {1: 500}], ("game",), ([0, 2, 3], [0, 0])),
        ("read while ps failed", [{1: 500}, None, {1: 700}], ("game",), ([0, 2], [100])),
        ("one process unread", [{1: 500, 2: 300}, {1: 500, 2: None}, {1: 500, 2: 300}], ("game",), ([0, 2], [0])),
        ("read while unread", [{7: 500}, {7: None}, {7: 580}], ("game", "7"), ([0, 2], [40])),
        ("first reading of one failed", [{1: 500, 2: None}, {1: 500, 2: 300}, {1: 500, 2: 310}], ("game",), ([1, 2], [10])),
        ("a zombie stays listed", [{1: 500, 2: 300}, {1: 500, 2: None}, {1: 520, 2: None}, {1: 550, 2: None}], ("game",),
         ([0, 2, 3], [10, 30])),
        ("readable again after two seconds", [{1: 500}, {1: None}, {1: None}, {1: 620}, {1: 660}], ("game",),
         ([0, 2, 3, 4], [0, 0, 40])),
        ("pid of an ended one used again", [{1: 100}, {}, {1: 600}], ("game",), ([0, 1, 2], [0, 600])),
        ("a helper ended", [{1: 500, 2: 300}, {1: 600}, {1: 600}], ("game",), ([0, 1, 2], [100, 0])),
        ("program ended", [{1: 500}, {}, {}], ("game",), ([0, 1, 2], [0, 0])),
        ("not started yet", [{}, {1: 80}, {1: 80}], ("game",), ([0, 1, 2], [80, 0])),
        ("pid used again", [{1: 500}, {1: 20}], ("game",), ([0, 1], [20])),
        ("attached, first reading failed", [{7: None}, {7: 500}, {7: 500}], ("game", "7"), ([1, 2], [0])),
        ("attached, never readable", [{7: None}, {7: None}], ("game", "7"), ([], [])),
    ):
        assert sampled_rates(tmp_path, ticks, args) == expected, (name, sampled_rates(tmp_path, ticks, args))


def test_a_hitch_in_a_second_without_a_reading_finds_its_rate():
    """Readings at 10 s and 13 s with 600 MiB between them give each of those seconds 200 MiB/s: one rate at 13 s left a hitch
    at 11.2 s with none. A clock set years ahead fills nothing."""
    mib = 2**20

    def rates(*rows):
        return [(round(t), round(rate)) for t, rate in disk_io.rates(disk_io.on_trace_clock(
            [(0, ms, total * mib) for ms, total in rows], 0, None))]
    assert rates((10_000, 0), (13_000, 600), (14_020, 600)) == [(11000, 200), (12000, 200), (13000, 200), (14020, 0)]
    assert rates((10_000, 0), (11_400, 140)) == [(11400, 100)]
    assert len(rates((10_000, 0), (1_800_000_000_000, 10), (1_800_000_001_000, 20))) == 2


def test_matching_pids_tells_a_failed_ps_from_no_program():
    listed = "  12 /x/game.exe -w\n  13 zsh perf_record.sh game.exe\n"
    for answer, expected in ((listed, [12]), ("  5 /bin/other\n", []), (OSError("fork"), None),
                             (subprocess.CalledProcessError(1, "ps"), None)):
        with mock.patch.object(disk_io.subprocess, "check_output", side_effect=[answer]):
            assert disk_io.matching_pids("game.exe") == expected, answer


HELPER_LINES = (  # (is it one of the recorder's own processes, a command line `ps` lists that holds the program's name)
    (False, "C:\\Games\\Blackhawk.exe -w"), (False, "/w/bin/wine /g/Blackhawk.exe"), (False, "/Users/x/zsh/build/game"),
    (False, "/tmp/perf_record_demo/game --log xctrace.txt"), (False, "/g/disk_io_bench 3"), (False, "/g/Tomahawk"),
    (False, "/g/Game.exe --shell /bin/zsh"), (False, "/Volumes/ps games/Blackhawk.exe"), (False, "/g/awk tools/game"),
    (False, "/g/perf_record/Game.exe"), (False, "/g/game --log perf_record.txt"), (False, "/g/perf_attach_tool"),
    (True, "node inspector --cli --tool-name perf_record --tool-arg program=/g/Game.exe"),
    (True, "python3 -c recording.tool_perf_attach(1, 'Game.exe')"), (True, "agent -p use perf_record on Game.exe"),
    (True, "bash -c ./perf_record.sh x 10 attach - - Game.exe; echo done"), (True, "sh -c xctrace record --attach Game.exe"),
    (True, "/Applications/Xcode 27.app/Contents/Developer/usr/bin/xctrace record --launch -- /g/game"),
    (True, "/Applications/Xcode.app/Contents/Developer/usr/bin/xctrace record --launch -- /g/Blackhawk.exe"),
    (True, "xcrun xctrace record --launch -- /g/game"), (True, "awk -v exe=Blackhawk.exe index"), (True, "/usr/bin/awk -v exe=g"),
    (True, "/bin/zsh -c run Blackhawk.exe"), (True, "zsh /s/metal_gpu_trace/perf_record.sh l 5 native - /g /g/game"),
    (True, "/py/Python -I /s/metal_gpu_trace/sampler.py /o/a 5 game"),
    (True, "/py/Python -I /s/metal_gpu_trace/program_group.py 4242 game"), (True, "-zsh"),
    (True, "ps -axo pid=,command="))


def test_only_the_recorders_own_processes_are_skipped():
    """A program is found whatever its name or folder holds: `awk` inside Blackhawk.exe left its disk reads at 0 and its
    window at no_window for the whole run."""
    listed = "".join(f"{pid:>6} {line}\n" for pid, (_, line) in enumerate(HELPER_LINES))
    with mock.patch.object(disk_io.subprocess, "check_output", return_value=listed):
        found = disk_io.matching_pids("")  # every line holds the empty name
    assert found == [pid for pid, (helper, _) in enumerate(HELPER_LINES) if not helper], found


@posix_only("awk")
def test_the_script_skips_the_same_processes(tmp_path):
    """perf_record.sh finds the program to attach to with disk_io.HELPERS, the sampler's rule."""
    script = (PKG / "perf_record.sh").read_text()
    assert f"helpers='{disk_io.HELPERS}'" in script and script.count("$0 !~ helpers") == 1, "one rule"
    listed = "".join(f"{pid:>6} {line}\n" for pid, (_, line) in enumerate(HELPER_LINES))
    kept = subprocess.run(["awk", "-v", f"helpers={disk_io.HELPERS}", "$0 !~ helpers {print $1}"], input=listed,
                          capture_output=True, text=True, check=True).stdout.split()
    assert [int(pid) for pid in kept] == [pid for pid, (helper, _) in enumerate(HELPER_LINES) if not helper], kept


def rows_while_recording(tmp_path, stubs_extra, program=None, pid=None):
    """Returns the first column of rss.csv, agx.csv and pressure.csv, read while perf_record.sh records a stub (a failed
    recording leaves none) until pressure.csv has four rows. `stubs_extra` maps more command names to their #!/bin/sh
    text; `program` replaces the stub's, which ends at once; `pid` is attached to instead."""
    stubs, out, stub_program = hang_stubs(tmp_path)
    xcrun = stubs / "xcrun"
    xcrun.write_text(xcrun.read_text().replace("sleep 60", "sleep 8"))
    for name, text in stubs_extra.items():
        (stubs / name).write_text("#!/bin/sh\n" + text)
        (stubs / name).chmod(0o755)
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_MIN_FREE_GB="0",
               PATH=f"{stubs}:{os.environ['PATH']}")
    target = ["attach", "-", "-", str(pid)] if pid else ["native", "-", str(tmp_path), str(program or stub_program)]
    script = subprocess.Popen(["zsh", str(PKG / "perf_record.sh"), "clock", "1", *target], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rows = {}
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and len(rows.get("pressure", [])) < 4:
            time.sleep(0.2)
            for kind in ("rss", "agx", "pressure"):
                found = list(out.glob(f"clock_*.{kind}.csv"))
                rows[kind] = [line.split(",")[0] for line in found[0].read_text().splitlines()[1:]] if found else []
    finally:
        script.wait(timeout=60)
    return rows


@slow
@posix_only("a #!/bin/zsh stub")
def test_the_recording_script_stamps_the_second_each_sample_ran_in(tmp_path):
    """The rows of rss.csv and agx.csv hold the second they were read in, against the wall clock of pressure.csv."""
    rows = rows_while_recording(tmp_path, {})
    wall = [int(ms) for ms in rows.get("pressure", [])]
    assert len(wall) >= 4, rows
    for kind in ("rss", "agx"):
        for t, ms in zip(rows[kind], wall):
            elapsed = (ms - wall[0]) / 1000
            assert elapsed - 1.3 < int(t) <= elapsed + 0.3, (kind, rows[kind], wall)


def flaky_ps(tmp_path):
    """Returns a ps that fails the first search for the program's group and the first check of who leads it."""
    return f"""case "$*" in
*ppid=*) n=group at=1 ;; *"comm= -p"*) n=leader at=1 ;; *) exec /bin/ps "$@" ;;
esac
echo >> {tmp_path}/$n.calls
[ $(wc -l < {tmp_path}/$n.calls) -eq $at ] && exit 1
exec /bin/ps "$@"
"""


@slow
@posix_only("a #!/bin/zsh stub")
def test_the_program_is_stopped_after_a_failed_ps(tmp_path):
    """The search for the program's process group goes on when ps fails once, so the program is stopped at the end."""
    program = stubborn_program(tmp_path / f"ps-{secrets.token_hex(4)}")
    try:
        rows, left = rows_while_recording(tmp_path, {"ps": flaky_ps(tmp_path)}, program), pids_named(program.name)
    finally:
        subprocess.run(["pkill", "-KILL", "-x", program.name], capture_output=True)
    assert len(rows["pressure"]) >= 4 and (tmp_path / "group.calls").exists(), rows
    assert left == [], "the program was left running"


@slow
@posix_only("a #!/bin/zsh stub")
def test_an_attached_program_is_sampled_by_its_pid(tmp_path):
    with subprocess.Popen(["sleep", "60"]) as program:
        try:
            rows = rows_while_recording(tmp_path, {}, pid=program.pid)
        finally:
            program.kill()
    assert len(rows["rss"]) >= 4 and rows["rss"][:4] == rows["agx"][:4], rows


@darwin_only
def test_a_process_is_known_by_the_folder_whose_files_it_maps(tmp_path):
    folder = tmp_path.resolve() / "server-1-2"
    folder.mkdir()
    (folder / "tmpmap").write_bytes(b"x" * 16384)
    with open(folder / "tmpmap", "rb") as mapped, mmap.mmap(mapped.fileno(), 0, access=mmap.ACCESS_READ):
        assert mac_probes.maps_file_under(os.getpid(), str(folder))
        assert not mac_probes.maps_file_under(os.getpid(), str(folder)[:-1]), "a prefix of the name is another folder"
    assert not mac_probes.maps_file_under(os.getpid(), str(folder)) and not mac_probes.maps_file_under(2**22, str(folder))


def test_wine_programs_are_the_new_ones_of_the_prefix(tmp_path):
    """Neither what already ran, nor another prefix's program, nor Wine's own services; one that maps the server's files late
    is asked again, and none is reported twice."""
    lines = {5: "game.exe", 6: "C:\\windows\\system32\\services.exe", 7: "other.exe", 8: "late.exe"}
    listed, asked = [[1, 2], [1, 2, 9], [1, 2, 5, 6, 7, 8], [1, 2, 5, 6, 7, 8], [1, 7, 8]], []

    def maps(pid, folder):
        asked.append(pid)
        return folder.endswith(f"/server-{at.st_dev:x}-{at.st_ino:x}") and (pid in (5, 6) or pid == 8 and asked.count(8) > 1)
    at = tmp_path.stat()
    with (mock.patch.object(mac_probes, "pids", lambda: listed.pop(0)), mock.patch.object(mac_probes, "maps_file_under", maps),
          mock.patch.object(mac_probes, "command_line", lines.get), mock.patch.object(sampler.os, "getuid", lambda: 501, create=True)):
        programs = sampler.WinePrograms(tmp_path / "new")
        assert programs.look() == [] and not asked, "Wine has not created the prefix"
        listed.insert(0, [1, 2])
        programs = sampler.WinePrograms(tmp_path)
        assert [programs.look() for _ in range(3)] == [[5], [8], []] and programs.found == [5, 8]
    assert not {1, 2} & set(asked) and asked.count(5) == 1, asked
