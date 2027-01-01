"""preflight: what a recording needs, checked in milliseconds before any process starts."""
import collections
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

import support
from support import PKG, macos_only  # also puts src/ on sys.path
from metal_gpu_trace import call_context, config, paths, perf_record_windows, perf_report_host, preflight, recording

Usage = collections.namedtuple("Usage", "total used free")
GB = 2**30


def refused(words, **kw):
    """Calls preflight.check(**kw) and returns the ToolError text, after checking it holds each of `words`."""
    try:
        preflight.check(**kw)
    except paths.ToolError as error:
        for word in words:
            assert word in str(error), (word, str(error))
        return str(error)
    raise AssertionError(f"preflight must refuse {words}")


def setup(tmp_path, free_gb=500):
    """A Wine directory, a native program, an `xcrun` on PATH and a runs folder; returns the keyword arguments of a
    check that passes, with the screen readable and unlocked, the disk roomy and no lock."""
    wine = tmp_path / "wine"
    (wine / "bin").mkdir(parents=True)
    (wine / "bin" / "wine").write_text("#!/bin/sh\n")
    (wine / "bin" / "wine").chmod(0o755)
    program = tmp_path / "prog"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "xcrun").write_text('#!/bin/sh\n[ "$1" = --find ] && echo "$0"\n')
    (stubs / "xcrun").chmod(0o755)
    config.OUT = tmp_path / "runs"
    config.OUT.mkdir()
    config.LOCK = tmp_path / "lock"
    shutil.disk_usage = lambda path: Usage(2 * free_gb * GB, free_gb * GB, free_gb * GB)  # never the host's real disk
    return {"wine": str(wine), "command": [str(program)], "seconds": 30,
            "environ": {"PATH": str(stubs), "TMPDIR": str(tmp_path)}, "read": lambda argv: "no lock here",
            "alive": lambda pid: False}


class Saved:
    """Restores what a test changed: config.OUT, config.LOCK, shutil.disk_usage, sys.platform and preflight.elevated."""
    def __enter__(self):
        self.state = config.OUT, config.LOCK, shutil.disk_usage, sys.platform, os.kill, shutil.which, preflight.elevated
        return self

    def __exit__(self, *exc):
        config.OUT, config.LOCK, shutil.disk_usage, sys.platform, os.kill, shutil.which, preflight.elevated = self.state


