"""Optional program events file: CSV `unix_ms,kind,label` written by the recorded program to the path in
METAL_TRACE_APP_EVENTS. read() parses it with a 1 MiB / 10 000-row cap and no symlinks; attach() puts the summary
counts in `summary["app_events"]` and lists up to 5 matching events on each hitch in `summary["hitches"]["worst"]`."""
import collections
import csv
import gzip
import pathlib
import re
import shutil
import tempfile

from metal_gpu_trace import app_metrics

ENV = "METAL_TRACE_APP_EVENTS"
MAX_BYTES = 1 * 2**20
MAX_EVENTS = 10_000
MAX_LABEL = 64
MAX_HITCH_EVENTS = 5
# a program that puts ids in `kind` could fill the summary with 10 000 keys; count stays exact
MAX_KINDS = 50
HITCH_LEAD_MS = 1000  # the hitch plus the second before it: the two clocks agree to a few hundred ms
KIND = re.compile(r"[A-Za-z0-9_.-]{1,32}")
# the rule perf_record.sh stops a watched recording on (its grep holds a copy): this header first, then a row
# `<digits>,watchdog`; the summary reads the file by the same rule, so it reports every stop the script made
WATCH_HEADER = re.compile(r"\s*unix_ms\s*,\s*kind\s*(,\s*label\s*)?")
WATCH_ROW = re.compile(r"\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*watchdog\s*(?:,(.*))?", re.S)


def path_for(bases=None):
    """Returns a new file path inside a private folder under the first of `bases` (default: the temp folder) that can
    hold it and whose path holds no whitespace (PERF_ENV is split on it), or None."""
    for base in bases or [tempfile.gettempdir()]:
        if not any(c.isspace() for c in str(base)):
            try:
                return pathlib.Path(tempfile.mkdtemp(prefix="mtm-ev-", dir=base)) / "app_events.csv"
            except OSError:  # missing, read-only, or no permission: try the next base
                continue
    return None


def discard(path):
    """Removes the file and its private folder, if they are there."""
    if path:
        shutil.rmtree(path.parent, ignore_errors=True)


def clean_label(text):
    """Strips `text`, drops any directory prefix before the last `/` or `\\`, and truncates to MAX_LABEL characters."""
    text = text.strip()
    if "/" in text or "\\" in text:
        text = re.split(r"[/\\]", text)[-1]
    return text[:MAX_LABEL]


def read(path):
    """Reads `path` (CSV `unix_ms,kind,label`, header required) and returns {"events", "truncated", "issues"}, or None
    when the file is absent, a symlink, or not a regular file. Caps at MAX_BYTES and MAX_EVENTS."""
    if path.is_symlink() or not path.is_file():
        return None
    with open(path, "rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    truncated = len(data) > MAX_BYTES
    text = data[:MAX_BYTES].decode("utf-8-sig", errors="replace")
    if truncated:
        text = text.rsplit("\n", 1)[0]  # the last line may be cut
    # no csv module: a quote must not swallow the rows after it, and a huge cell must not raise
    rows = [line.split(",", 2) for line in text.splitlines() if line.strip()]
    issues = {}
    if not rows:
        return {"events": [], "truncated": truncated, "issues": issues}
    header = [cell.strip() for cell in rows[0]]
    if len(header) < 2 or header[0] != "unix_ms" or header[1] != "kind" or (len(header) > 2 and header[2] != "label"):
        issues["header"] = "header must be unix_ms,kind,label"
        return {"events": [], "truncated": truncated, "issues": issues}
    events, bad_time, bad_kind = [], 0, 0
    for row in rows[1:]:
        if len(events) >= MAX_EVENTS:
            truncated = True
            break
        unix_ms = app_metrics.number(row[0].strip()) if len(row) >= 2 else None
        if unix_ms is None or unix_ms < 0:
            bad_time += 1
            continue
        kind = row[1].strip()
        if not KIND.fullmatch(kind):
            bad_kind += 1
            continue
        label = clean_label(row[2]) if len(row) > 2 else ""
        events.append((unix_ms, kind, label))
    events.sort(key=lambda item: item[0])
    if bad_time:
        issues["dropped_rows"] = bad_time
    if bad_kind:
        issues["bad_kinds"] = bad_kind
    return {"events": events, "truncated": truncated, "issues": issues}


def safe_read(path):
    """read(), but a failure to read the file gives None: the program's events never abort a recording."""
    try:
        return read(path)
    except (OSError, ValueError, MemoryError):
        return None


def attach(summary, parsed):
    """Sets `summary["app_events"]` from `parsed` (the result of read()) and, when `summary["started_unix_ms"]` and
    `summary["hitches"]["worst"]` exist, attaches up to MAX_HITCH_EVENTS matching events to each hitch."""
    if not parsed:
        return
    events = parsed.get("events") or []
    kinds = dict(collections.Counter(kind for _, kind, _ in events).most_common(MAX_KINDS))
    block = {"source": "app-file", "count": len(events), "kinds": kinds}
    if parsed.get("truncated"):
        block["truncated"] = True
    if parsed.get("issues"):
        block["issues"] = parsed["issues"]
    summary["app_events"] = block
    t0 = summary.get("started_unix_ms")
    worst = (summary.get("hitches") or {}).get("worst")
    if t0 is None or not worst or not events:
        return
    for hitch in worst:
        lo, hi = hitch["window_ms"]
        matched = []
        for unix_ms, kind, label in events:
            t_ms = unix_ms - t0
            if lo - HITCH_LEAD_MS <= t_ms <= hi:
                matched.append({"t_ms": round(t_ms, 1), "kind": kind, "label": label})
                if len(matched) >= MAX_HITCH_EVENTS:
                    break
        if matched:
            hitch["events"] = matched


def watch_row(path):
    """Returns (unix_ms, label) of the first row that stops a watched recording in the events file at `path`
    (WATCH_HEADER, then WATCH_ROW, read past MAX_EVENTS as the macOS script's grep does), or None; no symlinks."""
    try:
        if path and not path.is_symlink() and path.is_file():
            with open(path, encoding="utf-8-sig", errors="replace", newline="") as handle:
                if WATCH_HEADER.fullmatch(handle.readline().rstrip("\r\n")):
                    row = next(filter(None, (WATCH_ROW.fullmatch(line.rstrip("\r\n")) for line in handle)), None)
                    if row:
                        return float(row[1]), clean_label(row[2] or "")
    except OSError:
        pass
    return None


def watch(path, t0, frames_csv):
    """Returns the `watch` block of a watched recording: `triggered` when the events file at `path` has the row that
    stopped it (watch_row), with that row's `label`, and `at_s` from the start when the row is at or after it;
    `kept_s`, how many seconds of frames the recording kept (from the run's frames.csv.gz)."""
    block = {"triggered": False}
    row = watch_row(path)
    if row:
        block.update(triggered=True, label=row[1])
        if t0 is not None and row[0] >= t0:
            block["at_s"] = round((row[0] - t0) / 1000, 3)
    try:
        with gzip.open(frames_csv, "rt", encoding="utf-8") as handle:
            starts = [float(row["start_ms"]) for row in csv.DictReader(handle)]
    except (OSError, ValueError, KeyError, EOFError):
        starts = []
    if starts:
        block["kept_s"] = round((max(starts) - min(starts)) / 1000, 3)
    return block
