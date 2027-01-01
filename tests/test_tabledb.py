"""The tables file (<run>.tables.sqlite): written while a recording is summarized, read back by trace_tables, trace_count and
trace_query when the .trace is gone, with declarative filters instead of SQL."""
import json
import pathlib
import sqlite3
import time

from support import PKG  # noqa: F401  (puts src/ on sys.path)

from metal_gpu_trace import config, analysis_compare, passes, paths, perf_report, tabledb, traces

GPU = ("start", "duration", "channel-name", "process")


def xml_table(tmp_path, columns, rows, name="t.xml"):
    """Writes an xctrace-style export: `rows` are lists of cell XML snippets, one per column."""
    cols = "".join(f"<col><mnemonic>{c}</mnemonic></col>" for c in columns)
    body = "".join("<row>" + "".join(cells) + "</row>" for cells in rows)
    path = tmp_path / name
    path.write_text(f"<trace-query-result><node><schema>{cols}</schema>{body}</node></trace-query-result>")
    return str(path)


def gpu_cells(start, duration, channel="Vertex", pid=7, name="Game"):
    return [f'<start fmt="{start / 1e6} ms">{start}</start>', f'<duration fmt="{duration / 1e3} us">{duration}</duration>',
            f"<channel-name>{channel}</channel-name>", f'<process fmt="{name} ({pid})"><pid fmt="{pid}">{pid}</pid></process>']


def store(tmp_path, tables, label="r"):
    """Writes the tables file of run `label` from {schema: (columns, rows)}; returns its path."""
    target = tmp_path / f"{label}.tables.sqlite"
    writer = tabledb.Writer(target)
    try:
        for schema, (columns, rows) in tables.items():
            for _ in perf_report.rows(xml_table(tmp_path, columns, rows, f"{schema}.xml"), sink=writer.table(schema)):
                pass
        writer.commit()
    except BaseException:
        writer.abort()
        raise
    return target


def use(tmp_path):
    """Points the readers at tmp_path as the runs folder; returns what to restore."""
    saved = config.OUT
    config.OUT = tmp_path
    return saved


def rows_of(tmp_path, names, rows, **kwargs):
    store(tmp_path, {"metal-gpu-intervals": (names, rows)})
    saved = use(tmp_path)
    try:
        return traces.tool_trace_query("r", "metal-gpu-intervals", **kwargs)
    finally:
        config.OUT = saved


def sample(n=6):
    return [gpu_cells(1_000_000 * (i + 1), 100_000 * (i + 1), channel="Vertex" if i % 2 else "Fragment",
                      pid=7 if i < 4 else 9, name="Game" if i < 4 else "Other") for i in range(n)]


def test_where_columns_order_and_types(tmp_path):
    got = rows_of(tmp_path, GPU, sample(), where=[{"column": "duration", "op": ">=", "value": 300_000},
                                                   {"column": "channel-name", "op": "=", "value": "Vertex"}],
                  columns=["start", "channel-name"], order_by="start", descending=True)
    assert got["rows"] == [{"start": "6.0 ms", "channel-name": "Vertex"}, {"start": "4.0 ms", "channel-name": "Vertex"}], got
    assert got["total"] == 2 and got["next_offset"] is None, got
    # a number is compared as a number (10 > 9), not as text
    got = rows_of(tmp_path, ("n",), [["<n>9</n>"], ["<n>10</n>"], ["<n>100</n>"]], order_by="n", descending=True)
    assert [r["n"] for r in got["rows"]] == ["100", "10", "9"], got
    got = rows_of(tmp_path, ("n",), [["<n>9</n>"], ["<n>10</n>"]], where=[{"column": "n", "op": ">", "value": 9}])
    assert got["rows"] == [{"n": "10"}], got
    got = rows_of(tmp_path, ("n",), [["<n>a</n>"], ["<n/>"]], where=[{"column": "n", "op": "=", "value": None}])
    assert got["rows"] == [{"n": None}], got


