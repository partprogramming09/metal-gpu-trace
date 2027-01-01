"""Tests of recording: perf_record.sh, perf_record and its levers, layers and workloads."""
import json
import os
import pathlib
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time

from support import ROOT, PKG, HANG, darwin_only, macos_only, posix_only, hang_stubs, unique_program, slow  # also puts src/ on sys.path


def test_memory_param(tmp_path):
    """perf_record passes memory=false on to the recording, which sets PERF_MEMORY=0, and offers it in its schema."""
    from metal_gpu_trace import recording, tool_schemas
    seen = []
    saved = recording.record
    recording.record = lambda *args, **kw: seen.append(args[-1]) or {}
    program = tmp_path / "prog"
    program.write_text("")
    try:
        recording.tool_perf_record("m", str(program), wine="native")
        recording.tool_perf_record("m", str(program), wine="native", memory=False)
    finally:
        recording.record = saved
    assert seen == [True, False], seen
    assert tool_schemas.RECORD_PROPS["memory"]["type"] == "boolean"

@macos_only
def test_disk_guard(tmp_path):
    """perf_record.sh refuses to start, before locking or recording, when the disk lacks the space Instruments needs."""
    script = PKG / "perf_record.sh"
    env = {**os.environ, "PERF_OUT": str(tmp_path), "PERF_LOCK": str(tmp_path / ".recording"), "PERF_MIN_FREE_GB": "99999999"}
    proc = subprocess.run(["zsh", str(script), "g", "30", "native", "-", "-", sys.executable], env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 4 and "not enough free disk" in proc.stderr and "99999999 GB needed" in proc.stderr, proc
    assert not (tmp_path / ".recording").exists(), "no lock is left behind"
    default = subprocess.run(["zsh", str(script), "g", "60", "native", "-", "-", sys.executable],
                             env={**os.environ, "PERF_OUT": str(tmp_path), "TMPDIR": "/nonexistent"},
                             capture_output=True, text=True, timeout=60)
    assert default.returncode != 0, "a missing TMPDIR volume must not pass the guard"

@macos_only
def test_the_script_refuses_a_python_below_3_11_with_the_uvx_fix(tmp_path):
    """perf_record.sh summarises with METAL_TRACE_PYTHON (the Python running the server), never the system's python3,
    which is 3.9 on a Mac; a Python below 3.11, or none, ends the script at once, before any lock or recording, with a
    sentence that says how to fix it and no traceback."""
    old = tmp_path / "python-old"
    old.write_text("#!/bin/sh\nexit 1\n")  # what `python -c 'sys.exit(sys.version_info < (3, 11))'` does on 3.9
    old.chmod(0o755)
    for chosen in (str(old), str(tmp_path / "no-such-python")):
        env = {**os.environ, "PERF_OUT": str(tmp_path), "PERF_LOCK": str(tmp_path / ".recording"), "METAL_TRACE_PYTHON": chosen}
        proc = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "g", "30", "native", "-", "-", sys.executable], env=env,
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2 and "uvx metal-gpu-trace" in proc.stderr and "Python 3.11" in proc.stderr, proc
        assert "Traceback" not in proc.stderr and not (tmp_path / ".recording").exists(), proc
    ok = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "bad label!", "30", "native", "-", "-", sys.executable],
                        env={**os.environ, "PERF_OUT": str(tmp_path), "METAL_TRACE_PYTHON": sys.executable},
                        capture_output=True, text=True, timeout=60)
    assert ok.returncode == 2 and "label may hold only" in ok.stderr, ok  # a supported Python passes this check

@macos_only
def test_attach_by_name_never_picks_the_process_that_called_it(tmp_path):
    """The caller's own command line may hold the program's name (python -c "...Game.exe..."): the script must not attach to it."""
    # the name is unique per run: a second suite's caller holds this same sentence in its command line, and the script
    # matches the newest process whose command line holds the name, so a shared name would attach to that other suite
    token = f"NoSuchGame-{os.getpid()}-{secrets.token_hex(4)}.exe"
    # the command line must hold the name but none of the words the script already skips (zsh, perf_record, awk, xctrace)
    code = ("import os, subprocess; e = os.environ; env = dict(e, PERF_PARENT_PID=str(os.getpid()), PERF_LOCK=e['T'] + '/.l', "
            "PERF_OUT=e['T'], PERF_MIN_FREE_GB='99999999'); sh = 'z' + 'sh'; "
            "p = subprocess.run([sh, e['S'], 'a', '5', 'attach', '-', '-', '" + token + "'], env=env, capture_output=True, text=True); "
            "print(p.returncode); print(p.stderr)")
    proc = subprocess.run([sys.executable, "-c", code], env={**os.environ, "S": str(PKG / "perf_record.sh"), "T": str(tmp_path)},
                          capture_output=True, text=True, timeout=60)
    assert proc.stdout.splitlines()[0] == "2" and f"no running process matches {token}" in proc.stdout, proc

@slow
def test_levers(tmp_path):
    """memory_free_pct holds memory_pressure around a recording and stops it even when the recording fails;
    background sets PERF_PREFIX for perf_record.sh; out-of-range or Windows use is refused before anything starts."""
    from metal_gpu_trace import config, paths, preflight, recording, tool_schemas
    stable = tmp_path / "stable.sh"
    stable.write_text("#!/bin/sh\necho 'Stable at percent free: 40.'\nexec sleep 300\n")
    never = tmp_path / "never.sh"
    never.write_text("#!/bin/sh\nexec sleep 300\n")
    for script in (stable, never):
        script.chmod(0o755)
    assert recording.BACKGROUND_PREFIX.startswith("/") and recording.BACKGROUND_PREFIX.endswith(" -b"), recording.BACKGROUND_PREFIX
    if sys.platform == "darwin":
        assert os.access(recording.BACKGROUND_PREFIX.split()[0], os.X_OK), "taskpolicy must exist"
    saved = config.MEMORY_PRESSURE, recording.record_run
    try:
        config.MEMORY_PRESSURE = [str(stable)]
        proc = recording.hold_memory_pressure(40, 60)
        assert proc.poll() is None
        proc.terminate()
        proc.wait()
        config.MEMORY_PRESSURE = [str(never)]
        try:
            recording.hold_memory_pressure(40, 60, wait_s=1)
            raise AssertionError("a pressure that is never reached must fail")
        except paths.ToolError as error:
            assert "did not reach" in str(error), error
        started = []
        config.MEMORY_PRESSURE = [str(stable)]
        original = recording.hold_memory_pressure

        def spy(*args, **kwargs):
            started.append(original(*args, **kwargs))
            return started[-1]
        recording.hold_memory_pressure = spy
        seen = {}

        def fake_run(*args, **kwargs):
            seen.update(kwargs, held=started[0].poll() is None)
            raise RuntimeError("boom")
        recording.record_run = fake_run
        real_check, preflight.check = preflight.check, lambda **kw: None  # this test is about memory_pressure, not preflight
        try:
            recording.record("x", 5, "native", "-", ".", ["p"], memory_free_pct=40, background=True)
            raise AssertionError("the failure must come out")
        except RuntimeError:
            pass
        assert seen["held"] and seen["background"] is True, seen
        started[0].wait(timeout=10)
        assert started[0].poll() is not None, "memory_pressure must be stopped after the recording"
        recording.hold_memory_pressure = original
        for kwargs in ({"memory_free_pct": 10}, {"memory_free_pct": 61}, {"memory_free_pct": "x"}):
            try:
                recording.check_levers(**kwargs)
                raise AssertionError(kwargs)
            except paths.ToolError as error:
                assert "memory_free_pct" in str(error), error
        recording.check_levers(memory_free_pct=20, background=True)
    finally:
        config.MEMORY_PRESSURE, recording.record_run = saved
        recording.hold_memory_pressure = original
        preflight.check = real_check
    assert tool_schemas.RECORD_PROPS["memory_free_pct"]["type"] == "integer" and tool_schemas.RECORD_PROPS["background"]["type"] == "boolean"

def test_rosetta_layer(tmp_path):
    """An api marked rosetta in data/workloads.json is named as such in the run's layer, so perf_compare against native
    Metal says it compares two layers."""
    from metal_gpu_trace import config, metrics, run_identity, workloads
    entry = {"title": "t", "about": "a", "license": "l", "url": "https://example.invalid/x.tar.gz", "bytes": 1,
             "sha256": "0" * 64, "dir": "demo", "dim_variable": "DIM",
             "apis": {"mtl": {"program": "demo", "args": "--mtl", "wine": False},
                      "mtl-x64": {"program": "demo-x64", "args": "--mtl", "wine": False, "rosetta": True}}}
    saved = config.WORKLOADS
    config.WORKLOADS = {"demo": entry}
    try:
        assert workloads.workload_layer("demo", "mtl", 20) is None
        layer = workloads.workload_layer("demo", "mtl-x64", 20)
        assert "rosetta" in layer and layer["program_env"] == "DIM=20", layer
        assert metrics.layer_label(layer) == "rosetta"
        native = {"none": "native Metal, no translation layer", "program_env": "DIM=20"}
        ma = {"layer": native, "gpu": {"frames": 300}}
        mb = {"layer": layer, "gpu": {"frames": 300}}
        got = run_identity.layer_change(ma, mb, "a", "b")
        assert got["same"] is False and got["b"] == "rosetta" and "two layers" in got["note"], got
    finally:
        config.WORKLOADS = saved
    shipped = json.loads((PKG / "data" / "workloads.json").read_text())["workloads"]["drawstress"]
    assert shipped["apis"]["mtl-x64"]["rosetta"] is True and shipped["size_variables"] == ["DRAWSTRESS_WIDTH", "DRAWSTRESS_HEIGHT"]
    assert "workloads-10" in shipped["url"] and len(shipped["sha256"]) == 64

def test_pso_churn_and_x86_entries():
    """pso-churn is drawstress's own archive and programs with one more argument, and the 32-bit program runs
    only through d3d11-x86."""
    from metal_gpu_trace import config, workloads
    draw, churn = config.WORKLOADS["drawstress"], config.WORKLOADS["pso-churn"]
    assert {k: churn[k] for k in ("url", "sha256", "bytes", "dir")} == {k: draw[k] for k in ("url", "sha256", "bytes", "dir")}
    assert list(churn["apis"]) == list(draw["apis"])
    for api, run in draw["apis"].items():
        assert churn["apis"][api]["program"] == run["program"], api
        assert churn["apis"][api]["args"] == run["args"] + " --pso-churn", api
        assert run["program"].endswith("-x86.exe") == (api == "d3d11-x86") and run["wine"] == api.startswith("d3d"), api
    assert not workloads.supports_shots("pso-churn"), "a group of cubes shows for one frame in 30"
    assert "DRAWSTRESS_CHURN_START" in churn["about"]

def test_workloads_workflow():
    """The workflow that builds the drawstress archive puts in it every program of the catalogue and the 32-bit one,
    checks that this one is 32-bit, and applies every patch of workloads/."""
    from metal_gpu_trace import config
    root = pathlib.Path(__file__).parent.parent
    workflow = (root / ".github" / "workflows" / "workloads.yml").read_text()
    for program in {run["program"] for run in config.WORKLOADS["drawstress"]["apis"].values()} | {"drawstress-x86.exe"}:
        assert f"-type f -name example-17-drawstressRelease{'.exe' if program.endswith('.exe') else ''})\" drawstress/{program}\n" in workflow, program
    for patch in (root / "workloads").glob("*.patch"):
        assert f"apply ../workloads/{patch.name}\n" in workflow, patch.name
    assert 'file drawstress/drawstress-x86.exe | grep -q "PE32 executable.*80386"' in workflow

def test_size(tmp_path):
    """size ("WxH") becomes the workload's two size variables, is refused for a workload without them or when badly
    written, and perf_sweep can sweep it."""
    from metal_gpu_trace import config, experiments, paths, recording, tool_schemas, workloads
    entry = {"title": "t", "about": "a", "license": "l", "url": "https://example.invalid/x.tar.gz", "bytes": 1,
             "sha256": "0" * 64, "dir": "demo", "dim_variable": "DIM", "size_variables": ["DEMO_W", "DEMO_H"],
             "apis": {"mtl": {"program": "demo", "args": "--mtl", "wine": False}}}
    plain = {k: v for k, v in entry.items() if k != "size_variables"}
    saved, cache = config.WORKLOADS, config.CACHE
    config.CACHE = tmp_path
    try:
        config.WORKLOADS = {"demo": entry, "plain": plain}
        for name in ("demo", "plain"):
            (tmp_path / f"{name}-{'0' * 12}").mkdir()
        got = workloads.workload_command("demo", "mtl", 20, None, "", size="1280x720")
        assert got[3] == "DIM=20 DEMO_W=1280 DEMO_H=720", got
        assert workloads.workload_command("demo", "mtl", None, None, "")[3] == ""
        for name, size, words in (("plain", "1280x720", "size does not apply to plain"),
                                  ("demo", "big", "size is WIDTHxHEIGHT"), ("demo", "100x100", "size is WIDTHxHEIGHT"),
                                  ("demo", "9000x720", "size is WIDTHxHEIGHT")):
            try:
                workloads.workload_command(name, "mtl", None, None, "", size=size)
                raise AssertionError((name, size))
            except paths.ToolError as error:
                assert words in str(error), error
        made = []

        def fake_record(label, **kw):
            made.append((label, kw.get("size")))
            (tmp_path / f"{label}_20261018-000000.json").write_text(json.dumps(
                {"gpu": {"frames": 300, "fps_estimate": 100.0, "frame_gpu_ms": {"mean": 4.0}, "stutter_rate_pct": 0.0}}))
        saved_record, saved_out = recording.tool_perf_record, config.OUT
        recording.tool_perf_record, config.OUT = fake_record, tmp_path
        try:
            got = experiments.tool_perf_sweep("s", "size", ["640x360", "1280x720"], seconds=8)
            assert made == [("s-1-r1", "640x360"), ("s-2-r1", "1280x720")] and got["fit"] is None, (made, got)
            try:
                experiments.tool_perf_sweep("s", "size", ["640x360", "wide"])
                raise AssertionError("a bad size must fail before recording")
            except paths.ToolError as error:
                assert "WIDTHxHEIGHT" in str(error), error
        finally:
            recording.tool_perf_record, config.OUT = saved_record, saved_out
    finally:
        config.WORKLOADS, config.CACHE = saved, cache
    assert tool_schemas.RECORD_PROPS["size"]["type"] == "string"

@macos_only
def test_layer(tmp_path):
    """A recording's layer fingerprint is stable, changes with any Direct3D DLL, carries the overrides and program
    variables, and perf_compare tells two layers from one."""
    from metal_gpu_trace import metrics, run_identity
    wine, prefix = tmp_path / "mullion-wine", tmp_path / "prefix"
    (wine / "bin").mkdir(parents=True)
    (wine / "bin" / "wine").write_text("#!/bin/sh\necho wine-11.0\n")
    (wine / "bin" / "wine").chmod(0o755)
    builtin, system32 = wine / "lib" / "wine" / "x86_64-windows", prefix / "drive_c" / "windows" / "system32"
    builtin.mkdir(parents=True)
    system32.mkdir(parents=True)
    for name in run_identity.LAYER_DLLS:
        (builtin / f"{name}.dll").write_bytes(name.encode())
    (system32 / "d3d12.dll").write_bytes(b"d3d12")
    (prefix / "user.reg").write_text('[Software\\\\Wine\\\\DllOverrides] 1\n"*d3d12"="native,builtin"\n"comctl32"="n"\n'
                                     '[Software\\\\Wine\\\\Other] 2\n"dxgi"="n"\n')
    saved = os.environ.get("WINEDLLOVERRIDES")
    os.environ["WINEDLLOVERRIDES"] = "d3d11=n"
    try:
        one = run_identity.layer_of(str(wine), str(prefix), "MULLION_DIAG=profile LOG=/tmp/x/log.txt")
        assert one == run_identity.layer_of(str(wine), str(prefix), "MULLION_DIAG=profile LOG=/tmp/x/log.txt")
    finally:
        os.environ.pop("WINEDLLOVERRIDES") if saved is None else os.environ.update(WINEDLLOVERRIDES=saved)
    assert one["wine"] == "mullion-wine" and one["wine_version"] == "wine-11.0", one
    assert one["overrides"] == {"environment": "d3d11=n;mscoree=;mshtml=", "registry": {"*d3d12": "native,builtin"}}
    assert one["dlls"]["d3d12"]["prefix"]["bytes"] == 5 and one["dlls"]["dxgi"]["prefix"] is None, one["dlls"]
    assert one["program_env"] == "MULLION_DIAG=profile LOG=log.txt" and str(tmp_path) not in json.dumps(one)
    (builtin / "d3d11.dll").write_bytes(b"other build")
    two = run_identity.layer_of(str(wine), str(prefix))
    assert two["fingerprint"] != one["fingerprint"]
    # Wine's first boot copies its own DLLs into the prefix: the same DLL, so nothing changes
    (system32 / "dxgi.dll").write_bytes(b"dxgi")
    assert run_identity.layer_of(str(wine), str(prefix))["fingerprint"] == two["fingerprint"]
    (system32 / "dxgi.dll").write_bytes(b"other dxgi")
    three = run_identity.layer_of(str(wine), str(prefix))
    assert three["fingerprint"] != two["fingerprint"]
    assert run_identity.layer_change({"layer": two}, {"layer": three}, "a", "b")["differs"] == ["dxgi"]
    (system32 / "dxgi.dll").unlink()
    assert run_identity.layer_of("native", "-") == {"none": "native Metal, no translation layer", "program_env": ""}
    runs = {"one": one, "one-again": one, "two": two, "native": run_identity.layer_of("native", "-"), "old": None}
    same = run_identity.layer_change({"layer": runs["one"]}, {"layer": runs["one-again"]}, "a", "b")
    assert same["same"] and same["differs"] == [] and "program_env" not in same, same
    other = run_identity.layer_change({"layer": runs["one"]}, {"layer": runs["two"]}, "a", "b")
    assert not other["same"] and other["differs"] == ["d3d11"] and "two layers" in other["note"], other
    assert other["program_env"] == {"a": "MULLION_DIAG=profile LOG=log.txt", "b": ""}
    assert not run_identity.layer_change({"layer": runs["native"]}, {"layer": runs["one"]}, "a", "b")["same"]
    assert run_identity.layer_change({}, {"layer": runs["one"]}, "old", "b")["missing_in"] == ["old"]
    assert metrics.layer_label(runs["native"]) == "native" and metrics.layer_label(one).endswith("mullion-wine wine-11.0")

def test_layer_of_a_32bit_program(tmp_path):
    """A 32-bit program's layer is read from the 32-bit folders of Wine and the prefix; a 64-bit, .NET or unreadable
    one keeps the 64-bit folders and the fingerprint it had."""
    from metal_gpu_trace import run_identity

    def pe(name, machine, dotnet=False, directories=16):
        head = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0" + machine.to_bytes(2, "little") + bytes(18)
        optional = bytearray(224)
        optional[92:96] = directories.to_bytes(4, "little")
        optional[208:216] = b"\1" * 8 if dotnet else bytes(8)
        # with fewer directories the section table starts earlier, where the .NET entry would be
        (tmp_path / name).write_bytes(head + optional[:96 + 8 * directories] + b"\1" * 40 * (directories < 16))
        return tmp_path / name

    wine, windows = tmp_path / "wine", tmp_path / "prefix" / "drive_c" / "windows"
    for folder in (wine / "lib" / "wine" / "x86_64-windows", wine / "lib" / "wine" / "i386-windows", windows / "syswow64", windows / "system32"):
        folder.mkdir(parents=True)
        (folder / "d3d11.dll").write_text(folder.name)
    layer = lambda *program: run_identity.layer_of(str(wine), str(tmp_path / "prefix"), "", *program)
    size = lambda found: {k: v and v["bytes"] for k, v in found["dlls"]["d3d11"].items()}
    x86, wide = layer(pe("x86.exe", 0x14C)), layer()
    assert x86["bits"] == 32 and size(x86) == {"builtin": len("i386-windows"), "prefix": len("syswow64")}
    assert "bits" not in wide and size(wide) == {"builtin": len("x86_64-windows"), "prefix": len("system32")}
    assert layer(pe("small.exe", 0x14C, directories=2)) == x86, "a small program without the .NET entry"
    (tmp_path / "short.exe").write_bytes(b"MZ")
    for program in (pe("x64.exe", 0x8664), pe("anycpu.exe", 0x14C, dotnet=True), tmp_path / "short.exe", tmp_path / "missing.exe"):
        assert layer(program) == wide, program.name
    def same(one, two):
        assert (one["fingerprint"] == two["fingerprint"]) == run_identity.layer_change({"layer": one}, {"layer": two}, "a", "b")["same"]
        return one["fingerprint"] == two["fingerprint"]

    assert same(x86, layer(tmp_path / "x86.exe")) and not same(x86, wide)
    (windows / "syswow64" / "d3d11.dll").write_text("another build")
    assert not same(x86, layer(tmp_path / "x86.exe")), "two layers that differ only in their 32-bit files"
    assert same(wide, layer()), "which a 64-bit program does not load"
    for folder in ("i386-windows", "x86_64-windows"):
        (wine / "lib" / "wine" / folder / "d3d11.dll").write_text("the same bytes")
    alike = [run_identity.layer_of(str(wine), str(tmp_path / "no prefix"), "", program) for program in (tmp_path / "x86.exe", None)]
    assert not same(*alike), "32 and 64 bits are never one layer, even with equal files"
    (windows / "syswow64" / "d3d11.dll").unlink()
    (windows / "syswow64").rmdir()
    assert size(layer(tmp_path / "x86.exe"))["prefix"] == len("system32"), "a 32-bit prefix"

def test_workloads(tmp_path):
    """workload_fetch keeps an archive whose SHA-256 matches and refuses one that does not or that would extract
    outside its directory; perf_record turns a fetched workload into its program, Wine and arguments."""
    import hashlib
    import tarfile
    from metal_gpu_trace import config, paths, workloads
    source = tmp_path / "src" / "demo"
    source.mkdir(parents=True)
    (source / "demo").write_text("#!/bin/sh\n")
    (source / "demo").chmod(0o755)
    good, evil = tmp_path / "good.tar.gz", tmp_path / "evil.tar.gz"
    with tarfile.open(good, "w:gz") as tar:
        tar.add(source, arcname="demo")
    with tarfile.open(evil, "w:gz") as tar:
        tar.add(source / "demo", arcname="../escape")
    entry = {"title": "t", "about": "a", "license": "l", "url": "https://example.invalid/x.tar.gz", "bytes": 1 << 20,
             "dir": "demo", "dim_variable": "DIM", "apis": {"mtl": {"program": "demo", "args": "--mtl", "wine": False},
                                                         "d3d12": {"program": "demo", "args": "--d3d12", "wine": True}}}
    saved = config.WORKLOADS, config.CACHE, workloads.download
    served = {}
    config.CACHE, workloads.download = tmp_path / "cache", lambda url, path, max_bytes: shutil.copy(served["file"], path)
    try:
        for archive, sha, words in ((good, "0" * 64, "does not match"),
                                    (evil, hashlib.sha256(evil.read_bytes()).hexdigest(), "may not be extracted")):
            config.WORKLOADS, served["file"] = {"demo": {**entry, "sha256": sha}}, archive
            try:
                workloads.tool_workload_fetch("demo")
                raise AssertionError(f"{archive.name} must be refused")
            except paths.ToolError as error:
                assert words in str(error), error
            assert not any(p.name.startswith("demo-") for p in config.CACHE.iterdir()), list(config.CACHE.iterdir())
        assert not (tmp_path / "escape").exists()
        config.WORKLOADS, served["file"] = {"demo": {**entry, "sha256": hashlib.sha256(good.read_bytes()).hexdigest()}}, good
        assert workloads.tool_workload_list()["workloads"][0]["fetched"] is False
        try:
            workloads.workload_command("demo", "mtl", None, None, "")
            raise AssertionError("an unfetched workload must fail")
        except paths.ToolError as error:
            assert "perf_install" in str(error), error
        assert workloads.tool_workload_fetch("demo")["downloaded"] and not workloads.tool_workload_fetch("demo")["downloaded"]
        program, wine, args, env = workloads.workload_command("demo", "mtl", 20, "/opt/wine", "-x")
        assert program.is_file() and os.access(program, os.X_OK) and wine == "native", program
        assert (args, env) == ("--mtl -x", "DIM=20"), (args, env)
        layer_wine = "native" if sys.platform == "win32" else "/opt/wine"
        assert workloads.workload_command("demo", "d3d12", None, "/opt/wine", "")[1:] == (layer_wine, "--d3d12", "")
        for api in ("vulkan", None):
            try:
                workloads.workload_command("demo", api, None, None, "")
                raise AssertionError(f"api {api} must fail")
            except paths.ToolError as error:
                assert "api is one of mtl, d3d12" in str(error), error
    finally:
        config.WORKLOADS, config.CACHE, workloads.download = saved
    shipped = json.loads((PKG / "data" / "workloads.json").read_text())["workloads"]["drawstress"]
    assert len(shipped["sha256"]) == 64 and shipped["sha256"] != "0" * 64 and shipped["url"].startswith("https://")
    examples = json.loads((PKG / "data" / "workloads.json").read_text())["workloads"]["bgfx-examples"]
    assert "workloads-9" in examples["url"] and len(examples["sha256"]) == 64, "workloads-2's archive has no dxil shaders"

