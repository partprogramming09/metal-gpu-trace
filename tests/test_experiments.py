"""Tests of the experiment tools' own output: what a swept build says about itself."""
import json
import sys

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


def test_an_experiment_names_the_runs_that_do_not_compare(tmp_path):
    """An experiment whose second recording was loaded by another program, or stopped presenting, names that run and no
    other, even when nothing else in the answer changes; one with clean runs says nothing."""
    from metal_gpu_trace import config, experiments, recording
    stall = {"from_s": 3.0, "span_s": 9.0, "command_buffers": 40}
    cases = (({}, {}, None), ({"noisy_environment": True}, {}, "noisy_environment"), ({}, {"unpresented": stall}, "unpresented"))
    calls = {"ab": lambda name: experiments.tool_perf_ab(name, "", "A=1"),
             "sweep": lambda name: experiments.tool_perf_sweep(name, "dim", [10, 20]),
             "cold_warm": lambda name: experiments.tool_perf_cold_warm(name)}
    made = []

    def fake_record(label, **kw):
        made.append(f"{label}_20261018-000000")
        top, gpu = bad[0] if len(made) == 2 else ({}, {})
        (tmp_path / f"{made[-1]}.json").write_text(json.dumps({"noisy_environment": False} | top | {
            "gpu": {"frames": 300, "fps_estimate": 60.0, "frame_gpu_ms": {"mean": 4.0}} | gpu}))
    bad = []
    saved = recording.tool_perf_record, config.OUT, sys.platform
    recording.tool_perf_record, config.OUT, sys.platform = fake_record, tmp_path, "darwin"  # cold_warm refuses Windows
    try:
        for kind, call in calls.items():
            for top, gpu, key in cases:
                made.clear()
                bad[:] = [(top, gpu)]
                got = call(f"{kind}-{key or 'clean'}")
                flags = {k: list(got[k]["runs"]) for k in ("noisy_environment", "unpresented") if k in got}
                assert flags == ({key: [made[1]]} if key else {}), (kind, key, got)
    finally:
        recording.tool_perf_record, config.OUT, sys.platform = saved