def test_group_by_and_aggregates(tmp_path):
    got = rows_of(tmp_path, GPU, sample(), group_by=["channel-name"],
                  aggregates=[{"fn": "count"}, {"fn": "sum", "column": "duration"}, {"fn": "max", "column": "start"}],
                  order_by="sum_duration", descending=True)
    assert got["rows"] == [{"channel-name": "Vertex", "count": 3, "sum_duration": 1_200_000, "max_start": 6_000_000},
                           {"channel-name": "Fragment", "count": 3, "sum_duration": 900_000, "max_start": 5_000_000}], got
    assert got["total"] == 2, got
    only = rows_of(tmp_path, GPU, sample(), aggregates=[{"fn": "avg", "column": "duration"}])
    assert only["rows"] == [{"avg_duration": 350_000.0}], only
    default = rows_of(tmp_path, GPU, sample(), group_by=["channel-name"], order_by="count")
    assert {r["count"] for r in default["rows"]} == {3}, default


def test_declarative_arguments_are_checked_before_any_query(tmp_path):
    """Names come from the file, operators and functions from a fixed list, values are bound: none of these reaches SQL."""
    store(tmp_path, {"metal-gpu-intervals": (GPU, sample())})
    saved = use(tmp_path)
    before = (tmp_path / "r.tables.sqlite").read_bytes()
    bad = [
        {"where": [{"column": 'start" OR 1=1 --', "op": "=", "value": 1}]},
        {"where": [{"column": "start", "op": "= 1 OR 1=1 --", "value": 1}]},
        {"where": [{"column": "start", "op": "LIKE", "value": "%"}]},
        {"where": [{"column": "start", "op": "=", "value": [1]}]},
        {"where": [{"column": "start", "op": "<", "value": None}]},
        {"where": [{"column": "start", "op": "=", "value": True}]},
        {"where": [{"column": "start", "op": "="}]},
        {"where": ["start = 1"]},
        {"columns": ["start, (SELECT 1)"]},
        {"columns": ["start__fmt"]},
        {"columns": []},
        {"order_by": "start; DROP TABLE x"},
        {"order_by": "nope"},
        {"group_by": ["channel-name\" --"], "aggregates": [{"fn": "count"}]},
        {"group_by": ["channel-name"], "aggregates": [{"fn": "load_extension", "column": "start"}]},
        {"group_by": ["channel-name"], "aggregates": [{"fn": "sum", "column": "start) FROM x --"}]},
        {"group_by": ["channel-name"], "columns": ["start"]},
        {"group_by": ["channel-name"], "window_ms": 5},
        {"aggregates": [{"fn": "sum"}]},
    ]
    try:
        for kwargs in bad:
            try:
                traces.tool_trace_query("r", "metal-gpu-intervals", **kwargs)
            except paths.ToolError:
                continue
            raise AssertionError(f"accepted {kwargs}")
        try:
            traces.tool_trace_query("r", 'metal-gpu-intervals" --', where=[{"column": "start", "op": "=", "value": 1}])
        except paths.ToolError:
            pass
        else:
            raise AssertionError("a table name outside the file was accepted")
    finally:
        config.OUT = saved
    assert (tmp_path / "r.tables.sqlite").read_bytes() == before


def test_a_value_that_looks_like_sql_is_only_a_value(tmp_path):
    got = rows_of(tmp_path, ("name",), [["<name>x' OR '1'='1</name>"], ["<name>y</name>"]],
                  where=[{"column": "name", "op": "=", "value": "x' OR '1'='1"}])
    assert got["rows"] == [{"name": "x' OR '1'='1"}], got
    got = rows_of(tmp_path, ("name",), [["<name>x</name>"], ["<name>y</name>"]],
                  where=[{"column": "name", "op": "=", "value": "x' OR '1'='1"}])
    assert got["rows"] == [], got


