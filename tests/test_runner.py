"""tests/run.py: which tests --fast leaves out, and the options it refuses."""
import subprocess
import sys

import run
from support import ROOT, macos_only, posix_only, slow


def plain(tmp_path):
    return None


@slow
def marked(tmp_path):
    return None


@macos_only
@slow
def marked_inside(tmp_path):
    return None


@slow
@macos_only
def marked_outside(tmp_path):
    return None


def test_fast_leaves_out_slow_tests_whatever_the_decorator_order():
    tests = [plain, marked, marked_inside, marked_outside]
    assert run.chosen(tests, fast=False) == (tests, 0)
    assert run.chosen(tests, fast=True) == ([plain], 3)


def test_an_unknown_option_is_refused_before_any_test_runs():
    proc = subprocess.run([sys.executable, "-I", str(ROOT / "tests" / "run.py"), "--fsat"],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode != 0 and "unknown option --fsat" in proc.stderr, proc
    assert "tests ok" not in proc.stdout, proc


@posix_only("ps and process groups")
def test_leftovers_names_a_process_a_test_left_running_until_it_ends():
    """A child left in the run's process group is found by its group; one that started a session of its own is found
    by the run's mark in its environment (only under tests/run.py, which sets the mark)."""
    import os
    kept = subprocess.Popen(["sleep", "30"])
    away = None
    if os.environ.get(run.MARK):
        away = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        found = run.leftovers()
        assert any(line.startswith(f"{kept.pid} ") for line in found), found
        if away:
            assert any(line.startswith(f"{away.pid} ") for line in found), found
    finally:
        for proc in (kept, away):
            if proc:
                proc.kill()
                proc.wait()
    assert not [line for line in run.leftovers() if line.startswith((f"{kept.pid} ", f"{away and away.pid} "))]
