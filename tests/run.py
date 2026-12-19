"""Runs every test_* function of every tests/test_*.py without pytest: python3 -I tests/run.py [--fast] [module ...].

--fast leaves out the tests marked support.slow (real processes, seconds each) for a quick loop while working; run the
whole suite before a commit, as CI does.

Each module runs its tests in source order; a test that takes tmp_path gets a fresh temporary directory. The first
failure stops the run with its traceback and a non-zero exit. test_perf_record_windows.py is left out: it needs
pytest and Windows."""
import importlib
import inspect
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SKIP = {"test_perf_record_windows"}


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
    sys.path.insert(0, str(HERE))
    import support  # noqa: F401  (puts src/ on sys.path)
    names = names or sorted(p.stem for p in HERE.glob("test_*.py") if p.stem not in SKIP)
    count = left_out = 0
    for name in names:
        tests, skipped = chosen(tests_of(importlib.import_module(name)), fast)
        left_out += skipped
        for test in tests:
            count += run(test)
    print(f"{count} tests ok" + (f", {left_out} slow ones left out (--fast)" if fast else ""))
    print("ok")


if __name__ == "__main__":
    main(sys.argv[1:])