def test_the_file_is_opened_read_only(tmp_path):
    target = store(tmp_path, {"metal-gpu-intervals": (GPU, sample())})
    conn = tabledb.connect(target)
    try:
        for statement in ('INSERT INTO "metal-gpu-intervals" (start) VALUES (1)', "DROP TABLE \"metal-gpu-intervals\"",
                          "ATTACH DATABASE ':memory:' AS x", "PRAGMA query_only = OFF"):
            try:
                conn.execute(statement)
            except sqlite3.DatabaseError:
                continue
            raise AssertionError(f"ran {statement}")
    finally:
        conn.close()


def test_a_link_or_a_foreign_file_is_not_read(tmp_path):
    target = store(tmp_path, {"metal-gpu-intervals": (GPU, sample())})
    other = tmp_path / "elsewhere"
    other.mkdir()
    link = other / "x.tables.sqlite"
    link.symlink_to(target)
    try:
        tabledb.connect(link)
    except ValueError as error:
        assert "link" in str(error), error
    else:
        raise AssertionError("a link was opened")
    (tmp_path / "x.tables.sqlite").write_bytes(b"not a database at all")
    foreign = sqlite3.connect(tmp_path / "y.tables.sqlite")
    foreign.execute("CREATE TABLE a (b)")
    foreign.commit()
    foreign.close()
    for name in ("x", "y"):
        try:
            tabledb.connect(tmp_path / f"{name}.tables.sqlite")
        except ValueError:
            continue
        raise AssertionError(f"{name} was opened")
    saved = use(tmp_path)
    try:
        (tmp_path / "z.tables.sqlite").symlink_to(target)
        try:
            traces.tool_trace_tables("z")
        except paths.ToolError:
            pass
        else:
            raise AssertionError("trace_tables read a link")
    finally:
        config.OUT = saved


def test_columns_that_differ_from_the_expected_ones_are_stored(tmp_path):
    """The schema is whatever the export names: odd names, a table of no rows, a cell the first rows lack."""
    got = rows_of(tmp_path, ("a b", 'q"x', "e-f"), [["<c1>1</c1>", "<c2>2</c2>", "<c3>3</c3>"], ["<c1>4</c1>"]],
                  columns=["a b", 'q"x'], order_by="a b")
    assert got["rows"] == [{"a b": "1", 'q"x': "2"}, {"a b": "4", 'q"x': None}], got
    saved = use(tmp_path)
    try:
        assert traces.tool_trace_query("r", "metal-gpu-intervals", where=[{"column": "e-f", "op": "=", "value": 3}])["total"] == 1
    finally:
        config.OUT = saved


def test_private_paths_never_reach_the_file(tmp_path):
    """The argument columns get the summary's public_arguments, and a home folder anywhere else becomes ~."""
    rows = [["<name>Game</name>", "<arguments>/Users/ann/Games/game.exe --level 3 -I/Users/ann/inc</arguments>",
             '<note fmt="/Users/ann lee/Library/x /Users/bob/y">/Users/ann/z</note>', '<process fmt="G (7)"><pid>7</pid></process>']]
    target = store(tmp_path, {"process": (("name", "arguments", "note", "process"), rows)})
    assert b"Users" not in target.read_bytes()
    saved = use(tmp_path)
    try:
        got = traces.tool_trace_query("r", "process")["rows"][0]
    finally:
        config.OUT = saved
    assert got["arguments"].startswith("game.exe --level 3"), got
    assert "~" in got["note"], got
    wine = [["<name>Wine</name>", r"<arguments>Z:\Users\ann lee\save.dat</arguments>", r'<note fmt="C:\users\ann\x /prefix/drive_c/users/bob/y">Z:\Users\ann\z</note>', "<process/>"]]
    target = store(tmp_path, {"wine": (("name", "arguments", "note", "process"), wine)}, label="w")
    assert b"ann" not in target.read_bytes().replace(b"channel", b"") and b"bob" not in target.read_bytes(), target.read_bytes()


