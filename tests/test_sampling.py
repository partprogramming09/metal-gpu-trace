"""The samplers' seconds keep to the clock, whatever each tick's own work costs: disk_io.ticks and perf_record.sh."""
import os
import subprocess
import time
from unittest import mock

from support import PKG, hang_stubs, posix_only, slow  # also puts src/ on sys.path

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


@slow
@posix_only("a #!/bin/zsh stub")
def test_the_recording_script_stamps_the_second_each_sample_ran_in(tmp_path):
    """perf_record.sh's sampler stamps rss.csv and agx.csv with the second each tick starts in, read against the wall
    clock the same tick writes into pressure.csv: with an ioreg that takes 0.9 s, a tick count falls behind by the third
    row. The files are read while the recording runs (a failed one leaves none)."""
    stubs, out, program = hang_stubs(tmp_path)
    xcrun = stubs / "xcrun"
    xcrun.write_text(xcrun.read_text().replace("sleep 60", "sleep 8"))
    (stubs / "ioreg").write_text("#!/bin/sh\nsleep 0.9\n")
    (stubs / "ioreg").chmod(0o755)
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_MIN_FREE_GB="0",
               PATH=f"{stubs}:{os.environ['PATH']}")
    script = subprocess.Popen(["zsh", str(PKG / "perf_record.sh"), "clock", "1", "native", "-", str(tmp_path),
                               str(program)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
    wall = [int(ms) for ms in rows.get("pressure", [])]
    assert len(wall) >= 4, rows
    for kind in ("rss", "agx"):
        for t, ms in zip(rows[kind], wall):
            elapsed = (ms - wall[0]) / 1000
            assert elapsed - 1.3 < int(t) <= elapsed + 0.3, (kind, rows[kind], wall)