def test_workload_downloads(tmp_path):
    """A workload with `downloads` fetches each zip from its publisher, checks its SHA-512, unzips it with its file modes into
    the workload's folder, refuses a wrong hash, a link or a path outside, and substitutes {dir} in the api's arguments."""
    import hashlib
    import tarfile
    import zipfile
    from metal_gpu_trace import config, paths, recording, workloads
    project = tmp_path / "src" / "godot" / "project"
    project.mkdir(parents=True)
    (project / "project.godot").write_text("x")
    base = tmp_path / "base.tar.gz"
    with tarfile.open(base, "w:gz") as tar:
        tar.add(tmp_path / "src" / "godot", arcname="godot")

    def make_zip(name, members):
        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as zf:
            for member, mode, link in members:
                info = zipfile.ZipInfo(member)
                info.external_attr = ((0o120000 if link else 0o100000) | mode) << 16
                zf.writestr(info, "bin")
        return path
    good = make_zip("good.zip", [("Godot.app/Contents/MacOS/Godot", 0o755, False)])
    sha512 = lambda p: hashlib.sha512(p.read_bytes()).hexdigest()
    entry = {"title": "t", "about": "a", "license": "l", "url": "https://example.invalid/base.tar.gz",
             "sha256": hashlib.sha256(base.read_bytes()).hexdigest(), "bytes": base.stat().st_size, "dir": "godot",
             "downloads": [{"url": "https://example.invalid/g.zip", "sha512": sha512(good), "bytes": good.stat().st_size, "into": "bin"}],
             "apis": {"mtl": {"program": "bin/Godot.app/Contents/MacOS/Godot", "args": "--path {dir}/project", "wine": False}}}
    saved = config.WORKLOADS, config.CACHE, workloads.download
    served = {"https://example.invalid/base.tar.gz": base, "https://example.invalid/g.zip": good}
    config.CACHE, workloads.download = tmp_path / "cache", lambda url, path, max_bytes: shutil.copy(served[url], path)
    try:
        for archive, words in ((make_zip("link.zip", [("a", 0o777, True)]), "may not be extracted"),
                               (make_zip("up.zip", [("../escape", 0o644, False)]), "may not be extracted"),
                               (good, "does not match the SHA-512")):
            served["https://example.invalid/g.zip"] = archive
            config.WORKLOADS = {"demo": {**entry, "downloads": [{**entry["downloads"][0], "sha512": sha512(good) if words.startswith("may") else "0" * 128}]}}
            if words.startswith("may"):
                config.WORKLOADS["demo"]["downloads"][0]["sha512"] = sha512(archive)
            try:
                workloads.tool_workload_fetch("demo")
                raise AssertionError(f"{archive.name} must be refused")
            except paths.ToolError as error:
                assert words in str(error), error
            assert not any(p.name.startswith("demo-") for p in config.CACHE.iterdir()), list(config.CACHE.iterdir())
        assert not (tmp_path / "escape").exists()
        served["https://example.invalid/g.zip"] = good
        config.WORKLOADS = {"demo": entry}
        assert workloads.tool_workload_fetch("demo")["bytes"] == entry["bytes"] + good.stat().st_size
        assert workloads.tool_workload_list()["workloads"][0]["bytes"] == entry["bytes"] + good.stat().st_size
        program, wine, args, env = workloads.workload_command("demo", "mtl", None, None, "")
        assert program.is_file() and os.access(program, os.X_OK), "the zip's file mode must survive"
        assert recording.split_args(args) == ["--path", f"{program.parents[4]}/project"], (args, program)
        config.CACHE = tmp_path / "a cache with spaces"
        assert workloads.tool_workload_fetch("demo")["downloaded"]
        spaced = recording.split_args(workloads.workload_command("demo", "mtl", None, None, "")[2])
        assert len(spaced) == 2 and "a cache with spaces" in spaced[1], spaced
    finally:
        config.WORKLOADS, config.CACHE, workloads.download = saved

def test_example_traits(tmp_path):
    """Every shipped example has a class and the native encoder count measured for it, and workload_list shows them."""
    from metal_gpu_trace import workloads
    listed = {w["name"]: w for w in workloads.tool_workload_list()["workloads"]}["bgfx-examples"]
    assert set(listed["example_traits"]) == set(listed["examples"]), listed
    for name, traits in listed["example_traits"].items():
        assert traits["class"] in {"cpu_submit", "textured", "postprocess", "gpu_bandwidth", "compute", "gpu_alu",
                                   "streaming", "indirect", "ui_text", "shadows", "overdraw", "readback", "upscale",
                                   "format_coverage", "geometry", "multi_surface", "occlusion", "offscreen"}, name
        assert traits["native_encoders_per_frame"] > 0 and traits["d3d12_encoders_per_frame"] > 0, name

@slow
@macos_only
def test_overrun(tmp_path):
    """A recording that overruns its deadline is stopped, leaves no files and no lock behind and names the likely
    cause (a hidden window: the program renders unpaced and Instruments takes minutes to close the data), and the deadline
    covers a 30 s Wine D3D12 recording (more than 407 s in all on an M1 Pro) and reading back a 60 s one."""
    from metal_gpu_trace import config, paths, recording
    assert recording.deadline(30) > 407 and recording.deadline(60) > 87 * 6
    stubs, out = tmp_path / "stubs", tmp_path / "overrun"
    stubs.mkdir()
    out.mkdir()
    # an xctrace that starts its .trace and never finishes
    xcrun = stubs / "xcrun"
    xcrun.write_text("#!/bin/zsh\n[[ $1 == --find ]] && { echo $0; exit 0 }\n"
                     "while [[ $1 != --output ]]; do shift; done\nmkdir -p $2\n" + HANG)
    xcrun.chmod(0o755)
    program = unique_program(tmp_path, "hang")
    (out / ".tmp").mkdir()
    (out / ".tmp" / "orphan.xml").write_text("<x/>")  # what a killed perf_report.export leaves
    saved = config.OUT, recording.deadline, os.environ["PATH"]
    config.OUT, recording.deadline = out, lambda seconds: 3
    os.environ["PATH"] = f"{stubs}:{saved[2]}"
    try:
        recording.tool_perf_record("hang", str(program), seconds=1, wine="native")
        raise AssertionError("an overrunning recording must fail")
    except paths.ToolError as error:
        message = str(error)
        assert "stopped after" in message and "window" in message and "fewer seconds" in message, error
        assert "cancelled" not in message and "still lost" in message, error  # an overrun is not a cancel
        assert "the limit was 3 s" in message and "per recorded second" not in message, error
    finally:
        config.OUT, recording.deadline, os.environ["PATH"] = saved
    assert not list((out / ".tmp").glob("*.xml")) and [p.name for p in out.iterdir()] == [".tmp"], list(out.iterdir())

@slow
@macos_only
def test_overrun_removes_lock_with_pid(tmp_path):
    """The server's one lock for every recordings folder (config.LOCK, given to perf_record.sh as PERF_LOCK, its folder
    created) is taken during a recording, and removed with its pid file when the recording overruns."""
    from metal_gpu_trace import config, paths, recording
    stubs, out, program = hang_stubs(tmp_path)
    (stubs / "xcrun").write_text("#!/bin/zsh\n[[ $1 == --find ]] && { echo $0; exit 0 }\n"
                                 "test -s $PERF_LOCK/pid || exit 9\n"
                                 "while [[ $1 != --output ]]; do shift; done\nmkdir -p $2\n" + HANG)
    saved = config.OUT, recording.deadline, os.environ["PATH"], config.LOCK
    config.OUT, recording.deadline, config.LOCK = out, lambda seconds: 3, tmp_path / "cache" / "recording.lock"
    os.environ["PATH"] = f"{stubs}:{saved[2]}"
    try:
        recording.tool_perf_record("hang", str(program), seconds=1, wine="native")
        raise AssertionError("an overrunning recording must fail")
    except paths.ToolError as error:
        assert "stopped" in str(error), error
    finally:
        config.OUT, recording.deadline, os.environ["PATH"], config.LOCK = saved
    assert not list(out.iterdir()), list(out.iterdir())
    assert (tmp_path / "cache").is_dir() and not (tmp_path / "cache" / "recording.lock").exists()

@macos_only
def test_stale_lock_macos(tmp_path):
    """A .recording lock whose pid is dead is taken over by the next recording; one whose pid is alive still refuses."""
    stubs, out = tmp_path / "stubs", tmp_path / "runs"
    stubs.mkdir()
    out.mkdir()
    (stubs / "xcrun").write_text(f"#!/bin/zsh\ntouch {tmp_path}/xctrace-ran\n"
                                 "while [[ $1 != --output ]]; do shift; done\nmkdir -p $2\n")
    (stubs / "pkill").write_text("#!/bin/zsh\nexit 1\n")
    program = unique_program(tmp_path, "stale")
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_MIN_FREE_GB="0",
               PATH=f"{stubs}:{os.environ['PATH']}")

    def record():
        return subprocess.run(["zsh", str(PKG / "perf_record.sh"), "stale", "1", "native", "-", str(tmp_path), str(program)],
                              env=env, capture_output=True, text=True, timeout=60)
    dead = subprocess.Popen(["true"])
    dead.wait()
    lock = out / ".recording"
    lock.mkdir()
    (lock / "pid").write_text(f"{dead.pid}\n")
    proc = record()
    assert (tmp_path / "xctrace-ran").exists() and "another recording" not in proc.stderr, proc
    assert not lock.exists(), "the recording that took the lock frees it"
    lock.mkdir()
    (lock / "pid").write_text(f"{os.getpid()}\n")  # alive: this test's own process
    proc = record()
    assert proc.returncode == 3 and "another recording is running" in proc.stderr, proc
    assert (lock / "pid").read_text().strip() == str(os.getpid()), "a live owner's lock is left alone"
    (lock / "pid").write_text(f"{dead.pid}\n")
    (out / ".recording.takeover").mkdir()  # another recording is taking the dead lock over right now
    proc = record()
    assert proc.returncode == 3 and "another recording is running" in proc.stderr, proc
    assert (lock / "pid").read_text().strip() == str(dead.pid), "only one recording takes a dead lock over"
    assert ".recording.takeover" in proc.stderr, "a takeover lock left by a killed recording is named, to remove"

def failing_ps(tmp_path, pattern, times):
    """Returns the environment and the xctrace mark of a recording of a stub whose ps fails the first `times` calls whose
    arguments match the sh `pattern`."""
    stubs, out = tmp_path / "stubs", tmp_path / "runs"
    for folder in (stubs, out):
        folder.mkdir(parents=True)
    ran = tmp_path / "xctrace-ran"
    (stubs / "xcrun").write_text(f"#!/bin/zsh\ntouch {ran}\nwhile [[ $1 != --output ]]; do shift; done\nmkdir -p $2\n")
    (stubs / "ps").write_text(f'#!/bin/sh\ncase "$*" in {pattern}) echo >> {tmp_path}/calls\n'
                              f'[ $(wc -l < {tmp_path}/calls) -le {times} ] && exit 1 ;; esac\nexec /bin/ps "$@"\n')
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    return dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_MIN_FREE_GB="0",
                PATH=f"{stubs}:{os.environ['PATH']}"), ran


def record_stub(env, tmp_path, *target):
    return subprocess.run(["zsh", str(PKG / "perf_record.sh"), "ps", "1", *target], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)


@slow
@macos_only
def test_a_failed_ps_does_not_take_a_live_lock(tmp_path):
    """A ps that fails says nothing about the lock's owner: the second recording took the lock of the first. One failure
    does not keep a dead owner's lock either, and a number no process can have is a dead owner."""
    with subprocess.Popen(["true"]) as gone:
        pass
    for name, owner, times, taken in (("alive", os.getpid(), 99, False), ("alive once", os.getpid(), 1, False),
                                      ("alive twice", os.getpid(), 2, False), ("dead", gone.pid, 1, True),
                                      ("dead unknown", gone.pid, 99, False), ("no such number", 123456789, 0, True)):
        folder = tmp_path / name.replace(" ", "-")
        env, ran = failing_ps(folder, "*-p*", times)
        lock = folder / "runs" / ".recording"
        lock.mkdir()
        (lock / "pid").write_text(f"{owner}\n")
        done = record_stub(env, folder, "native", "-", str(folder), str(unique_program(folder, "lock")))
        assert ran.exists() == taken, (name, done)
        if not taken:
            assert done.returncode == 3 and "another recording is running" in done.stderr, (name, done)
            assert (lock / "pid").read_text().strip() == str(owner), name
            assert not (folder / "runs" / ".recording.takeover").exists(), name


@slow
@macos_only
def test_a_failed_ps_at_the_start_is_tried_again_or_named(tmp_path):
    """The script's own process group and the program to attach to come from ps: one failure ended the recording with no
    message. It is tried again, and one that keeps failing is named, not told as a program that is not running."""
    seconds = f"60.{os.getpid()}"  # the name to attach to: no other process holds it
    with subprocess.Popen(["sleep", seconds]) as program:
        try:
            for name, pattern, target in (("group", "*pgid=*-p*", None), ("attach", "*-axo*pid=,command=*", seconds)):
                for times, recorded in ((1, True), (99, False)):
                    folder = tmp_path / f"{name}{times}"
                    env, ran = failing_ps(folder, pattern, times)
                    done = record_stub(env, folder, *(["attach", "-", "-", target] if target else
                                                      ["native", "-", str(folder), str(unique_program(folder, "own"))]))
                    assert ran.exists() == recorded, (name, times, done)
                    assert recorded or done.returncode == 1 and "ps failed" in done.stderr, (name, times, done)
                    assert not (folder / "runs" / ".recording").exists(), "the lock is freed"
        finally:
            program.kill()


def test_dir_in_args_quotes_the_folder_and_the_path_after_it_as_one_argument():
    """On Windows "C:\\a b"/project split in two (the folder and /project): the quotes must cover the whole path."""
    from metal_gpu_trace import recording, workloads
    saved = sys.platform
    try:
        sys.platform = "win32"
        text = workloads.dir_in_args("--path {dir}/project --x 1", "C:\\Users\\a b\\godot")
        assert text == '--path "C:\\Users\\a b\\godot/project" --x 1', text
        assert recording.split_args(text) == ["--path", "C:\\Users\\a b\\godot/project", "--x", "1"]
        sys.platform = "linux"
        text = workloads.dir_in_args("--path {dir}/project --x 1", "/tmp/a b/godot")
        assert recording.split_args(text) == ["--path", "/tmp/a b/godot/project", "--x", "1"], text
        assert workloads.dir_in_args("{dir}", "/tmp/g") == "/tmp/g" and workloads.dir_in_args("--no-dir", "/x") == "--no-dir"
        two = workloads.dir_in_args("--a {dir}/x,{dir}/y", "/tmp/a b")  # each {dir} and its path, none left over
        assert "{dir}" not in two and recording.split_args(two) == ["--a", "/tmp/a b/x,/tmp/a b/y"], two
    finally:
        sys.platform = saved


def test_a_windows_recording_reaches_the_windows_engine_whatever_was_imported_first(tmp_path):
    """recording imported its Windows engine only when it was first imported on Windows; a module first imported under
    another platform (as a test run does) then failed with a NameError on the first Windows recording."""
    from metal_gpu_trace import config, paths, perf_record_windows, recording
    saved = sys.platform, config.OUT, perf_record_windows.record_windows
    asked = []

    def engine(*args, **kwargs):
        asked.append(args[0])
        raise RuntimeError("engine reached")
    try:
        sys.platform, config.OUT, perf_record_windows.record_windows = "win32", tmp_path, engine
        recording.__dict__.pop("perf_record_windows", None)  # as if the module had been imported on another platform
        try:
            recording.record_run("w", 1, "native", "-", str(tmp_path), ["prog"])
            raise AssertionError("the engine's error must reach the caller")
        except paths.ToolError as error:
            assert "engine reached" in str(error), error
    finally:
        sys.platform, config.OUT, perf_record_windows.record_windows = saved
    assert asked == ["w"]


def stubborn_pair(tmp_path):
    """Returns (program, bystander): a built program that ignores SIGTERM, under a name only this test uses (8 random
    hex digits keep it within the 15 characters a process name keeps), and another process of that name already
    running, which no stop may touch."""
    from support import pids_named, stubborn_program, wait_until
    program = stubborn_program(tmp_path / f"ig-{secrets.token_hex(4)}")
    bystander = subprocess.Popen([str(program)], start_new_session=True)
    wait_until(lambda: pids_named(program.name) == [bystander.pid])
    return program, bystander


def stop_all(program, *procs):
    """Kills every process left of `program` (the test's own name) and reaps `procs`."""
    subprocess.run(["pkill", "-KILL", "-x", program.name], capture_output=True)
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


@slow
def test_kill_program_and_watchdog(tmp_path):
    """kill_program ends a process group that ignores SIGTERM, and is harmless on one that is gone; perf_record.sh
    stops its recording, frees its lock and stops the program it launched (with its child), and no other process of
    that name, when the server named in PERF_PARENT_PID dies. The test's own cleanup leaves another recording alone: it
    used to end every perf_record.sh of the clone, such as one of a test group running beside it."""
    import time
    from metal_gpu_trace import program_group
    from support import pids_named, wait_until
    stubs, out, _ = hang_stubs(tmp_path)
    program, bystander = stubborn_pair(tmp_path)
    target = subprocess.Popen([str(program)], start_new_session=True)  # leads its own group, as xctrace's launch
    wait_until(lambda: len(pids_named(program.name)) == 2)
    program_group.kill_program(target.pid, program.name)
    assert target.wait(timeout=15) is not None, "kill_program must escalate to SIGKILL"
    program_group.kill_program(target.pid, program.name)  # gone: a repeated stop raises nothing
    assert bystander.poll() is None, "kill_program must stop its group only"
    # the recording's parent dies: the script must exit, free its lock and stop the program it launched
    parent = subprocess.Popen(["sleep", "60"])
    # PERF_MIN_FREE_GB=0: the disk check needs 26 GB for 30 s, and a CI runner's free space varies
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_PARENT_PID=str(parent.pid),
               PERF_MIN_FREE_GB="0",
               PATH=f"{stubs}:{os.environ['PATH']}")
    logfile = tmp_path / "script.log"  # a file, not a pipe: the stub's orphaned sleep would hold a pipe open
    other = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(120)", str(PKG / "perf_record.sh")])
    script = subprocess.Popen(["zsh", str(PKG / "perf_record.sh"), "orphan", "30", "native", "-", str(tmp_path),
                               str(program), "fork"], env=env, stdout=open(logfile, "w"), stderr=subprocess.STDOUT,
                              start_new_session=True)
    try:
        deadline = time.time() + 40
        while not (out / ".recording" / "program").is_file() and time.time() < deadline:
            time.sleep(0.2)
        assert (out / ".recording" / "program").is_file(), (
            f"the launched program was never found; the script's exit code is {script.poll()} "
            f"and its output {logfile.read_text()[-600:]!r}")
        wait_until(lambda: len(pids_named(program.name)) == 3)  # the bystander, the program and its child
        parent.kill()
        parent.wait()
        script.wait(timeout=30)
        wait_until(lambda: pids_named(program.name) == [bystander.pid], timeout=15)
    finally:
        try:
            os.killpg(script.pid, signal.SIGKILL)  # it leads its own group, which its samplers share
        except (ProcessLookupError, PermissionError):  # ended already (macOS answers EPERM for a zombie)
            pass
        stop_all(program, script, bystander)
        spared = other.poll() is None
        other.kill()
        other.wait()
    assert spared, "the cleanup must end this test's recording only"
    assert not list(out.iterdir()), f"the lock and the partial files must go: {list(out.iterdir())} {logfile.read_text()[-400:]!r}"


def test_launched_group_reads_only_a_valid_group_of_its_own_lock(tmp_path):
    """launched_group returns the group perf_record.sh kept in its lock only when the lock is that script's and the
    group is a number above 1 in ASCII digits (int() also takes other scripts' digits)."""
    from metal_gpu_trace import config, recording
    saved, config.LOCK = config.LOCK, tmp_path / "recording.lock"
    try:
        assert recording.launched_group(42) is None, "no lock"
        config.LOCK.mkdir()
        (config.LOCK / "pid").write_text("42\n")
        assert recording.launched_group(42) is None, "no program yet"
        for text, expected in (("", None), ("abc", None), ("0", None), ("1", None), ("-7", None), ("٣٤", None),
                               ("12 13", None), ("4242\n", 4242)):
            (config.LOCK / "program").write_text(text)
            assert recording.launched_group(42) == expected, (text, recording.launched_group(42))
        assert recording.launched_group(43) is None, "another recording's lock"
    finally:
        config.LOCK = saved


def test_kill_program_checks_the_group_before_signalling(tmp_path):
    """kill_program signals nothing for group 0 (the caller's own group), 1 or below, nor a group whose leader now
    runs another program (its number was reused); a group whose leader is gone while its members live on is still
    the program's (a pid is not reused while a group holds its number) and is stopped."""
    import time
    from metal_gpu_trace import program_group
    from support import pids_named, wait_until
    sent, real = [], os.killpg
    os.killpg = lambda group, sig: sent.append((group, sig))
    try:
        for group in (0, 1, -5):
            program_group.kill_program(group, "anything")
    finally:
        os.killpg = real
    assert sent == [], sent
    program, bystander = stubborn_pair(tmp_path)
    other = subprocess.Popen(["sleep", "30"], start_new_session=True)  # a group led by another program
    orphaned = subprocess.Popen(["sh", "-c", f"{program} & exit 0"], start_new_session=True)  # its leader exits
    try:
        orphaned.wait()
        wait_until(lambda: len(pids_named(program.name)) == 2)
        started = time.monotonic()
        program_group.kill_program(other.pid, program.name)
        assert other.poll() is None and time.monotonic() - started < 2, "another program's group must not be signalled"
        program_group.kill_program(orphaned.pid, program.name)
        wait_until(lambda: pids_named(program.name) == [bystander.pid])
        assert bystander.poll() is None
    finally:
        stop_all(program, bystander, other)


