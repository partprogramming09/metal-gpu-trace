"""How a recorded program crashed: macOS crash reports (.ips) of the program and its children, read into the summary's
`crash` block, and the exceptions Wine caught in the program's output, read into `wine_crash`. Only the kind of fault,
the second, the Rosetta flag and the first library outside the system leave this module: no path, no address, no user
name."""
import datetime
import json
import os
import re
import stat
import time

BUG_TYPE = "309"  # the crash report; others in the same folder (hangs, analytics) are not crashes
MAX_BYTES = 8 * 2**20  # a report of a program with many threads is about 1 MiB
MAX_REPORTS = 5
MAX_TEXT = 120
BEFORE_MS, AFTER_MS = 1000, 5000  # the report's capture time against the recording, for clocks read a moment apart
SYSTEM = ("/usr/lib/", "/usr/libexec/", "/System/", "/Library/Apple/")  # Rosetta's runtime lives in the last two
# only a fault or an abort sends these; the recording ends a program with SIGKILL
CRASH_SIGNALS = {"SIGSEGV", "SIGBUS", "SIGABRT", "SIGILL", "SIGFPE", "SIGTRAP", "SIGSYS"}
SUBTYPE = re.compile(r"[A-Z][A-Z0-9_]+")
# Wine's kernelbase start_debugger writes this even with WINEDEBUG=-all, then its debugger keeps the program frozen
# (it may follow a program's own text that had no newline yet: only the last `wine: ` of a line is read)
WINE_UNHANDLED = re.compile(r"(.+) at address [0-9A-Fa-f]+ \(thread [0-9A-Fa-f]+\), starting debugger\.\.\.")
WINE_PAGE_FAULT = re.compile(r"Unhandled page fault(?: on (read|write|execute) access to [0-9A-Fa-f]+)?")
WINE_STUB = re.compile(r"Unimplemented function (\S+) called")
WINE_CODE = re.compile(r"Unhandled exception (0x[0-9a-f]{8}) in thread [0-9a-f]+")
WINE_LOCK = re.compile(r"Critical section [0-9A-Fa-f]+ wait failed")
WINE_PLAIN = re.compile(r"(?:Unhandled )?([a-z][a-z ]*[a-z])", re.IGNORECASE)  # "Unhandled stack overflow", "Assertion failed"
WINE_CTRL_C = "Unhandled ^C"
MAX_LINE = 2000  # a longer line is cut before it is read; Wine's own message is under 256 bytes


def last_of_lines(handle):
    """Yields each line of `handle`, only its last MAX_LINE characters: a program's output may hold one line of gigabytes,
    and Wine's message ends the line it is on."""
    tail = ""
    while piece := handle.readline(MAX_LINE):
        tail = (tail + piece)[-MAX_LINE:]
        if tail.endswith("\n"):
            yield tail
            tail = ""
    if tail:
        yield tail


def wine_unhandled(lines):
    """Returns the `wine_crash` block of a Wine program's output (stdout and stderr, as lines): `count` of the exceptions
    Wine caught with no handler of the program's own, and the first MAX_REPORTS of them in order, or None without one.
    Wine's line carries no time, so the entries have none."""
    count, reports = 0, []
    for line in lines:
        line = line[:MAX_LINE].rstrip("\r\n")
        at = line.rfind("wine: ")
        found = WINE_UNHANDLED.fullmatch(line, at + len("wine: ")) if at >= 0 else None
        if not found:
            continue
        entry = wine_entry(found.group(1))
        count += 1
        if len(reports) < MAX_REPORTS:
            reports.append(entry)
    return {"source": "wine_log", "count": count, "reports": reports} if count else None


def wine_entry(what):
    """The entry of one of Wine's messages (kernelbase format_exception_msg) without its addresses; `other` for a message
    this Wine does not write, so a caught exception is never dropped."""
    if found := WINE_PAGE_FAULT.fullmatch(what):
        return {"exception": "page fault", **({"access": found.group(1)} if found.group(1) else {})}
    if found := WINE_STUB.fullmatch(what):
        name = clean(found.group(1))
        return {"exception": "unimplemented function", **({"function": name} if name else {})}
    if found := WINE_CODE.fullmatch(what):
        return {"exception": "exception", "code": found.group(1)}
    if WINE_LOCK.fullmatch(what):
        return {"exception": "critical section wait failed"}
    if what == WINE_CTRL_C:
        return {"exception": "control-c"}
    if found := WINE_PLAIN.fullmatch(what):
        return {"exception": found.group(1).lower()}
    return {"exception": "other"}


def crashed(reason):
    """True when a process's termination reason (Instruments' `termination-reason`) is a crash signal."""
    return isinstance(reason, str) and reason in CRASH_SIGNALS


