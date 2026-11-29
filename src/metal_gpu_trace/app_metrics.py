"""The optional telemetry file a recorded program writes: CSV, first column `t_ms`, then named numeric columns and,
optionally, a text column `phase` that the summary also aggregates by. The
recording gives its path in METAL_TRACE_APP_METRICS; read() turns it into the summary's `app_metrics` block."""
import math
import os
import pathlib
import re
import shutil
import tempfile

from metal_gpu_trace import metrics

ENV = "METAL_TRACE_APP_METRICS"
ENV_MAX_MB = "METAL_TRACE_APP_METRICS_MAX_MB"  # read by the server, not the program: how many MiB of the file to read
MAX_BYTES = 8 * 2**20  # the default when ENV_MAX_MB is unset
MAX_COLUMNS = 32
MAX_PHASES = 16  # distinct values of the optional `phase` column that are summarized apart
PHASE = "phase"  # an optional text column: the program's own name for what it is doing (loading, steady, ...)
MAX_T_MS = 1e12  # about 31 years: a larger t_ms is a bug in the program, and 1e308 would overflow the duration
NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def path_for(bases=None):
    """Returns a new file path inside a private folder under the first of `bases` (default: the temp folder) that can
    hold it and whose path holds no whitespace (PERF_ENV is split on it), or None."""
    for base in bases or [tempfile.gettempdir()]:
        if not any(c.isspace() for c in str(base)):
            try:
                return pathlib.Path(tempfile.mkdtemp(prefix="mtm-app-", dir=base)) / "app_metrics.csv"
            except OSError:  # missing, read-only, or no permission: try the next base
                continue
    return None


def discard(path):
    """Removes the file and its private folder, if they are there."""
    if path:
        shutil.rmtree(path.parent, ignore_errors=True)


def number(text):
    """Returns the finite float in `text`, or None."""
    try:
        value = float(text) if text.isascii() and "_" not in text else math.nan  # float() takes 1_0 and other scripts' digits
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def read(path, environ=None):
    """Returns the `app_metrics` block for the file at `path`, or None when it is absent, a link or not a file. Reads
    the first ENV_MAX_MB MiB (from `environ`, os.environ by default; a whole number of 1 or more) or MAX_BYTES."""
    if path.is_symlink() or not path.is_file():
        return None
    given = (os.environ if environ is None else environ).get(ENV_MAX_MB)
    limit, bad_limit = MAX_BYTES, False
    if given is not None:
        given = given.strip()
        if given.isascii() and given.isdigit() and int(given) >= 1:
            limit = int(given) * 2**20
        else:
            bad_limit = True
    with open(path, "rb") as handle:
        data = handle.read(limit + 1)
    truncated = len(data) > limit
    text = data[:limit].decode("utf-8-sig", errors="replace")
    if truncated:
        text = text.rsplit("\n", 1)[0]  # the last line may be cut
    # no csv module: a quote must not swallow the rows after it, and a huge cell must not raise
    rows = [line.split(",") for line in text.splitlines() if line.strip()]
    block = {"source": "app-file", "comparable": False,
             "reason": "the names and meaning of the columns belong to the program", "samples": 0}
    if truncated:
        block["truncated"] = True
    issues = {"max_mb": f"{ENV_MAX_MB} must be a whole number of 1 or more"} if bad_limit else {}
    if not rows:
        if issues:
            block["issues"] = issues
        return block
    header = [cell.strip() for cell in rows[0]]
    if header[0] != "t_ms":
        block["issues"] = dict(issues, header="first column must be t_ms")
        return block
    keep, ignored, phase_at = {}, [], None  # column index -> name
    for index, name in enumerate(header[1:], 1):
        if name == PHASE and phase_at is None:
            phase_at = index  # text, not a number: it groups the other columns
        elif name in keep.values() or name == PHASE:
            ignored.append(name)
        elif NAME.fullmatch(name) and len(keep) < MAX_COLUMNS:
            keep[index] = name
    if ignored:
        issues["ignored_columns"] = ignored
    samples, dropped, bad = [], 0, 0
    for row in rows[1:]:
        t = number(row[0]) if len(row) == len(header) else None
        if t is None or abs(t) > MAX_T_MS:
            dropped += 1
            continue
        samples.append((t, row))
    unordered = sum(1 for a, b in zip(samples, samples[1:]) if b[0] < a[0])
    samples.sort(key=lambda item: item[0])
    values = {name: [] for name in keep.values()}
    for _, row in samples:
        for index, name in keep.items():
            value = number(row[index])
            if value is None:
                bad += 1
            else:
                values[name].append(value)
    for key, count in (("dropped_rows", dropped), ("bad_cells", bad), ("out_of_order_rows", unordered)):
        if count:
            issues[key] = count
    block["samples"] = len(samples)
    if samples:
        block["duration_ms"] = round(samples[-1][0] - samples[0][0], 3)
        block["columns"] = {name: dict(metrics.stats(v), min=round(min(v), 3), last=round(v[-1], 3))
                            for name, v in values.items() if v}
    if phase_at is not None and samples:
        block["phases"], bad_phase = by_phase(samples, keep, phase_at)
        if bad_phase:
            issues["bad_phases"] = bad_phase
    if issues:
        block["issues"] = issues
    return block


def by_phase(samples, keep, phase_at):
    """Returns ({phase: {"samples", "duration_ms", "columns"}}, rows left out) for `samples` ((t, cells) sorted by time):
    each column aggregated over the rows of one phase, in order of first appearance. A phase name is NAME's characters; a
    row with another, or past MAX_PHASES distinct names, is counted in the second value and left out."""
    groups, bad = {}, 0
    for t, row in samples:
        name = row[phase_at].strip()
        if not NAME.fullmatch(name) or (name not in groups and len(groups) >= MAX_PHASES):
            bad += 1
            continue
        groups.setdefault(name, []).append((t, row))
    out = {}
    for name, rows in groups.items():
        values = {column: [v for _, row in rows if (v := number(row[index])) is not None] for index, column in keep.items()}
        out[name] = {"samples": len(rows), "duration_ms": round(rows[-1][0] - rows[0][0], 3),
                     "columns": {c: dict(metrics.stats(v), min=round(min(v), 3), last=round(v[-1], 3))
                                 for c, v in values.items() if v}}
    return out, bad


def safe_read(path):
    """read(), but a failure to read the file gives None: the program's telemetry never aborts a recording."""
    try:
        return read(path)
    except (OSError, ValueError, MemoryError):
        return None