@slow
@macos_only
def test_kill_program_signals_nothing_when_ps_does_not_answer(tmp_path):
    """A ps that fails does not say whose the group is: another program that got the number was stopped. One failure is
    tried again, so the program is still stopped, also when only its children are left, with a leader that ended (gone, or
    <defunct> until its parent reaps it)."""
    from metal_gpu_trace import program_group
    from support import pids_named, wait_until
    program, bystander = stubborn_pair(tmp_path)
    other = subprocess.Popen(["sleep", "30"], start_new_session=True)  # a group led by another program
    led = subprocess.Popen([str(program)], start_new_session=True)
    orphaned = subprocess.Popen(["sh", "-c", f"{program} & exit 0"], start_new_session=True)  # its leader exits
    defunct = subprocess.Popen(["sh", "-c", f"{program} & exit 0"], start_new_session=True)  # not reaped until the end
    saved = os.environ["PATH"]
    try:
        orphaned.wait()
        wait_until(lambda: len(pids_named(program.name)) == 4)
        for name, group, times in (("never", other.pid, 99), ("once", other.pid, 1), ("never-own", led.pid, 99)):
            os.environ["PATH"] = failing_ps(tmp_path / name, "*comm=*-p*", times)[0]["PATH"]
            said = program_group.kill_program(group, program.name)
            assert ("may still be running" in said) == (times == 99), (name, said)
            time.sleep(0.3)
            assert other.poll() is None, (name, "another program's group must not be signalled")
        assert led.poll() is None, "it cannot be told from another program's"
        for name, group in (("once-led", led.pid), ("once-orphaned", orphaned.pid), ("once-defunct", defunct.pid)):
            os.environ["PATH"] = failing_ps(tmp_path / name, "*comm=*-p*", 1)[0]["PATH"]
            assert program_group.kill_program(group, program.name) == "", name
            time.sleep(0.5)
            listed = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,stat=,comm="], capture_output=True, text=True).stdout
            left = [line.split() for line in listed.splitlines() if line.split()[2] == str(group)]
            assert all(row[3].startswith("Z") for row in left), (name, left)
        led.wait(timeout=10)
        os.environ["PATH"] = failing_ps(tmp_path / "never-gone", "*comm=*-p*", 99)[0]["PATH"]
        assert program_group.kill_program(led.pid, program.name) == "", "a program that ended is not told as running"
        try:
            wait_until(lambda: pids_named(program.name) == [bystander.pid])
        except AssertionError as error:
            raise AssertionError([line for line in listed.splitlines() if program.name in line or " Z" in line]) from error
    finally:
        os.environ["PATH"] = saved
        stop_all(program, bystander, other, led, defunct)


@slow
@macos_only
def test_the_stop_ends_what_it_began(tmp_path):
    """A SIGTERM or a Ctrl-C to the step that stops the program does not cut it short, which left a program that ignores
    SIGTERM running; a group the script made itself is stopped whatever its leader's name, also when ps fails."""
    from support import stubborn_program
    program = stubborn_program(tmp_path / f"cu-{secrets.token_hex(4)}")
    target = subprocess.Popen([str(program)], start_new_session=True)
    try:
        time.sleep(0.3)  # until it ignores SIGTERM
        stop = subprocess.Popen([sys.executable, "-I", str(PKG / "program_group.py"), str(target.pid)],
                                env=dict(os.environ, PATH=failing_ps(tmp_path / "ps", "*", 99)[0]["PATH"]))
        for asked in (signal.SIGTERM, signal.SIGINT):
            time.sleep(0.7)
            stop.send_signal(asked)
        assert stop.wait(timeout=15) == 0 and target.wait(timeout=5) == -signal.SIGKILL
    finally:
        stop_all(program, target)


@slow
@macos_only
def test_a_program_that_may_still_run_is_told_to_the_client(tmp_path):
    """When ps fails as a recording is cancelled, the tool's answer says the program may still be running; when it fails as
    one ends well, the summary does (program_left_running). No other recording carries the note."""
    import threading
    from metal_gpu_trace import call_context, config, paths, recording
    stubs, out, _ = hang_stubs(tmp_path)
    program, bystander = stubborn_pair(tmp_path)
    (stubs / "ps").symlink_to(failing_ps(tmp_path / "ps", '*"comm= -p"*', 99)[0]["PATH"].split(":")[0] + "/ps")
    cancel = threading.Event()
    saved = config.OUT, config.PROGRESS_TICKS, os.environ["PATH"], config.PACKAGE_DIR
    config.OUT, config.PROGRESS_TICKS = out, 1
    os.environ["PATH"] = f"{stubs}:{saved[2]}"
    note = f"ps failed three times, so {program.name} may still be running"
    call_context.RUN.cancel = cancel
    call_context.RUN.progress = lambda *_: cancel.set() if (config.LOCK / "program").is_file() else None
    try:
        recording.tool_perf_record("cancel", str(program), seconds=20, wine="native")
        raise AssertionError("a cancelled recording must fail")
    except paths.ToolError as error:
        assert str(error).endswith(f"nothing was saved; {note}"), error
    finally:
        config.OUT, config.PROGRESS_TICKS, os.environ["PATH"] = saved[:3]
        call_context.RUN.cancel = call_context.RUN.progress = None
        stop_all(program, bystander)
    config.PACKAGE_DIR, config.OUT = tmp_path / "package", out
    config.PACKAGE_DIR.mkdir()
    os.environ["PATH"] = f"{stubs}:{saved[2]}"  # its xctrace: preflight looks for one
    try:
        failed = f"{program.name} may still be running: the step that stops it failed"
        for label, said, expected in (("unsure", note, note), ("failed", failed, failed), ("sure", "xctrace said something", None)):
            (config.PACKAGE_DIR / "perf_record.sh").write_text(
                f"echo '{said}' >&2\necho '{{\"gpu\": {{\"intervals\": 1}}}}' > $PERF_OUT/$1_20260101-000000.json\n")
            assert recording.tool_perf_record(label, str(program), seconds=1, wine="native").get(
                "program_left_running") == expected, label
    finally:
        config.OUT, os.environ["PATH"], config.PACKAGE_DIR = saved[0], *saved[2:]


@slow
@macos_only
def test_the_watchdog_stops_the_program_of_a_script_that_was_killed(tmp_path):
    """The script is killed (no trap runs) and then its server dies: the watchdog left behind still stops the program."""
    from support import pids_named, wait_until
    stubs, out, _ = hang_stubs(tmp_path)
    program, bystander = stubborn_pair(tmp_path)
    parent = subprocess.Popen(["sleep", "60"])
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_PARENT_PID=str(parent.pid),
               PERF_MIN_FREE_GB="0", PATH=f"{stubs}:{os.environ['PATH']}")
    script = subprocess.Popen(["zsh", str(PKG / "perf_record.sh"), "killed", "30", "native", "-", str(tmp_path),
                               str(program)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              start_new_session=True)
    try:
        wait_until((out / ".recording" / "program").is_file, timeout=20)
        script.kill()
        script.wait()
        parent.kill()
        parent.wait()
        wait_until(lambda: pids_named(program.name) == [bystander.pid], timeout=15)
    finally:
        try:
            os.killpg(script.pid, signal.SIGKILL)  # what the script left behind: its samplers and the stub's sleep
        except (ProcessLookupError, PermissionError):
            pass
        stop_all(program, script, parent, bystander)


@slow
def test_recording_end_spares_a_group_whose_leader_runs_another_program(tmp_path):
    """perf_record.sh does not signal the kept group when its leader no longer runs the launched program, as when
    that number now belongs to another process, nor when ps fails and cannot say who leads it."""
    from support import wait_until
    for name, times in (("answers", 0), ("fails", 99)):
        folder = tmp_path / name
        folder.mkdir()
        stubs, out, _ = hang_stubs(folder)
        xcrun = stubs / "xcrun"
        xcrun.write_text(xcrun.read_text().replace("sleep 60", "sleep 4"))
        failing = failing_ps(folder / "ps", '*"comm= -p"*', times)[0]["PATH"].split(":")[0]
        (stubs / "ps").symlink_to(f"{failing}/ps")
        # found under its own name, then it becomes /bin/sleep: the group's leader runs another program
        program = folder / f"ex-{secrets.token_hex(4)}"
        source = folder / "ex.c"
        source.write_text("#include <unistd.h>\nint main(void) {\n  sleep(2);\n"
                          "  execl(\"/bin/sleep\", \"sleep\", \"30\", (char *)0);\n  return 1;\n}\n")
        subprocess.run(["cc", "-o", str(program), str(source)], check=True)
        env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_MIN_FREE_GB="0",
                   PATH=f"{stubs}:{os.environ['PATH']}")
        log = folder / "script.log"  # a file, not a pipe: a sleep left behind would hold a pipe open
        with log.open("w") as stderr:
            script = subprocess.Popen(["zsh", str(PKG / "perf_record.sh"), "spare", "1", "native", "-", str(folder),
                                       str(program)], env=env, stdout=subprocess.DEVNULL, stderr=stderr)
        group = None
        try:
            wait_until((out / ".recording" / "program").is_file, timeout=20)
            group = int((out / ".recording" / "program").read_text())
            script.wait(timeout=60)
            leader = subprocess.run(["ps", "-o", "comm=", "-p", str(group)], capture_output=True, text=True).stdout
            assert leader.strip().endswith("sleep"), f"{name}: the group's leader must be left running: {leader!r}"
            assert ("may still be running" in log.read_text()) == bool(times), (name, log.read_text())
        finally:
            if script.poll() is None:
                script.kill()
            if group:
                subprocess.run(["kill", "-KILL", f"-{group}"], capture_output=True)


@slow
def test_cancel_stops_only_the_launched_program(tmp_path):
    """A cancelled native recording stops the program it launched and that program's child, even though they ignore
    SIGTERM, and leaves alone another process with the same name (pkill -x killed it too)."""
    import threading
    from metal_gpu_trace import call_context, config, paths, recording
    from support import pids_named
    stubs, out, _ = hang_stubs(tmp_path)
    program, bystander = stubborn_pair(tmp_path)
    cancel = threading.Event()
    saved = config.OUT, config.PROGRESS_TICKS, os.environ["PATH"]
    config.OUT, config.PROGRESS_TICKS = out, 1
    os.environ["PATH"] = f"{stubs}:{saved[2]}"
    ticks = []

    def tick(*_):
        """Cancels once the launched program and its child run beside the bystander and the script has found them
        (or 10 s on, should it never find them)."""
        ticks.append(1)
        if len(pids_named(program.name)) == 3 and ((config.LOCK / "program").is_file() or len(ticks) > 10):
            cancel.set()
    call_context.RUN.cancel, call_context.RUN.progress = cancel, tick
    try:
        recording.tool_perf_record("cancel", str(program), seconds=20, wine="native", args="fork")
        raise AssertionError("a cancelled recording must fail")
    except paths.ToolError as error:
        assert "cancelled" in str(error), error
        assert bystander.poll() is None, "another process with the program's name must keep running"
        assert pids_named(program.name) == [bystander.pid], "the launched program and its child must be stopped"
    finally:
        config.OUT, config.PROGRESS_TICKS, os.environ["PATH"] = saved
        call_context.RUN.cancel = call_context.RUN.progress = None
        stop_all(program, bystander)
    assert not list(out.iterdir()), list(out.iterdir())


@slow
@macos_only
def test_a_program_that_saves_as_it_ends_has_the_time_to(tmp_path):
    """The script asks the program to end and gives it as long as a cancelled recording does, with Instruments and in a
    quick recording: one that takes 1.5 s to save was killed after 1 s, its save lost."""
    from metal_gpu_trace import quick_report
    stubs, out, _ = hang_stubs(tmp_path)
    program, saved, ready = tmp_path / f"sv-{secrets.token_hex(4)}", tmp_path / "saved", tmp_path / "ready"
    xcrun = stubs / "xcrun"  # an xctrace that ends, with an empty trace, once its program runs and the script knows its
    # group: a fixed wait could ask a program that a slow Mac was still starting, which ends at once and saves nothing
    xcrun.write_text(xcrun.read_text().replace(
        "sleep 60", f"for _ in {{1..300}}; do [[ -e {ready} && -e $PERF_LOCK/program ]] && break; sleep 0.1; done"))
    source = tmp_path / "save.c"
    source.write_text("#include <fcntl.h>\n#include <signal.h>\n#include <unistd.h>\nstatic volatile sig_atomic_t asked;\n"
                      "static void ask(int s) { (void)s; asked = 1; }\nint main(int argc, char **argv) {\n  (void)argc;\n"
                      "  signal(SIGTERM, ask);\n  close(open(argv[2], O_CREAT | O_WRONLY, 0600));\n  for (int i = 0; i < 600 && !asked; i++) usleep(100000);\n"
                      "  usleep(1500000);\n  close(open(argv[1], O_CREAT | O_WRONLY, 0600));\n"
                      "  return 0;\n}\n")
    subprocess.run(["cc", "-o", str(program), str(source)], check=True)
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_MIN_FREE_GB="0",
               PATH=f"{stubs}:{os.environ['PATH']}")
    try:
        for quick in ("0", "1") if pathlib.Path(quick_report.TOOL).exists() else ("0",):
            saved.unlink(missing_ok=True)
            ready.unlink(missing_ok=True)
            # a quick recording starts the program itself and ends at its time limit: 4 s leave a slow Mac time to start it
            done = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "save", "4", "native", "-", str(tmp_path), str(program),
                                   str(saved), str(ready)], env=dict(env, PERF_QUICK=quick), capture_output=True, text=True, timeout=60)
            assert ready.exists(), f"the program never started (PERF_QUICK={quick}): {done}"
            assert saved.exists(), f"the program was killed while it saved (PERF_QUICK={quick}): {done}"
    finally:
        stop_all(program)


@slow
def test_recording_end_stops_only_the_launched_program(tmp_path):
    """When xctrace returns, perf_record.sh stops what is left of the program it launched (its child here) and
    nothing else of that name."""
    from support import pids_named
    stubs, out, _ = hang_stubs(tmp_path)
    xcrun = stubs / "xcrun"  # an xctrace that ends after 3 s, its program still running, with an empty trace
    xcrun.write_text(xcrun.read_text().replace("sleep 60", "sleep 3"))
    program, bystander = stubborn_pair(tmp_path)
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_MIN_FREE_GB="0",
               PATH=f"{stubs}:{os.environ['PATH']}")
    try:
        proc = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "end", "1", "native", "-", str(tmp_path),
                               str(program), "fork"], env=env, capture_output=True, text=True, timeout=60)
        assert proc.returncode, proc  # the empty trace has nothing to read back
        assert bystander.poll() is None, "another process with the program's name must keep running"
        assert pids_named(program.name) == [bystander.pid], "the launched program and its child must be stopped"
    finally:
        stop_all(program, bystander)


def test_cancelled_attach_leaves_the_program_running(tmp_path):
    """Cancelling perf_attach stops the recording only: the program it attached to keeps running."""
    import threading
    from metal_gpu_trace import call_context, config, paths, quick_report, recording
    stubs, out, _ = hang_stubs(tmp_path)
    program, running = stubborn_pair(tmp_path)
    saved = config.OUT, config.PROGRESS_TICKS, os.environ["PATH"]
    config.OUT, config.PROGRESS_TICKS = out, 1
    os.environ["PATH"] = f"{stubs}:{saved[2]}"
    try:
        for tier in ("standard", "quick") if pathlib.Path(quick_report.TOOL).exists() else ("standard",):
            cancel = threading.Event()
            call_context.RUN.cancel = cancel
            call_context.RUN.progress = lambda done, *a, cancel=cancel: done > 0 and cancel.set()
            try:
                recording.tool_perf_attach("attach", running.pid, seconds=20, tier=tier)
                raise AssertionError("a cancelled recording must fail")
            except paths.ToolError as error:
                assert "cancelled" in str(error), error
                assert running.poll() is None, "the attached program must keep running"
    finally:
        config.OUT, config.PROGRESS_TICKS, os.environ["PATH"] = saved
        call_context.RUN.cancel = call_context.RUN.progress = None
        stop_all(program, running)

@darwin_only
def test_a_recording_that_cannot_be_read_is_kept(tmp_path):
    """When the recording is made and reading it fails, perf_record.sh keeps the .trace and what reading it again
    needs, names how to do it in its last line, and deletes the half-written results. `metal-gpu-trace reread` that
    fails leaves the recording there."""
    stubs, out = tmp_path / "stubs", tmp_path / "runs"
    stubs.mkdir()
    out.mkdir()
    xcrun = stubs / "xcrun"  # records an empty .trace, then fails every export
    xcrun.write_text("#!/bin/zsh\n[[ $1 == --find ]] && { echo $0; exit 0 }\n"
                     "[[ $2 == export ]] && { echo 'Document Missing Template Error' >&2; exit 1 }\n"
                     "while [[ $1 != --output ]]; do shift; done\nmkdir -p $2\n")
    xcrun.chmod(0o755)
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_MIN_FREE_GB="0",
               METAL_TRACE_PYTHON=sys.executable, PATH=f"{stubs}:{os.environ['PATH']}")
    env.pop("KEEP_TRACE", None)
    failed = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "k", "2", "native", "-", str(tmp_path),
                             str(unique_program(tmp_path))], capture_output=True, text=True, env=env, timeout=60)
    assert failed.returncode == 1, failed
    trace, = out.glob("k_*.trace")
    run, last = trace.stem, failed.stderr.strip().splitlines()[-1]
    assert f"metal-gpu-trace reread {run}" in last and str(tmp_path) not in last, last
    assert "Document Missing Template Error" in failed.stderr, failed
    names = {p.name for p in out.iterdir()}
    assert f"{run}.reread" in names, names
    assert not {f"{run}{s}" for s in (".json", ".tables.sqlite", ".tables.sqlite.part", ".frames.csv.gz")} & names, names
    again = subprocess.run([sys.executable, "-I", str(PKG / "metal_trace_mcp.py"), "reread", run], capture_output=True,
                           text=True, env=dict(env, METAL_TRACE_OUT=str(out), METAL_TRACE_LOCK=str(out / ".recording")),
                           cwd=tmp_path, timeout=60)
    assert again.returncode == 2 and "Document Missing Template Error" in again.stderr, again
    assert trace.is_dir() and (out / f"{run}.reread").is_file(), list(out.iterdir())
    from metal_gpu_trace import config, run_delete
    saved = config.OUT, config.LOCK
    config.OUT, config.LOCK = out, out / ".recording"
    try:
        gone = run_delete.tool_perf_runs_delete([run], dry_run=False)
    finally:
        config.OUT, config.LOCK = saved
    assert gone["deleted"] == [run] and [p.name for p in out.iterdir()] in ([], [".tmp"]), (gone, list(out.iterdir()))


@darwin_only
def test_reread_writes_the_summary_of_a_kept_recording(tmp_path):
    """`reread` hands perf_report.py the options of the recording, and when it ends the .reread goes, and the .trace
    too unless KEEP_TRACE=1 was set when it was recorded."""
    from metal_gpu_trace import config, paths, reread
    saved = config.OUT, config.LOCK, config.PACKAGE_DIR
    (tmp_path / "perf_report.py").write_text(
        "import os, sys, pathlib\npathlib.Path(sys.argv[5], sys.argv[3] + '.json').write_text("
        "' '.join(sys.argv[6:]) + ' ' + os.environ['PERF_WINE_DIR'])\n")
    config.OUT, config.LOCK, config.PACKAGE_DIR = tmp_path, tmp_path / ".recording", tmp_path
    try:
        for run, keep in (("a", "0"), ("b", "1")):
            (tmp_path / f"{run}.trace").mkdir()
            (tmp_path / f"{run}.reread").write_text(f"native\0-\0{keep}\0\0\0--no-memory\0--pids=7\0")
            assert reread.reread(run) == {"run": run, "summary": f"{run}.json"}
            assert (tmp_path / f"{run}.json").read_text() == "--no-memory --pids=7 native"
            assert not (tmp_path / f"{run}.reread").exists() and (tmp_path / f"{run}.trace").exists() == (keep == "1")
        (tmp_path / "c.trace").mkdir()
        for text in ("", "native\0-\0", "native\0-\x000\0\0\0--out=/tmp\0", "native\0-\x000\0\0\0--pids=x\0",
                     "native\0-\x000\0\0\0--pids=\u0662\0"):
            (tmp_path / "c.reread").write_text(text)
            try:
                reread.reread("c")
                raise AssertionError(f"reread took {text!r}")
            except paths.ToolError as error:
                assert "not as a recording writes it" in str(error), error
        assert not (tmp_path / "c.json").exists() and (tmp_path / "c.trace").is_dir()
        # a summary already there is not this reading's to overwrite or delete
        (tmp_path / "c.reread").write_text("native\0-\x000\0\0\0")
        (tmp_path / "c.json").write_text("good")
        (tmp_path / "perf_report.py").write_text("raise SystemExit('unreadable')\n")
        try:
            reread.reread("c")
            raise AssertionError("reread took a run that has a summary")
        except paths.ToolError as error:
            assert "c.json" in str(error), error
        assert (tmp_path / "c.json").read_text() == "good" and (tmp_path / "c.trace").is_dir()
        for bad in ("a", "missing", "../a"):
            try:
                reread.reread(bad)
                raise AssertionError(f"reread took {bad}")
            except paths.ToolError:
                pass
    finally:
        config.OUT, config.LOCK, config.PACKAGE_DIR = saved


@slow
@macos_only
def test_overrun_while_reading_keeps_the_recording(tmp_path):
    """A recording that was made and overruns while it is read keeps its .trace, and the error says how to read it."""
    from metal_gpu_trace import config, paths, recording
    stubs, out, program = hang_stubs(tmp_path)
    (stubs / "xcrun").write_text("#!/bin/zsh\n[[ $1 == --find ]] && { echo $0; exit 0 }\n"
                                 "if [[ $2 == export ]]; then\n" + HANG + "fi\n"
                                 "while [[ $1 != --output ]]; do shift; done\nmkdir -p $2\n")
    saved = config.OUT, recording.deadline, os.environ["PATH"], config.LOCK
    config.OUT, recording.deadline, config.LOCK = out, lambda seconds: 8, tmp_path / "cache" / "recording.lock"
    os.environ["PATH"] = f"{stubs}:{saved[2]}"
    try:
        recording.tool_perf_record("slow.v2", str(program), seconds=1, wine="native")
        raise AssertionError("an overrunning read must fail")
    except paths.ToolError as error:
        message = str(error)
    finally:
        config.OUT, recording.deadline, os.environ["PATH"], config.LOCK = saved
    trace, = out.glob("slow.v2_*.trace")
    assert f"reread {trace.stem}" in message and str(tmp_path) not in message, message
    assert (out / f"{trace.stem}.reread").is_file() and not list(out.glob("slow.v2_*.json")), list(out.iterdir())


def test_script_failure_cleanup(tmp_path):
    """perf_record.sh frees its lock and deletes its partial files when a recording fails, and refuses a program that
    is not an executable file before it starts Instruments."""
    stubs, out = tmp_path / "stubs", tmp_path / "runs"
    stubs.mkdir()
    out.mkdir()
    xcrun = stubs / "xcrun"  # an xctrace that fails at once
    xcrun.write_text("#!/bin/zsh\nexit 1\n")
    xcrun.chmod(0o755)
    program, text = unique_program(tmp_path), tmp_path / "notes.txt"
    text.write_text("x")
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_MIN_FREE_GB="0",
               PATH=f"{stubs}:{os.environ['PATH']}")

    def run(path):
        return subprocess.run(["zsh", str(PKG / "perf_record.sh"), "f", "2", "native", "-", str(tmp_path), str(path)],
                              capture_output=True, text=True, env=env, timeout=60)
    failed = run(program)
    assert failed.returncode == 1 and "no recording" in failed.stderr, failed
    assert not list(out.iterdir()), f"a failed recording left {list(out.iterdir())}"
    empty = tmp_path / "empty"  # the execute bit, but no program inside
    empty.touch()
    empty.chmod(0o755)
    refused = run(empty)
    assert refused.returncode == 2 and "not a program the system can run" in refused.stderr, refused
    assert not list(out.iterdir())
    for bad in (text, tmp_path, tmp_path / "missing"):
        refused = run(bad)
        assert refused.returncode == 2 and "not an executable file" in refused.stderr, (bad, refused)
        assert str(tmp_path) not in refused.stderr, "the error must not carry a local path"
    assert not list(out.iterdir())

