"""Tests of reading macOS crash reports (.ips) into a run's `crash` block: matching the program and its children inside
the recording, what each report keeps, files that are not reports, and waiting for a report macOS writes late."""
import json
import os

import support  # noqa: F401  (puts src/ on sys.path)

from metal_gpu_trace import crash_reports

PID, CHILD, OTHER = 4100, 4200, 9900
START_MS = 1_797_896_574_000  # 2026-12-21 18:42:54.000 -0500
TZ = "-0500"


def capture(offset_ms):
    """The `captureTime` text of a report written `offset_ms` after START_MS."""
    import datetime
    when = datetime.datetime.fromtimestamp((START_MS + offset_ms) / 1000, datetime.timezone(datetime.timedelta(hours=-5)))
    return when.strftime("%Y-%m-%d %H:%M:%S.") + f"{when.microsecond // 100:04d} {TZ}"


def report(pid=PID, name="game", offset_ms=3000, parent=1, bug_type="309", translated=False, frames=None, **extra):
    """A report shaped like the ones macOS 27 writes: a JSON header line, then the JSON body."""
    images = [{"name": "libsystem_kernel.dylib", "path": "/usr/lib/system/libsystem_kernel.dylib"},
              {"name": "libdxmt.dylib", "path": "/Users/someone/wine/lib/libdxmt.dylib"},
              {"name": "game", "path": "/Users/someone/game"}]
    body = {"procName": name, "pid": pid, "parentPid": parent, "captureTime": capture(offset_ms),
            "translated": translated, "faultingThread": 0, "usedImages": images,
            "exception": {"type": "EXC_BAD_ACCESS", "signal": "SIGSEGV",
                          "subtype": "KERN_INVALID_ADDRESS at 0x0000000000000010"},
            "threads": [{"triggered": True, "frames": frames if frames is not None else [
                {"imageIndex": 0, "symbol": "__pthread_kill"}, {"imageIndex": 1, "symbol": "dxmt::Present"},
                {"imageIndex": 2, "symbol": "main"}]}]} | extra
    return json.dumps({"bug_type": bug_type, "name": name}) + "\n" + json.dumps(body)


def write(folder, name, text, mtime_ms=None):
    path = folder / name
    path.write_text(text)
    when = (mtime_ms or START_MS + 5000) / 1000
    os.utime(path, (when, when))
    return path


def find(folder, **kw):
    args = {"pid": PID, "start_ms": START_MS, "end_ms": START_MS + 30_000, "wait_s": 0}
    return crash_reports.find(folder, **(args | kw))


def test_a_crash_of_the_program_is_kept_without_paths_or_addresses(tmp_path):
    """The program's report gives its exception, signal, second, Rosetta flag and the first frame outside the system
    libraries (the layer, here), with no path and no address anywhere in the block."""
    write(tmp_path, "game-2026-12-21-184257.ips", report(translated=True))
    block = find(tmp_path)
    assert block == {"source": "macos_crash_report", "count": 1, "reports": [{
        "process": "game", "relation": "program", "at_s": 3.0, "exception": "EXC_BAD_ACCESS", "signal": "SIGSEGV",
        "subtype": "KERN_INVALID_ADDRESS", "translated": True, "image": "libdxmt.dylib", "symbol": "dxmt::Present"}]}, block
    text = json.dumps(block)
    assert "/" not in text and "0x" not in text, text


def test_which_reports_count(tmp_path):
    """A child (by parent pid) counts as `child`; another process (also one with the program's name), a report before or well after the recording, and a
    report that is not a crash (bug_type other than 309) do not count."""
    for name, text, expected in (
        ("child", report(pid=CHILD, name="winedevice", parent=PID), [("winedevice", "child")]),
        ("same name, other pid", report(pid=OTHER, name="game"), []),
        ("another process", report(pid=OTHER, name="Safari"), []),
        ("before the recording", report(offset_ms=-5000), []),
        ("long after it", report(offset_ms=60_000), []),
        ("a hang report", report(bug_type="288"), []),
    ):
        folder = tmp_path / name.replace(" ", "_").replace(",", "")
        folder.mkdir()
        write(folder, "x.ips", text)
        block = find(folder)
        assert [(r["process"], r["relation"]) for r in block["reports"]] == expected, (name, block)
        assert block["count"] == len(expected), name


def test_frames_without_a_named_image(tmp_path):
    """Under Rosetta the top frame may have no image: the first frame with one outside the system is taken; when every
    frame is a system one, the top named frame is; with no frames, image and symbol are left out."""
    for frames, image, symbol in (
        ([{"symbol": None}, {"imageIndex": 2, "symbol": "main"}], "game", "main"),
        ([{"imageIndex": 0, "symbol": "__pthread_kill"}], "libsystem_kernel.dylib", "__pthread_kill"),
        ([], None, None),
    ):
        folder = tmp_path / f"f{len(frames)}{image}"
        folder.mkdir()
        write(folder, "x.ips", report(frames=frames))
        got = find(folder)["reports"][0]
        assert (got.get("image"), got.get("symbol")) == (image, symbol), (frames, got)