def test_the_file_is_replaced_whole_or_not_at_all(tmp_path):
    target = store(tmp_path, {"metal-gpu-intervals": (GPU, sample())})
    before = target.read_bytes()
    writer = tabledb.Writer(target)
    for _ in perf_report.rows(xml_table(tmp_path, GPU, sample(2)), sink=writer.table("metal-gpu-intervals")):
        pass
    assert target.read_bytes() == before, "nothing is visible before the commit"
    writer.abort()
    assert target.read_bytes() == before and sorted(p.name for p in tmp_path.glob("r.*")) == ["r.tables.sqlite"], list(tmp_path.iterdir())
    writer = tabledb.Writer(target)
    writer.commit()
    assert target.read_bytes() != before and not list(tmp_path.glob("*.part")), "an empty file replaces it on commit"


def test_ingest_speed_and_size(tmp_path):
    """A table of a few thousand rows is stored in one pass; the figures for 200 000 rows are in the changelog's evidence."""
    rows = [gpu_cells(i * 1000, 500 + i % 7) for i in range(3000)]
    began = time.perf_counter()
    target = store(tmp_path, {"metal-gpu-intervals": (GPU, rows)})
    assert time.perf_counter() - began < 30 and target.stat().st_size > 0
    assert pathlib.Path(target).name == "r.tables.sqlite"


def test_an_empty_cell_reads_as_none_like_the_export_route(tmp_path):
    """Found on a real recording: a cell with fmt="" and no text is None on the export route, never ''."""
    got = rows_of(tmp_path, ("a", "b"), [['<a fmt=""/>', "<b>2</b>"], ["<a>1</a>", '<b fmt="x">2</b>']],
                  columns=["a", "b"], order_by="b")
    assert got["rows"][0] == {"a": None, "b": "2"} and got["rows"][1] == {"a": "1", "b": "x"}, got


def test_decimals_ending_in_zero_and_large_integers_compare_as_numbers(tmp_path):
    """Review finding: '0.0' and '2.0' were stored as text, and in SQLite any text sorts after every number."""
    cells = [[f"<v>{v}</v>"] for v in ("0.0", "0.5", "2.0", "10.5", "1000000000000000000", "9223372036854775807")]
    got = rows_of(tmp_path, ("v",), cells, where=[{"column": "v", "op": ">", "value": 0.2}], order_by="v", descending=True)
    assert [r["v"] for r in got["rows"]] == ["9223372036854775807", "1000000000000000000", "10.5", "2.0", "0.5"], got
    top = rows_of(tmp_path, ("v",), cells, aggregates=[{"fn": "max", "column": "v"}])
    assert top["rows"] == [{"max_v": 9223372036854775807}], top  # an aggregate is a number


def test_a_number_beyond_what_sqlite_holds_is_a_tool_error(tmp_path):
    store(tmp_path, {"metal-gpu-intervals": (GPU, sample())})
    saved = use(tmp_path)
    try:
        for argument in ({"offset": 10 ** 20}, {"pid": 10 ** 20}):
            try:
                traces.tool_trace_query("r", "metal-gpu-intervals", **argument)
            except paths.ToolError:
                continue
            raise AssertionError(f"{argument} was accepted")
    finally:
        config.OUT = saved


def test_a_table_that_came_without_columns_is_still_readable(tmp_path):
    got = rows_of(tmp_path, (), [])
    assert got["total"] == 0 and got["rows"] == [], got


def refused(call, says):
    try:
        call()
    except paths.ToolError as error:
        assert says in str(error), str(error)
    else:
        raise AssertionError(f"accepted; expected: {says}")


PASS_COLUMNS = ("start", "duration", "channel-name", "process", "frame-number", "event-label")


def pass_cells(frame, label, duration, channel="Fragment", pid=7):
    tag = f"{label}   (Game ({pid})) 0x{frame:x}{duration:x}"
    return gpu_cells(frame * 1_000_000, duration, channel, pid) + [f"<n>{frame}</n>", f'<event-label fmt="{tag}"/>']