def test_moltenvk(tmp_path):
    """api vk needs METAL_TRACE_MOLTENVK (a directory with libMoltenVK.dylib and no spaces), runs the program with
    DYLD_LIBRARY_PATH set to it, and names MoltenVK as the layer without a local path, so perf_compare tells a
    MoltenVK run from a native Metal run."""
    from metal_gpu_trace import config, metrics, paths, recording, run_identity, workloads
    entry = {"title": "t", "about": "a", "license": "l", "url": "https://example.invalid/x.tar.gz", "bytes": 1,
             "sha256": "0" * 64, "dir": "demo", "dim_variable": "DIM",
             "apis": {"mtl": {"program": "demo", "args": "--mtl", "wine": False},
                      "vk": {"program": "demo", "args": "--vk", "wine": False, "moltenvk": True}}}
    cache = tmp_path / "cache"
    (cache / ("demo-" + "0" * 12) / "demo").mkdir(parents=True)
    (cache / ("demo-" + "0" * 12) / "demo" / "demo").write_text("#!/bin/sh\n")
    lib, spaced = tmp_path / "mvk", tmp_path / "with space"
    lib.mkdir()
    spaced.mkdir()
    (lib / "libMoltenVK.dylib").write_bytes(b"fake")
    (spaced / "libMoltenVK.dylib").write_bytes(b"fake")
    saved = config.WORKLOADS, config.CACHE, recording.record, os.environ.get("METAL_TRACE_MOLTENVK")
    config.WORKLOADS, config.CACHE = {"demo": entry}, cache
    seen = {}
    recording.record = lambda *args, **kw: seen.update(args=args, kw=kw) or {}

    def refused(path, words):
        os.environ.pop("METAL_TRACE_MOLTENVK", None) if path is None else os.environ.__setitem__("METAL_TRACE_MOLTENVK", str(path))
        try:
            workloads.workload_command("demo", "vk", None, None, "")
            raise AssertionError(f"{path} must be refused")
        except paths.ToolError as error:
            assert words in str(error) and str(tmp_path) not in str(error), error
    try:
        refused(None, "set METAL_TRACE_MOLTENVK")
        refused(tmp_path, "holds no libMoltenVK.dylib")
        refused(spaced, "spaces")
        os.environ["METAL_TRACE_MOLTENVK"] = str(lib)
        program, wine, args, env = workloads.workload_command("demo", "vk", 20, None, "-x")
        assert wine == "native" and args == "--vk -x" and env == f"DIM=20 DYLD_LIBRARY_PATH={lib.resolve()}", (wine, args, env)
        layer = workloads.workload_layer("demo", "vk", 20)
        assert layer["moltenvk"] and len(layer["dylib"]["sha256"]) == 64 and layer["program_env"] == "DIM=20", layer
        assert str(tmp_path) not in json.dumps(layer), "the layer must not carry a local path"
        assert workloads.workload_layer("demo", "mtl", 20) is None
        recording.tool_perf_record("v", workload="demo", api="vk", seconds=5)
        assert seen["kw"]["layer"]["moltenvk"] and "DYLD_LIBRARY_PATH=" in seen["args"][6], seen
        recording.tool_perf_record("m", workload="demo", api="mtl", seconds=5)
        assert seen["kw"]["layer"] is None
    finally:
        config.WORKLOADS, config.CACHE, recording.record = saved[:3]
        os.environ.pop("METAL_TRACE_MOLTENVK", None) if saved[3] is None else os.environ.__setitem__("METAL_TRACE_MOLTENVK", saved[3])
    vk, vk2 = {"layer": layer}, {"layer": {**layer}}
    native = {"layer": {"none": "native Metal, no translation layer", "program_env": "DIM=20"}}
    assert metrics.layer_label(layer).startswith("moltenvk ") and len(metrics.layer_label(layer)) == 21
    assert run_identity.layer_change(native, vk, "a", "b")["same"] is False
    assert run_identity.layer_change(vk, vk2, "a", "b")["same"] is True
    assert "vk" in json.loads((PKG / "data" / "workloads.json").read_text())["workloads"]["drawstress"]["apis"]

def test_pack_examples(tmp_path):
    """pack-examples.sh puts both binaries and only the named assets in one flat folder, and fails when one is missing."""
    bgfx, out = tmp_path / "bgfx", tmp_path / "out"
    runtime = bgfx / "examples" / "runtime"
    for folder in ("shaders/metal", "shaders/dxbc", "shaders/dxil", "shaders/glsl", "textures", "meshes", "font", "images", "text"):
        (runtime / folder).mkdir(parents=True)
    for asset in ("shaders/metal/vs.bin", "shaders/dxbc/vs.bin", "shaders/dxil/vs.bin", "shaders/glsl/vs.bin", "textures/uffizi.ktx",
                  "textures/other.dds", "meshes/bunny.bin", "meshes/other.bin"):
        (runtime / asset).write_text("x")
    for path in ("osx-arm64/bin/examples.app/Contents/MacOS/examplesRelease",
                 "win64_mingw-gcc/bin/examples.app/Contents/MacOS/examplesRelease.exe"):
        (bgfx / ".build" / path).parent.mkdir(parents=True)
        (bgfx / ".build" / path).write_text("bin")
    script = str(ROOT / "workloads" / "pack-examples.sh")
    result = subprocess.run(["sh", script, str(bgfx), str(out)], capture_output=True, text=True)
    assert result.returncode, "a missing asset (fieldstone, meshes) must fail the script"
    for asset in ("textures/fieldstone-n.dds", "textures/fieldstone-rgba.dds", "meshes/column.bin", "meshes/cube.bin",
                  "meshes/hollowcube.bin", "meshes/orb.bin", "meshes/tree.bin", "meshes/unit_sphere.bin",
                  "textures/8k_mars.jpg", "textures/particle.ktx", "textures/figure-rgba.dds", "textures/flare.dds",
                  "textures/pf_alpha_test.dds", "textures/pf_uv_filtering_test.dds", "images/blender_icons16.png",
                  "textures/texture_compression_bc1.ktx", "textures/texture_compression_astc_4x4.dds", "font/droidsans.ttf",
                  "font/five_minutes.otf", "images/image1.jpg", "images/image12.jpg", "meshes/bunny_decimated.bin",
                  "textures/parallax-d.ktx", "textures/parallax-h.ktx", "textures/parallax-n.ktx", "textures/dmap.png",
                  "text/sherlock_holmes_a_scandal_in_bohemia_arthur_conan_doyle.txt"):
        (runtime / asset).write_text("x")
    shutil.rmtree(out)
    result = subprocess.run(["sh", script, str(bgfx), str(out)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    packed = sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())
    assert "examples" in packed and "examples.exe" in packed and "shaders/metal/vs.bin" in packed, packed
    assert "shaders/dxbc/vs.bin" in packed and "shaders/dxil/vs.bin" in packed, "Direct3D 11 reads dxbc and 12 reads dxil"
    assert "shaders/glsl/vs.bin" not in packed and "textures/other.dds" not in packed and "meshes/other.bin" not in packed, packed
    assert (out / "temp").is_dir(), "40-svt crashes without a temp folder"
    for kept in ("textures/8k_mars.jpg", "textures/texture_compression_bc1.ktx", "textures/texture_compression_astc_4x4.dds",
                 "font/droidsans.ttf", "font/five_minutes.otf", "images/blender_icons16.png", "images/image1.jpg",
                 "images/image12.jpg", "textures/dmap.png", "meshes/bunny_decimated.bin",
                 "text/sherlock_holmes_a_scandal_in_bohemia_arthur_conan_doyle.txt"):
        assert kept in packed, kept

def test_workload_example(tmp_path):
    """A workload with `examples` needs one named, and its argument follows the api's arguments."""
    from metal_gpu_trace import config, paths, tool_schemas, workloads
    entry = {"title": "t", "about": "a", "license": "l", "url": "https://example.invalid/x.tar.gz", "bytes": 1,
             "sha256": "0" * 64, "dir": "demo", "dim_variable": "DIM",
             "examples": {"21-deferred": "21-", "01-cubes": "01-"},
             "apis": {"mtl": {"program": "demo", "args": "--mtl", "wine": False}}}
    plain = {k: v for k, v in entry.items() if k != "examples"}
    saved = config.WORKLOADS, config.CACHE
    config.CACHE = tmp_path
    try:
        config.WORKLOADS = {"demo": entry, "plain": plain}
        for name in ("demo", "plain"):
            (tmp_path / f"{name}-{'0' * 12}").mkdir()
        assert workloads.workload_command("demo", "mtl", None, None, "-x", example="21-deferred")[2] == "--mtl 21- -x"
        for name, example, words in (("demo", None, "example is one of 21-deferred, 01-cubes"),
                                     ("demo", "nope", "example is one of 21-deferred, 01-cubes"),
                                     ("plain", "21-deferred", "takes no example")):
            try:
                workloads.workload_command(name, "mtl", None, None, "", example=example)
                raise AssertionError(f"{name} with example {example} must fail")
            except paths.ToolError as error:
                assert words in str(error), error
        assert workloads.workload_command("plain", "mtl", None, None, "")[2] == "--mtl"
        no_dim = {k: v for k, v in entry.items() if k != "dim_variable"}
        config.WORKLOADS = {"demo": no_dim}
        try:
            workloads.workload_command("demo", "mtl", 20, None, "", example="01-cubes")
            raise AssertionError("dim on a workload without dim_variable must fail")
        except paths.ToolError as error:
            assert "dim does not apply to demo" in str(error), error
        assert workloads.workload_command("demo", "mtl", None, None, "", example="01-cubes")[3] == ""
        config.WORKLOADS = {"demo": entry, "plain": plain}
        assert workloads.tool_workload_list()["workloads"][0]["examples"] == ["21-deferred", "01-cubes"]
    finally:
        config.WORKLOADS, config.CACHE = saved
    assert tool_schemas.RECORD_PROPS["example"]["type"] == "string"


def test_daemon_candidates():
    """The Windows recorder looks for no daemon by default; METAL_TRACE_HW_DAEMON names one by path, and the names in
    METAL_TRACE_DAEMON_NAMES are searched in build/ beside the clone and beside its parent."""
    from metal_gpu_trace import perf_record_windows as prw
    exe = "hw_daemon.exe"
    expected = [pathlib.Path("..") / "build" / exe, pathlib.Path("build") / exe, ROOT.parent / "build" / exe,
                ROOT / "build" / exe]
    saved = {k: os.environ.pop(k, None) for k in ("METAL_TRACE_DAEMON_NAMES", "METAL_TRACE_HW_DAEMON")}
    try:
        assert prw.daemon_candidates() == [], prw.daemon_candidates()
        assert prw.daemon_candidates("x.exe") == [pathlib.Path("x.exe")]
        os.environ["METAL_TRACE_HW_DAEMON"] = " /opt/hw/daemon "
        assert prw.daemon_candidates("x.exe") == [pathlib.Path("x.exe"), pathlib.Path("/opt/hw/daemon")]
        os.environ["METAL_TRACE_HW_DAEMON"] = "daemon.exe"  # relative: ignored, it would run what the working folder holds
        assert prw.daemon_candidates() == [], prw.daemon_candidates()
        os.environ.pop("METAL_TRACE_HW_DAEMON")
        os.environ["METAL_TRACE_DAEMON_NAMES"] = exe
        assert prw.daemon_candidates() == expected, prw.daemon_candidates()
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v


def test_record_new_summary(tmp_path):
    """record_new_summary records with perf_record and returns the name and the summary of the run that recording
    wrote, not of an older run with the same label."""
    from metal_gpu_trace import config, paths, recording
    (tmp_path / "x_old.json").write_text('{"old": true}')

    def fake_record(label, **record):
        (tmp_path / f"{label}_new.json").write_text(json.dumps({"seen": record}))
    saved = recording.tool_perf_record, config.OUT
    recording.tool_perf_record, config.OUT = fake_record, tmp_path
    try:
        assert recording.record_new_summary("x", seconds=3) == ("x_new", {"seen": {"seconds": 3}})
        recording.tool_perf_record = lambda label, **record: None
        try:
            recording.record_new_summary("x")
            raise AssertionError("a recording that wrote no summary must fail")
        except paths.ToolError as error:
            assert "no summary" in str(error), error
    finally:
        recording.tool_perf_record, config.OUT = saved


def test_free_lock_only_frees_its_own(tmp_path):
    """A stopped recording frees the .recording lock only when the lock holds its own pid: another recording's lock,
    or one whose owner did not write its pid yet, is left alone."""
    from metal_gpu_trace import config, recording
    saved, config.LOCK = config.LOCK, tmp_path / "recording.lock"
    try:
        lock = tmp_path / "recording.lock"
        lock.mkdir()
        (lock / "pid").write_text("111\n")
        recording.free_lock(222)
        assert (lock / "pid").read_text() == "111\n", "another recording's lock stays"
        recording.free_lock(111)
        assert not lock.exists()
        lock.mkdir()
        recording.free_lock(111)
        assert lock.exists(), "a lock without a pid file may belong to a recording that is starting"
        recording.free_lock(111)  # no error when there is nothing to free
    finally:
        config.LOCK = saved


@macos_only
def test_takeover_rechecks_the_owner(tmp_path):
    """The takeover reads the owner again once it holds .recording.takeover: an owner seen dead before and alive after
    (another recording took the lock in between) keeps its lock, and this recording refuses with exit 3."""
    stubs, out = tmp_path / "stubs", tmp_path / "runs"
    stubs.mkdir()
    out.mkdir()
    (stubs / "xcrun").write_text(f"#!/bin/zsh\ntouch {tmp_path}/xctrace-ran\n")
    (stubs / "ps").write_text(f"#!/bin/zsh\nn=$(cat {tmp_path}/ps-calls 2>/dev/null || echo 0)\n"
                              f"echo $((n + 1)) > {tmp_path}/ps-calls\n(( n >= 1 ))\n")  # dead first, alive after
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    lock = out / ".recording"
    lock.mkdir()
    (lock / "pid").write_text("4242\n")
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(out / ".recording"), PERF_MIN_FREE_GB="0",
               PATH=f"{stubs}:{os.environ['PATH']}")
    program = unique_program(tmp_path, "recheck")
    proc = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "recheck", "1", "native", "-", str(tmp_path), str(program)],
                          env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 3 and "another recording is running" in proc.stderr, proc
    assert (lock / "pid").read_text() == "4242\n" and not (tmp_path / "xctrace-ran").exists()
    assert not (out / ".recording.takeover").exists(), "the takeover lock is released"


def prune_folder(tmp_path):
    """Writes two recordings plus baselines.json and panel.json, the last two the oldest, and returns the folder."""
    out = tmp_path / "runs"
    out.mkdir()
    for age, name in enumerate(("baselines.json", "panel.json", "old.json", "old.frames.csv.gz", "new.json")):
        (out / name).write_text("{}")
        os.utime(out / name, (1_000_000 + age * 100, 1_000_000 + age * 100))
    return out


@macos_only
def test_prune_keeps_baselines_and_panel_layout(tmp_path):
    out = prune_folder(tmp_path)
    subprocess.run(["zsh", str(PKG / "prune_runs.sh"), str(out), "1"], check=True)
    assert sorted(p.name for p in out.iterdir()) == ["baselines.json", "new.json", "panel.json"]


def test_windows_prune_never_removes_a_trace(tmp_path):
    from metal_gpu_trace import perf_record_windows
    out = prune_folder(tmp_path)
    (out / "old.trace").write_text("x")
    perf_record_windows.clean_runs(out, 1)
    assert (out / "old.trace").exists() and not (out / "old.json").exists()


def test_windows_prune_keeps_baselines_and_panel_layout(tmp_path):
    from metal_gpu_trace import perf_record_windows
    out = prune_folder(tmp_path)
    perf_record_windows.clean_runs(out, 1)
    assert sorted(p.name for p in out.iterdir()) == ["baselines.json", "new.json", "panel.json"]


@macos_only
def test_prune_refuses_a_keep_that_is_not_a_whole_number(tmp_path):
    out = prune_folder(tmp_path)
    for keep in ("0", "abc", ""):
        proc = subprocess.run(["zsh", str(PKG / "prune_runs.sh"), str(out), keep], capture_output=True, text=True)
        assert proc.returncode == 2 and "keep" in proc.stderr, keep
    assert len(list(out.iterdir())) == 5


@macos_only
def test_keep_runs_after_a_recording_keeps_baselines_and_panel_layout(tmp_path):
    """perf_record.sh prunes through prune_runs.sh once its summary is written: KEEP_RUNS=1 leaves the new recording,
    baselines.json and panel.json."""
    out = prune_folder(tmp_path)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "xcrun").write_text("#!/bin/zsh\nwhile [[ $1 != --output ]]; do shift; done\nmkdir -p $2\n")
    (stubs / "python3").write_text('#!/bin/zsh\n[[ $2 == -c ]] && exit 0  # the version probe\nwhile [[ $1 != --label ]]; do shift; done\necho "{}" > $4/$2.json\n')
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    program = unique_program(tmp_path, "kept")
    env = dict(os.environ, PERF_OUT=str(out), PERF_MIN_FREE_GB="0", KEEP_RUNS="1",
               PATH=f"{stubs}:{os.environ['PATH']}")
    proc = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "kept", "1", "native", "-", str(tmp_path), str(program)],
                          env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc
    left = {p.name for p in out.iterdir()}
    assert {"baselines.json", "panel.json"} <= left and not any(n.startswith("old.") for n in left), left
    assert len([n for n in left if n.startswith("kept_") and n.endswith(".json")]) == 1, left


def test_tests_never_take_the_users_recording_lock():
    from metal_gpu_trace import config
    assert config.LOCK.parent != config.CACHE and "metal-gpu-trace-tests-" in str(config.LOCK), config.LOCK


@macos_only
def test_script_takes_the_shared_lock_by_default(tmp_path):
    """Run by hand, without PERF_LOCK, perf_record.sh takes the same lock in the user's cache as the MCP server, so a
    recording by hand and one by the server exclude each other whatever their folders."""
    stubs, out, home = tmp_path / "stubs", tmp_path / "runs", tmp_path / "home"
    stubs.mkdir()
    lock = home / "Library" / "Caches" / "metal-gpu-trace" / "recording.lock"
    (stubs / "xcrun").write_text(f"#!/bin/zsh\ntest -s {lock}/pid && touch {tmp_path}/locked\nexit 1\n")
    (stubs / "xcrun").chmod(0o755)
    program = unique_program(tmp_path, "byhand")
    env = {k: v for k, v in os.environ.items() if k != "PERF_LOCK"}
    env.update(PERF_OUT=str(out), PERF_MIN_FREE_GB="0", HOME=str(home), PATH=f"{stubs}:{os.environ['PATH']}")
    subprocess.run(["zsh", str(PKG / "perf_record.sh"), "byhand", "1", "native", "-", str(tmp_path), str(program)],
                   env=env, capture_output=True, text=True, timeout=60)
    assert (tmp_path / "locked").exists() and not lock.exists() and not (out / ".recording").exists()


@macos_only
def test_recordings_into_two_folders_run_one_at_a_time(tmp_path):
    from metal_gpu_trace import config, paths, recording
    stubs, out, program = hang_stubs(tmp_path)
    lock = tmp_path / "cache" / "recording.lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{os.getpid()}\n")  # another project's recording, alive
    saved = config.OUT, config.LOCK, os.environ["PATH"]
    config.OUT, config.LOCK = out, lock
    os.environ["PATH"] = f"{stubs}:{saved[2]}"
    try:
        recording.tool_perf_record("second", str(program), seconds=1, wine="native")
        raise AssertionError("a second recording must wait for the first")
    except paths.ToolError as error:
        assert "another recording is running" in str(error), error
    finally:
        config.OUT, config.LOCK, os.environ["PATH"] = saved
    assert (lock / "pid").exists() and not list(out.glob("second_*"))


def test_lock_path_is_absolute(tmp_path):
    code = "from metal_gpu_trace import config; print(config.LOCK)"
    for given in ("rel/recording.lock", "~/x/recording.lock"):
        env = dict(os.environ, METAL_TRACE_LOCK=given, HOME=str(tmp_path), PYTHONPATH=str(ROOT / "src"))
        got = subprocess.run([sys.executable, "-c", code], env=env, cwd=tmp_path, capture_output=True, text=True).stdout
        assert pathlib.Path(got.strip()).is_absolute() and "~" not in got, (given, got)


@macos_only
def test_no_gpu_work_is_an_error(tmp_path):
    """A program that ends without any GPU work (Wine failing to start it) is an error that says how it ended and
    after how long, and its empty run is not saved; a run with GPU work is returned as before."""
    from metal_gpu_trace import config, paths, recording
    package, out = tmp_path / "package", tmp_path / "runs"
    package.mkdir()
    out.mkdir()
    script = package / "perf_record.sh"  # writes the summary the real script would, from SUMMARY
    script.write_text('#!/bin/zsh\nprint -r -- "$SUMMARY" > "$PERF_OUT/${1}_1.json"\ntouch "$PERF_OUT/${1}_1.frames.csv"\n')
    empty = {"process": {"name": "wine", "termination-reason": "exit(1)"}, "duration_s": 2.027,
             "gpu": {"intervals": 0, "frames": 0}}
    working = {"process": {"name": "x"}, "duration_s": 20.0, "gpu": {"intervals": 900, "frames": 300}}
    saved = config.PACKAGE_DIR, config.OUT, os.environ.get("SUMMARY")
    config.PACKAGE_DIR, config.OUT = package, out
    try:
        os.environ["SUMMARY"] = json.dumps(empty)
        try:
            recording.record_run("w", 30, "native", "-", str(tmp_path), [str(script)], layer={"none": "x"})
            raise AssertionError("a run without GPU work must fail")
        except paths.ToolError as error:
            assert "exit(1)" in str(error) and "2.0 s" in str(error) and "no GPU work" in str(error), error
        assert not list(out.iterdir()), f"the empty run was kept: {list(out.iterdir())}"
        neighbour = out / "w_1_20261112-101010.json"  # another run whose label starts like this one's file name
        neighbour.write_text("{}")
        (out / "w_1.trace").mkdir()  # the .trace a KEEP_TRACE=1 recording leaves
        os.environ["KEEP_TRACE"] = "1"
        try:
            recording.record_run("w", 30, "native", "-", str(tmp_path), [str(script)], layer={"none": "x"})
            raise AssertionError("a run without GPU work must fail")
        except paths.ToolError as error:
            assert "w_1.trace is kept" in str(error), error
        finally:
            os.environ.pop("KEEP_TRACE")
        assert sorted(p.name for p in out.iterdir()) == ["w_1.trace", "w_1_20261112-101010.json"], list(out.iterdir())
        shutil.rmtree(out / "w_1.trace")
        neighbour.unlink()
        os.environ["SUMMARY"] = json.dumps(working)
        got = recording.record_run("ok", 20, "native", "-", str(tmp_path), [str(script)], layer={"none": "x"})
        assert got["gpu"]["frames"] == 300 and (out / "ok_1.json").exists()
        saved_context = json.loads((out / "ok_1.json").read_text())["context"]
        assert set(saved_context) == {"git", "instruments"} and saved_context == got["context"], saved_context
    finally:
        config.PACKAGE_DIR, config.OUT = saved[0], saved[1]
        os.environ.pop("SUMMARY") if saved[2] is None else os.environ.update(SUMMARY=saved[2])


