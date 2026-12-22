"""perf_runs_delete: removes only the files a run owns, validates everything first, never follows a link."""
import json
import os

import support  # noqa: F401  (puts src/ on sys.path)
from metal_gpu_trace import config, metal_trace_mcp, paths, protocol, registry, retention, run_delete, worker  # noqa: F401


def setup(tmp_path):
    """Points the runs folder, lock and baselines at tmp_path (restored by the caller through `restore`)."""
    saved = (config.OUT, config.LOCK, config.BASELINES)
    config.OUT, config.LOCK, config.BASELINES = tmp_path, tmp_path.parent / (tmp_path.name + ".lock"), tmp_path / "baselines.json"
    return saved


def restore(saved):
    config.OUT, config.LOCK, config.BASELINES = saved


def make(out, run, suffixes=(".json", ".trace", ".rss.csv")):
    for s in suffixes:
        if s == ".trace":
            (out / (run + s)).mkdir()
            (out / (run + s) / "data").write_bytes(b"t" * 10)
        else:
            (out / (run + s)).write_bytes(b"x" * 5)


def fails(call, *words):
    try:
        call()
    except paths.ToolError as error:
        assert all(w in str(error) for w in words), str(error)
        return
    raise AssertionError("no ToolError")


def with_dir(test):
    def wrapped(tmp_path):
        saved = setup(tmp_path)
        try:
            test(tmp_path)
        finally:
            restore(saved)
    wrapped.__name__ = test.__name__
    return wrapped


@with_dir
def test_dry_run_is_the_default_and_lists_files_and_bytes(tmp_path):
    make(tmp_path, "a")
    got = run_delete.tool_perf_runs_delete(["a"])
    assert got == {"dry_run": True, "deleted": ["a"], "files": ["a.json", "a.trace", "a.rss.csv"], "bytes": got["bytes"]}, got
    assert got["bytes"] >= 20 and len(os.listdir(tmp_path)) == 3


@with_dir
def test_delete_removes_exactly_the_runs_files_and_spares_neighbours(tmp_path):
    for name in ("a", "a.b", "a_2"):
        make(tmp_path, name)
    got = run_delete.tool_perf_runs_delete(["a"], dry_run=False)
    assert got["dry_run"] is False and sorted(got["files"]) == ["a.json", "a.rss.csv", "a.trace"], got
    assert sorted(os.listdir(tmp_path)) == sorted(f"{n}{s}" for n in ("a.b", "a_2") for s in (".json", ".rss.csv", ".trace"))


@with_dir
def test_bad_names_refuse_everything(tmp_path):
    make(tmp_path, "ok")
    for bad in ("../x", ".hidden", "", "a/b", "nope", 5):
        fails(lambda bad=bad: run_delete.tool_perf_runs_delete(["ok", bad], dry_run=False))
    for bad in ([], "ok", [f"r{i}" for i in range(51)]):
        fails(lambda bad=bad: run_delete.tool_perf_runs_delete(bad, dry_run=False), "runs is a list")
    assert len(os.listdir(tmp_path)) == 3


@with_dir
def test_symlinked_summary_and_trace_are_refused_not_followed(tmp_path):
    outside = tmp_path.parent / (tmp_path.name + "_outside")
    outside.mkdir()
    (outside / "keep").write_text("k")
    (tmp_path / "s.json").symlink_to(outside / "keep")
    fails(lambda: run_delete.tool_perf_runs_delete(["s"], dry_run=False), "no run")
    make(tmp_path, "t", (".json",))
    (tmp_path / "t.trace").symlink_to(outside, target_is_directory=True)
    fails(lambda: run_delete.tool_perf_runs_delete(["t"], dry_run=False), "t.trace", "link")
    assert (outside / "keep").read_text() == "k" and (tmp_path / "t.json").exists()


@with_dir
def test_lock_and_baseline_refuse(tmp_path):
    make(tmp_path, "a")
    make(tmp_path, "b")
    (tmp_path / "baselines.json").write_text(json.dumps({"ref": {"runs": ["b"]}}))
    fails(lambda: run_delete.tool_perf_runs_delete(["a", "b"], dry_run=False), "b is part of the reference ref", "drop")
    config.LOCK.mkdir()
    try:
        fails(lambda: run_delete.tool_perf_runs_delete(["a"], dry_run=False), "wait")
    finally:
        config.LOCK.rmdir()
    assert len(os.listdir(tmp_path)) == 7


@with_dir
def test_same_call_twice_errors_on_the_second(tmp_path):
    make(tmp_path, "a")
    run_delete.tool_perf_runs_delete(["a"], dry_run=False)
    fails(lambda: run_delete.tool_perf_runs_delete(["a"], dry_run=False), "no run")


def test_every_recorder_suffix_is_listed():
    for suffix in (".json", ".trace", ".chrome-trace", ".tables.sqlite", ".tables.sqlite.part", ".frames.csv.gz",
                   ".rss.csv", ".agx.csv", ".presentmon.csv", ".presentmon.err", ".drawstress.log", ".validation.log", ".wine.log",
                   ".shots"):
        assert suffix in retention.RUN_SUFFIXES, suffix


