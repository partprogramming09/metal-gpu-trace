"""tests/run.py: which tests --fast leaves out, and the options it refuses."""
import subprocess
import sys

import run
from support import ROOT, macos_only, slow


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