def test_crossover_version(tmp_path):
    """CrossOver's wine --version prints several "Key: Value" lines: the layer keeps its product name and public
    version on one line; a plain Wine keeps its one line."""
    from metal_gpu_trace import run_identity
    for printed, expected in (("wine-11.0", "wine-11.0"),
                              ("Product Name: CrossOver\nPublic Version: 26.3.0\nProduct Version: 26.3.0.39832\n"
                               "Build Tag: cxoffice-26.3.0rc2\nBuild Timestamp: 20260715T103801Z", "CrossOver 26.3.0"),
                              ("", None)):
        wine = tmp_path / printed[:4].strip() / "wine-dir"
        (wine / "bin").mkdir(parents=True, exist_ok=True)
        (wine / "bin" / "wine").write_text(f"#!/bin/sh\nprintf '%s\\n' '{printed}'\n" if printed else "#!/bin/sh\n")
        (wine / "bin" / "wine").chmod(0o755)
        assert run_identity.layer_of(str(wine), str(tmp_path / "prefix"))["wine_version"] == expected, printed


# --- context: where a run came from ---------------------------------------------------------------------------------

def context_with(tmp_path, answers, project=True):
    """Runs run_identity.run_context with `answers` {first argv word: output or exception} and returns (context, argvs)."""
    from metal_gpu_trace import config, run_identity
    argvs, envs = [], []

    def read(argv, env=None):
        argvs.append(tuple(argv))
        envs.append(env)
        subcommand = next((w for w in argv if w in ("rev-parse", "status")), None) if argv[0] == "git" else argv[-2]
        answer = answers.get(subcommand, "")
        if isinstance(answer, Exception):
            raise answer
        return answer
    saved = config.PROJECT
    config.PROJECT = {"name": "p", "root": tmp_path} if project else None
    try:
        context_with.envs = envs
        return run_identity.run_context(read), argvs
    finally:
        config.PROJECT = saved


def test_context_has_the_short_commit_the_dirty_flag_and_instruments(tmp_path):
    answers = {"rev-parse": "abc1234\n", "status": "", "xctrace": "xctrace version 27.2 (27B52)\n"}
    got, _ = context_with(tmp_path, answers)
    assert got == {"git": {"commit": "abc1234", "dirty": False}, "instruments": "27.2 (27B52)"}, got
    answers["status"] = " M src/x.py\n"
    assert context_with(tmp_path, answers)[0]["git"]["dirty"] is True


def test_context_reads_the_project_repo_not_the_working_directory(tmp_path):
    _, argvs = context_with(tmp_path, {"rev-parse": "abc1234", "status": ""})
    git = [a for a in argvs if a[0] == "git"]
    assert git and all(a[:4] == ("git", "--no-optional-locks", "-C", str(tmp_path)) for a in git), argvs
    assert all("--short=12" in a for a in git if "rev-parse" in a), argvs


def test_context_drops_the_git_variables_of_the_environment(tmp_path):
    os.environ["GIT_DIR"], os.environ["GIT_INDEX_FILE"] = "/elsewhere/.git", "/elsewhere/index"
    try:
        context_with(tmp_path, {"rev-parse": "abc1234", "status": ""})
    finally:
        os.environ.pop("GIT_DIR"), os.environ.pop("GIT_INDEX_FILE")
    assert context_with.envs and all(not any(k.startswith("GIT_") for k in env) for env in context_with.envs), context_with.envs


def test_context_without_a_project_file_or_a_repo_has_no_git(tmp_path):
    from subprocess import CalledProcessError
    assert context_with(tmp_path, {}, project=False)[0]["git"] is None
    failing = {"rev-parse": CalledProcessError(128, "git"), "xctrace": OSError("no xctrace")}
    assert context_with(tmp_path, failing)[0] == {"git": None, "instruments": None}


def test_context_names_no_branch_path_or_person(tmp_path):
    answers = {"rev-parse": "abc1234", "status": "", "xctrace": "xctrace version 27.2 (27B52)"}
    got, argvs = context_with(tmp_path, answers)
    text = json.dumps(got)
    assert set(got) == {"git", "instruments"} and set(got["git"]) == {"commit", "dirty"}, got
    assert str(tmp_path) not in text and "branch" not in text and "/" not in text, text
    # the folder under test is named after this test (pytest) and says "branch": only the words git was given count
    assert not any("branch" in word or "--abbrev-ref" in word for argv in argvs for word in argv
                   if str(tmp_path) not in word), argvs


def test_context_change_says_whether_two_runs_share_a_context():
    from metal_gpu_trace import run_identity
    one = {"context": {"git": {"commit": "abc1234", "dirty": False}, "instruments": "27.2 (27B52)"}}
    two = {"context": {"git": {"commit": "def5678", "dirty": False}, "instruments": "27.2 (27B52)"}}
    assert run_identity.context_change(one, dict(one), "a", "b") == {"same": True}
    got = run_identity.context_change(one, two, "a", "b")
    assert got["same"] is False and got["a"] == one["context"] and got["b"] == two["context"], got
    old = run_identity.context_change(one, {}, "a", "b")
    assert old["missing_in"] == ["b"], old
    nogit = {"context": {"git": None, "instruments": "27.2 (27B52)"}}
    assert run_identity.context_change(nogit, dict(nogit), "a", "b") == {"same": None, "unknown_in": ["a", "b"]}
    mixed = run_identity.context_change(one, nogit, "a", "b")
    assert mixed["same"] is False and mixed["unknown_in"] == ["b"], mixed


def test_context_records_extra_sources_without_paths(tmp_path):
    from subprocess import CalledProcessError
    from metal_gpu_trace import config, run_identity
    dxmt = (tmp_path / ".." / "dxmt").resolve()
    missing = (tmp_path / "missing").resolve()

    def read(argv, env=None):
        if argv[0] != "git":
            return ""
        folder = pathlib.Path(argv[3])
        if folder == missing:
            raise CalledProcessError(128, "git")
        if "rev-parse" in argv:
            return "111111111111\n" if folder == tmp_path else "222222222222\n"
        return " M src/a.cpp\n" if folder == dxmt else ""

    saved = config.PROJECT
    try:
        config.PROJECT = {"name": "p", "root": tmp_path, "sources": {}}
        assert "sources" not in run_identity.run_context(read)
        config.PROJECT = {"name": "p", "root": tmp_path, "sources": {"dxmt": dxmt, "other": missing}}
        got = run_identity.run_context(read)
        assert got["sources"] == {"dxmt": {"commit": "222222222222", "dirty": True}, "other": None}, got
        text = json.dumps(got)
        assert str(dxmt) not in text and str(missing) not in text and "/" not in text, text
    finally:
        config.PROJECT = saved


def test_context_change_compares_sources():
    from metal_gpu_trace import run_identity
    base = {"git": {"commit": "abc1234", "dirty": False}, "instruments": "27.2"}
    a = {"context": {**base, "sources": {"dxmt": {"commit": "111111111111", "dirty": False}}}}
    b = {"context": {**base, "sources": {"dxmt": {"commit": "222222222222", "dirty": False}}}}
    plain = {"context": dict(base)}
    diff = run_identity.context_change(a, b, "a", "b")
    assert diff["same"] is True
    assert diff["sources"] == {"same": False, "changed": ["dxmt"], "only_a": [], "only_b": [], "unknown": []}, diff
    same = run_identity.context_change(a, dict(a), "a", "b")
    assert same["sources"] == {"same": True, "changed": [], "only_a": [], "only_b": [], "unknown": []}, same
    only_a = run_identity.context_change(a, plain, "a", "b")
    assert only_a["sources"] == {"same": False, "changed": [], "only_a": ["dxmt"], "only_b": [], "unknown": []}, only_a
    only_b = run_identity.context_change(plain, b, "a", "b")
    assert only_b["sources"] == {"same": False, "changed": [], "only_a": [], "only_b": ["dxmt"], "unknown": []}, only_b
    gone = {"context": {**base, "sources": {"dxmt": None}}}
    unknown = run_identity.context_change(gone, dict(gone), "a", "b")
    assert unknown["sources"] == {"same": None, "changed": [], "only_a": [], "only_b": [], "unknown": ["dxmt"]}, unknown
    mixed = run_identity.context_change(a, gone, "a", "b")
    assert mixed["sources"]["same"] is None and mixed["sources"]["unknown"] == ["dxmt"], mixed


def test_perf_compare_carries_the_context_change(tmp_path):
    from metal_gpu_trace import analysis, config
    base = {"gpu": {"frames": 300, "fps_estimate": 60.0}}
    git = lambda commit: {"git": {"commit": commit, "dirty": False}, "instruments": None}
    (tmp_path / "a.json").write_text(json.dumps({**base, "context": git("abc1234")}))
    (tmp_path / "b.json").write_text(json.dumps({**base, "context": git("def5678")}))
    (tmp_path / "old.json").write_text(json.dumps(base))
    saved, config.OUT = config.OUT, tmp_path
    try:
        assert analysis.tool_perf_compare("a", "b")["context"]["same"] is False
        assert analysis.tool_perf_compare("a", "a")["context"] == {"same": True}
        assert analysis.tool_perf_compare("a", "old")["context"]["missing_in"] == ["old"]
    finally:
        config.OUT = saved


@macos_only
def test_record_run_prunes_and_notes_it(tmp_path):
    """With METAL_TRACE_MAX_DISK_MB set, record_run removes an older run's .trace to fit, writes what it did into the
    summary (also in the JSON on disk), and leaves the new run's tables; without the limit nothing is removed."""
    from metal_gpu_trace import config, recording
    package, out = tmp_path / "package", tmp_path / "runs"
    package.mkdir()
    out.mkdir()
    script = package / "perf_record.sh"
    script.write_text('#!/bin/zsh\nprint -r -- "$SUMMARY" > "$PERF_OUT/${1}_1.json"\n'
                      'head -c 1048576 /dev/zero > "$PERF_OUT/${1}_1.frames.csv.gz"\n')
    (out / "old_1.trace").write_bytes(b"x" * (2 * 2**20))
    os.utime(out / "old_1.trace", (1_000_000, 1_000_000))
    summary = {"process": {"name": "x"}, "duration_s": 20.0, "gpu": {"intervals": 900, "frames": 300}}
    saved = config.PACKAGE_DIR, config.OUT, config.MAX_DISK_MB, os.environ.get("SUMMARY"), config.LOCK
    config.PACKAGE_DIR, config.OUT, config.LOCK = package, out, tmp_path / "lock"  # a recording running here must not matter
    os.environ["SUMMARY"] = json.dumps(summary)
    try:
        config.MAX_DISK_MB = None
        got = recording.record_run("r", 20, "native", "-", str(tmp_path), [str(script)], layer={"none": "x"})
        assert "retention" not in got and (out / "old_1.trace").exists()
        (out / "r_1.json").unlink()
        config.MAX_DISK_MB = 2
        got = recording.record_run("r", 20, "native", "-", str(tmp_path), [str(script)], layer={"none": "x"})
        assert got["retention"]["removed"] == 1 and got["retention"]["trace_dropped"] is False, got.get("retention")
        assert json.loads((out / "r_1.json").read_text())["retention"] == got["retention"]
        assert not (out / "old_1.trace").exists() and (out / "r_1.frames.csv.gz").exists()
    finally:
        config.PACKAGE_DIR, config.OUT, config.MAX_DISK_MB = saved[:3]
        config.LOCK = saved[4]
        os.environ.pop("SUMMARY") if saved[3] is None else os.environ.update(SUMMARY=saved[3])


def test_windows_branch_prunes_too(tmp_path):
    """The Windows branch of record_run returns early; the quota still applies there and its note reaches the JSON."""
    from metal_gpu_trace import config, perf_record_windows, recording
    out = tmp_path / "runs"
    out.mkdir()
    (out / "old_1.trace").write_bytes(b"x" * (2 * 2**20))
    os.utime(out / "old_1.trace", (1_000_000, 1_000_000))

    def record_windows(label, *args, **kwargs):
        path = out / f"{label}_1.json"
        path.write_text("{}")
        return {"gpu": {"intervals": 5}}, path
    saved = config.OUT, config.MAX_DISK_MB, sys.platform, perf_record_windows.record_windows, config.LOCK
    config.OUT, config.MAX_DISK_MB, config.LOCK = out, 1, tmp_path / "lock"
    perf_record_windows.record_windows = record_windows
    sys.platform = "win32"
    try:
        got = recording.record_run("w", 5, "native", "-", str(tmp_path), ["prog"], layer={"none": "x"})
    finally:
        sys.platform = saved[2]
        config.OUT, config.MAX_DISK_MB = saved[:2]
        perf_record_windows.record_windows = saved[3]
        config.LOCK = saved[4]
    assert got["retention"]["removed"] == 1, got
    assert json.loads((out / "w_1.json").read_text())["retention"]["removed"] == 1
    assert not (out / "old_1.trace").exists()


@macos_only
def test_keep_runs_still_removes_old_tables(tmp_path):
    """KEEP_RUNS removes every file of an older run, the compressed tables included (prune_runs.sh's `${old:r}.*`)."""
    out = tmp_path / "runs"
    out.mkdir()
    for age, name in enumerate(("old.json", "old.frames.csv.gz", "old.metal_memory.csv.gz", "new.json")):
        (out / name).write_text("{}")
        os.utime(out / name, (1_000_000 + age * 100, 1_000_000 + age * 100))
    subprocess.run(["zsh", str(PKG / "prune_runs.sh"), str(out), "1"], check=True)
    assert sorted(p.name for p in out.iterdir()) == ["new.json"]


@macos_only
def test_keep_runs_never_removes_a_trace(tmp_path):
    """ADR-0006: KEEP_RUNS never prunes a .trace (only the disk quota frees it); the rest of the older run goes."""
    out = tmp_path / "runs"
    out.mkdir()
    for age, name in enumerate(("baselines.json", "old.json", "old.frames.csv.gz", "old.chrome-trace", "old.trace", "new.json", "new.trace")):
        if name.endswith(".trace"):
            (out / name).mkdir()
            (out / name / "form.template").write_text("x")
        else:
            (out / name).write_text("{}")
        os.utime(out / name, (1_000_000 + age * 100, 1_000_000 + age * 100))
    subprocess.run(["zsh", str(PKG / "prune_runs.sh"), str(out), "1"], check=True)
    assert sorted(p.name for p in out.iterdir()) == ["baselines.json", "new.json", "new.trace", "old.trace"]


@macos_only
def test_keep_trace_argument_keeps_the_trace_of_an_empty_run(tmp_path):
    """A deep recording (keep_trace) whose program did no GPU work keeps its .trace and says so, like KEEP_TRACE=1 does."""
    from metal_gpu_trace import config, paths, recording
    package, out = tmp_path / "package", tmp_path / "runs"
    package.mkdir()
    out.mkdir()
    (package / "perf_record.sh").write_text('#!/bin/zsh\nprint -r -- \'{"gpu": {"intervals": 0}}\' > "$PERF_OUT/${1}_1.json"\n'
                                            'mkdir "$PERF_OUT/${1}_1.trace"\n')
    saved = config.PACKAGE_DIR, config.OUT, os.environ.pop("KEEP_TRACE", None)
    config.PACKAGE_DIR, config.OUT = package, out
    try:
        try:
            recording.record_run("k", 5, "native", "-", str(tmp_path), ["prog"], layer={"none": "x"}, keep_trace=True)
            raise AssertionError("a run without GPU work must fail")
        except paths.ToolError as error:
            assert "k_1.trace is kept" in str(error), error
            assert "validation log" not in str(error), error
        assert [p.name for p in out.iterdir()] == ["k_1.trace"]
    finally:
        config.PACKAGE_DIR, config.OUT = saved[:2]
        if saved[2] is not None:
            os.environ["KEEP_TRACE"] = saved[2]


@macos_only
def test_empty_run_includes_validation_hints_from_the_summary(tmp_path):
    """A run with no GPU work names up to 5 examples of the summary's `validation` block, with no absolute paths."""
    from metal_gpu_trace import config, paths, recording
    package, out = tmp_path / "package", tmp_path / "runs"
    package.mkdir()
    out.mkdir()
    summary = {"gpu": {"intervals": 0}, "validation": {"messages": 7, "by_kind": {"x": 7}, "examples": [
        f"shader compile error {n} at <path>" for n in range(1, 8)]}}
    (package / "perf_record.sh").write_text(
        f"#!/bin/zsh\ncat > \"$PERF_OUT/${{1}}_1.json\" <<'EOF'\n{json.dumps(summary)}\nEOF\n")
    saved = config.PACKAGE_DIR, config.OUT
    config.PACKAGE_DIR, config.OUT = package, out
    try:
        try:
            recording.record_run("v", 5, "native", "-", str(tmp_path), ["prog"], layer={"none": "x"})
            raise AssertionError("a run without GPU work must fail")
        except paths.ToolError as error:
            msg = str(error)
            assert "validation: shader compile error 1 at <path>" in msg and "error 5 at" in msg, msg
            assert "error 6" not in msg and "/Users" not in msg, msg
    finally:
        config.PACKAGE_DIR, config.OUT = saved


def test_validation_hints_need_messages():
    """No `validation` key, or zero messages, gives no hints."""
    from metal_gpu_trace import recording
    assert recording._validation_hints(None) == [] and recording._validation_hints({"messages": 0}) == []


def test_resolve_tier_table():
    """A tier sets memory, counters and whether the .trace is kept; a memory or counters given on its own wins."""
    from metal_gpu_trace import config, recording
    resolve = recording.resolve_tier
    assert config.TIERS == ("quick", "light", "standard", "deep")
    assert resolve("quick", None, None) == (False, False, False)
    assert resolve("light", None, None) == (False, False, False)
    assert resolve("standard", None, None) == (True, False, False)
    assert resolve("deep", None, None) == (True, True, True)
    assert resolve("deep", False, None) == (False, True, True)
    assert resolve("light", True, None) == (True, False, False)
    assert resolve("standard", None, True) == (True, True, False)
    assert resolve("deep", None, False) == (True, False, True)


def test_unknown_tier_is_tool_error(tmp_path):
    from metal_gpu_trace import paths, recording
    program = tmp_path / "prog"
    program.write_text("")
    for bad in ("fast", "", "Deep", None, 3, ["light"]):
        for call in (lambda bad=bad: recording.resolve_tier(bad, None, None),
                     lambda bad=bad: recording.tool_perf_record("t", str(program), wine="native", tier=bad)):
            try:
                call()
            except paths.ToolError as error:
                assert "tier is one of quick, light, standard, deep" in str(error), error
            else:
                raise AssertionError(f"{bad!r} must be refused")


def capture_record(tmp_path, **options):
    """Calls tool_perf_record with `recording.record` stubbed and returns what it was given: (positional, keyword)."""
    from metal_gpu_trace import recording
    program = tmp_path / "prog"
    program.write_text("")
    seen = {}
    saved = recording.record
    recording.record = lambda *args, **kw: seen.update(args=args, kw=kw) or {}
    try:
        recording.tool_perf_record("t", str(program), wine="native", **options)
    finally:
        recording.record = saved
    return seen["args"], seen["kw"]


def test_default_is_unchanged(tmp_path):
    """With no tier, memory and counters, a recording is what it was before tiers existed."""
    args, kw = capture_record(tmp_path)
    assert args[7] is True and kw["counters"] is False and kw["keep_trace"] is False and kw["tier"] == "standard", (args, kw)
    args, kw = capture_record(tmp_path, memory=False, counters=True)
    assert args[7] is False and kw["counters"] is True and kw["keep_trace"] is False, (args, kw)


def test_tiers_reach_the_recording(tmp_path):
    args, kw = capture_record(tmp_path, tier="light")
    assert args[7] is False and kw["counters"] is False and kw["keep_trace"] is False and kw["tier"] == "light"
    args, kw = capture_record(tmp_path, tier="deep")
    assert args[7] is True and kw["counters"] is True and kw["keep_trace"] is True and kw["tier"] == "deep"
    args, kw = capture_record(tmp_path, tier="deep", memory=False)
    assert args[7] is False and kw["counters"] is True, (args, kw)


def run_stub_recording(tmp_path, **record_options):
    """Runs record_run against a script that reports the environment it was given, and returns that report."""
    from metal_gpu_trace import config, recording
    package, out = tmp_path / "package", tmp_path / "runs"
    package.mkdir()
    out.mkdir()
    (package / "perf_record.sh").write_text(
        '#!/bin/zsh\nprint -r -- \'{"gpu": {"intervals": 1}, "seen": {"memory": "\'${PERF_MEMORY-unset}\'", '
        '"instruments": "\'${PERF_INSTRUMENTS-unset}\'", "keep": "\'${KEEP_TRACE-unset}\'", "python": "\'${METAL_TRACE_PYTHON-unset}\'"}}\' > "$PERF_OUT/${1}_1.json"\n')
    saved_env = {k: os.environ.pop(k, None) for k in ("PERF_MEMORY", "PERF_INSTRUMENTS", "KEEP_TRACE")}
    saved = config.PACKAGE_DIR, config.OUT, config.MAX_DISK_MB
    config.PACKAGE_DIR, config.OUT, config.MAX_DISK_MB = package, out, None
    try:
        return recording.record_run("t", 5, "native", "-", str(tmp_path), ["prog"], layer={"none": "x"},
                                    **record_options)
    finally:
        config.PACKAGE_DIR, config.OUT, config.MAX_DISK_MB = saved
        os.environ.update({k: v for k, v in saved_env.items() if v is not None})


@macos_only
def test_light_sets_no_memory_env(tmp_path):
    summary = run_stub_recording(tmp_path, memory=False, counters=False, keep_trace=False, tier="light")
    assert summary["seen"] == {"memory": "0", "instruments": "unset", "keep": "unset", "python": sys.executable}, summary["seen"]
    assert summary["tier"] == "light"


@macos_only
def test_deep_sets_counters_and_keep_trace(tmp_path):
    summary = run_stub_recording(tmp_path, memory=True, counters=True, keep_trace=True, tier="deep")
    assert summary["seen"] == {"memory": "unset", "instruments": "Metal GPU Counters", "keep": "1",
                               "python": sys.executable}, summary["seen"]
    assert summary["tier"] == "deep"


@macos_only
def test_standard_sets_nothing_extra(tmp_path):
    summary = run_stub_recording(tmp_path, tier="standard")
    assert summary["seen"] == {"memory": "unset", "instruments": "unset", "keep": "unset",
                               "python": sys.executable} and summary["tier"] == "standard"


def test_baseline_record_passes_tier(tmp_path):
    from metal_gpu_trace import analysis, config, experiments, recording
    seen = []
    saved = recording.tool_perf_record, analysis.tool_perf_baseline, config.OUT
    config.OUT = tmp_path

    def fake(label, **kw):
        seen.append(kw.get("tier"))
        (tmp_path / f"{label}_x.json").write_text("{}")
    recording.tool_perf_record = fake
    analysis.tool_perf_baseline = lambda name, runs, skip_s=0: {}
    try:
        experiments.tool_perf_baseline_record("tb", count=2, tier="light")
    finally:
        recording.tool_perf_record, analysis.tool_perf_baseline, config.OUT = saved
    assert seen == ["light", "light"], seen


def test_deep_refused_on_windows(tmp_path):
    from metal_gpu_trace import paths
    saved = sys.platform
    sys.platform = "win32"
    try:
        try:
            capture_record(tmp_path, tier="deep")
        except paths.ToolError as error:
            assert "deep needs Metal GPU counters: macOS only" in str(error), error
        else:
            raise AssertionError("deep must be refused under Windows")
        capture_record(tmp_path, tier="light")
        capture_record(tmp_path, tier="standard")
    finally:
        sys.platform = saved


def test_tier_is_in_the_record_schemas():
    from metal_gpu_trace import registry, tool_schemas
    assert tool_schemas.RECORD_PROPS["tier"]["enum"] == ["quick", "light", "standard", "deep"]
    for tool in ("perf_record", "perf_baseline", "perf_experiment"):
        assert "tier" in registry.TOOLS[tool][1]["properties"], tool
    for tool in ("perf_compare", "perf_check", "perf_diagnose"):
        assert "tier" not in registry.TOOLS[tool][1]["properties"], tool