@with_dir
def test_delete_removes_shots_folder_and_respects_dry_run(tmp_path):
    make(tmp_path, "a", (".json",))
    shots = tmp_path / "a.shots"
    shots.mkdir()
    (shots / "frame-120.png").write_bytes(b"p" * 16)
    dry = run_delete.tool_perf_runs_delete(["a"], dry_run=True)
    assert "a.shots" in dry["files"] and shots.is_dir(), dry
    real = run_delete.tool_perf_runs_delete(["a"], dry_run=False)
    assert "a.shots" in real["files"] and not shots.exists(), real


@with_dir
def test_tools_list_and_call_end_to_end(tmp_path):
    tools = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    tool = next(t for t in tools if t["name"] == "perf_runs_delete")
    assert len(tools) == 15 and tool["annotations"]["destructiveHint"] is True and tool["annotations"]["readOnlyHint"] is False
    assert all("description" in p for p in tool["inputSchema"]["properties"].values())
    make(tmp_path, "a")
    result = worker.call("perf_runs_delete", {"runs": ["a"], "dry_run": False})
    assert result["structuredContent"]["deleted"] == ["a"] and os.listdir(tmp_path) == [], result


@with_dir
def test_deleting_a_reference_frees_its_runs_for_deletion(tmp_path):
    """perf_baseline action=delete removes one reference and leaves its runs and the other references alone, so
    perf_runs_delete, which refuses a run a reference uses, can then remove those runs; an unknown name is an error."""
    for name in ("a", "b"):
        make(tmp_path, name)
    (tmp_path / "baselines.json").write_text(json.dumps({"ref": {"runs": ["a"]}, "keep": {"runs": ["b"]}}))
    fails(lambda: run_delete.tool_perf_runs_delete(["a"], dry_run=False), "reference ref")
    result = worker.call("perf_baseline", {"action": "delete", "name": "ref"})
    assert result["structuredContent"] == {"deleted": "ref", "runs": ["a"], "baselines": ["keep"]}, result
    assert json.loads((tmp_path / "baselines.json").read_text()) == {"keep": {"runs": ["b"]}}
    assert (tmp_path / "a.json").exists(), "deleting a reference keeps its runs"
    assert run_delete.tool_perf_runs_delete(["a"], dry_run=False)["deleted"] == ["a"]
    missing = worker.call("perf_baseline", {"action": "delete", "name": "ref"})
    assert missing["isError"] is True and "no reference ref" in missing["content"][0]["text"], missing


@with_dir
def test_baseline_match_ignores_case(tmp_path):
    make(tmp_path, "RunA")
    (tmp_path / "baselines.json").write_text(json.dumps({"ref": {"runs": ["runa", 7, None]}}))
    fails(lambda: run_delete.tool_perf_runs_delete(["RunA"], dry_run=False), "reference ref")
    assert (tmp_path / "RunA.json").exists()


@with_dir
def test_non_string_run_names_are_tool_errors(tmp_path):
    make(tmp_path, "a")
    for bad in ({"x": 1}, 3, None, ["a"], "a b"):
        fails(lambda bad=bad: run_delete.tool_perf_runs_delete(["a", bad], dry_run=False), "run name")
    assert (tmp_path / "a.json").exists()


@with_dir
def test_a_vanishing_file_names_only_the_file(tmp_path):
    make(tmp_path, "a")
    real = os.lstat

    def lstat(path, *a, **k):
        if str(path).endswith("a.rss.csv"):
            raise FileNotFoundError(2, "gone", str(path))
        return real(path, *a, **k)
    os.lstat = lstat
    try:
        try:
            run_delete.tool_perf_runs_delete(["a"])
        except paths.ToolError as error:
            assert "a.rss.csv" in str(error) and str(tmp_path) not in str(error), str(error)
        else:
            raise AssertionError("no ToolError")
    finally:
        os.lstat = real


@with_dir
def test_lock_is_held_while_deleting_and_released_after(tmp_path):
    make(tmp_path, "a")
    seen = []
    real = run_delete.shutil.rmtree

    def spy(path, *a, **k):
        if path != config.LOCK:
            seen.append(os.path.isdir(config.LOCK))
        return real(path, *a, **k)
    run_delete.shutil.rmtree = spy
    try:
        run_delete.tool_perf_runs_delete(["a"], dry_run=False)
    finally:
        run_delete.shutil.rmtree = real
    assert seen == [True] and not os.path.lexists(config.LOCK)


def test_a_failed_lock_write_leaves_no_lock(tmp_path):
    """A disk that refuses the lock's pid file gets an error, deletes nothing and leaves no lock behind."""
    import pathlib
    saved, write = setup(tmp_path), pathlib.Path.write_text
    make(tmp_path, "a")

    def refuse(self, *args, **kwargs):
        raise OSError(28, "No space left on device")
    pathlib.Path.write_text = refuse
    try:
        fails(lambda: run_delete.tool_perf_runs_delete(["a"], dry_run=False), "lock", "nothing was deleted")
    finally:
        pathlib.Path.write_text = write
        restore(saved)
    assert not os.path.lexists(tmp_path.parent / (tmp_path.name + ".lock"))
    assert (tmp_path / "a.json").exists()