def test_perf_passes_ranks_the_programs_passes(tmp_path):
    """Passes are ranked by GPU time over every presented frame, vertex and fragment apart, intervals of one pass in one
    frame added up; other programs and unpresented frames are left out."""
    rows = []
    for frame in range(1, 5):
        rows += [pass_cells(frame, "Command Buffer 1:Render Command 3", 2_000_000), pass_cells(frame, "Command Buffer 1:Render Command 3", 1_000_000),
                 pass_cells(frame, "Command Buffer 1:Render Command 3", 500_000, "Vertex"), pass_cells(frame, "Shadow (sun)", 400_000),
                 pass_cells(frame, "Window", 9_000_000, pid=9)]
    rows += [pass_cells(2, "Rare", 400_000), pass_cells(50, "Loading", 90_000_000)]
    store(tmp_path, {"metal-gpu-intervals": (PASS_COLUMNS, rows)})
    summary = {"process": {"pid": "7"}, "gpu": {"unpresented": {"frames": [50]}}}
    (tmp_path / "r.json").write_text(json.dumps(summary))
    saved = use(tmp_path)
    try:
        got = traces.tool_perf_passes("r", top=3)
        assert (got["frames"], got["gpu_ms_per_frame"], got["passes_total"], got["listed_share_pct"]) == (4, 4.0, 4, 97.5), got
        assert got["passes"][0] == {"pass": "Command Buffer 1:Render Command 3", "channel": "Fragment", "ms_per_frame": 3.0,
                                    "share_pct": 75.0, "p95_ms": 3.0, "frames_pct": 100.0}, got
        assert [(p["pass"], p["channel"]) for p in got["passes"][1:]] == [("Command Buffer 1:Render Command 3", "Vertex"), ("Shadow (sun)", "Fragment")]
        rare = traces.tool_perf_passes("r")["passes"][3]
        assert (rare["pass"], rare["ms_per_frame"], rare["p95_ms"], rare["frames_pct"]) == ("Rare", 0.1, 0.4, 25.0), rare
        for bad in (0, 101, True, "3", None):
            refused(lambda b=bad: traces.tool_perf_passes("r", top=b), "whole number from 1 to 100")
    finally:
        config.OUT = saved


ENCODER_COLUMNS = ("start", "process", "frame-number", "cmdbuffer-label", "encoder-label", "cmdbuffer-id", "encoder-id")


def save_frames(folder, name, frames, encoders=True, summary=None):
    """Writes run `name` whose `frames` are lists of command buffers, (label, [(pass, fragment ns)]) each."""
    work, made = [], []
    for frame, buffers in enumerate(frames, 1):
        for b, (buffer, held) in enumerate(buffers):
            for e, (label, ns) in enumerate(held):
                ids = 1000 * frame + 100 * b, 1000 * frame + 100 * b + e + 1
                work.append(pass_cells(frame, f"{buffer}:{label}", ns) + [f"<n>{ids[1]}</n>"])
                made.append([gpu_cells(ids[1], 1)[i] for i in (0, 3)] + [f"<n>{v}</n>" for v in (frame, buffer, label, *ids)])
    store(folder, {"metal-gpu-intervals": ((*PASS_COLUMNS, "encoder-id"), work),
                   **({"metal-application-encoders-list": (ENCODER_COLUMNS, made[::-1])} if encoders else {})}, label=name)
    (folder / f"{name}.json").write_text(json.dumps({"process": {"pid": "7"}, **(summary or {})}))


def passes_of(tmp_path, frames, encoders=True, summary=None):
    """Returns perf_passes of a run with those `frames` (`save_frames`)."""
    save_frames(tmp_path, "r", frames, encoders, summary)
    saved = use(tmp_path)
    try:
        return traces.tool_perf_passes("r")
    finally:
        config.OUT = saved