def test_check_cooldown_bounds():
    from metal_gpu_trace import paths
    assert paths.check_cooldown(None) == 0 and paths.check_cooldown(0) == 0 and paths.check_cooldown("30") == 30.0
    assert paths.check_cooldown(600) == 600.0 and paths.check_cooldown(0.5) == 0.5
    for bad in (-1, 601, "x", float("nan"), float("inf"), True, [5]):
        try:
            paths.check_cooldown(bad)
        except paths.ToolError as error:
            assert "cooldown_s is 0 to 600 seconds" in str(error), error
        else:
            raise AssertionError(f"{bad!r} must be refused")


def test_cooldown_sleeps_total_in_short_slices():
    import time
    from metal_gpu_trace import call_context, recording
    slept, said = [], []
    saved = time.sleep, call_context.progress
    time.sleep = slept.append
    call_context.progress = lambda done, total, message: said.append((done, total, message))
    try:
        recording.cooldown(3.5)
    finally:
        time.sleep, call_context.progress = saved
    assert abs(sum(slept) - 3.5) < 1e-9 and max(slept) <= 1 and len(slept) == 4, slept
    assert said[0][2] == "cooling down: 4 s left" and said[-1][2] == "cooling down: 1 s left", said
    assert all(total == 3.5 for _, total, _ in said)


def test_cooldown_cancel_raises_and_stops():
    import threading
    import time
    from metal_gpu_trace import call_context, paths, recording
    slept = []
    event = threading.Event()
    event.set()
    saved = time.sleep, getattr(call_context.RUN, "cancel", None)
    time.sleep = slept.append
    call_context.RUN.cancel = event
    try:
        try:
            recording.cooldown(30)
        except paths.ToolError as error:
            assert "cancelled while cooling down" in str(error), error
        else:
            raise AssertionError("a cancelled cooldown must raise")
    finally:
        time.sleep, call_context.RUN.cancel = saved
    assert slept == [], "no slice is slept once cancelled"


def test_cooldown_cancelled_in_the_middle():
    import threading
    import time
    from metal_gpu_trace import call_context, paths, recording
    event, slept = threading.Event(), []

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 2:
            event.set()
    saved = time.sleep, getattr(call_context.RUN, "cancel", None)
    time.sleep = sleep
    call_context.RUN.cancel = event
    try:
        try:
            recording.cooldown(10)
        except paths.ToolError as error:
            assert "cancelled while cooling down" in str(error)
        else:
            raise AssertionError("must raise")
    finally:
        time.sleep, call_context.RUN.cancel = saved
    assert len(slept) == 2, slept


def test_zero_cooldown_never_sleeps():
    import time
    from metal_gpu_trace import recording
    saved = time.sleep
    time.sleep = lambda s: (_ for _ in ()).throw(AssertionError("slept"))
    try:
        recording.cooldown(0)
    finally:
        time.sleep = saved


def run_experiment(tmp_path, call, events=None):
    """Runs `call(experiments)` with recordings and cooldowns stubbed; returns the order of events, "rec" and "cool N"
    (`events`, when given, is the list they go to, so a call that raises still shows them)."""
    from metal_gpu_trace import analysis, config, experiments, recording
    events = [] if events is None else events
    saved = recording.record_new_summary, recording.cooldown, analysis.steady_summary, config.OUT
    config.OUT = tmp_path

    def record(label, **kw):
        events.append("rec")
        return label, {"gpu": {"frames": 300, "fps_estimate": 60.0}}
    recording.record_new_summary = record
    recording.cooldown = lambda seconds: events.append(f"cool {seconds:g}")
    analysis.steady_summary = lambda run, skip_s=0: {"gpu": {"frames": 300, "fps_estimate": 60.0, "frame_gpu_ms": {"mean": 4.0},
                                                             "stutter_rate_pct": 0.0, "fps_1pct_low": 50.0}}
    saved_baseline = analysis.tool_perf_baseline
    analysis.tool_perf_baseline = lambda name, runs, skip_s=0: {}
    try:
        call(experiments)
    finally:
        recording.record_new_summary, recording.cooldown, analysis.steady_summary, config.OUT = saved
        analysis.tool_perf_baseline = saved_baseline
    return events


def test_baseline_record_cooldown_between_runs_only(tmp_path):
    events = run_experiment(tmp_path, lambda e: e.tool_perf_baseline_record("b", count=3, cooldown_s=5))
    assert events == ["rec", "cool 5", "rec", "cool 5", "rec"], events


def test_ab_cooldown_between_every_pair(tmp_path):
    one = run_experiment(tmp_path, lambda e: e.tool_perf_ab("x", "A=1", "A=2", rounds=1, cooldown_s=7))
    assert one.count("rec") == 4 and one.count("cool 7") == 3 and one[0] == "rec" and one[-1] == "rec", one
    two = run_experiment(tmp_path, lambda e: e.tool_perf_ab("x", "A=1", "A=2", rounds=2, cooldown_s=7))
    assert two.count("rec") == 8 and two.count("cool 7") == 7, two
    assert all(a != b for a, b in zip(two, two[1:])), "a pause between any two recordings, never two in a row"


def test_sweep_cooldown(tmp_path):
    events = run_experiment(tmp_path, lambda e: e.tool_perf_sweep("s", "dim", [10, 20, 30], rounds=2, cooldown_s=2))
    assert events.count("rec") == 6 and events.count("cool 2") == 5 and events[0] == "rec" and events[-1] == "rec", events


def test_zero_cooldown_pauses_never(tmp_path):
    events = run_experiment(tmp_path, lambda e: e.tool_perf_baseline_record("b", count=3))
    assert events == ["rec", "rec", "rec"], events
    events = run_experiment(tmp_path, lambda e: e.tool_perf_ab("x", "A=1", "A=2", cooldown_s=0))
    assert not any(x.startswith("cool") for x in events), events


def test_bad_cooldown_is_refused_before_recording(tmp_path):
    from metal_gpu_trace import paths
    seen = []
    for call in (lambda e: e.tool_perf_baseline_record("b", cooldown_s=601), lambda e: e.tool_perf_ab("x", "", "", cooldown_s="x"),
                 lambda e: e.tool_perf_sweep("s", "dim", [1, 2], cooldown_s=-1)):
        try:
            seen.append(run_experiment(tmp_path, call))
        except paths.ToolError as error:
            assert "cooldown_s" in str(error)
        else:
            raise AssertionError("must be refused")
    assert seen == []


def test_cooldown_in_schema():
    from metal_gpu_trace import registry
    for tool in ("perf_baseline", "perf_experiment"):
        assert "cooldown_s" in registry.TOOLS[tool][1]["properties"], tool
    for tool in registry.TOOLS:
        if tool not in ("perf_baseline", "perf_experiment"):
            assert "cooldown_s" not in registry.TOOLS[tool][1].get("properties", {}), tool


def test_cancelled_cooldown_starts_no_next_recording(tmp_path):
    """A cancel during the rest ends the experiment with the pause's error: the next recording never starts."""
    from metal_gpu_trace import paths, recording
    for call in (lambda e: e.tool_perf_baseline_record("b", count=3, cooldown_s=5), lambda e: e.tool_perf_ab("x", "", "", cooldown_s=5),
                 lambda e: e.tool_perf_sweep("s", "dim", [1, 2, 3], cooldown_s=5)):
        events = []

        def cancelled(seconds):
            raise paths.ToolError("cancelled while cooling down")
        try:
            run_experiment(tmp_path, lambda e, call=call: (recording.__dict__.update(cooldown=cancelled), call(e)), events)
        except paths.ToolError as error:
            assert "cancelled while cooling down" in str(error)
        else:
            raise AssertionError("must end with the cancel")
        assert events == ["rec"], f"no recording starts after the cancel: {events}"


def test_one_recording_has_no_pause(tmp_path):
    events = run_experiment(tmp_path, lambda e: e.tool_perf_baseline_record("b", count=1, cooldown_s=60))
    assert events == ["rec"], events


def test_finish_leaves_the_runs_folder_alone_while_another_recording_runs(tmp_path):
    """Another recording's .trace is written into the runs folder as it goes: pruning then could delete it."""
    from metal_gpu_trace import config, recording
    out = tmp_path / "runs"
    out.mkdir()
    saved = config.OUT, config.LOCK, config.MAX_DISK_MB
    config.OUT, config.LOCK, config.MAX_DISK_MB = out, tmp_path / "lock", 1
    try:
        (out / "live.trace").write_bytes(b"x" * (2 * 2**20))
        config.LOCK.mkdir()
        (config.LOCK / "pid").write_text(str(os.getpid()))  # a live process holds the recording lock
        got = recording.finish({}, out / "cur.json", None, None)
        assert (out / "live.trace").exists() and "retention" not in got, got
        (config.LOCK / "pid").unlink()
        got = recording.finish({}, out / "cur.json", None, None)
        assert not (out / "live.trace").exists() and got["retention"]["removed"] == 1, got
    finally:
        config.OUT, config.LOCK, config.MAX_DISK_MB = saved


def test_finish_refreshes_the_common_block_with_the_layer(tmp_path):
    """`common` is built before the layer is known; finish adds the layer and rebuilds it, so it names the layer."""
    from metal_gpu_trace import metrics, recording
    summary = {"schema_version": 3, "gpu": {}}
    summary["common"] = metrics.common_block(summary)
    assert summary["common"]["api"]["translation_layer"] == "unknown"
    got = recording.finish(summary, tmp_path / "r.json", {"none": "native Windows"}, None)
    assert got["common"]["api"]["translation_layer"] == "native"
    assert json.loads((tmp_path / "r.json").read_text())["common"]["api"]["translation_layer"] == "native"


def test_finish_does_not_add_common_to_an_older_summary(tmp_path):
    from metal_gpu_trace import recording
    assert "common" not in recording.finish({"schema_version": 2, "gpu": {}}, tmp_path / "old.json", None, None)


def test_readme_states_the_deadline_the_code_uses():
    """The README's deadline for a recording through the server is the one `deadline` computes (limit 2)."""
    from metal_gpu_trace import recording
    assert (recording.deadline(1), recording.deadline(1, True)) == (15 + 180, 55 + 180)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "15 s per recorded second plus 180" in readme and "10 s per recorded second" not in readme


def test_first_progress_message_says_read_back_only_off_windows():
    """Windows has no read-back, so its first progress line does not promise one (limit 8)."""
    from metal_gpu_trace import recording
    assert recording.worst_case_message(630, windows=False) == "recording: up to 630 s including read-back"
    assert recording.worst_case_message(630, windows=True) == "recording: up to 630 s"


def test_daemon_architecture_empty_or_null_is_an_absent_key():
    """A daemon that answers with null, empty or blank architectures, or a block that is not an object, adds no key:
    never the text "None" and never an error."""
    from metal_gpu_trace import perf_record_windows as prw
    for payload in ({"cpu_architecture": None, "gpu_architecture": None}, {"cpu_architecture": "", "gpu_architecture": " "},
                    {"cpu": None, "gpu": None, "ram": None}, {"cpu": [], "gpu": "x", "ram": 3},
                    {"cpu_architecture": 5, "gpu_architecture": {"a": 1}}, {}):
        device = {"platform": "Windows"}
        prw._enrich_device_with_hw_daemon(device, payload)
        assert device == {"platform": "Windows"}, (payload, device)
    device = {}
    prw._enrich_device_with_hw_daemon(device, {"cpu_architecture": " Zen 2 ", "gpu_architecture": None,
                                              "gpu": {"adapter_name": "AMD (Vega 6 / GCN 5.0)"}})
    assert device == {"cpu_architecture": "Zen 2", "gpu_architecture": "Vega 6 / GCN 5.0"}, device


def test_graphics_api_comes_from_the_loaded_modules():
    """graphics_api() names the runtime from the graphics DLLs a process holds (d3d12 beats d3d11, d3d9, vulkan and OpenGL)
    and the translation layer from where they were loaded from; an empty or unreadable list is `unknown`, never a guess."""
    from metal_gpu_trace import perf_record_windows as prw
    sysdir = {"d3d11.dll": True, "dxgi.dll": True}
    assert prw.graphics_api([("d3d11.dll", True), ("dxgi.dll", True)]) == {"runtime": "d3d11", "translation_layer": None}
    assert prw.graphics_api([("d3d11.dll", True), ("d3d12.dll", True)])["runtime"] == "d3d12"  # 11on12 loads both
    assert prw.graphics_api([("D3D9.DLL", True)])["runtime"] == "d3d9"
    assert prw.graphics_api([("vulkan-1.dll", True)])["runtime"] == "vulkan"
    assert prw.graphics_api([("opengl32.dll", True)])["runtime"] == "opengl"
    assert prw.graphics_api([("vulkan-1.dll", True), ("d3d11.dll", False), ("dxgi.dll", False)]) == {"runtime": "d3d11", "translation_layer": "dxvk"}
    assert prw.graphics_api([("d3d12.dll", False), ("dxgi.dll", False), ("vulkan-1.dll", True)]) == {"runtime": "d3d12", "translation_layer": "vkd3d-proton"}
    assert prw.graphics_api([("kernel32.dll", True)]) == {"runtime": "unknown", "translation_layer": None}
    assert prw.graphics_api([]) == {"runtime": "unknown", "translation_layer": None}
    assert prw.graphics_api(None) == {"runtime": "unknown", "translation_layer": None}  # the list could not be read
    assert sysdir  # the names are lower-cased before they are compared


def test_gpu_engine_counters_give_the_program_and_the_others():
    """parse_gpu_engines() sums typeperf's `GPU Engine` utilization by pid; gpu_noise() flags a recording when the other
    processes used NOISY_EXTERNAL_PCT points or more of the GPU; no sample, or a header without rows, gives None."""
    from metal_gpu_trace import perf_record_windows as prw
    header = ('"(PDH-CSV 4.0)","\\\\PC\\GPU Engine(pid_10_luid_0x0_0x1_phys_0_eng_0_engtype_3D)\\Utilization Percentage",'
              '"\\\\PC\\GPU Engine(pid_10_luid_0x0_0x1_phys_0_eng_1_engtype_Copy)\\Utilization Percentage",'
              '"\\\\PC\\GPU Engine(pid_20_luid_0x0_0x1_phys_0_eng_0_engtype_3D)\\Utilization Percentage"')
    text = "\n" + header + '\n"11/17/2026 22:27:58.556","40.5","2.0","30.0"\n\nExiting, please wait...   The command completed successfully.\n'
    assert prw.parse_gpu_engines(text) == {10: 42.5, 20: 30.0}, prw.parse_gpu_engines(text)
    assert prw.parse_gpu_engines("") == {} and prw.parse_gpu_engines(header) == {} and prw.parse_gpu_engines("garbage") == {}
    noisy = prw.gpu_noise([{10: 50.0, 20: 30.0}, {10: 60.0, 20: 20.0}], 10)
    assert noisy == {"flag": True, "process_busy_pct": 55.0, "external_pct": 25.0, "samples": 2}, noisy
    assert prw.gpu_noise([{10: 50.0, 20: 5.0}], 10)["flag"] is False
    assert prw.gpu_noise([{10: 50.0}], 10)["external_pct"] == 0.0  # alone on the GPU
    assert prw.gpu_noise([], 10) is None


def test_daemon_bus_width_must_be_a_positive_number():
    """A bus width that is a bool, text, blank, an object or not positive is absent: no `bus True-bit`."""
    from metal_gpu_trace import perf_record_windows as prw
    for bad in (True, "   ", "None", {"a": 1}, 0, -64, None):
        device = {}
        prw._enrich_device_with_hw_daemon(device, {"ram": {"memory_bus_width_bits": bad}})
        assert device == {}, (bad, device)
    device = {}
    prw._enrich_device_with_hw_daemon(device, {"ram": {"memory_bus_width_bits": 128}})
    assert device == {"gpu_architecture": "bus 128-bit"}, device


def test_daemon_output_that_is_not_utf8_is_invalid_json_not_missing(tmp_path):
    """Bytes that are not text come back as `invalid_json` (the daemon answered, badly), not `missing`."""
    if sys.platform == "win32":
        return  # the fake daemon is a shell script
    from metal_gpu_trace import perf_record_windows as prw
    exe = tmp_path / "daemon.sh"
    exe.write_text("#!/bin/sh\nprintf '\\377\\376'\n")
    exe.chmod(0o755)
    assert prw.daemon_info(exe) == (None, "invalid_json")


def test_daemon_that_does_not_answer_says_why_without_its_path(tmp_path):
    """`--system-info` that times out, prints no JSON, a JSON that is not an object, nothing, or exits non-zero says
    a short reason in the device block; the daemon's path is never in it."""
    from metal_gpu_trace import perf_record_windows as prw
    exe = tmp_path / "secret-dir" / "hw_daemon.exe"
    exe.parent.mkdir()
    exe.write_text("x")

    def answer(stdout="", code=0, error=None):
        def run(*args, **kwargs):
            if args[0][1:] != ["--system-info"]:  # platform and ctypes may spawn their own commands
                return real_run(*args, **kwargs)
            if error:
                raise error
            return subprocess.CompletedProcess(args[0], code, stdout, "")
        return run

    cases = [(answer(error=subprocess.TimeoutExpired("d", 1)), "timeout"), (answer("{broken"), "invalid_json"),
             (answer("[1]"), "invalid_json"), (answer(""), "missing"), (answer("{}", code=3), "missing"),
             (answer(error=OSError("no")), "missing")]
    saved = real_run = prw.subprocess.run
    try:
        for run, reason in cases:
            prw.subprocess.run = run
            device = prw.collect_device_info(daemon_path=exe)
            assert device["daemon_info_error"] == reason, (reason, device)
            assert "secret-dir" not in json.dumps(device), device
        prw.subprocess.run = answer('{"cpu_architecture": "Zen 2"}')
        device = prw.collect_device_info(daemon_path=exe)
        assert device["cpu_architecture"] == "Zen 2" and "daemon_info_error" not in device, device
    finally:
        prw.subprocess.run = saved
    assert "daemon_info_error" not in prw.collect_device_info(daemon_path=tmp_path / "none.exe")  # no daemon: not an error


def test_daemon_names_are_configurable():
    """METAL_TRACE_DAEMON_NAMES lists other file names to look for; a name with a path in it is ignored."""
    from metal_gpu_trace import perf_record_windows as prw
    saved = os.environ.get("METAL_TRACE_DAEMON_NAMES")
    os.environ["METAL_TRACE_DAEMON_NAMES"] = "other.exe, ../evil.exe,,sub/x.exe, .., ., a\\b.exe"
    try:
        names = {c.name for c in prw.daemon_candidates()}
    finally:
        if saved is None:
            os.environ.pop("METAL_TRACE_DAEMON_NAMES")
        else:
            os.environ["METAL_TRACE_DAEMON_NAMES"] = saved
    assert names == {"other.exe"}, names


def test_daemon_output_over_a_megabyte_is_invalid_json(tmp_path):
    """A hardware report is a few KB: a daemon that prints more than 1 MB is not answering with one."""
    if sys.platform == "win32":
        return  # the fake daemon is a shell script
    from metal_gpu_trace import perf_record_windows as prw
    exe = tmp_path / "daemon.sh"
    exe.write_text("#!/bin/sh\nhead -c 1100000 /dev/zero | tr '\\0' 'a'\n")
    exe.chmod(0o755)
    assert prw.daemon_info(exe) == (None, "invalid_json")


@posix_only("ps")
def test_process_running_skips_the_recorders_own_processes():
    """perf_attach's wait counts a program as running by the rule perf_record.sh attaches with, whatever its name holds."""
    from unittest import mock
    from metal_gpu_trace import recording
    from test_sampling import HELPER_LINES
    for helper, line in HELPER_LINES:
        listed = subprocess.CompletedProcess([], 0, stdout=f"  999 {line}\n")
        with mock.patch.object(recording.subprocess, "run", return_value=listed):
            assert recording.process_running(line) is not helper, line


@slow
@posix_only("the program to wait for is a #!/bin/sh script, found through ps")
def test_attach_waits_for_the_program(tmp_path):
    """wait_s makes perf_attach wait for a program that starts late, fails clearly when none appears, and refuses a value
    outside 0 to 120; a cancel ends the wait."""
    import threading
    from metal_gpu_trace import call_context, paths, recording
    token = f"late-{os.getpid()}-{time.monotonic_ns()}"
    for bad in (-1, 121, "5", True):
        try:
            recording.tool_perf_attach("x", token, wait_s=bad)
            raise AssertionError(f"wait_s={bad!r} must be refused")
        except paths.ToolError as error:
            assert "wait_s" in str(error), error
    started = time.monotonic()
    try:
        recording.wait_for_process(token, 1.2)
        raise AssertionError("nothing runs under that name")
    except paths.ToolError as error:
        assert "within 1.2 s" in str(error), error
    assert 1.0 <= time.monotonic() - started < 6
    program = tmp_path / token
    program.write_text("#!/bin/sh\nsleep 30\n")
    program.chmod(0o755)
    proc = []  # in a group of its own, so the finally below stops the script's sleep with it
    timer = threading.Timer(0.6, lambda: proc.append(subprocess.Popen([str(program)], start_new_session=True)))
    timer.start()
    try:
        recording.wait_for_process(token, 10)  # returns once the program runs
        assert proc and proc[0].poll() is None
    finally:
        timer.cancel()
        for p in proc:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
    cancel = threading.Event()
    cancel.set()
    call_context.RUN.cancel = cancel
    try:
        recording.wait_for_process(token, 10)
        raise AssertionError("a cancelled wait must fail")
    except paths.ToolError as error:
        assert "cancelled" in str(error), error
    finally:
        call_context.RUN.cancel = None


def test_finish_remembers_the_run_for_the_resource_link(tmp_path):
    """Both engines end in finish(), which notes the run it wrote: worker.call turns that into the resource_link of
    perf_record's reply (a call that records nothing leaves none)."""
    from metal_gpu_trace import call_context, config, recording, registry, worker
    from metal_gpu_trace import metal_trace_mcp  # noqa: F401  (configures protocol and worker)
    saved, config.OUT = config.OUT, tmp_path
    original = registry.BRANCHES["perf_record"]

    def record(label):
        return recording.finish({"gpu": {"frames": 100}}, tmp_path / f"{label}_20260101-000000.json", {"none": "x"}, "light")
    registry.BRANCHES["perf_record"] = (record, original[1], original[2])
    try:
        reply = worker.call("perf_record", {"label": "viaengine"})
        assert [c["type"] for c in reply["content"]] == ["text", "resource_link"], reply
        assert reply["content"][1]["uri"] == "metal-trace://runs/viaengine_20260101-000000", reply
        assert (tmp_path / "viaengine_20260101-000000.json").is_file()
        assert call_context.RUN.last_run == "viaengine_20260101-000000"
    finally:
        registry.BRANCHES["perf_record"] = original
        call_context.RUN.last_run = None
        config.OUT = saved


def test_finish_adds_the_detected_layer_without_paths(tmp_path):
    """finish() writes detected.layer_kind from the layer and the variable names, and no value or path of the program's
    environment reaches the summary."""
    from metal_gpu_trace import config, recording
    saved, config.OUT = config.OUT, tmp_path
    try:
        summary = {"schema_version": 3, "layer": {"wine": "w", "wine_version": None, "dlls": {}, "program_env": ""}}
        got = recording.finish(summary, tmp_path / "r.json", summary["layer"], None,
                               context_extra={"env_keys": ["MULLION_DIAG", "LOG"]})
        assert got["detected"]["layer_kind"]["value"] == "mullion", got["detected"]
        assert got["detected"]["layer_kind"]["basis"] == ["env:MULLION_DIAG"], got["detected"]
        assert "/Users" not in json.dumps(got["detected"]) and json.loads((tmp_path / "r.json").read_text())["detected"]
    finally:
        config.OUT = saved


