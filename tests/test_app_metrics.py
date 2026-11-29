"""app_metrics: the optional telemetry file a recorded program writes (t_ms plus named numeric columns)."""
import os

from support import PKG  # noqa: F401  (puts src/ on sys.path)
from metal_gpu_trace import app_metrics, recording


def put(tmp_path, text, raw=None):
    path = tmp_path / "app.csv"
    path.write_bytes(raw if raw is not None else text.encode())
    return path


def test_summarises_each_column(tmp_path):
    block = app_metrics.read(put(tmp_path, "t_ms,vram_mb,uma_mb\n0,100,10\n1000,200,20\n2000,300,30\n"))
    assert block["samples"] == 3 and block["duration_ms"] == 2000
    assert block["comparable"] is False and block["source"] == "app-file"
    assert block["columns"]["vram_mb"] == {"count": 3, "mean": 200.0, "p50": 200.0, "p95": 300.0, "max": 300.0,
                                           "min": 100.0, "last": 300.0}


def test_missing_file_gives_no_block(tmp_path):
    assert app_metrics.read(tmp_path / "none.csv") is None


def test_empty_and_header_only_files_say_zero_samples(tmp_path):
    assert app_metrics.read(put(tmp_path, ""))["samples"] == 0
    assert app_metrics.read(put(tmp_path, "t_ms,a\n"))["samples"] == 0


def test_bom_crlf_nan_and_infinity(tmp_path):
    raw = b"\xef\xbb\xbft_ms,a\r\n0,1\r\n1,nan\r\n2,inf\r\n3,5\r\n"
    block = app_metrics.read(put(tmp_path, "", raw))
    assert block["samples"] == 4 and block["columns"]["a"]["count"] == 2 and block["issues"]["bad_cells"] == 2


def test_unordered_times_are_sorted_and_counted(tmp_path):
    block = app_metrics.read(put(tmp_path, "t_ms,a\n2000,3\n0,1\n1000,2\n"))
    assert block["duration_ms"] == 2000 and block["columns"]["a"]["last"] == 3.0 and block["issues"]["out_of_order_rows"] == 1


def test_repeated_column_keeps_the_first(tmp_path):
    block = app_metrics.read(put(tmp_path, "t_ms,a,a\n0,1,9\n1,3,9\n"))
    assert block["columns"]["a"]["max"] == 3.0 and block["issues"]["ignored_columns"] == ["a"]


def test_wrong_header_or_row_shape(tmp_path):
    assert app_metrics.read(put(tmp_path, "time,a\n0,1\n"))["issues"]["header"] == "first column must be t_ms"
    block = app_metrics.read(put(tmp_path, "t_ms,a\n0,1\n1\n2,x,y\n3,4\n"))
    assert block["samples"] == 2 and block["issues"]["dropped_rows"] == 2


def test_bad_column_names_and_column_cap(tmp_path):
    assert "a b" not in app_metrics.read(put(tmp_path, "t_ms,a b,c\n0,1,2\n"))["columns"]
    header = ",".join(["t_ms"] + [f"c{i}" for i in range(40)])
    assert len(app_metrics.read(put(tmp_path, header + "\n" + ",".join(["0"] * 41) + "\n"))["columns"]) == app_metrics.MAX_COLUMNS


def test_huge_file_is_cut_at_the_limit(tmp_path, monkeypatch=None):
    old = app_metrics.MAX_BYTES
    app_metrics.MAX_BYTES = 200
    try:
        text = "t_ms,a\n" + "".join(f"{i},1\n" for i in range(500))
        block = app_metrics.read(put(tmp_path, text))
    finally:
        app_metrics.MAX_BYTES = old
    assert block["truncated"] is True and 0 < block["samples"] < 500


def test_symlink_and_directory_are_not_read(tmp_path):
    real = put(tmp_path, "t_ms,a\n0,1\n")
    link = tmp_path / "link.csv"
    os.symlink(real, link)
    assert app_metrics.read(link) is None and app_metrics.read(tmp_path) is None


def test_path_for_avoids_spaces(tmp_path):
    spaced = tmp_path / "a b"
    spaced.mkdir()
    assert app_metrics.path_for([spaced, tmp_path]).parent.parent == tmp_path
    assert app_metrics.path_for([spaced]) is None


def test_path_for_skips_a_missing_base(tmp_path):
    good = tmp_path / "good"
    good.mkdir()
    path = app_metrics.path_for([tmp_path / "gone", good])
    assert path is not None and path.parent.parent == good and path.parent.is_dir()


def test_path_for_gives_none_when_no_base_can_hold_it(tmp_path):
    assert app_metrics.path_for([tmp_path / "gone", tmp_path / "also-gone"]) is None


