"""The samplers' seconds keep to the clock, whatever each tick's own work costs: disk_io.ticks and perf_record.sh."""
import os
import subprocess
import time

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