def test_screenshots_catalogue_and_recording(tmp_path):
    """Catalogue marks shots only on patched bgfx workloads/examples; perf_record refuses shots elsewhere and sets
    BGFX_FIXED_DT, BGFX_SHOT_FRAMES and BGFX_SHOT_DIR when supported, moving shots into <run>.shots."""
    from metal_gpu_trace import config, paths, recording, screenshots, workloads
    assert workloads.supports_shots("drawstress")
    entry = config.WORKLOADS["bgfx-examples"]
    assert set(entry["shots"]) < set(entry["examples"]), "each scene that takes screenshots is one of the examples"
    # the pictures of six change from run to run; 32-particles starts with no particles
    assert set(entry["examples"]) - set(entry["shots"]) == {
        "08-update", "10-font", "24-nbody", "26-occlusion", "32-particles", "37-gpudrivenrendering", "41-tess"}
    assert all(workloads.supports_shots("bgfx-examples", ex) for ex in entry["shots"])
    assert not workloads.supports_shots("bgfx-examples", "24-nbody") and not workloads.supports_shots("bgfx-examples")
    assert not workloads.supports_shots("godot")
    listed = {row["name"]: row for row in workloads.tool_workload_list()["workloads"]}
    assert [len(screenshots.check_rects(listed[n]["shots_ignore"])) for n in ("drawstress", "bgfx-examples")] == [2, 1]
    assert "shots_ignore" not in listed["godot"] and listed["bgfx-examples"]["shots"] == entry["shots"]
    lags = {(name, api): workloads.shot_lag(name, api) for name in ("drawstress", "bgfx-examples")
            for api in config.WORKLOADS[name]["apis"]}
    assert {key for key, lag in lags.items() if lag} == {("drawstress", "d3d12"), ("bgfx-examples", "d3d12")}, lags

    for bad in ([], [0], [-1], [True], [1] * 9, "120"):
        try:
            recording.check_screenshots(bad)
            raise AssertionError(bad)
        except paths.ToolError:
            pass

    try:
        recording.tool_perf_record("x", workload="godot", api="mtl", screenshots=[120])
        raise AssertionError("godot must refuse screenshots")
    except paths.ToolError as error:
        assert "supports shots: drawstress, bgfx-examples" in str(error), error

    try:
        recording.tool_perf_record("x", workload="bgfx-examples", example="24-nbody", api="mtl", screenshots=[120])
        raise AssertionError("an example whose picture varies must refuse screenshots")
    except paths.ToolError as error:
        assert "does not support 24-nbody" in str(error) and "01-cubes" in str(error), error
    for unknown in (None, "99-nope"):
        assert workloads.shots_refusal("bgfx-examples", unknown).startswith("pass example, one that supports shots: 01-cubes, "), unknown

    seen = {}
    saved_out, saved_run, saved_replace = config.OUT, recording.run_recording, pathlib.Path.replace

    def held(*_):
        raise PermissionError(13, "held")

    config.OUT = tmp_path

    def fake_run(label, seconds, wine, prefix, workdir, command, program_env="", *args, shots=None, shot_dir=None, shot_lag=0, **kw):
        seen["env"] = program_env
        seen["shots"] = shots
        for n in seen["write"]:
            (shot_dir / f"frame-{n}.png").write_bytes(b"png %d" % n)
        return recording.finish({"gpu": {"frames": 120}}, tmp_path / f"{label}_20260101-000000.json",
                                {"none": "native"}, "light", shots=shots, shot_dir=shot_dir, shot_lag=shot_lag)

    recording.run_recording = fake_run
    try:
        cases = [
            ("all", [120, 600], {"dir": "all_20260101-000000.shots", "frames": [120, 600]}, True),
            ("partial", [120], {"dir": "partial_20260101-000000.shots", "frames": [120], "missing": [600]}, True),
            ("none", [], {"frames": [], "missing": [120, 600],
                          "reason": "the program saved no PNG: it ended before those frames, or its build predates the shots patch"}, False),
        ]
        for label, write_frames, want, expect_dir in cases:
            seen["write"] = write_frames
            got = recording.record_run(label, 10, "native", tmp_path, tmp_path, ["/bin/true"], "", shots=[120, 600])
            assert "BGFX_FIXED_DT=0.016" in seen["env"]
            assert "BGFX_SHOT_FRAMES=120,600" in seen["env"]
            assert "BGFX_SHOT_DIR=" in seen["env"]
            assert got["screenshots"] == want, (label, got["screenshots"])
            assert (tmp_path / f"{label}_20260101-000000.shots").is_dir() is expect_dir, label
            assert "common" not in got or "screenshots" not in got["common"]

        # a renderer one frame late is asked for the next frame, and each picture takes the number asked for
        for label, asked, write_frames, frames in (("late", [121, 120], [121, 122], [121, 120]), ("cut", [120, 121], [121], [120])):
            seen["write"] = write_frames
            got = recording.record_run(label, 10, "native", tmp_path, tmp_path, ["/bin/true"], "", shots=asked, shot_lag=1)
            assert f"BGFX_SHOT_FRAMES={','.join(str(n + 1) for n in asked)}" in seen["env"], seen
            assert got["screenshots"]["frames"] == frames, got["screenshots"]
            saved = {p.name: p.read_bytes() for p in (tmp_path / got["screenshots"]["dir"]).iterdir()}
            assert saved == {f"frame-{n}.png": b"png %d" % (n + 1) for n in frames}, saved

        # a file another program holds: the recording is kept, and no picture is passed off as another frame
        seen["write"] = [121, 122]
        pathlib.Path.replace = held
        got = recording.record_run("held", 10, "native", tmp_path, tmp_path, ["/bin/true"], "", shots=[120, 121], shot_lag=1)
        assert got["screenshots"]["frames"] == [] and got["screenshots"]["missing"] == [120, 121], got["screenshots"]
        assert got["screenshots"]["reason"].endswith("numbers asked for: held"), got["screenshots"]

        spaced = tmp_path / "Application Support"
        try:
            recording.shot_dir_for([spaced, tmp_path / "with space"])
            raise AssertionError("whitespace-only bases must raise ToolError")
        except paths.ToolError as error:
            assert "spaces" in str(error), error
    finally:
        config.OUT, recording.run_recording, pathlib.Path.replace = saved_out, saved_run, saved_replace


def test_record_run_sets_app_events_env_and_cleans_up(tmp_path):
    """record_run sets METAL_TRACE_APP_EVENTS in program_env and removes its private folder in finally."""
    from metal_gpu_trace import app_events, config, recording
    seen = {}

    def fake_run(label, seconds, wine, prefix, workdir, command, program_env="", *args, **kw):
        seen["env"] = program_env
        seen["events_file"] = kw.get("events_file")
        assert seen["events_file"] is not None and seen["events_file"].parent.is_dir()
        return {}

    saved = recording.run_recording, config.OUT
    recording.run_recording, config.OUT = fake_run, tmp_path
    try:
        recording.record_run("ev", 1, "native", "-", str(tmp_path), ["prog"])
    finally:
        recording.run_recording, config.OUT = saved
    assert f"{app_events.ENV}={seen['events_file']}" in seen["env"], seen
    assert not seen["events_file"].parent.exists(), "events folder must be removed after record_run"


def test_background_load_check():
    """check keeps one to three distinct kinds in cpu, memory, disk order, and refuses anything else."""
    from metal_gpu_trace import background_load, paths
    for value, want in ((None, []), ([], []), (["disk"], ["disk"]), (["disk", "cpu"], ["cpu", "disk"]),
                        (["memory", "disk", "cpu"], ["cpu", "memory", "disk"])):
        assert background_load.check(value) == want, value
    for bad in (["cpu", "cpu"], ["gpu"], ["cpu", "memory", "disk", "cpu"], "cpu", {"cpu": 1}, [1], 7, [["cpu"]]):
        try:
            background_load.check(bad)
            raise AssertionError(bad)
        except paths.ToolError as error:
            assert "cpu, memory, disk" in str(error), error


@slow
def test_background_load_children_report_and_stop(tmp_path):
    """Each kind starts a real child; stop returns its numbers, can be called again, and leaves no child alive."""
    from metal_gpu_trace import background_load
    os.environ[background_load.DISK_MIB_ENV] = "16"
    try:
        handle = background_load.start(["cpu", "memory", "disk"])
    finally:
        del os.environ[background_load.DISK_MIB_ENV]
    pids = [proc.pid for _, proc in handle.children]
    time.sleep(3.0)  # a busy CI runner can take over 1 s to start a child and fill its 256 MiB of buffers
    got = background_load.stop(handle)
    assert got["cpu"]["workers"] >= 1, got
    assert got["memory"]["mib_s"] > 0 and got["disk"]["mib_s"] > 0, got
    assert background_load.stop(handle) == got
    assert all(not _alive(pid) for pid in pids), pids


@slow
@posix_only("ps reads the child's CPU time")
def test_background_load_ends_with_the_recording_window(tmp_path):
    """Given seconds, a child stops loading when they are up, so the minutes of read-back after a recording run unloaded;
    its numbers still come back at stop, measured over the loaded seconds only."""
    from metal_gpu_trace import background_load
    handle = background_load.start(["memory"], seconds=0.5)
    time.sleep(2.0)
    _, proc = handle.children[0]
    cpu = _cpu_seconds(proc.pid)
    time.sleep(1.0)
    idle = _cpu_seconds(proc.pid) - cpu
    got = background_load.stop(handle)
    assert idle < 0.2, idle
    assert got["memory"]["mib_s"] > 0, got


def _cpu_seconds(pid):
    out = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True, check=True).stdout.strip()
    parts = [float(x) for x in out.replace("-", ":").split(":")]
    return sum(value * 60 ** i for i, value in enumerate(reversed(parts)))


def test_background_load_refuses_bad_input_before_any_child():
    """start checks kinds and seconds itself, so a bad value never spawns a child that exits at once; stop takes anything."""
    from metal_gpu_trace import background_load, paths
    for kinds, seconds in [(["gpu"], None), ("memory", None), (["cpu"], 0), (["cpu"], -1), (["cpu"], float("nan")),
                           (["cpu"], float("inf")), (["cpu"], 86400), (["cpu"], "abc"), (["cpu"], True)]:
        try:
            background_load.start(kinds, seconds)
            raise AssertionError((kinds, seconds))
        except paths.ToolError:
            pass
    for handle in ("x", 1, {}, None):
        assert background_load.stop(handle) == {}, handle


def test_background_load_failing_midway_stops_the_started_children():
    """Any error while starting, not only OSError, stops the children already running."""
    from metal_gpu_trace import background_load
    real, spawned = subprocess.Popen, []

    def flaky(*args, **kwargs):
        if len(spawned) == 2:
            raise ValueError("third spawn")
        spawned.append(real(*args, **kwargs))
        return spawned[-1]
    background_load.subprocess.Popen = flaky
    try:
        try:
            background_load.start(["memory", "disk", "cpu"])
            raise AssertionError("the failure must come out")
        except ValueError:
            pass
    finally:
        background_load.subprocess.Popen = real
    assert all(proc.poll() is not None for proc in spawned), [proc.pid for proc in spawned]


def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


@posix_only("the holder is killed with SIGKILL")
def test_background_load_dies_with_a_killed_parent(tmp_path):
    """A parent that is SIGKILLed cannot stop its load, so the children end by themselves when their stdin pipe closes."""
    import signal
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); from metal_gpu_trace import background_load as b; "
            "h = b.start(['cpu', 'memory', 'disk']); print(*[p.pid for _, p in h.children], flush=True); time.sleep(60)")
    holder = subprocess.Popen([sys.executable, "-I", "-c", code, str(ROOT / "src")], stdout=subprocess.PIPE, text=True)
    try:
        pids = [int(x) for x in holder.stdout.readline().split()]
        assert pids and all(_alive(pid) for pid in pids)
    finally:
        os.kill(holder.pid, signal.SIGKILL)
        holder.wait()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(_alive(pid) for pid in pids):
        time.sleep(0.1)
    alive = [pid for pid in pids if _alive(pid)]
    for pid in alive:
        os.kill(pid, signal.SIGKILL)
    assert not alive, alive


def test_a_failing_recording_still_stops_the_load(tmp_path):
    """record starts the load before the recording and stops it when the recording raises; a good one hands it to finish."""
    from metal_gpu_trace import preflight, recording
    started, stopped, seen = [], [], {}
    saved = preflight.check, recording.loadgen.start, recording.loadgen.stop, recording.record_run

    def fake_run(*args, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("boom")
    preflight.check = lambda **kw: None
    recording.loadgen.start = lambda kinds, seconds: started.append((kinds, seconds)) or "handle"
    recording.loadgen.stop = lambda handle: stopped.append(handle) or {}
    recording.record_run = fake_run
    try:
        try:
            recording.record("x", 5, "native", "-", ".", ["p"], load_kinds=["cpu", "disk"])
            raise AssertionError("the failure must come out")
        except RuntimeError:
            pass
    finally:
        preflight.check, recording.loadgen.start, recording.loadgen.stop, recording.record_run = saved
    assert started == [(["cpu", "disk"], 5 + recording.LOAD_MARGIN_S)] and stopped == ["handle"] and seen["load"] == ("handle", ["cpu", "disk"]), (started, stopped, seen)


def test_finish_writes_the_load_into_the_summary(tmp_path):
    """finish stops the load before writing: the summary lists the kinds, each child's numbers and `common.background_load`."""
    from metal_gpu_trace import recording
    saved = recording.loadgen.stop
    recording.loadgen.stop = lambda handle: {"cpu": {"workers": 6}, "disk": {"mib_s": 812.5}}
    try:
        got = recording.finish({"gpu": {"frames": 100}, "common": {}}, tmp_path / "r.json", None, None, load=("h", ["cpu", "disk"]))
    finally:
        recording.loadgen.stop = saved
    assert got["background_load"] == {"kinds": ["cpu", "disk"], "children": {"cpu": {"workers": 6}, "disk": {"mib_s": 812.5}}}, got
    assert got["common"]["background_load"] == ["cpu", "disk"], got["common"]
    plain = recording.finish({"gpu": {"frames": 100}, "common": {}}, tmp_path / "s.json", None, None)
    assert "background_load" not in plain and plain["common"]["background_load"] == [], plain

@slow
@macos_only
def test_memory_faults_reach_xctrace_in_attach_and_launch(tmp_path):
    """perf_record and perf_attach with memory_faults=True add --instrument "Virtual Memory Trace" to xctrace, in the
    attach mode too (it used to drop PERF_INSTRUMENTS); a non-boolean is refused before anything starts."""
    from metal_gpu_trace import config, paths, recording
    stubs, out = tmp_path / "stubs", tmp_path / "runs"
    stubs.mkdir()
    out.mkdir()
    calls = tmp_path / "calls"
    # an xctrace that notes its arguments, one per line, and writes no trace: the run then fails, which is fine here
    (stubs / "xcrun").write_text("#!/bin/zsh\n[[ $1 == --find ]] && { echo $0; exit 0 }\n"
                                 f"[[ $2 == record ]] && print -l -- $@ >> {calls}\nexit 0\n")
    (stubs / "xcrun").chmod(0o755)
    program = unique_program(tmp_path, "vmfaults")
    running = subprocess.Popen(["sleep", "30"])  # the program perf_attach finds by pid
    saved = config.OUT, os.environ["PATH"], config.LOCK, os.environ.get("PERF_MIN_FREE_GB")
    config.OUT, config.LOCK = out, tmp_path / "recording.lock"
    os.environ["PATH"], os.environ["PERF_MIN_FREE_GB"] = f"{stubs}:{saved[1]}", "0"
    try:
        for call in (lambda: recording.tool_perf_attach("vm", str(running.pid), seconds=1, memory_faults=True),
                     lambda: recording.tool_perf_record("vm", str(program), seconds=1, wine="native", memory_faults=True)):
            try:
                call()
            except paths.ToolError:
                pass
        try:
            recording.tool_perf_attach("vm", str(running.pid), seconds=1, memory_faults="yes")
            raise AssertionError("a non-boolean memory_faults must be refused")
        except paths.ToolError as error:
            assert "memory_faults" in str(error), error
    finally:
        running.kill()
        running.wait()
        config.OUT, os.environ["PATH"], config.LOCK = saved[:3]
        if saved[3] is None:
            os.environ.pop("PERF_MIN_FREE_GB", None)
        else:
            os.environ["PERF_MIN_FREE_GB"] = saved[3]
    lines = calls.read_text().splitlines()
    records = "\n".join(lines).split("xctrace\nrecord\n")[1:]
    assert len(records) == 2, lines
    for args, mode in zip(records, ("--attach", "--launch")):
        args = args.splitlines()
        assert mode in args and "Virtual Memory Trace" in args, args
        assert args[args.index("Virtual Memory Trace") - 1] == "--instrument", args


def test_attach_refuses_a_blank_process():
    """perf_attach refuses an empty or blank process before anything starts: an empty name matches every command line,
    so the script would attach to whatever process started last."""
    from metal_gpu_trace import paths, recording
    for process in ("", "   ", None):
        try:
            recording.tool_perf_attach("blank", process, seconds=1)
            raise AssertionError(f"{process!r} must be refused")
        except paths.ToolError as error:
            assert "process" in str(error), error


def test_perf_record_sh_refuses_a_blank_attach_name(tmp_path):
    """perf_record.sh in attach mode exits 2 on an empty or blank name, before it locks or records anything."""
    env = dict(os.environ, PERF_OUT=str(tmp_path), PERF_LOCK=str(tmp_path / "lock"))
    for name in ("", "  "):
        done = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "blank", "1", "attach", "-", "-", name],
                              env=env, capture_output=True, text=True, timeout=30)
        assert done.returncode == 2 and "attach to" in done.stderr, done
        assert not (tmp_path / "lock").exists(), list(tmp_path.iterdir())


@posix_only("a #!/bin/sh stub stands in for memory_pressure")
def test_hold_memory_pressure_reads_what_memory_pressure_says(tmp_path):
    """hold_memory_pressure returns once memory_pressure is stable, and fails at once with a message that names the
    cause when memory_pressure runs out of memory to allocate (it then idles instead of exiting)."""
    from metal_gpu_trace import config, paths, recording
    cases = (  # what the stub prints, then the outcome
        ("CMD: Allocating pages to go from 77% to 40% percent free\nStable at percent free: 40\n", None),
        ("CMD: Allocating pages to go from 77% to 25% percent free...\nRun out of allocable memory\n",
         "could not take the Mac down to 25% free (it started at 77%)"),
    )
    saved = config.MEMORY_PRESSURE
    try:
        for i, (said, error) in enumerate(cases):
            stub = tmp_path / f"memory_pressure{i}"
            stub.write_text(f"#!/bin/sh\ncat <<'EOF'\n{said}EOF\nexec sleep 60\n")
            stub.chmod(0o755)
            config.MEMORY_PRESSURE = [str(stub)]
            start = time.monotonic()
            try:
                proc = recording.hold_memory_pressure(40 if error is None else 25, 5, wait_s=30)
            except paths.ToolError as err:
                assert error is not None and error in str(err), (i, err)
            else:
                assert error is None, i
                proc.terminate()
                proc.wait()
            assert time.monotonic() - start < 10, (i, "waited for the timeout instead of reading the output")
        config.MEMORY_PRESSURE = [str(tmp_path / "missing")]
        try:
            recording.hold_memory_pressure(40, 5, wait_s=1)
        except paths.ToolError as err:
            assert "not available" in str(err), err
        else:
            raise AssertionError("a missing memory_pressure must be refused")
    finally:
        config.MEMORY_PRESSURE = saved


@macos_only
def test_a_launched_program_starts_through_the_shell_not_by_name(tmp_path):
    """xctrace has LaunchServices start what it launches, and LaunchServices can start another app of the same name
    instead (a Wine wrapper bundle named after an .exe did, and the run had no GPU work): perf_record.sh launches
    /bin/sh, which execs the program. A DYLD_ variable, which /bin/sh drops, keeps the direct launch. zsh goes first: it
    undoes the SIGTERM that xctrace leaves ignored."""
    from metal_gpu_trace import config, paths, recording
    stubs, out = tmp_path / "stubs", tmp_path / "runs"
    stubs.mkdir()
    out.mkdir()
    calls = tmp_path / "calls"
    # an xctrace that notes its arguments, one per line, and writes no trace: the run then fails, which is fine here
    (stubs / "xcrun").write_text("#!/bin/zsh\n[[ $1 == --find ]] && { echo $0; exit 0 }\n"
                                 f"[[ $2 == record ]] && print -l -- $@ >> {calls}\nexit 0\n")
    (stubs / "xcrun").chmod(0o755)
    program = unique_program(tmp_path, "launched")
    saved = config.OUT, os.environ["PATH"], config.LOCK, os.environ.get("PERF_MIN_FREE_GB")
    config.OUT, config.LOCK = out, tmp_path / "recording.lock"
    os.environ["PATH"], os.environ["PERF_MIN_FREE_GB"] = f"{stubs}:{saved[1]}", "0"
    try:
        for env in ("", "DYLD_INSERT_LIBRARIES=/x.dylib"):
            try:
                recording.tool_perf_record("ln", str(program), seconds=1, wine="native", args="-w 1", env=env)
            except paths.ToolError:
                pass
    finally:
        config.OUT, os.environ["PATH"], config.LOCK = saved[:3]
        if saved[3] is None:
            os.environ.pop("PERF_MIN_FREE_GB", None)
        else:
            os.environ["PERF_MIN_FREE_GB"] = saved[3]
    records = calls.read_text().split("xctrace\nrecord\n")[1:]
    launched = [r.splitlines()[r.splitlines().index("--launch") + 2:] for r in records]
    assert launched == [["/bin/zsh", "-fc", 'trap - TERM; exec "$@"', "zsh", "/bin/sh", "-c", 'exec "$@"', "sh", str(program.resolve()), "-w", "1"],
                        [str(program.resolve()), "-w", "1"]], launched


@slow
@darwin_only
def test_a_program_is_asked_to_close_before_xctrace_kills_it(tmp_path):
    """xctrace starts a program with SIGTERM ignored and kills it at its time limit, so what it was saving was lost: the
    script asks it to close after `seconds`. One that saves for 1.5 s ends by itself, and one that does nothing about
    SIGTERM ends at once. The moment it was asked is noted for perf_report.py, also for a #! script, whose process has its
    shell's name and is left to xctrace; a program that had ended by then has none."""
    stubs, out, calls, saved = tmp_path / "stubs", tmp_path / "runs", tmp_path / "calls", tmp_path / "saved"
    stubs.mkdir()
    out.mkdir()
    # an xctrace that does as Apple's: it says when it records, ends when the program does and kills it at the limit
    (stubs / "xcrun").write_text(f"""#!{sys.executable}
import glob, os, signal, subprocess, sys, time
args = sys.argv[1:]
if args[0] == "--find":
    print(sys.argv[0]); sys.exit(0)
if args[1] == "export":
    sys.exit("Document Missing Template Error")
def as_apple_does():
    os.setpgrp(); signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(1)
started = time.monotonic()
child = subprocess.Popen(args[args.index("--launch") + 2:], preexec_fn=as_apple_does)
subprocess.run(["notifyutil", "-p", args[args.index("--notify-tracing-started") + 1]], check=True)
try:
    child.wait(timeout=int(args[args.index("--time-limit") + 1].rstrip("s")))
except subprocess.TimeoutExpired:
    child.kill(); child.wait()
noted = len(glob.glob({str(out)!r} + "/*.closing"))
open({str(calls)!r}, "a").write(f"{{child.returncode}} {{time.monotonic() - started:.1f}} {{noted}}\\n")
""")
    (stubs / "xcrun").chmod(0o755)
    source = tmp_path / "closing.c"
    source.write_text("#include <fcntl.h>\n#include <signal.h>\n#include <unistd.h>\nstatic volatile sig_atomic_t asked;\n"
                      "static void ask(int s) { (void)s; asked = 1; }\nint main(int argc, char **argv) {\n"
                      "  if (argv[1][0] == 'e') return 0;\n  if (argv[1][0] == 's') signal(SIGTERM, ask);\n"
                      "  for (int i = 0; i < 600 && !asked; i++) usleep(100000);\n  usleep(1500000);\n"
                      "  close(open(argv[argc - 1], O_CREAT | O_WRONLY, 0600));\n  return 0;\n}\n")
    program = tmp_path / f"cl-{secrets.token_hex(4)}"
    subprocess.run(["cc", "-o", str(program), str(source)], check=True)
    script = tmp_path / "script.sh"
    script.write_text(f"#!/bin/sh\nexec {program} nothing {saved}\n")
    script.chmod(0o755)
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(tmp_path / "lock"), PERF_MIN_FREE_GB="0", PATH=f"{stubs}:{os.environ['PATH']}")
    try:
        for how in ("saves", "nothing", "ends", "script"):
            run = script if how == "script" else program
            done = subprocess.run(["zsh", str(PKG / "perf_record.sh"), "close", "2", "native", "-", str(tmp_path), str(run), how,
                                   str(saved)], env=env, capture_output=True, text=True, timeout=60)
            assert saved.exists() == (how == "saves"), (how, done)
            saved.unlink(missing_ok=True)
    finally:
        stop_all(program)
    ended = [line.split() for line in calls.read_text().splitlines()]
    assert [(code, noted) for code, _, noted in ended] == [("0", "1"), (str(-signal.SIGTERM), "1"), ("0", "0"),
                                                         (str(-signal.SIGKILL), "1")], ended
    assert 3 <= float(ended[0][1]) < 6.5 and 2 <= float(ended[1][1]) < 5 and float(ended[2][1]) < 2, ended


