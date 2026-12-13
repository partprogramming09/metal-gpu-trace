"""Tests for app_events: CSV parsing, sanitization, caps, symlink refusal, and attaching events to hitches."""
import os
import sys

from metal_gpu_trace import app_events, disk_io


def test_app_events_read_and_sanitize(tmp_path):
    """read() parses unix_ms,kind,label, skips bad kinds and counts them in issues, strips paths from labels,
    truncates labels to 64 chars, and returns None for symlinks."""
    long_label = "a" * 70
    csv_path = tmp_path / "app_events.csv"
    csv_path.write_text(
        "unix_ms,kind,label\n"
        "1000,load,/Users/bob/assets/level_01.pak\n"
        "1010,bad kind!,ignored\n"
        f"1020,shader_pso,C:\\Games\\x\\{long_label}\n"
        "1030,gc,\n",
        encoding="utf-8",
    )
    parsed = app_events.read(csv_path)
    assert parsed["events"] == [
        (1000.0, "load", "level_01.pak"),
        (1020.0, "shader_pso", "a" * 64),
        (1030.0, "gc", ""),
    ], parsed
    assert parsed["issues"] == {"bad_kinds": 1} and not parsed["truncated"], parsed

    link = tmp_path / "link.csv"
    link.symlink_to(csv_path)
    assert app_events.read(link) is None


def test_app_events_cap_truncates(tmp_path):
    """A file exceeding MAX_BYTES is cut cleanly and marked truncated."""
    csv_path = tmp_path / "big.csv"
    line = "1000,load," + ("x" * 50) + "\n"
    count = (app_events.MAX_BYTES // len(line)) + 100
    csv_path.write_text("unix_ms,kind,label\n" + line * count, encoding="utf-8")
    parsed = app_events.read(csv_path)
    assert parsed["truncated"] is True and 0 < len(parsed["events"]) <= app_events.MAX_EVENTS, parsed


def test_app_events_attach_to_hitches():
    """attach() puts events within [lo - 1000, hi] onto each hitch (max 5, earliest first), leaves far events out,
    omits `events` on hitches with no match, and skips per-hitch matching when started_unix_ms is absent."""
    t0 = 1_700_000_000_000
    parsed = {
        "events": [
            (t0 + 100, "load", "far_before.pak"),
            (t0 + 1700, "load", "near_before.pak"),  # 300 ms before hitch [2000, 2100]
            (t0 + 2010, "pso", "p1"),
            (t0 + 2020, "pso", "p2"),
            (t0 + 2030, "pso", "p3"),
            (t0 + 2040, "pso", "p4"),
            (t0 + 2050, "pso", "p5"),  # 6th matching event: capped at 5
            (t0 + 9000, "load", "far_after.pak"),
        ],
        "truncated": False,
        "issues": {},
    }
    summary = {
        "started_unix_ms": t0,
        "hitches": {
            "worst": [
                {"frame": 10, "interval_ms": 100.0, "cause": "cpu_or_wait", "window_ms": [2000.0, 2100.0]},
                {"frame": 50, "interval_ms": 50.0, "cause": "cpu_or_wait", "window_ms": [5000.0, 5050.0]},
            ]
        },
    }
    app_events.attach(summary, parsed)
    assert summary["app_events"] == {"source": "app-file", "count": 8, "kinds": {"pso": 5, "load": 3}}, summary["app_events"]
    h0, h1 = summary["hitches"]["worst"]
    assert len(h0["events"]) == 5 and h0["events"][0] == {"t_ms": 1700.0, "kind": "load", "label": "near_before.pak"}, h0
    assert "events" not in h1, h1

    no_t0 = {"hitches": {"worst": [{"frame": 10, "interval_ms": 100.0, "cause": "cpu_or_wait", "window_ms": [2000.0, 2100.0]}]}}
    app_events.attach(no_t0, parsed)
    assert no_t0["app_events"]["count"] == 8 and "events" not in no_t0["hitches"]["worst"][0], no_t0


def test_macos_read_bytes_self():
    """On macOS, disk_io.read_bytes(os.getpid()) returns a non-negative int."""
    if sys.platform != "darwin":
        return
    val = disk_io.read_bytes(os.getpid())
    assert isinstance(val, int) and val >= 0, val


def test_app_events_kinds_keep_only_the_most_common():
    events = [(i, f"k{i}", "") for i in range(200)] + [(500, "load", "")] * 3
    summary = {}
    app_events.attach(summary, {"events": events})
    kinds = summary["app_events"]["kinds"]
    assert len(kinds) == app_events.MAX_KINDS and kinds["load"] == 3
    assert summary["app_events"]["count"] == 203