def ranked(got):
    return [(p["pass"], p.get("buffer_passes"), p["ms_per_frame"], p["frames_pct"]) for p in got["passes"]]


def test_perf_passes_follows_a_pass_whose_buffer_changes_number(tmp_path):
    """A buffer that comes and goes moves the number of the ones after it: the passes stay apart, under their usual name."""
    def frame(extra, scene=3_000_000):
        found = [("Copy", [("Blit Command 0", 100_000)])] if extra else []
        for held in ([("Render Command 0", scene), ("Render Command 1", 2_000_000)], [("Render Command 0", 1_000_000)]):
            found.append((f"Command Buffer {len(found)}", held))
        return found
    frames = [frame(False), frame(True), frame(False)]
    want = [("Command Buffer 0:Render Command 0", 2, 3.0, 100.0), ("Command Buffer 0:Render Command 1", 2, 2.0, 100.0),
            ("Command Buffer 1:Render Command 0", 1, 1.0, 100.0), ("Copy:Blit Command 0", 1, 0.033, 33.3)]
    assert ranked(passes_of(tmp_path, frames)) == want
    mixed = ranked(passes_of(tmp_path, frames, encoders=False))  # by name alone, as a file without the list of encoders
    assert ("Command Buffer 1:Render Command 0", None, 1.667, 100.0) in mixed, mixed


def test_perf_passes_places_only_what_it_can_follow(tmp_path):
    """Equal buffers are told apart by their order, a kind of buffer in few frames and passes the program named go by
    name, and an unpresented frame does not count."""
    one = lambda n, ns: (f"Command Buffer {n}", [("Render Command 0", ns)])
    got = passes_of(tmp_path, [[one(0, 2_000_000), one(1, 1_000_000)]] * 2)
    assert ranked(got) == [("Command Buffer 0:Render Command 0", 1, 2.0, 100.0), ("Command Buffer 1:Render Command 0", 1, 1.0, 100.0)]
    rare = [[one(0, 1_000_000)]] * 11 + [[("Command Buffer 0", [("Compute Command 0", 1_000_000)])]]
    assert ranked(passes_of(tmp_path, rare))[1] == ("Command Buffer 0:Compute Command 0", None, 0.083, 8.3)
    named = [[("Main", [("Shadow", 1_000_000), ("Shadow", 1_000_000)])]] * 2
    assert ranked(passes_of(tmp_path, named)) == [("Main:Shadow", None, 2.0, 100.0)]
    got = passes_of(tmp_path, [[one(0, 1_000_000)], [one(0, 1_000_000), one(1, 9_000_000)]], summary={"gpu": {"unpresented": {"frames": [2]}}})
    assert ranked(got) == [("Command Buffer 0:Render Command 0", 1, 1.0, 100.0)]


def test_perf_passes_keeps_a_pass_whole_when_its_buffer_changes(tmp_path):
    """A buffer that sometimes holds one more pass is the same buffer, one of two equal buffers may be missing, and two kinds
    of frame that take turns are both followed."""
    def scene(extra):
        return [("Command Buffer 0", [("Shadow", 2_000_000), ("Render Command 1", 4_000_000)] + [("Render Command 2", 1_000_000)] * extra)]
    assert ranked(passes_of(tmp_path, [scene(n in (1, 3)) for n in range(5)])) == [
        ("Command Buffer 0:Render Command 1", 2, 4.0, 100.0), ("Command Buffer 0:Shadow", 2, 2.0, 100.0),
        ("Command Buffer 0:Render Command 2", 2, 0.4, 40.0)]
    copies = [[(f"Command Buffer {i}", [("Blit Command 0", 1_000_000)]) for i in range(1 + n % 2)] for n in range(4)]
    assert [r[2:] for r in ranked(passes_of(tmp_path, copies))] == [(1.0, 100.0), (0.5, 50.0)]
    turns = [[("Command Buffer 0", [("Render Command 0", 1_000_000 * (1 + n % 2))] + [("Render Command 1", 500_000)] * (3 * (n % 2)))] for n in range(5)]
    got = ranked(passes_of(tmp_path, turns))
    assert ("Command Buffer 0:Render Command 0", 4, 0.8, 40.0) in got and ("Command Buffer 0:Render Command 0", 1, 0.6, 60.0) in got, got


