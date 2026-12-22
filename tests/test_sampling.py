"""The samplers' seconds keep to the clock, whatever each tick's own work costs: disk_io.ticks and perf_record.sh."""
import os
import secrets
import subprocess
import time
from unittest import mock

from support import PKG, hang_stubs, pids_named, posix_only, slow, stubborn_program  # also puts src/ on sys.path

from metal_gpu_trace import disk_io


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


def test_the_disk_sampler_stamps_each_reading_with_the_wall_clock(tmp_path):
    """disk.csv keeps time_s and read_bytes and adds the wall clock of each reading, taken after it: a slow reading is
    stamped when its number was true, not when its tick began."""
    now = [1000.0]

    def slow_read(_pid):
        now[0] += 0.75
        return 4096
    out = tmp_path / "run.disk.csv"
    with (mock.patch.object(disk_io, "read_bytes", slow_read), mock.patch.object(disk_io, "ticks", lambda *_: iter([0, 1])),
          mock.patch.object(disk_io.time, "time", lambda: now[0]), mock.patch.object(disk_io.signal, "signal")):
        assert disk_io.main([str(out), "1", "game", "42"]) == 0
    assert out.read_text() == "time_s,read_bytes,unix_ms\n0,4096,1000750\n1,4096,1001500\n"
    assert disk_io.read_samples(out) == [(0, 1000750, 4096), (1, 1001500, 4096)]
    out.write_text("time_s,read_bytes,unix_ms\n0,1,x\n1,,5\nz,1,5\n2,3\n")  # a cut or malformed row is left out
    assert disk_io.read_samples(out) == [(0, None, 1), (2, None, 3)]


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
    out, now = tmp_path / "run.disk.csv", [0]

    def each_second(*_):
        for now[0] in range(len(ticks)):
            yield now[0]

    def count(pid):
        value = (ticks[now[0]] or {}).get(pid)
        return None if value is None else value * 2**20
    with (mock.patch.object(disk_io, "ticks", each_second), mock.patch.object(disk_io.signal, "signal"),
          mock.patch.object(disk_io, "read_bytes", count),
          mock.patch.object(disk_io, "matching_pids", lambda _: None if ticks[now[0]] is None else list(ticks[now[0]]))):
        assert disk_io.main([str(out), "1", *args]) == 0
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
    (True, "/py/Python -I /s/metal_gpu_trace/disk_io.py /o/a.disk.csv 5 game"), (True, "-zsh"),
    (True, "/py/Python -I /s/metal_gpu_trace/window_state.py /o/a.window.csv 5 game"), (True, "ps -axo pid=,command="))


def test_only_the_recorders_own_processes_are_skipped():
    """A program is found whatever its name or folder holds: `awk` inside Blackhawk.exe left its disk reads at 0 and its
    window at no_window for the whole run."""
    listed = "".join(f"{pid:>6} {line}\n" for pid, (_, line) in enumerate(HELPER_LINES))
    with mock.patch.object(disk_io.subprocess, "check_output", return_value=listed):
        found = disk_io.matching_pids("")  # every line holds the empty name
    assert found == [pid for pid, (helper, _) in enumerate(HELPER_LINES) if not helper], found


@posix_only("awk")
def test_the_script_skips_the_same_processes(tmp_path):
    """perf_record.sh finds the program to attach to and adds up its memory with disk_io.HELPERS, the same rule."""
    script = (PKG / "perf_record.sh").read_text()
    assert f"helpers='{disk_io.HELPERS}'" in script and script.count("$0 !~ helpers") == 2, "one rule, two uses"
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
    """perf_record.sh's sampler stamps rss.csv and agx.csv with the second each tick starts in, read against the wall
    clock the same tick writes into pressure.csv: with an ioreg that takes 0.9 s, a tick count falls behind by the third
    row."""
    rows = rows_while_recording(tmp_path, {"ioreg": "sleep 0.9\n"})
    wall = [int(ms) for ms in rows.get("pressure", [])]
    assert len(wall) >= 4, rows
    for kind in ("rss", "agx"):
        for t, ms in zip(rows[kind], wall):
            elapsed = (ms - wall[0]) / 1000
            assert elapsed - 1.3 < int(t) <= elapsed + 0.3, (kind, rows[kind], wall)


def flaky_ps(tmp_path):
    """Returns a ps that fails the second reading of resident memory, the first search for the program's group and the
    first check of who leads it."""
    return f"""case "$*" in
*rss=*) n=rss at=2 ;; *ppid=*) n=group at=1 ;; *"comm= -p"*) n=leader at=1 ;; *) exec /bin/ps "$@" ;;
esac
echo >> {tmp_path}/$n.calls
[ $(wc -l < {tmp_path}/$n.calls) -eq $at ] && exit 1
exec /bin/ps "$@"
"""


def check_one_sample_is_missing(rows):
    # which seconds they are depends on the machine: a slow tick skips one in both files
    assert len(rows["pressure"]) >= 4 and len(rows["agx"]) >= 4, rows
    assert rows["rss"][:3] == rows["agx"][:1] + rows["agx"][2:4], rows


@slow
@posix_only("a #!/bin/zsh stub")
def test_one_failed_ps_costs_one_sample(tmp_path):
    """A ps that fails once leaves that second out of rss.csv only: it ended the sampler, and with it the GPU and memory
    pressure rows of the rest of the recording. The search for the program's process group goes on too, so the program is
    stopped at the end."""
    program = stubborn_program(tmp_path / f"ps-{secrets.token_hex(4)}")
    try:
        rows, left = rows_while_recording(tmp_path, {"ps": flaky_ps(tmp_path)}, program), pids_named(program.name)
    finally:
        subprocess.run(["pkill", "-KILL", "-x", program.name], capture_output=True)
    check_one_sample_is_missing(rows)
    assert left == [], "the program was left running"


@slow
@posix_only("a #!/bin/zsh stub")
def test_one_failed_ps_costs_one_sample_when_attached(tmp_path):
    with subprocess.Popen(["sleep", "60"]) as program:
        try:
            rows = rows_while_recording(tmp_path, {"ps": flaky_ps(tmp_path)}, pid=program.pid)
        finally:
            program.kill()
    check_one_sample_is_missing(rows)
