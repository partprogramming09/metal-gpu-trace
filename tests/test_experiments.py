"""Tests of the experiment tools' own output: what a swept build says about itself."""
import json

from support import ROOT  # noqa: F401  # also puts src/ on sys.path


def test_sweep_fingerprints_a_folder_value_and_only_that(tmp_path):
    """A swept `env:` value that is a folder gets the fingerprint of the files in it; a plain value gets no key."""
    from metal_gpu_trace import config, experiments, recording
    build = tmp_path / "build-a"
    build.mkdir()
    (build / "d3d11.dll").write_bytes(b"one")
    (build / "dxgi.dll").write_bytes(b"two")
    (build / "sub").mkdir()  # a folder inside is not a file of the build
    seen = []

    def fake_record(label, **kw):
        seen.append(kw["env"])
        (tmp_path / f"{label}_20261018-000000.json").write_text(json.dumps({"gpu": {"frames": 300, "fps_estimate": 60.0}}))
    saved = recording.tool_perf_record, config.OUT, config.READ
    recording.tool_perf_record, config.OUT, config.READ = fake_record, tmp_path, [tmp_path.resolve()]
    try:
        got = experiments.tool_perf_sweep("f", "env:WINEDLLPATH", [str(build), "plain"])
    finally:
        recording.tool_perf_record, config.OUT, config.READ = saved
    folder, plain = got["rows"]
    assert [f["name"] for f in folder["fingerprint"]] == ["d3d11.dll", "dxgi.dll"], folder
    assert all(len(f["sha256"]) == 16 and f["size"] == 3 for f in folder["fingerprint"]), folder
    assert "fingerprint" not in plain and seen[0] == f"WINEDLLPATH={build}", (plain, seen)
