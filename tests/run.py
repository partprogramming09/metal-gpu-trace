"""Runs every test_* function of every tests/test_*.py without pytest: python3 -I tests/run.py [--fast] [module ...].

--fast leaves out the tests marked support.slow (real processes, seconds each) for a quick loop while working; run the
whole suite before a commit, as CI does.

Each module runs its tests in source order; a test that takes tmp_path gets a fresh temporary directory. The first
failure stops the run with its traceback and a non-zero exit, and so does a module that leaves a process it started
running (not on Windows). test_perf_record_windows.py is left out: it needs pytest and Windows."""
import importlib
import inspect
import os
import pathlib
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SKIP = {"test_perf_record_windows"}
MARK = "METAL_GPU_TRACE_TEST_RUN"
LEFTOVER_WAIT_S = 6.0  # frame_capture leaves a `sleep 3` on purpose when it stops a program: 3 s was a tie


def leftovers():
    """Returns "pid command" for each process this run started that is still alive: one in the run's process group (an
    orphan keeps it), or one whose environment carries the run's MARK (a program that started a session of its own;
    macOS hides the environment of its system binaries, which the group still catches)."""
    if sys.platform == "win32":
        return []
    mark, me, found = os.environ.get(MARK), os.getpid(), {}
    ps = subprocess.Popen(["ps", "-axww", "-o", "pid=,pgid=,command="], stdout=subprocess.PIPE, text=True)
    for line in ps.communicate()[0].splitlines():
        pid, pgid, *command = line.split(None, 2)
        if int(pgid) == os.getpgrp() and int(pid) not in (me, ps.pid):
            found[int(pid)] = " ".join(command)
    if mark:
        pids = set()
        if sys.platform == "darwin":
            env = subprocess.Popen(["ps", "-axEww", "-o", "pid=,command="], stdout=subprocess.PIPE, text=True)
            pids = {int(line.split(None, 1)[0]) for line in env.communicate()[0].splitlines() if f"{MARK}={mark}" in line}
            pids.discard(env.pid)
        else:
            for proc in pathlib.Path("/proc").glob("[0-9]*"):
                try:
                    if f"{MARK}={mark}".encode() in (proc / "environ").read_bytes().split(b"\0"):
                        pids.add(int(proc.name))
                except OSError:
                    continue
        pids -= {me, ps.pid}
        if pids:
            names = subprocess.run(["ps", "-o", "pid=,command=", "-p", ",".join(map(str, pids))], capture_output=True,
                                   text=True).stdout.splitlines()
            for name in names:
                pid, *command = name.split(None, 1)
                found[int(pid)] = " ".join(command)
    return [f"{pid} {command}" for pid, command in sorted(found.items())]


def check_leftovers(module):
    """Exits naming `module` when it left processes running after LEFTOVER_WAIT_S; kills them first."""
    end = time.monotonic() + LEFTOVER_WAIT_S
    while (left := leftovers()) and time.monotonic() < end:
        time.sleep(0.2)
    if left:
        for line in left:
            try:
                os.kill(int(line.split()[0]), signal.SIGKILL)
            except OSError:
                pass
        sys.exit(f"{module} left processes running (killed now):\n  " + "\n  ".join(left))


def tests_of(module):
    """Returns the module's test_* functions in source order."""
    found = [f for name, f in vars(module).items() if name.startswith("test_") and callable(f)
             and getattr(inspect.unwrap(f), "__module__", None) == module.__name__]
    return sorted(found, key=lambda f: inspect.unwrap(f).__code__.co_firstlineno)


def run(test):
    """Runs one test; returns False when it skipped itself (unittest.SkipTest, as support.posix_only raises on Windows)."""
    try:
        if inspect.signature(test).parameters:
            with tempfile.TemporaryDirectory() as tmp:
                test(pathlib.Path(tmp).resolve())
        else:
            test()
    except unittest.SkipTest as skip:
        print(f"skipped {test.__name__}: {skip}")
        return False
    return True


def chosen(tests, fast):
    """Returns (the tests to run, how many --fast left out)."""
    kept = [t for t in tests if not (fast and getattr(t, "slow", False))]
    return kept, len(tests) - len(kept)


def main(args):
    unknown = [a for a in args if a.startswith("-") and a != "--fast"]
    if unknown:
        sys.exit(f"unknown option {unknown[0]}; usage: python3 -I tests/run.py [--fast] [module ...]")
    fast = "--fast" in args
    names = [a for a in args if a != "--fast"]
    os.environ.setdefault(MARK, secrets.token_hex(8))
    if sys.platform != "win32" and os.getpgrp() != os.getpid() and not sys.stdin.isatty():
        os.setpgrp()  # a group of its own, so a process left in it is this run's; a terminal's job control already does it
    sys.path.insert(0, str(HERE))
    import support  # noqa: F401  (puts src/ on sys.path)
    names = names or sorted(p.stem for p in HERE.glob("test_*.py") if p.stem not in SKIP)
    count = left_out = 0
    for name in names:
        tests, skipped = chosen(tests_of(importlib.import_module(name)), fast)
        left_out += skipped
        for test in tests:
            count += run(test)
        check_leftovers(name)
    print(f"{count} tests ok" + (f", {left_out} slow ones left out (--fast)" if fast else ""))
    print("ok")


if __name__ == "__main__":
    main(sys.argv[1:])