def test_path_for_skips_a_read_only_base(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    good = tmp_path / "good"
    good.mkdir()
    os.chmod(locked, 0o500)
    try:
        if os.access(locked, os.W_OK):
            return  # running as root: the folder is not read-only for us, so there is nothing to check
        path = app_metrics.path_for([locked, good])
        assert path is not None and path.parent.parent == good
    finally:
        os.chmod(locked, 0o700)


def test_finish_adds_the_block_when_the_program_wrote_a_file(tmp_path):
    path = put(tmp_path, "t_ms,a\n0,1\n1000,2\n")
    assert recording.finish({}, tmp_path / "r.json", None, None, app_file=path)["app_metrics"]["samples"] == 2
    assert "app_metrics" not in recording.finish({}, tmp_path / "s.json", None, None, app_file=tmp_path / "no.csv")


def test_record_run_hands_over_the_path_and_always_removes_it(tmp_path):
    seen = {}

    def fake(label, seconds, wine, prefix, workdir, command, program_env, app_file=None, **options):
        seen.update(env=program_env, file=app_file)
        assert app_file.parent.is_dir() and f"{app_metrics.ENV}={app_file}" in program_env
        raise RuntimeError("stop")

    old = recording.run_recording
    recording.run_recording = fake
    try:
        recording.record_run("x", 5, "native", "-", "-", ["p"], "A=1")
    except RuntimeError:
        pass
    finally:
        recording.run_recording = old
    assert seen["env"].startswith("A=1 ") and not seen["file"].parent.exists()


def test_a_huge_cell_is_one_bad_cell(tmp_path):
    block = app_metrics.read(put(tmp_path, "", b"t_ms,a\n0,1\n1," + b"9" * 200000 + b"\n2,3\n"))
    assert block["samples"] == 3 and block["issues"]["bad_cells"] == 1


def test_absurd_times_keep_every_number_finite(tmp_path):
    block = app_metrics.read(put(tmp_path, "t_ms,a\n1e308,1\n-1e308,2\n0,3\n"))
    assert block["samples"] == 1 and block["issues"]["dropped_rows"] == 2 and block["duration_ms"] == 0


def test_blank_first_line_and_quotes_do_not_hide_rows(tmp_path):
    assert app_metrics.read(put(tmp_path, "\r\n\r\n"))["samples"] == 0
    assert app_metrics.read(put(tmp_path, "\nt_ms,a\n0,1\n"))["samples"] == 1
    assert app_metrics.read(put(tmp_path, 't_ms,a\n0,1\n1,"2\n2,3\n3,4\n'))["samples"] == 4


def test_only_plain_ascii_numbers_count(tmp_path):
    block = app_metrics.read(put(tmp_path, "t_ms,a\n0,1_0\n1,٣\n2,5\n"))
    assert block["columns"]["a"]["count"] == 1 and block["issues"]["bad_cells"] == 2


def test_limit_comes_from_the_environment(tmp_path):
    path = put(tmp_path, "t_ms,a\n" + "".join(f"{i},1\n" for i in range(200_000)))  # about 1.8 MiB
    one = app_metrics.read(path, {app_metrics.ENV_MAX_MB: "1"})
    assert one["truncated"] is True and 0 < one["samples"] < 200_000
    block = app_metrics.read(path, {app_metrics.ENV_MAX_MB: " 2 "})
    assert "truncated" not in block and "issues" not in block and block["samples"] == 200_000
    assert "issues" not in app_metrics.read(path, {})  # unset: the 8 MiB default, no complaint


def test_a_bad_limit_keeps_the_default_and_says_so(tmp_path):
    path = put(tmp_path, "t_ms,a\n" + "".join(f"{i},1\n" for i in range(200_000)))
    for bad in ("0", "-1", "x", "1.5", "1_0", "٣", ""):
        block = app_metrics.read(path, {app_metrics.ENV_MAX_MB: bad})
        assert block["samples"] == 200_000, bad  # read with the 8 MiB default
        assert block["issues"]["max_mb"] == "METAL_TRACE_APP_METRICS_MAX_MB must be a whole number of 1 or more", bad


def test_phase_column_groups_the_other_columns_and_a_file_without_it_is_unchanged(tmp_path):
    """An optional `phase` column adds `phases` (each column aggregated per phase, in order of first appearance); `phase`
    itself is not a numeric column and not a bad cell; a file without it has no `phases`."""
    text = "t_ms,draws,phase,gpu_mib\n0,10,load,100\n500,20,load,300\n1000,100,steady,400\n2000,300,steady,500\n3000,50,load,200\n"
    block = app_metrics.read(put(tmp_path, text))
    assert list(block["phases"]) == ["load", "steady"] and "phase" not in block["columns"], block
    assert "issues" not in block and block["samples"] == 5, block
    load, steady = block["phases"]["load"], block["phases"]["steady"]
    assert load["samples"] == 3 and load["duration_ms"] == 3000 and load["columns"]["draws"]["mean"] == 26.667, load
    assert steady["columns"]["gpu_mib"]["max"] == 500.0 and steady["columns"]["draws"]["last"] == 300.0, steady
    plain = app_metrics.read(put(tmp_path, "t_ms,draws\n0,1\n1,2\n"))
    assert "phases" not in plain and "issues" not in plain, plain
    # a repeated phase column keeps the first; a phase name with spaces or past the cap is counted and left out
    odd = app_metrics.read(put(tmp_path, "t_ms,x,phase,phase\n0,1,ok,z\n1,2,not ok,z\n2,3,,z\n"))
    assert list(odd["phases"]) == ["ok"] and odd["issues"] == {"ignored_columns": ["phase"], "bad_phases": 2}, odd
    many = "t_ms,x,phase\n" + "".join(f"{i},1,p{i}\n" for i in range(20))
    cut = app_metrics.read(put(tmp_path, many))
    assert len(cut["phases"]) == app_metrics.MAX_PHASES and cut["issues"] == {"bad_phases": 4}, cut
    only = app_metrics.read(put(tmp_path, "t_ms,phase\n0,a\n1,b\n"))
    assert only["phases"]["a"]["columns"] == {} and only["samples"] == 2, only