def test_perf_passes_says_when_much_of_the_work_has_no_owner(tmp_path):
    frames = [[("Command Buffer 0", [("Render Command 0", 1_000_000)])]] * 2
    summary = {"gpu": {"frames": 2, "channel_busy_s": {"Fragment": 1.0}}, "gpu_unattributed": {"busy_s": 1.0}}
    got = passes_of(tmp_path, frames, summary=summary)["unowned"]
    assert (got["busy_s"], got["share_pct"], got["ms_per_frame"]) == (1.0, 50.0, 500.0) and "Metal HUD" in got["note"], got
    summary["gpu_unattributed"]["busy_s"] = 0.02
    assert "unowned" not in passes_of(tmp_path, frames, summary=summary)
    hung = {"gpu": {**summary["gpu"], "unpresented": {"frames": []}}, "gpu_unattributed": {"busy_s": 5.0, "longest_submission": {"busy_s": 5.0}}}
    assert "unowned" not in passes_of(tmp_path, frames, summary=hung), "perf_diagnose calls that a hang"


def test_perf_passes_refuses_a_run_it_cannot_read(tmp_path):
    """No tables file, no process in the summary, no GPU work of the program or a table without labels: each is a ToolError."""
    saved = use(tmp_path)
    try:
        def summary(name, body):
            (tmp_path / f"{name}.json").write_text(json.dumps(body))
        summary("bare", {"process": {"pid": "7"}})
        refused(lambda: traces.tool_perf_passes("bare"), "bare.tables.sqlite is not there")
        store(tmp_path, {"metal-gpu-intervals": (PASS_COLUMNS, [pass_cells(1, "A", 1000)])}, "r")
        for body, says in (({}, "does not say which process"), ({"process": []}, "does not say which process"),
                           ({"process": {"pid": "8"}}, "no GPU work"), ({"process": {"pid": "9" * 30}}, "")):
            summary("r", body)
            refused(lambda: traces.tool_perf_passes("r"), says)
        store(tmp_path, {"metal-gpu-intervals": (GPU, sample())}, "old")
        summary("old", {"process": {"pid": "7"}})
        refused(lambda: traces.tool_perf_passes("old"), "no GPU intervals with a frame")
        refused(lambda: traces.tool_perf_passes("../r"), "")
    finally:
        config.OUT = saved


def saved_passes(folder, name, work):
    """Writes run `name` (summary and tables file) whose `work` is {pass name: fragment ns}, each in every one of 4 frames."""
    rows = [pass_cells(frame, label, ns) for frame in range(1, 5) for label, ns in work.items()]
    store(folder, {"metal-gpu-intervals": (PASS_COLUMNS, rows)}, label=name)
    (folder / f"{name}.json").write_text(json.dumps({"process": {"pid": "7"}}))


def test_compare_pairs_passes_by_name_and_lists_what_has_no_pair(tmp_path):
    """The largest change comes first; a pass only one run has is listed apart, unless it is under 1 % of its run."""
    saved_passes(tmp_path, "a", {"Shadow": 1_000_000, "Scene": 4_000_000, "Old": 500_000, "Tiny": 10_000})
    saved_passes(tmp_path, "b", {"Shadow": 1_100_000, "Scene": 6_000_000, "New": 700_000})
    saved = use(tmp_path)
    try:
        got = passes.compare("a", {"process": {"pid": "7"}}, "b", {"process": {"pid": "7"}})
    finally:
        config.OUT = saved
    assert [(p["pass"], p["ms_per_frame_a"], p["ms_per_frame_b"], p["ms_per_frame_change"]) for p in got["paired"]] == [
        ("Scene", 4.0, 6.0, 2.0), ("Shadow", 1.0, 1.1, 0.1)], got
    assert [(p["pass"], p["ms_per_frame"]) for p in got["only_a"]] == [("Old", 0.5)], got
    assert [(p["pass"], p["ms_per_frame"]) for p in got["only_b"]] == [("New", 0.7)], got
    assert got["paired_share_pct"] == 90.9 and "note" not in got, got