def test_passes_when_everything_is_in_place(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        preflight.check(**kw)
        preflight.check(**{**kw, "wine": "native"})
        preflight.check(**{**kw, "wine": "attach", "command": ["1234"]})


def test_missing_wine_binary(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        refused(["no Wine", "native"], **{**kw, "wine": str(tmp_path / "nowhere")})
        assert str(tmp_path) not in refused(["no Wine"], **{**kw, "wine": str(tmp_path / "nowhere")}), "no path in the message"


def test_native_program_not_executable(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        plain = tmp_path / "plain"
        plain.write_text("x")
        if os.name != "nt":  # on Windows every file passes the executable check
            refused(["not an executable file"], **{**kw, "wine": "native", "command": [str(plain)]})
        refused(["not an executable file"], **{**kw, "wine": "native", "command": [str(tmp_path / "missing")]})


def test_no_xcrun(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        kw["environ"]["PATH"] = str(tmp_path / "empty")
        shutil.which = lambda name, path=None: None
        refused(["xcrun"], **kw)


def test_environment_report_says_ok_for_a_machine_that_can_record(tmp_path):
    """The reusable report F2.2's doctor and init share: one entry per check, all `ok` here, no invented warning."""
    with Saved():
        kw = setup(tmp_path)
        report = preflight.environment_report(wine=kw["wine"], seconds=30, environ=kw["environ"],
                                              read=kw["read"], alive=kw["alive"])
        names = [item["name"] for item in report["checks"]]
        assert report["ok"] is True, report
        assert names == ["python", "wine", "xctrace", "disk (temporary folder)", "disk (runs folder)", "screen", "lock"], names
        assert all(item["status"] == "ok" and "solution" not in item for item in report["checks"]), report


def test_old_python_says_to_run_it_with_uvx():
    """The interpreter below 3.11 gets a clear fix, `uvx metal-gpu-trace`, in the report `doctor` prints; 3.11 and later is ok."""
    for version, fine in (((3, 9, 6), False), ((3, 10, 14), False), ((3, 11, 0), True), ((3, 14, 1), True)):
        problem = preflight.python_problem(version)
        assert (problem is None) is fine, (version, problem)
        if not fine:
            assert "uvx metal-gpu-trace" in problem and ".".join(map(str, version)) in problem, problem
    assert preflight.python_problem() is None, "the interpreter that runs the tests is the supported one"
    report = preflight.environment_report(python=(3, 9, 6), environ={"PATH": ""}, platform="linux", which=lambda name, **kw: None)
    found = [item for item in report["checks"] if item["name"] == "python"]
    assert report["ok"] is False and found[0]["status"] == "missing" and found[0]["fatal"] is True, report
    assert "uvx metal-gpu-trace" in found[0]["solution"], found[0]


def test_missing_xctrace_says_to_install_xcode_not_the_command_line_tools(tmp_path):
    """xcrun ships with the Command Line Tools, which do not bring xctrace: `xcode-select --install` did not fix it."""
    with Saved():
        kw = setup(tmp_path)
        stub = tmp_path / "stubs" / "xcrun"
        stub.write_text('#!/bin/sh\necho "xcrun: error: unable to find utility \\"xctrace\\", not a developer tool or in '
                        'PATH" >&2\nexit 72\n')
        stub.chmod(0o755)
        text = refused(["xctrace", "Xcode", "App Store"], **kw)
        assert "xcode-select --install" not in text, text
        assert str(tmp_path) not in text, text
        report = preflight.environment_report(wine=kw["wine"], seconds=30, environ=kw["environ"],
                                              read=kw["read"], alive=kw["alive"])
        found = [item for item in report["checks"] if item["name"] == "xctrace"]
        assert report["ok"] is False and found[0]["status"] == "missing" and "Xcode" in found[0]["solution"], report
        assert str(tmp_path) not in found[0]["solution"], found[0]


def windows_report(tmp_path, which):
    """Returns the environment report of a Windows PC that has `which` and no Process Monitor in its cache."""
    return preflight.environment_report(wine="native", seconds=30, environ={"PATH": str(tmp_path / "empty"),
                                                                            "LOCALAPPDATA": str(tmp_path / "local")},
                                        read=lambda argv: "no lock here", alive=lambda pid: False,
                                        platform="win32", which=which)


def test_xctrace_is_found_with_the_callers_environment(tmp_path):
    """xcrun must see the DEVELOPER_DIR of the request, not the process's own: passing environ only to `which` was half
    the check, and `xcode-select` can point at the Command Line Tools while DEVELOPER_DIR names Xcode."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    xcrun = stubs / "xcrun"
    xcrun.write_text('#!/bin/sh\n[ "$DEVELOPER_DIR" = "test-developer-dir-4f1c9" ] && echo xctrace\n')
    xcrun.chmod(0o755)
    environ = {"PATH": str(stubs), "DEVELOPER_DIR": "test-developer-dir-4f1c9"}
    assert preflight.xctrace_problem(environ, shutil.which) is None
    assert preflight.xctrace_problem({"PATH": str(stubs)}, shutil.which) is not None


def test_windows_without_presentmon_says_how_to_install_it(tmp_path):
    """PresentMon is optional (the engine falls back to the desktop compositor), so the report names it without refusing.
    The lookup uses the `which` and `environ` the report received, not the process's own."""
    with Saved():
        report = windows_report(tmp_path, which=lambda name, **kw: None)
        found = [item for item in report["checks"] if item["name"] == "presentmon"]
        assert found[0]["status"] == "missing" and "perf_install" in found[0]["solution"], report
        assert report["ok"] is True, "without PresentMon the engine still records: the report must not refuse it"


def test_windows_presentmon_found_is_ok(tmp_path):
    with Saved():
        report = windows_report(tmp_path, which=lambda name, **kw: str(tmp_path / name))
        found = [item for item in report["checks"] if item["name"] == "presentmon"]
        assert found[0]["status"] == "ok" and "solution" not in found[0], report


def test_windows_permissions_say_whether_it_is_elevated_without_refusing(tmp_path):
    """PresentMon wants administrator rights; the file is still written, so the check is not fatal."""
    with Saved():
        for admin, status in ((False, "missing"), (True, "ok"), (None, "unknown")):
            preflight.elevated = lambda admin=admin: admin
            report = windows_report(tmp_path, which=lambda name, **kw: None)
            found = [item for item in report["checks"] if item["name"] == "permissions"][0]
            assert found["status"] == status and found["fatal"] is False, (admin, report)
            if admin is False:
                assert "not elevated" in found["solution"], found
            else:
                assert "solution" not in found, found
            assert report["ok"] is True, report


def test_not_enough_disk_names_the_override(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        shutil.disk_usage = lambda path: Usage(10 * GB, 9 * GB, 1 * GB)
        text = refused(["not enough free disk", "PERF_MIN_FREE_GB", "1 GB free", "26 GB needed"], **kw)
        assert str(tmp_path) not in text, text
        kw["environ"]["PERF_MIN_FREE_GB"] = "1"
        preflight.check(**kw)
        kw["environ"]["PERF_MIN_FREE_GB"] = "nonsense"  # not a number: the formula applies
        refused(["26 GB needed"], **kw)


def test_the_disk_refusal_says_what_fits(tmp_path):
    """The seconds it offers are the most the free space allows (disk_needed turned round); none are offered when none
    fit, without Instruments or when PERF_MIN_FREE_GB sets the need."""
    for free in (3, 4, 10, 24, 65):
        fits = int(preflight.disk_hint(free, {}).split("up to ")[1].split(" s")[0])
        assert preflight.disk_needed(fits, {}) <= free < preflight.disk_needed(fits + 1, {}), (free, fits)
        assert "tier=quick (macOS 27) needs 1 GB" in preflight.disk_hint(free, {})
    assert "up to" not in preflight.disk_hint(2, {}) and "tier=quick" in preflight.disk_hint(2, {})
    for text in (preflight.disk_hint(0, {}, True), preflight.disk_hint(24, {"PERF_MIN_FREE_GB": "99"})):
        assert "up to" not in text and "quick" not in text and "METAL_TRACE_MAX_DISK_MB" in text, text


@macos_only
def test_the_script_refuses_the_disk_as_preflight_does(tmp_path):
    """perf_record.sh, run by hand, offers the same ways out and names no path."""
    (tmp_path / "df").write_text("#!/bin/sh\necho h\necho 'd 1 1 25165824 1% /'\n")  # 24 GB free
    (tmp_path / "df").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "PERF_MIN_FREE_GB"}
    env.update(PERF_OUT=str(tmp_path), PERF_LOCK=str(tmp_path / ".recording"), METAL_TRACE_PYTHON=sys.executable,
               PATH=f"{tmp_path}:{os.environ['PATH']}")
    done = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "g", "30", "native", "-", "-", sys.executable],
                          env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 4 and preflight.disk_hint(24, {}) in done.stderr and str(tmp_path) not in done.stderr, done


def test_unreadable_disk_is_an_entry_of_the_environment_report(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        shutil.disk_usage = lambda path: (_ for _ in ()).throw(OSError("gone"))
        report = preflight.environment_report(seconds=30, environ=kw["environ"], read=kw["read"], alive=kw["alive"])
        found = [item for item in report["checks"] if item["name"].startswith("disk (")]
        assert len(found) == 2 and all(i["status"] == "missing" and i["fatal"] for i in found), report
        assert all("cannot be read" in i["solution"] and str(tmp_path) not in i["solution"] for i in found), found


def test_disk_formula_matches_the_shell():
    for seconds in (1, 10, 60):
        assert preflight.disk_needed(seconds, {}) == 2 + (seconds * 8 + 9) // 10, seconds
    assert preflight.disk_needed(30, {"PERF_MIN_FREE_GB": "7"}) == 7
    assert preflight.disk_needed(30, {"PERF_MIN_FREE_GB": "0"}) == 0


def test_runs_folder_that_does_not_exist_yet_uses_its_parent(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        config.OUT = tmp_path / "new" / "deeper"
        seen = []
        shutil.disk_usage = lambda path: seen.append(str(path)) or Usage(0, 0, 500 * GB)
        preflight.check(**kw)
        assert str(tmp_path) in seen and all(os.path.exists(p) for p in seen), seen


def test_locked_screen_refuses_and_names_the_override(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        kw["read"] = lambda argv: "... CGSSessionScreenIsLocked ..."
        refused(["screen is locked", "METAL_TRACE_ALLOW_LOCKED=1", "server"], **kw)


def test_locked_screen_allowed_with_env(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        kw["read"] = lambda argv: "CGSSessionScreenIsLocked"
        kw["environ"]["METAL_TRACE_ALLOW_LOCKED"] = "1"
        preflight.check(**kw)
        kw["environ"]["METAL_TRACE_ALLOW_LOCKED"] = "yes"  # only 1 counts
        refused(["screen is locked"], **kw)


def test_unreadable_screen_state_passes(tmp_path):
    with Saved():
        kw = setup(tmp_path)

        def broken(argv):
            raise OSError("no ioreg")
        kw["read"] = broken
        preflight.check(**kw)
        assert perf_report_host.screen_locked(broken) is None


def make_lock(tmp_path, pid):
    config.LOCK.mkdir()
    if pid is not None:
        (config.LOCK / "pid").write_text(f"{pid}\n")


def test_live_lock_refuses(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        make_lock(tmp_path, 4242)
        asked = []
        kw["alive"] = lambda pid: asked.append(pid) or True
        text = refused(["another recording is running"], **kw)
        assert asked == [4242] and str(tmp_path) not in text, (asked, text)


def test_dead_lock_passes(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        make_lock(tmp_path, 4242)
        preflight.check(**kw)


def test_lock_without_pid_passes(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        make_lock(tmp_path, None)
        preflight.check(**kw)
        (config.LOCK / "pid").write_text("not a number")
        preflight.check(**kw)


def test_lock_that_is_a_file_or_link_is_not_followed(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        pidfile = tmp_path / "elsewhere"
        pidfile.write_text("4242\n")
        config.LOCK.symlink_to(tmp_path, target_is_directory=True)
        (tmp_path / "pid").write_text("4242\n")
        kw["alive"] = lambda pid: True
        preflight.check(**kw)  # a link in place of the lock folder is not a live owner
        config.LOCK.unlink()
        config.LOCK.write_text("a file where the folder should be")
        preflight.check(**kw)


def test_lock_check_never_signals_on_windows(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        make_lock(tmp_path, 4242)
        del kw["alive"]
        sys.platform = "win32"

        def never(pid, sig):
            raise AssertionError("os.kill must not be called on Windows: it terminates the process there")
        os.kill = never
        asked = []
        saved = perf_record_windows.is_process_alive
        perf_record_windows.is_process_alive = lambda pid: asked.append(pid) or True
        try:
            refused(["another recording is running"], **kw)
        finally:
            perf_record_windows.is_process_alive = saved
        assert asked == [4242]


def test_windows_skips_xcrun_and_the_screen_and_needs_little_disk(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        sys.platform = "win32"
        kw["environ"] = {"PATH": str(tmp_path / "empty")}
        kw["read"] = lambda argv: (_ for _ in ()).throw(AssertionError("the screen is not read on Windows"))
        shutil.disk_usage = lambda path: Usage(0, 0, 3 * GB)
        preflight.check(**{**kw, "wine": "native", "seconds": 60})  # the macOS formula would ask 50 GB
        refused(["not enough free disk"], **{**kw, "wine": "native", "environ": {"PERF_MIN_FREE_GB": "9"}})


def test_linux_ci_shape_passes(tmp_path):
    """No ioreg (read raises OSError), a stub xcrun on PATH: the CI's machine passes."""
    with Saved():
        kw = setup(tmp_path)

        def no_ioreg(argv):
            raise OSError("ioreg not found")
        kw["read"] = no_ioreg
        shutil.which = lambda name, path=None: str(tmp_path / "stubs" / name) if name == "xcrun" else None
        preflight.check(**kw)


def test_default_alive_uses_a_signal_zero_and_counts_permission_denied_as_alive():
    if os.name == "posix":  # a real signal 0: on Windows it would be CTRL_C_EVENT and interrupt the test run
        assert preflight.process_alive(os.getpid()) is True
        assert preflight.process_alive(2**22 + 12345) is False
    with Saved():
        sys.platform = "linux"  # the POSIX branch, whatever machine runs the test

        def fake(pid, sig):
            assert sig == 0
            if pid == 1:
                raise PermissionError
            if pid != 4242:
                raise ProcessLookupError
        os.kill = fake
        assert preflight.process_alive(4242) is True
        assert preflight.process_alive(1) is True  # another user's process refuses the signal: it exists
        assert preflight.process_alive(4243) is False


def test_process_alive_never_signals_on_windows_even_when_called_directly():
    """os.kill(pid, 0) on Windows is CTRL_C_EVENT: asking about the test's own pid interrupted the whole pytest run."""
    with Saved():
        sys.platform = "win32"

        def never(pid, sig):
            raise AssertionError("os.kill must not be called on Windows")
        os.kill = never
        asked = []
        saved = perf_record_windows.is_process_alive
        perf_record_windows.is_process_alive = lambda pid: asked.append(pid) or True
        try:
            assert preflight.process_alive(os.getpid()) is True
            assert preflight.process_alive(0) is False  # a bad pid is refused before any platform call
            perf_record_windows.is_process_alive = lambda pid: False
            assert preflight.process_alive(os.getpid()) is False  # the engine's answer is the answer
        finally:
            perf_record_windows.is_process_alive = saved
        assert asked == [os.getpid()]


def test_record_runs_preflight_before_memory_pressure(tmp_path):
    saved = recording.hold_memory_pressure, preflight.check
    called = []
    recording.hold_memory_pressure = lambda *a, **k: called.append("pressure")

    def failing(**kw):
        raise paths.ToolError("preflight said no")
    preflight.check = failing
    try:
        try:
            recording.record("p", 5, "native", "-", str(tmp_path), ["prog"], True, memory_free_pct=30)
        except paths.ToolError as error:
            assert "preflight said no" in str(error)
        else:
            raise AssertionError("record must raise")
    finally:
        recording.hold_memory_pressure, preflight.check = saved
    assert called == [], "memory_pressure must not start for a doomed run"


@support.macos_only
def test_preflight_failure_starts_no_process(tmp_path):
    stubs, out, program = support.hang_stubs(tmp_path)
    # --find answers like a real xcrun (the preflight asks it); only a recording's own call touches the marker
    (stubs / "xcrun").write_text(f"#!/bin/zsh\n[[ $1 == --find ]] && {{ echo {program}; exit 0 }}\ntouch {tmp_path}/xctrace-ran\n")
    saved = config.OUT, config.LOCK, os.environ.get("PATH"), os.environ.pop("PERF_MIN_FREE_GB", None)
    config.OUT = out
    os.environ["PATH"] = f"{stubs}:{saved[2]}"
    os.environ["PERF_MIN_FREE_GB"] = "99999999"
    try:
        try:
            recording.record("n", 5, "native", "-", str(tmp_path), [str(program)], "", True)
        except paths.ToolError as error:
            assert "not enough free disk" in str(error), error
        else:
            raise AssertionError("a doomed recording must be refused")
    finally:
        config.OUT, config.LOCK = saved[:2]
        os.environ["PATH"] = saved[2]
        os.environ.pop("PERF_MIN_FREE_GB")
        if saved[3] is not None:
            os.environ["PERF_MIN_FREE_GB"] = saved[3]
    assert not (tmp_path / "xctrace-ran").exists() and not list(out.iterdir())


def test_first_progress_says_the_worst_case(tmp_path):
    saved = call_context.progress, config.PACKAGE_DIR, config.OUT
    seen = []
    call_context.progress = lambda done, total, message: seen.append((done, total, message))
    config.OUT = tmp_path
    config.PACKAGE_DIR = tmp_path  # no perf_record.sh here: the run fails right after its first progress line
    try:
        try:
            recording.record_run("q", 20, "native", "-", str(tmp_path), ["prog"], layer={"none": "x"})
        except (paths.ToolError, OSError, FileNotFoundError):
            pass
    finally:
        call_context.progress, config.PACKAGE_DIR, config.OUT = saved
    limit = recording.deadline(20)
    assert seen[0] == (0, limit, f"recording: up to {limit} s including read-back"), seen


def test_hostile_pid_files_are_not_a_live_owner(tmp_path):
    """A pid of 0 (a signal to a whole process group), a negative or huge one, text, or a link or FIFO in place of the pid
    file never counts as a live owner and never raises."""
    with Saved():
        kw = setup(tmp_path)
        kw["alive"] = preflight.process_alive
        config.LOCK.mkdir()
        for text in ("0", "-1", "9" * 40, "1e3", "", "12 34", "\x00", "4294967297"):
            (config.LOCK / "pid").write_text(text)
            preflight.check(**kw)
        (config.LOCK / "pid").unlink()
        (config.LOCK / "pid").symlink_to(tmp_path / "prog")
        preflight.check(**kw)
        (config.LOCK / "pid").unlink()
        os.mkfifo(config.LOCK / "pid")
        preflight.check(**kw)  # a FIFO would block a plain read
    assert [preflight.process_alive(p) for p in (0, -1, 2**31, 10**30, "1", None, True)] == [False] * 7
    assert preflight.process_alive(0) is False and preflight.process_alive(-1) is False
    assert preflight.process_alive(10**30) is False and preflight.process_alive(os.getpid()) is True


def test_seconds_are_checked_before_anything_else(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        for bad in (0, -5, "abc", 3601, None, True, [1], 1.5e400):
            refused(["seconds"], **{**kw, "seconds": bad})
        preflight.check(**{**kw, "seconds": "20"})
        kw["environ"]["PERF_MIN_FREE_GB"] = "1"  # 3600 s would ask for 2882 GB
        preflight.check(**{**kw, "seconds": 3600})


def test_record_checks_the_label_before_pressure_and_preflight(tmp_path):
    saved = recording.hold_memory_pressure, preflight.check
    called = []
    recording.hold_memory_pressure = lambda *a, **k: called.append("pressure")
    preflight.check = lambda **kw: called.append("preflight")
    try:
        try:
            recording.record("bad label!", 5, "native", "-", str(tmp_path), ["prog"], True, memory_free_pct=30)
        except paths.ToolError as error:
            assert "label holds" in str(error)
        else:
            raise AssertionError("an odd label must be refused")
    finally:
        recording.hold_memory_pressure, preflight.check = saved
    assert called == []


def test_attach_goes_through_preflight(tmp_path):
    saved = preflight.check, recording.record_run
    seen = []
    preflight.check = lambda **kw: seen.append(kw)
    recording.record_run = lambda *a, **k: {}
    try:
        recording.tool_perf_attach("at", "1234", seconds=7)
    finally:
        preflight.check, recording.record_run = saved
    assert seen[0]["wine"] == "attach" and seen[0]["command"] == ["1234"] and seen[0]["seconds"] == 7, seen


def test_what_worked_before_still_passes(tmp_path):
    """Hardening must not refuse the forms the package itself passes: seconds as digits or a whole float, Path objects."""
    import pathlib
    with Saved():
        kw = setup(tmp_path)
        kw["environ"]["PERF_MIN_FREE_GB"] = "1"
        for seconds in (20, "20", 20.0, " 20 "):
            preflight.check(**{**kw, "seconds": seconds})
        preflight.check(**{**kw, "wine": pathlib.Path(kw["wine"]), "command": [pathlib.Path(kw["command"][0])]})
        preflight.check(**{**kw, "wine": "native", "command": [pathlib.Path(kw["command"][0])]})
        for bad in ("10_0", 10.5, 3600.9, "２０", "1e1", float("nan"), float("inf")):
            refused(["seconds"], **{**kw, "seconds": bad})


def test_missing_path_in_environ_is_not_the_process_path(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        kw["environ"] = {"TMPDIR": str(tmp_path), "PERF_MIN_FREE_GB": "1"}
        refused(["xcrun"], **kw)


def test_a_pid_beyond_what_the_system_gives_is_never_asked_about(tmp_path):
    """On Windows OpenProcess takes a 32-bit pid: a lock file with a larger one must not reach it (ctypes raises)."""
    with Saved():
        kw = setup(tmp_path)
        asked = []
        kw["alive"] = lambda pid: asked.append(pid) or True
        make_lock(tmp_path, 2**31)
        preflight.check(**kw)
        assert asked == [], asked
        (config.LOCK / "pid").write_text(str(2**31 - 1))
        refused(["another recording is running"], **kw)
        assert asked == [2**31 - 1], asked


def test_windows_is_process_alive_refuses_a_pid_outside_32_bits_before_the_api():
    """OpenProcess takes a 32-bit pid and a stale lock file can hold anything; on macOS reaching ctypes.windll raises."""
    for pid in (0, -1, 2**31, 2**32 + 1, 10**20):
        assert perf_record_windows.is_process_alive(pid) is False, pid


# --- release 0.32: the GPU's load before recording ----------------------------------------------------------------------------

def ioreg_with(*percents):
    """The text `ioreg -c IOAccelerator` prints for accelerators using `percents` of their device."""
    return "\n".join(f'    | "PerformanceStatistics" = {{"Renderer Utilization %"=1,"Device Utilization %"={p},"x"=2}}'
                     for p in percents)


def sequence_reader(*answers):
    """A `read` that answers each call with the next of `answers` (the last one again after that) and counts the calls."""
    calls = []

    def read(argv):
        calls.append(argv)
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer
    read.calls = calls
    return read


def never_sleeps(seconds):
    raise AssertionError("a quiet GPU needs no second look")


def test_a_quiet_gpu_is_read_once_without_waiting():
    read = sequence_reader(ioreg_with(3))
    assert perf_report_host.gpu_load(read, never_sleeps) == {"device_pct": 3.0, "samples": 1}
    assert len(read.calls) == 1 and read.calls[0][0] == "ioreg", read.calls


def test_a_loaded_gpu_is_read_three_times_and_averaged():
    slept = []
    read = sequence_reader(ioreg_with(60), ioreg_with(40), ioreg_with(20))
    got = perf_report_host.gpu_load(read, slept.append)
    assert got == {"device_pct": 40.0, "samples": 3} and slept == [0.25, 0.25], (got, slept)


def test_with_several_accelerators_the_busiest_counts_and_nonsense_is_ignored():
    assert perf_report_host.gpu_load(sequence_reader(ioreg_with(2, 7)), never_sleeps)["device_pct"] == 7.0
    assert perf_report_host.gpu_load(sequence_reader(ioreg_with(250, 1000, 4)), never_sleeps)["device_pct"] == 4.0


def test_an_unreadable_gpu_load_is_none_never_zero():
    for answer in ("", "no gpu here", OSError("no ioreg"), ioreg_with(250)):
        assert perf_report_host.gpu_load(sequence_reader(answer), never_sleeps) is None, answer
    # a failed second look keeps the first reading
    got = perf_report_host.gpu_load(sequence_reader(ioreg_with(50), OSError("gone"), OSError("gone")), lambda s: None)
    assert got == {"device_pct": 50.0, "samples": 1}, got


def report_with(tmp_path, *answers, platform=None):
    with Saved():
        kw = setup(pathlib.Path(tempfile.mkdtemp(dir=tmp_path)))  # a folder per call: setup makes its folders afresh
        return preflight.environment_report(wine=kw["wine"], seconds=30, environ=kw["environ"],
                                            read=sequence_reader(*answers), alive=kw["alive"], sleep=lambda s: None,
                                            platform=platform)


def test_the_report_says_a_busy_gpu_without_refusing_to_record(tmp_path):
    report = report_with(tmp_path, ioreg_with(55))
    gpu = next(item for item in report["checks"] if item["name"] == "gpu")
    assert gpu["status"] == "busy" and gpu["fatal"] is False and report["ok"] is True, report
    assert "55" in gpu["solution"] and "close" in gpu["solution"] and "/" not in gpu["solution"], gpu
    names = [item["name"] for item in report["checks"]]
    assert names.index("screen") < names.index("gpu") < names.index("lock"), names


def test_the_report_says_ok_for_a_quiet_gpu_and_is_silent_when_it_cannot_tell(tmp_path):
    quiet = report_with(tmp_path, ioreg_with(2))
    assert next(item for item in quiet["checks"] if item["name"] == "gpu") == {"name": "gpu", "status": "ok", "fatal": False}
    assert "gpu" not in [item["name"] for item in report_with(tmp_path, "no gpu here")["checks"]]


def test_windows_reports_no_gpu_load(tmp_path):
    assert "gpu" not in [item["name"] for item in report_with(tmp_path, ioreg_with(90), platform="win32")["checks"]]


def test_check_records_on_a_busy_gpu(tmp_path):
    with Saved():
        kw = setup(tmp_path)
        kw["read"] = sequence_reader(ioreg_with(95))
        preflight.check(**kw)


def test_the_real_gpu_load_of_this_mac_is_a_percentage_or_unknown():
    load = perf_report_host.gpu_load()
    assert load is None or (0 <= load["device_pct"] <= 100 and 1 <= load["samples"] <= 3), load


def test_perf_doctor_tool_says_what_the_doctor_command_says(tmp_path):
    """perf_doctor is a read-only tool whose answer holds the same checks as `doctor`, and it names no path."""
    import contextlib
    import io
    from metal_gpu_trace import cli, registry, worker
    assert registry.TOOLS["perf_setup"][2]["readOnlyHint"] is True
    saved = os.environ.get("PERF_MIN_FREE_GB"), config.OUT, perf_report_host.gpu_load
    os.environ["PERF_MIN_FREE_GB"], config.OUT = "999999999", tmp_path / "runs"
    # both answers sample the real GPU a moment apart; a fixed load keeps a busy Mac from making them differ
    perf_report_host.gpu_load = lambda *_: {"device_pct": 0.0, "samples": 1}
    try:
        result = worker.call("perf_doctor", {})
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = cli.doctor([])
    finally:
        if saved[0] is None:
            os.environ.pop("PERF_MIN_FREE_GB")
        else:
            os.environ["PERF_MIN_FREE_GB"] = saved[0]
        config.OUT, perf_report_host.gpu_load = saved[1], saved[2]
    report = result["structuredContent"]
    assert not result.get("isError") and report["ok"] is False and code == 2, (result, code)
    lines = printed.getvalue().splitlines()
    for item in report["checks"]:
        assert any(line.split()[:2] == [item["status"], item["name"]] or line.startswith(f"{item['status']:<8} {item['name']}")
                   for line in lines), (item, lines)
    assert any(c["name"].startswith("disk") and c["status"] == "missing" for c in report["checks"]), report
    assert str(tmp_path) not in result["content"][0]["text"], "a report is shared: it names no path"
    assert report["update"]["status"] == "off", report  # the tests turn the PyPI read off (support.py)
    assert any(line.startswith("off      version") for line in lines), lines


def test_update_notice_says_when_pypi_has_a_newer_release_and_never_installs():
    """update_notice compares the running version with PyPI's newest release: newer says so with the manual fix, equal
    or older is ok, an unreadable or odd version is unknown, and METAL_TRACE_NO_UPDATE_CHECK=1 never asks PyPI."""
    def answer(value):
        def fetch():
            if isinstance(value, Exception):
                raise value
            return value
        return fetch

    on = {}
    cases = [  # (current, environ, PyPI answer, status, latest)
        ("0.34.1", on, answer("0.35.0"), "available", "0.35.0"),
        ("0.9.9", on, answer("0.10.0"), "available", "0.10.0"),  # by number, not as text
        ("0.35.0", on, answer("0.35.0"), "ok", "0.35.0"),
        ("0.36.0", on, answer("0.35.0"), "ok", "0.35.0"),  # a build ahead of PyPI
        ("0.35.0", on, answer(OSError("offline")), "unknown", None),
        ("0.35.0", on, answer(ValueError("bad JSON")), "unknown", None),
        ("0.35.0", on, answer("1.0.0rc1"), "unknown", None),
        ("0.35.0", on, answer(None), "unknown", None),
        (None, on, answer("0.35.0"), "unknown", None),  # the version was never configured
        ("0.34.1", {"METAL_TRACE_NO_UPDATE_CHECK": "1"}, answer(AssertionError("PyPI was asked")), "off", None),
    ]
    for current, environ, fetch, status, latest in cases:
        notice = preflight.update_notice(current, environ=environ, fetch=fetch)
        assert notice["status"] == status and notice.get("latest") == latest and notice["current"] == current, notice
        assert ("solution" in notice) == (status in ("available", "unknown")), notice
        if status == "available":
            assert latest in notice["solution"] and "by hand" in notice["solution"], notice


def test_latest_on_pypi_reads_info_version_and_refuses_any_other_shape():
    """latest_on_pypi returns PyPI's info.version and raises ValueError for an answer without it as text."""
    import io
    import json

    saved = preflight.urllib.request.urlopen
    try:
        for body, expected in [
            (json.dumps({"info": {"version": "0.35.0"}, "releases": {}}), "0.35.0"),
            (json.dumps({"info": {"version": 35}}), ValueError),
            (json.dumps({"info": None}), ValueError),
            (json.dumps(["0.35.0"]), ValueError),
            ("not json", ValueError),
        ]:
            preflight.urllib.request.urlopen = lambda url, timeout, body=body: io.BytesIO(body.encode())
            if expected is ValueError:
                try:
                    preflight.latest_on_pypi()
                except ValueError:
                    continue
                raise AssertionError(f"no ValueError for {body}")
            assert preflight.latest_on_pypi() == expected
    finally:
        preflight.urllib.request.urlopen = saved