def test_files_that_are_not_reports(tmp_path):
    """Broken JSON, a missing or non-integer pid, an unreadable time and an oversized file are counted as `unreadable`;
    other suffixes, links and files older than the recording are not read at all."""
    write(tmp_path, "broken.ips", "{not json")
    write(tmp_path, "nopid.ips", report(pid=None))
    write(tmp_path, "strpid.ips", report(pid="4100"))
    bad_time = json.loads(report().split("\n", 1)[1]) | {"captureTime": "yesterday"}
    write(tmp_path, "badtime.ips", json.dumps({"bug_type": "309"}) + "\n" + json.dumps(bad_time))
    write(tmp_path, "huge.ips", report() + " " * crash_reports.MAX_BYTES)
    write(tmp_path, "notes.txt", report())
    write(tmp_path, "old.ips", report(), mtime_ms=START_MS - 60_000)
    real = write(tmp_path, "real.json", report())
    (tmp_path / "link.ips").symlink_to(real)
    assert find(tmp_path) == {"source": "macos_crash_report", "count": 0, "reports": [], "unreadable": 5}


def test_many_crashes_keep_the_first_five(tmp_path):
    """`count` is every match; `reports` keeps the first MAX_REPORTS by time."""
    for i in range(7):
        write(tmp_path, f"c{i}.ips", report(pid=PID + 1 + i, parent=PID, offset_ms=1000 * (7 - i)))
    block = find(tmp_path)
    assert block["count"] == 7 and len(block["reports"]) == crash_reports.MAX_REPORTS, block
    assert [r["at_s"] for r in block["reports"]] == [1.0, 2.0, 3.0, 4.0, 5.0], block


def test_no_folder_means_not_checked(tmp_path):
    """Without the folder (not macOS, or a user without one) there is no block: absent means not checked."""
    assert find(tmp_path / "missing") is None


def test_waits_for_a_report_written_late(tmp_path):
    """macOS writes the report about 5 s after the crash: with wait_s the folder is read again each second until a
    match appears, and not waited on when one is already there or wait_s is 0."""
    naps = []

    def nap(seconds):
        naps.append(seconds)
        if len(naps) == 2:
            write(tmp_path, "late.ips", report())

    block = crash_reports.find(tmp_path, pid=PID, start_ms=START_MS, end_ms=START_MS + 30_000, wait_s=10,
                               sleep=nap)
    assert block["count"] == 1 and naps == [1, 1], (block, naps)
    naps.clear()
    crash_reports.find(tmp_path, pid=PID, start_ms=START_MS, end_ms=START_MS + 30_000, wait_s=10, sleep=nap)
    assert naps == [], naps
    # a child's earlier report does not end the wait for the program's own
    both = tmp_path / "both"
    both.mkdir()
    write(both, "child.ips", report(pid=PID + 1, parent=PID, offset_ms=1000))

    def nap_both(seconds):
        naps.append(seconds)
        if len(naps) == 2:
            write(both, "late.ips", report())

    block = crash_reports.find(both, pid=PID, start_ms=START_MS, end_ms=START_MS + 30_000, wait_s=10, sleep=nap_both)
    assert [r["relation"] for r in block["reports"]] == ["child", "program"] and naps == [1, 1], (block, naps)
    assert find(tmp_path / "empty_not_there") is None


def test_crashed_says_which_endings_are_crashes():
    """A signal that only a fault or abort sends is a crash; the recording's own SIGKILL, a normal exit and a missing
    reason are not."""
    for reason, expected in (("SIGSEGV", True), ("SIGABRT", True), ("SIGBUS", True), ("SIGILL", True),
                             ("SIGKILL", False), ("exit(0)", False), (None, False), (7, False)):
        assert crash_reports.crashed(reason) is expected, reason