def test_compare_says_when_passes_do_not_match_or_cannot_be_read(tmp_path):
    saved_passes(tmp_path, "a", {"Shadow": 1_000_000})
    saved_passes(tmp_path, "b", {"Sombra": 1_000_000})
    (tmp_path / "bare.json").write_text("{}")
    summary = {"process": {"pid": "7"}}
    saved = use(tmp_path)
    try:
        apart = passes.compare("a", summary, "b", summary)
        assert apart["paired"] == [] and apart["paired_share_pct"] == 0.0 and "no pair" in apart["note"], apart
        bare = passes.compare("a", summary, "bare", summary)
        assert list(bare) == ["not_compared"] and "bare.tables.sqlite is not there" in bare["not_compared"], bare
    finally:
        config.OUT = saved


def compared(tmp_path, a, b, encoders=True):
    """Returns the comparison of two runs with those frames (`save_frames`)."""
    save_frames(tmp_path, "a", a, encoders)
    save_frames(tmp_path, "b", b, encoders)
    saved = use(tmp_path)
    try:
        return passes.compare("a", {"process": {"pid": "7"}}, "b", {"process": {"pid": "7"}})
    finally:
        config.OUT = saved


def frame_of(*names):
    """One frame with one command buffer the program did not name."""
    return [("Command Buffer 0", [(name, 1_000_000) for name in names])]


def test_compare_pairs_a_named_pass_of_an_unnamed_buffer_when_one_is_added(tmp_path):
    got = compared(tmp_path, [frame_of("Shadow", "Lighting")] * 4, [frame_of("Shadow", "SSAO", "Lighting")] * 4)
    assert sorted(p["pass"] for p in got["paired"]) == ["Lighting", "Shadow"], got
    assert [p["pass"] for p in got["only_b"]] == ["SSAO"] and got["only_a"] == [], got


def test_compare_pairs_equal_programs_whose_usual_buffer_differs(tmp_path):
    """Both runs vary between two and three passes; which one is the usual differs."""
    two, three = (frame_of(*(f"Render Command {i}" for i in range(n))) for n in (2, 3))
    got = compared(tmp_path, [two] * 3 + [three] * 2, [two] * 2 + [three] * 3)
    assert got["paired_share_pct"] == 100.0, got
    assert "Command Buffer 0:Render Command 0" in [p["pass"] for p in got["paired"]], got


def test_compare_does_not_guess_when_the_program_changed_its_unnamed_passes(tmp_path):
    three, four = (frame_of(*(f"Render Command {i}" for i in range(n))) for n in (3, 4))
    got = compared(tmp_path, [three] * 4, [four] * 4)
    assert got["paired"] == [] and "added or removed" in got["note"], got


def test_compare_never_pairs_a_numbered_pass_it_cannot_place(tmp_path):
    got = compared(tmp_path, [frame_of("Render Command 0")] * 4, [frame_of("Render Command 0")] * 4, encoders=False)
    assert got["paired"] == [], got


def test_compare_markdown_shows_the_passes(tmp_path):
    got = compared(tmp_path, [frame_of("Shadow")] * 4, [frame_of("Shadow", "SSAO")] * 4)
    text = analysis_compare.markdown_report({"a": "a", "b": "b", "metrics": {}, "too_short": [], "passes": got})
    assert "Passes only in b: SSAO." in text, text