def find(folder, pid, start_ms, end_ms, wait_s=0, sleep=time.sleep):
    """Returns the `crash` block for the program `pid` recorded from `start_ms` to `end_ms` (Unix ms):
    `count` of its crash reports and its direct children's, up to MAX_REPORTS of them by time, and `unreadable` when some
    report could not be read; None when `folder` does not exist (not checked). Only the pid decides: the summary's name
    carries the program's arguments, and another process may share a name. macOS writes a report about 5 s after
    the crash, so with `wait_s` the folder is read again each second until the program's own report
    appears (a child's may be there first) or the time runs out."""
    if not os.path.isdir(folder):
        return None
    try:
        found, unreadable = scan(folder, pid, start_ms, end_ms)
        for _ in range(int(wait_s)):
            if any(r["relation"] == "program" for r in found):
                break
            sleep(1)
            found, unreadable = scan(folder, pid, start_ms, end_ms)
    except OSError:  # the recording itself is fine: say the check could not be made, never fail the run
        return {"source": "macos_crash_report", "count": 0, "reports": [], "error": "the crash report folder could not be read"}
    found.sort(key=lambda r: r["at_s"])
    block = {"source": "macos_crash_report", "count": len(found), "reports": found[:MAX_REPORTS]}
    if unreadable:
        block["unreadable"] = unreadable
    return block


def scan(folder, pid, start_ms, end_ms):
    """Returns (matching reports, how many .ips files could not be read) of one pass over `folder`."""
    found, unreadable = [], 0
    for entry in os.scandir(folder):
        if not entry.name.endswith(".ips"):
            continue
        try:
            info = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue  # moved away (ReportCrash retires old reports) between listing and reading
        if not stat.S_ISREG(info.st_mode) or info.st_mtime * 1000 < start_ms - BEFORE_MS:
            continue  # a link is never followed; an older file cannot hold a crash of this recording
        body = read(entry.path, info.st_size)
        if body is None:
            unreadable += 1
            continue
        if body is False:
            continue
        at_ms = capture_ms(body.get("captureTime"))
        own, parent = body.get("pid"), body.get("parentPid")
        if not isinstance(own, int) or isinstance(own, bool) or at_ms is None:
            unreadable += 1
            continue
        if not start_ms - BEFORE_MS <= at_ms <= end_ms + AFTER_MS:
            continue
        if own == pid:
            relation = "program"
        elif isinstance(parent, int) and not isinstance(parent, bool) and parent == pid:
            relation = "child"
        else:
            continue
        found.append(entry_of(body, relation, round((at_ms - start_ms) / 1000, 2)))
    return found, unreadable


def read(path, size):
    """Returns the report's body (a dict), False when the file is another kind of report, or None when it cannot be read
    as one (too large, not JSON, no header line)."""
    if size > MAX_BYTES:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, encoding="utf-8", errors="replace") as handle:
            head, _, rest = handle.read(MAX_BYTES + 1).partition("\n")
        header = json.loads(head)
        if not isinstance(header, dict):
            return None
        if header.get("bug_type") != BUG_TYPE:
            return False
        body = json.loads(rest)
    except (OSError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def capture_ms(text):
    """The Unix ms of a report's `captureTime` ("2026-12-21 18:42:54.2204 -0500"), or None."""
    if not isinstance(text, str):
        return None
    try:
        return round(datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S.%f %z").timestamp() * 1000)
    except ValueError:
        return None


def clean(value):
    """A short name with no folder in it, or None when `value` is not a non-empty string."""
    if not isinstance(value, str):
        return None
    value = value.rsplit("/", 1)[-1].strip()[:MAX_TEXT]
    return value if value and value.isprintable() else None


def entry_of(body, relation, at_s):
    """One report as the summary keeps it."""
    exception = body.get("exception") if isinstance(body.get("exception"), dict) else {}
    subtype = SUBTYPE.match(exception.get("subtype") or "") if isinstance(exception.get("subtype"), str) else None
    entry = {"process": clean(body.get("procName")), "relation": relation, "at_s": at_s,
             "exception": clean(exception.get("type")), "signal": clean(exception.get("signal")),
             "subtype": subtype.group(0) if subtype else None}
    if isinstance(body.get("translated"), bool):
        entry["translated"] = body["translated"]
    image, symbol = faulting_frame(body)
    if image:
        entry["image"] = image
        if symbol:
            entry["symbol"] = symbol
    return {k: v for k, v in entry.items() if v is not None}


def faulting_frame(body):
    """(image, symbol) of the crashed thread's first frame outside the system libraries, else of its first frame with an
    image; (None, None) when no frame names one."""
    threads, index = body.get("threads"), body.get("faultingThread")
    images = body.get("usedImages") if isinstance(body.get("usedImages"), list) else []
    if not isinstance(threads, list) or not isinstance(index, int) or not 0 <= index < len(threads):
        return None, None
    thread = threads[index] if isinstance(threads[index], dict) else {}
    named = []
    for frame in thread.get("frames") if isinstance(thread.get("frames"), list) else []:
        at = frame.get("imageIndex") if isinstance(frame, dict) else None
        if not isinstance(at, int) or isinstance(at, bool) or not 0 <= at < len(images) or not isinstance(images[at], dict):
            continue
        image = clean(images[at].get("name"))
        if not image:
            continue
        path = images[at].get("path") if isinstance(images[at].get("path"), str) else ""
        named.append((image, clean(frame.get("symbol")), path.startswith(SYSTEM)))
    for image, symbol, system in named:
        if not system:
            return image, symbol
    return (named[0][0], named[0][1]) if named else (None, None)