@slow
@macos_only
def test_watch_keeps_a_window_and_stops_on_the_programs_watchdog_row(tmp_path):
    """watch=true records with xctrace's ring buffer (--window 30s) and, once the program writes a `watchdog` row to
    METAL_TRACE_APP_EVENTS, stops xctrace with SIGINT about 1 s later instead of waiting out `seconds`; the disk guard
    counts the window, not the 600 s wait. Without watch, no window and no early stop. The disk is a stub with 30 GB
    free: enough for the 30 s window (26 GB), far short of the wait (482 GB), on any Mac the suite runs on."""
    from metal_gpu_trace import config, paths, preflight, recording
    stubs, out = tmp_path / "stubs", tmp_path / "runs"
    stubs.mkdir()
    out.mkdir()
    # perf_record.sh reads `df -k`, preflight free_gb(): both see the same 30 GB
    (stubs / "df").write_text('#!/bin/sh\nprintf "Filesystem 1024-blocks Used Available\\nstub 0 0 %d\\n" $((30 * 1048576))\n')
    (stubs / "df").chmod(0o755)
    saved_free = preflight.free_gb
    calls = tmp_path / "calls"
    # an xctrace that notes its arguments, starts what follows --launch -- with the --env pairs, and records until
    # SIGINT (a watched run) or its --time-limit; Python, because a shell's background job cannot trap SIGINT
    (stubs / "xcrun").write_text(f"""#!{sys.executable}
import os, signal, subprocess, sys
args = sys.argv[1:]
if args[0] == "--find":
    print(sys.argv[0]); sys.exit(0)
log = open({str(calls)!r}, "a")
log.write(" ".join(args) + "\\n"); log.flush()
env = dict(os.environ, **dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--env"))
child = subprocess.Popen(args[args.index("--launch") + 2:], env=env)
def stop(*_):
    log.write("SIGINT\\n"); log.flush(); child.kill(); sys.exit(0)
signal.signal(signal.SIGINT, stop)
try:
    child.wait(timeout=int(args[args.index("--time-limit") + 1].rstrip("s")))
except subprocess.TimeoutExpired:
    child.kill()
""")
    (stubs / "xcrun").chmod(0o755)
    program = unique_program(tmp_path, "watched")
    program.write_text('#!/bin/sh\nprintf "unix_ms,kind,label\\n" >> "$METAL_TRACE_APP_EVENTS"\nsleep 1\n'
                       'echo "$(date +%s)000,watchdog,boom" >> "$METAL_TRACE_APP_EVENTS"\nexec sleep 15\n')
    # the summary reads no row from a file without its header, so neither may the stop
    headless = unique_program(tmp_path, "headless")
    headless.write_text('#!/bin/sh\necho "$(date +%s)000,watchdog,boom" >> "$METAL_TRACE_APP_EVENTS"\nexec sleep 15\n')
    headless.chmod(0o755)
    saved = config.OUT, os.environ["PATH"], config.LOCK, os.environ.get("PERF_MIN_FREE_GB")
    config.OUT, config.LOCK = out, tmp_path / "recording.lock"
    os.environ["PATH"] = f"{stubs}:{saved[1]}"
    os.environ.pop("PERF_MIN_FREE_GB", None)
    took = {}
    try:
        preflight.free_gb = lambda folder: 30
        for name, run, seconds, watch in (("watch", program, 600, True), ("plain", program, 3, False),
                                          ("headless", headless, 3, True)):
            started = time.monotonic()
            try:
                recording.tool_perf_record("wd", str(run), seconds=seconds, wine="native", watch=watch)
            except paths.ToolError:
                pass  # the stub writes no trace
            took[name] = time.monotonic() - started
    finally:
        config.OUT, os.environ["PATH"], config.LOCK = saved[:3]
        preflight.free_gb = saved_free
        if saved[3] is not None:
            os.environ["PERF_MIN_FREE_GB"] = saved[3]
    lines = calls.read_text().splitlines()
    assert lines[0].startswith("xctrace record --window 30s ") and lines[1] == "SIGINT", lines
    assert "--window" not in lines[2] and lines[3].startswith("xctrace record --window 30s ") and len(lines) == 4, lines
    assert took["watch"] < 15, f"the watchdog row stopped the run after {took['watch']:.1f} s"
    for bad in ("yes", 1):
        try:
            recording.tool_perf_record("wd", str(program), wine="native", watch=bad)
            raise AssertionError(bad)
        except paths.ToolError as error:
            assert "true or false" in str(error)


def test_crash_block_reads_the_programs_reports(tmp_path):
    """crash_block finds the program's crash report in config.CRASH_REPORTS from the summary's pid and recording
    time, waits for a late report only when the program ended on a crash signal, and gives None when the summary lacks
    a pid it can trust; crash_text names the first crash for an error message."""
    import test_crash_reports as ips
    from metal_gpu_trace import config, recording
    saved = config.CRASH_REPORTS, recording.CRASH_WAIT_S
    config.CRASH_REPORTS, recording.CRASH_WAIT_S = tmp_path, 0
    try:
        summary = {"process": {"name": "game", "pid": str(ips.PID), "termination-reason": "SIGSEGV"},
                   "started_unix_ms": ips.START_MS, "duration_s": 30.0}
        ips.write(tmp_path, "game.ips", ips.report())
        block = recording.crash_block(summary)
        assert block["count"] == 1 and block["reports"][0]["image"] == "libdxmt.dylib", block
        assert recording.crash_text(block) == ("; game crashed at 3.0 s: EXC_BAD_ACCESS (SIGSEGV) in libdxmt.dylib"
                                               " (dxmt::Present)"), recording.crash_text(block)
        for bad in ({"pid": None}, {"pid": "12x"}, {"pid": "1" * 11}, {"pid": 4100}):
            broken = summary | {"process": summary["process"] | bad}
            assert recording.crash_block(broken) is None, bad
        assert recording.crash_block(summary | {"started_unix_ms": None}) is None
        assert recording.crash_text(None) == "" and recording.crash_text({"count": 0, "reports": []}) == ""
    finally:
        config.CRASH_REPORTS, recording.CRASH_WAIT_S = saved


def test_wine_crash_text_names_the_first_exception():
    """wine_crash_text turns the summary's wine_crash block into the clause of the no-GPU-work error, and gives "" without
    a block it can read."""
    from metal_gpu_trace import recording

    def block(*entries):
        return {"source": "wine_log", "count": len(entries), "reports": list(entries)}

    said = "; Wine reported an unhandled exception in the program or another process of its Wine: "
    frozen = "; its debugger keeps that process frozen until the recording ends"
    cases = [(block({"exception": "page fault", "access": "write"}), said + "page fault (write)" + frozen),
             (block({"exception": "unimplemented function", "function": "d3d12.dll.6"}, {"exception": "page fault"}),
              said + "unimplemented function (d3d12.dll.6)" + frozen),
             (block({"exception": "exception", "code": "0xc0000409"}), said + "exception (0xc0000409)" + frozen),
             (block({"exception": "stack overflow"}), said + "stack overflow" + frozen),
             (None, ""), (block(), ""), ("page fault", ""), ({"reports": None}, "")]
    for caught, text in cases:
        assert recording.wine_crash_text(caught) == text, (caught, recording.wine_crash_text(caught))


@slow
@macos_only
def test_a_wine_launch_keeps_wines_own_lines_for_wine_crash(tmp_path):
    """Under Wine perf_record.sh passes the program's stderr through a filter that keeps only Wine's own lines, in
    <run>.wine.log, so a program that prints a lot cannot fill the disk; a validation run keeps its .validation.log
    instead, and a native launch keeps neither. A failed run leaves no file behind, the pipe included. The pipe is
    made in the temporary folder: the runs folder may be on a disk that holds none (exFAT refuses mkfifo)."""
    from metal_gpu_trace import config
    stubs, out, wine, temp = tmp_path / "stubs", tmp_path / "runs", tmp_path / "wine", tmp_path / "temp"
    for folder in (stubs, out, wine / "bin", temp):
        folder.mkdir(parents=True)
    seen = tmp_path / "seen"
    (stubs / "mkfifo").write_text(f"""#!/bin/sh
case "$1" in {out}/*) echo "mkfifo: $1: Operation not supported" >&2; exit 1;; esac
exec /usr/bin/mkfifo "$@"
""")
    # an xctrace that, like the real one, sends what it launches to --target-stdout when told to, then notes what the
    # run kept (the filter writes as it reads: polled for up to 5 s)
    (stubs / "xcrun").write_text(f"""#!{sys.executable}
import glob, subprocess, sys, time
args = sys.argv[1:]
if args[0] == "--find":
    print(sys.argv[0]); sys.exit(0)
if args[1] == "record":
    target = args[args.index("--target-stdout") + 1] if "--target-stdout" in args else None
    with open(target or "/dev/null", "w") as sink:
        subprocess.run(args[args.index("--launch") + 2:], stdout=sink, stderr=subprocess.DEVNULL if target else None)
    under_wine = any(arg.endswith("/bin/wine") for arg in args)
    for _ in range(50):  # the filter also creates the file at its own pace
        kept = target or (glob.glob({str(out)!r} + "/*.wine.log") or [None])[0]
        if open(kept).read() if kept else not under_wine:
            break
        time.sleep(0.1)
    with open({str(seen)!r}, "a") as note:
        note.write(f"{{kept.rsplit('.', 2)[-2] if kept else 'none'}} {{open(kept).read() if kept else ''}}|")
""")
    crash = "wine: Unhandled page fault at address 1 (thread 0024), starting debugger..."
    (wine / "bin" / "wine").write_text(f"#!/bin/sh\necho chatty\necho 'err:chatty' >&2\nprintf 'loading... {crash}\\n' >&2\n")
    (wine / "bin" / "wineserver").write_text("#!/bin/sh\nexit 0\n")
    program = unique_program(tmp_path, "native")
    for stub in (stubs / "xcrun", stubs / "mkfifo", wine / "bin" / "wine", wine / "bin" / "wineserver"):
        stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "PERF_OUT": str(out), "PERF_MIN_FREE_GB": "0",
           "PERF_LOCK": str(tmp_path / "recording.lock"), "METAL_TRACE_PYTHON": sys.executable, "TMPDIR": f"{temp}/"}
    script = str(config.PACKAGE_DIR / "perf_record.sh")
    for mode, extra in ((str(wine), ""), (str(wine), "MTL_SHADER_VALIDATION=1"), ("native", "")):
        target = "game.exe" if mode != "native" else str(program)
        subprocess.run(["zsh", script, "w", "1", mode, str(tmp_path), str(tmp_path), target],
                       env={**env, "PERF_ENV": extra}, capture_output=True, timeout=60)
    assert seen.read_text().split("|")[:3] == [f"wine loading... {crash}\n", f"validation chatty\nerr:chatty\nloading... {crash}\n",
                                               "none "], seen.read_text()
    assert not list(out.iterdir()), "a run without a trace leaves no file behind"
    assert not list(temp.glob("*.stderr")), "nor its pipe"


def mach_o(cputype):
    return b"\xcf\xfa\xed\xfe" + cputype.to_bytes(4, "little") + bytes(24)


def pe32(path, machine=0x14C):
    path.write_bytes(b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0" + machine.to_bytes(2, "little") + bytes(18 + 224))
    return path


def test_every_process_is_recorded_only_for_a_32bit_program_under_an_arm64_wine(tmp_path):
    """A Wine built for arm64 opens a 32-bit program as another process: only then PERF_FOLLOW asks perf_record.sh to
    record every process, whatever the server's own environment says."""
    from metal_gpu_trace import config, paths, recording, run_identity
    arm, intel = 0x0100000C, 0x01000007
    fat = lambda *types: b"\xca\xfe\xba\xbe" + len(types).to_bytes(4, "big") + b"".join(t.to_bytes(4, "big") + bytes(16) for t in types)
    wine = tmp_path / "wine"
    (wine / "bin").mkdir(parents=True)
    x86, x64 = pe32(tmp_path / "x86.exe"), pe32(tmp_path / "x64.exe", 0x8664)
    assert not run_identity.runs_on_arm64(wine), "no wine there"
    saved = config.PACKAGE_DIR, config.OUT, os.environ.get("PERF_FOLLOW")
    config.PACKAGE_DIR, config.OUT = tmp_path / "package", tmp_path
    config.PACKAGE_DIR.mkdir()
    (config.PACKAGE_DIR / "perf_record.sh").write_text('echo "follow=${PERF_FOLLOW:-no}" >&2\nexit 1\n')
    os.environ["PERF_FOLLOW"] = "1"
    try:
        for header, program, where, expected in (
                (mach_o(arm), x86, wine, "1"), (fat(intel, arm), x86, wine, "1"), (mach_o(arm), x64, wine, "no"),
                (mach_o(intel), x86, wine, "no"), (fat(intel), x86, wine, "no"), (b"#!/bin/sh\n", x86, wine, "no"),
                (mach_o(arm), x86, "native", "no"), (mach_o(arm), x86, "attach", "no")):
            (wine / "bin" / "wine").write_bytes(header)
            try:
                recording.run_recording("follow", 1, where if isinstance(where, str) else str(where), str(tmp_path), str(tmp_path),
                                        [str(program)], layer={"none": "x"})
                raise AssertionError("the script failed")
            except paths.ToolError as error:
                assert str(error).endswith(f"follow={expected}"), (header, program.name, where, error)
    finally:
        config.PACKAGE_DIR, config.OUT = saved[:2]
        os.environ.pop("PERF_FOLLOW") if saved[2] is None else os.environ.update(PERF_FOLLOW=saved[2])


def follow_stubs(tmp_path, seconds=15, records=20, program="sleep 3 & echo \"child $!\" >> $LOG; wait"):
    """Returns the command and environment of a PERF_FOLLOW recording with stand-ins for xctrace, Wine and the report, and
    the file where each writes what it was asked."""
    stubs, out, wine = tmp_path / "stubs", tmp_path / "out", tmp_path / "wine"
    for folder in (stubs, out, wine / "bin"):
        folder.mkdir(parents=True)
    log = tmp_path / "log"
    (stubs / "xcrun").write_text(f"""#!/bin/zsh
echo "xctrace $*" >> {log}
name=${{@[(i)--notify-tracing-started]}}; name=${{@[name+1]}}; trace=${{@[(i)--output]}}; trace=${{@[trace+1]}}
mkdir -p $trace; trap 'echo stopped >> {log}; exit 0' INT
sleep 1; echo recording >> {log}; notifyutil -p $name
for i in {{1..{records * 5}}}; do sleep 0.2; done
""")
    (wine / "bin" / "wine").write_text(f"""#!/bin/zsh
echo "wine $* prefix=$WINEPREFIX mine=$MINE $$" >> {log}
LOG={log}
{program}
""")
    (wine / "bin" / "wineserver").write_text(f"#!/bin/zsh\necho wineserver $* >> {log}\n")
    python = stubs / "python"  # the report's arguments, without an Instruments trace to read
    python.write_text(f"""#!/bin/zsh
[[ "$*" == *perf_report.py* ]] && {{ echo "report $*" >> {log}; exit 0 }}
exec {sys.executable} "$@"
""")
    for path in (stubs / "xcrun", python, wine / "bin" / "wine", wine / "bin" / "wineserver"):
        path.chmod(0o755)
    env = dict(os.environ, PERF_OUT=str(out), PERF_LOCK=str(tmp_path / "lock"), PERF_MIN_FREE_GB="0", PERF_FOLLOW="1",
               TMPDIR=str(tmp_path), PERF_ENV="MINE=yes", METAL_TRACE_PYTHON=str(python), PATH=f"{stubs}:{os.environ['PATH']}")
    return ["zsh", str(PKG / "perf_record.sh"), "follow", str(seconds), str(wine), str(tmp_path / "prefix"), str(tmp_path),
            "/games/Game.exe", "-x"], env, log


@slow
@darwin_only
def test_a_program_that_wine_hands_to_another_process_is_followed(tmp_path):
    """With PERF_FOLLOW the program starts after the recording does, with its variables, and the report gets the pids of
    its process group: the launched one, which only waits, and the one that draws. The recording ends with the program."""
    command, env, log = follow_stubs(tmp_path)
    proc = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
    lines = log.read_text().splitlines()
    assert proc.returncode == 0, (proc, lines)
    kinds = [line.split()[0] for line in lines]
    assert kinds == ["xctrace", "recording", "wine", "child", "stopped", "wineserver", "report"], lines
    assert "--all-processes" in lines[0] and "--launch" not in lines[0]
    assert f"/games/Game.exe -x prefix={tmp_path / 'prefix'} mine=yes" in lines[2]
    pids = lines[-1].split("--pids=")[1].split()[0].split(",")
    assert {lines[2].split()[-1], lines[3].split()[1]} <= set(pids) and lines[-1].endswith("--arguments=/games/Game.exe -x"), lines
    assert not (tmp_path / "lock").exists()


@slow
@darwin_only
def test_a_followed_program_that_ends_at_once_or_after_the_recording(tmp_path):
    """One that dies at once still gives the report its pid; one that outlives the time limit leaves xctrace to save."""
    for case, options, stopped in (("dies", {"program": "exit 1"}, True), ("outlives", {"seconds": 4, "records": 7, "program": "sleep 6"}, False)):
        (tmp_path / case).mkdir()
        command, env, log = follow_stubs(tmp_path / case, **options)
        proc = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
        lines = log.read_text().splitlines()
        wine = next(line for line in lines if line.startswith("wine "))
        assert proc.returncode == 0 and ("stopped" in lines) == stopped, (case, proc, lines)
        assert wine.split()[-1] in lines[-1].split("--pids=")[1].split()[0].split(","), (case, lines)


@slow
@darwin_only
def test_a_followed_recording_stopped_by_hand_leaves_nothing_running(tmp_path):
    for sent, code in ((signal.SIGTERM, 143), (signal.SIGINT, 130)):
        (tmp_path / sent.name).mkdir()
        _stop_by_hand(tmp_path / sent.name, sent, code)


def _stop_by_hand(tmp_path, sent, code):
    command, env, log = follow_stubs(tmp_path, program="sleep 60 & echo \"child $!\" >> $LOG; wait")
    proc = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    limit = time.monotonic() + 30
    while not (child := re.search(r"^child (\d+)\n", log.read_text() if log.exists() else "", re.M)) and time.monotonic() < limit:
        time.sleep(0.1)
    proc.send_signal(sent)
    assert proc.wait(timeout=20) == code
    time.sleep(0.5)
    left = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout.splitlines()
    assert not [line for line in left if str(tmp_path / "stubs" / "xcrun") in line or line.split()[0] == child[1]]
    assert "wineserver -k" in log.read_text() and "report" not in log.read_text()
    assert not (tmp_path / "lock").exists() and not (files := list((tmp_path / "out").iterdir())), files


def test_reread_asks_for_what_the_recording_asked_for(tmp_path):
    """The Instruments added to a recording and its WINEDLLPATH reach the reading again, its leftover logs go once it is
    read, and a reading that fails leaves no half-written result behind."""
    from metal_gpu_trace import config, paths, reread
    saved = config.OUT, config.LOCK, config.PACKAGE_DIR
    (tmp_path / "perf_report.py").write_text(
        "import os, sys, pathlib\nout = pathlib.Path(sys.argv[5], sys.argv[3] + '.json')\n"
        "out.write_text(os.environ.get('PERF_INSTRUMENTS', '') + '|' + os.environ.get('WINEDLLPATH', '') + '|'\n"
        "               + str(pathlib.Path(sys.argv[5], '.recording', 'pid').is_file()))\n"
        "sys.exit('broken' if sys.argv[3] == 'broken' else 0)\n")
    config.OUT, config.LOCK, config.PACKAGE_DIR = tmp_path, tmp_path / ".recording", tmp_path
    leftovers = (".validation.log", ".wine.log", ".modules.txt", ".closing")
    try:
        for run in ("a", "broken"):
            (tmp_path / f"{run}.trace").mkdir()
            (tmp_path / f"{run}.reread").write_text("native\0-\x000\0Metal GPU Counters\0/dlls\0")
            for suffix in leftovers:
                (tmp_path / f"{run}{suffix}").write_text("x")
        reread.reread("a")
        assert (tmp_path / "a.json").read_text() == "Metal GPU Counters|/dlls|True"  # read while holding the lock
        assert not [s for s in leftovers if (tmp_path / f"a{s}").exists()] and not config.LOCK.exists()
        try:
            reread.reread("broken")
            raise AssertionError("a failed reading was taken as good")
        except paths.ToolError as error:
            assert "could not be read and stays: broken" in str(error), error
        assert not (tmp_path / "broken.json").exists() and not config.LOCK.exists()
        assert all((tmp_path / f"broken{s}").exists() for s in (*leftovers, ".reread", ".trace"))
    finally:
        config.OUT, config.LOCK, config.PACKAGE_DIR = saved


def test_a_kept_recording_is_not_mistaken_for_another_file(tmp_path):
    """A runs folder from elsewhere cannot use a .reread to overwrite or delete baselines.json or panel.json, and the
    disk limit removes older traces but never the only copy of a recording that is still unread."""
    from metal_gpu_trace import config, paths, reread, retention, run_delete
    saved = config.OUT, config.LOCK
    config.OUT, config.LOCK = tmp_path, tmp_path / ".recording"
    try:
        for name in ("baselines", "panel"):
            (tmp_path / f"{name}.json").write_text("{}")
            (tmp_path / f"{name}.reread").write_text("native\0-\x000\0\0\0")
            (tmp_path / f"{name}.trace").mkdir()
            for call in (lambda n=name: reread.reread(n), lambda n=name: run_delete.tool_perf_runs_delete([n], dry_run=False)):
                try:
                    call()
                    raise AssertionError(f"{name} was taken as a run")
                except paths.ToolError:
                    assert (tmp_path / f"{name}.json").read_text() == "{}"
    finally:
        config.OUT, config.LOCK = saved
    out = tmp_path / "quota"
    for run in ("unread_1", "read_1"):
        (out / f"{run}.trace").mkdir(parents=True)
        (out / f"{run}.trace" / "data").write_bytes(b"x" * 2**20)
    (out / "unread_1.reread").write_text("")
    (out / "read_1.json").write_text("{}")
    retention.prune_to_quota(out, 0, "current")
    assert (out / "unread_1.trace").is_dir() and not (out / "read_1.trace").exists()