def test_a_folder_or_report_that_cannot_be_read_never_breaks_the_recording(tmp_path):
    """A folder that cannot be listed gives an explicit `error` instead of raising; a report macOS moves away between
    listing and reading is skipped; Rosetta's and Apple's own images count as system ones for `image`."""
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        assert find(locked) == {"source": "macos_crash_report", "count": 0, "reports": [],
                                "error": "the crash report folder could not be read"}
    finally:
        locked.chmod(0o755)
    gone = tmp_path / "gone"
    gone.mkdir()
    write(gone, "x.ips", report())
    entries = list(os.scandir(gone))
    (gone / "x.ips").unlink()  # listed, then moved away by ReportCrash
    original = crash_reports.os.scandir
    crash_reports.os.scandir = lambda folder: iter(entries)
    try:
        assert find(gone) == {"source": "macos_crash_report", "count": 0, "reports": []}
    finally:
        crash_reports.os.scandir = original
    rosetta = tmp_path / "rosetta"
    rosetta.mkdir()
    body = json.loads(report().split("\n", 1)[1])
    body["usedImages"] = [{"name": "libRosettaRuntime", "path": "/Library/Apple/usr/libexec/oah/libRosettaRuntime"},
                          {"name": "runtime", "path": "/usr/libexec/rosetta/runtime"}, {"name": "game", "path": "/x/game"}]
    body["threads"][0]["frames"] = [{"imageIndex": 0, "symbol": "a"}, {"imageIndex": 1, "symbol": "b"},
                                    {"imageIndex": 2, "symbol": "main"}]
    write(rosetta, "x.ips", json.dumps({"bug_type": "309"}) + "\n" + json.dumps(body))
    assert find(rosetta)["reports"][0]["image"] == "game"


def unhandled(what, address="00000001400014D5", thread="0024"):
    """The line Wine writes to the program's stderr when no handler takes an exception (kernelbase start_debugger)."""
    return f"wine: {what} at address {address} (thread {thread}), starting debugger...\n"


WINE_CASES = [  # what Wine says → the entry kept; every message format_exception_msg writes
    ("Unhandled page fault on write access to 0000000000000010", {"exception": "page fault", "access": "write"}),
    ("Unhandled page fault on read access to FFFFFFFFFFFFFFFF", {"exception": "page fault", "access": "read"}),
    ("Unhandled page fault on execute access to 0000000000000000", {"exception": "page fault", "access": "execute"}),
    ("Unhandled page fault", {"exception": "page fault"}),
    ("Unhandled division by zero", {"exception": "division by zero"}),
    ("Unhandled stack overflow", {"exception": "stack overflow"}),
    ("Unhandled illegal instruction", {"exception": "illegal instruction"}),
    ("Unimplemented function ucrtbase.dll._get_heap_handle called",
     {"exception": "unimplemented function", "function": "ucrtbase.dll._get_heap_handle"}),
    ("Unimplemented function d3d12.dll.6 called", {"exception": "unimplemented function", "function": "d3d12.dll.6"}),
    ("Unhandled exception 0xc0000409 in thread 24", {"exception": "exception", "code": "0xc0000409"}),
    ("Critical section 000000007BC4A2C0 wait failed", {"exception": "critical section wait failed"}),
    ("Assertion failed", {"exception": "assertion failed"}),
    ("Unhandled ^C", {"exception": "control-c"}),
    ("Unhandled #something a later Wine writes#", {"exception": "other"}),  # counted, never dropped
]


def test_wine_says_what_it_caught_without_addresses():
    for what, entry in WINE_CASES:
        block = crash_reports.wine_unhandled(["before\n", unhandled(what), "WineDbg attached to pid 0020\n"])
        assert block == {"source": "wine_log", "count": 1, "reports": [entry]}, what
    # the program's own text with no newline yet, then Wine's line
    glued = crash_reports.wine_unhandled(["Loading level 3... " + unhandled("Unhandled stack overflow")])
    assert glued == {"source": "wine_log", "count": 1, "reports": [{"exception": "stack overflow"}]}, glued


def test_wine_lines_that_are_not_a_caught_exception():
    others = ["wine: created the configuration directory '/tmp/prefix'\n",
              'wine: failed to start L"C:\\\\windows\\\\syswow64\\\\rundll32.exe": c0000135\n',
              "0144:err:seh:dispatch_exception unhandled exception code c0000005\n",
              "Unhandled page fault on write access to 0000000000000010 at address 1 (thread 0024), starting debugger...\n",
              unhandled("Unhandled page fault").replace("starting debugger...", "starting"),
              "wine: " + "Unhandled " * 400 + " at address 1 (thread 1), starting debugger...\n",
              "", "\n"]
    assert crash_reports.wine_unhandled(others) is None
    assert crash_reports.wine_unhandled([]) is None


def test_many_wine_crashes_keep_the_first_five():
    lines = [unhandled(f"Unimplemented function lib.dll.f{i} called") for i in range(7)]
    block = crash_reports.wine_unhandled(lines)
    assert block["count"] == 7
    assert [entry["function"] for entry in block["reports"]] == [f"lib.dll.f{i}" for i in range(5)]


def test_a_wine_function_name_is_cleaned():
    block = crash_reports.wine_unhandled([unhandled("Unimplemented function " + "x" * 300 + " called")])
    assert block["reports"][0]["function"] == "x" * crash_reports.MAX_TEXT
