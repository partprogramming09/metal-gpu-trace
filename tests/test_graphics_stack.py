"""Tests of graphics_stack.py: the layers between a program and Metal, told by the files it had loaded."""
import json
from unittest import mock

from support import PKG  # noqa: F401  puts src/ on sys.path

from metal_gpu_trace import analysis_compare, graphics_stack, mac_probes, metrics, run_identity, sampler

OWN = {"d3d12.dll": b"wined3d", "d3d11.dll": b"wined3d", "d3d9.dll": b"wined3d", "dxgi.dll": b"wined3d", "opengl32.dll": b"-", "winevulkan.dll": b"-"}
MVK, KK, WINEMETAL = ("lib/libMoltenVK.dylib", b"-"), ("lib/kk/libvulkan_kosmickrisp.dylib", b"-"), "lib/wine/aarch64-unix/winemetal.so"
VULKAN = ("lib/wine/aarch64-unix/winevulkan.so", b"-")


def wine_at(tmp_path, files=()):
    """Writes an arm64 Wine with its own DLLs and `files` ((path in it, content) pairs), and returns its folder."""
    wine = tmp_path / "wine"
    for name, code in [*((f"lib/wine/aarch64-windows/{n}", c) for n, c in OWN.items()), ("lib/wine/aarch64-unix/ntdll.so", b"-"), *files]:
        path = wine / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"MZ.." + code + b"..")
    return wine


def said(name, kind="builtin", folder="system32", wine_pid="0020:", at="00006FA182E00000"):
    where = name if ":" in name else f"C:\\windows\\{folder}\\{name}"
    return wine_pid + '0024:trace:loaddll:build_module Loaded L"' + where.replace("\\", "\\\\") + f'" at {at}: {kind}'


def seen(tmp_path, mapped=(), log=(), files=(), dll_path="", pid=7, name="game.exe"):
    """Returns the graphics_api of a Wine program that maps `mapped` (paths in the Wine) and whose Wine said `log`."""
    wine = wine_at(tmp_path, files)
    run = tmp_path / "run_20261229-010000"
    (tmp_path / "run_20261229-010000.modules.txt").write_text(f"7\t{name}\n" + "".join(f"7\t{wine / m}\n" for m in mapped) + f"8\t{wine}/lib/wine/aarch64-windows/d3d9.dll\n")
    (tmp_path / "run_20261229-010000.wine.log").write_text("" if log is None else "\n".join([said("C:\\game\\game.exe", "native"), *log]))
    return graphics_stack.read(run, pid, {"PERF_WINE_DIR": str(wine), "PERF_WINE_PREFIX": str(tmp_path / "prefix"),
                                          "PERF_ENV": f"A=1 WINEDLLPATH={wine / dll_path}" if dll_path else ""})


def test_each_layer_is_told_by_its_code_and_not_by_its_name(tmp_path):
    """The chains seen with the real layers on 2026-12-29: DXMT and Mullion share every file name, and Wine loads MoltenVK by
    itself, which is no sign of Vulkan."""
    own, extra = "lib/wine/aarch64-windows/", "lib/x/aarch64-windows/"
    dxmt, mullion = (WINEMETAL, b"DXMT_LOG"), (WINEMETAL, b"MULLION_LOG DXMT_")
    cases = {
        "dxmt": ([WINEMETAL, MVK[0]], [said("d3d11.dll"), said("DXGI.DLL")], [dxmt, MVK, (extra + "d3d11.dll", b"DXMT_")], "lib/x",
                 "d3d11 > dxmt > metal", "high"),
        "mullion": ([WINEMETAL, own + "d3d12.dll", own + "d3d12core.dll"], [], [mullion, (own + "d3d12.dll", b"thin"), (own + "d3d12core.dll", b"DXMT_ MULLION_")], "",
                    "d3d12 > mullion > metal", "high"),
        "proton": ([VULKAN[0], MVK[0], own + "d3d11.dll"], [said("d3d12.dll"), said("d3d12core.dll"), said("opengl32.dll")],
                   [VULKAN, MVK, (extra + "d3d12.dll", b"vkd3d-proton"), (extra + "d3d12core.dll", b"vkd3d-proton")], "lib/x",
                   "d3d12 > vkd3d-proton > vulkan > moltenvk > metal", "medium"),
        "kosmickrisp": ([VULKAN[0], KK[0]], [said("d3d9.dll")], [VULKAN, KK, (extra + "d3d9.dll", b"DXVK_")], "lib/x",
                        "d3d9 > dxvk > vulkan > kosmickrisp > metal", "high"),
        "wine": ([own + "d3d11.dll", own + "opengl32.dll", MVK[0]], [], [MVK], "", "d3d11 > wined3d > opengl > metal", "high"),
        "gptk": ([own + "d3d12.dll", "lib/external/D3DMetal.framework/Versions/A/D3DMetal"], [],
                 [(own + "d3d12.dll", b"D3DMetal"), ("lib/external/D3DMetal.framework/Versions/A/D3DMetal", b"-")], "", "d3d12 > d3dmetal > metal", "high"),
        "unknown": ([own + "d3d11.dll"], [], [(own + "d3d11.dll", b"a layer of tomorrow")], "", "d3d11 > unknown > metal", "low"),
        "idle d3d12": ([WINEMETAL, own + "d3d12.dll", own + "d3d11.dll"], [], [dxmt, (own + "d3d11.dll", b"DXMT_")], "", "d3d11 > dxmt > metal", "high"),
    }
    for case, (mapped, log, files, dll_path, chain, confidence) in cases.items():
        (tmp_path / case).mkdir()
        found = seen(tmp_path / case, mapped, log, files, dll_path)
        assert (" > ".join(found["chain"]), found["confidence"]) == (chain, confidence), (case, found)
        assert case != "dxmt" or "dxgi.dll" in found["files"], found
        assert str(tmp_path) not in json.dumps(found), "a summary holds no path"


def test_a_native_dll_beside_the_program_is_found(tmp_path):
    """A game that brings its own DXVK: Wine names it by its drive, and it is no builtin."""
    game = tmp_path / "prefix" / "drive_c" / "game"
    game.mkdir(parents=True)
    (game / "d3d9.dll").write_bytes(b"MZ DXVK_")
    found = seen(tmp_path, [VULKAN[0], MVK[0]], [said("C:\\game\\d3d9.dll", "native")], [VULKAN, MVK])
    assert found["chain"] == ["d3d9", "dxvk", "vulkan", "moltenvk", "metal"] and "d3d9.dll" in found["files"], found


def test_a_launcher_is_not_taken_for_its_game(tmp_path):
    """Both write to one log. Without Wine's process numbers, or a name to match, nothing says whose a DLL is."""
    files = [VULKAN, MVK, (WINEMETAL, b"DXMT_"), ("lib/wine/aarch64-windows/d3d11.dll", b"DXMT_"), ("lib/wine/aarch64-windows/d3d9.dll", b"DXVK_")]
    mapped = [VULKAN[0], MVK[0]]
    launcher = [said("Z:\\l\\launcher.exe", "native", wine_pid="0010:"), said("d3d11.dll", wine_pid="0010:"), said("winemetal.dll", wine_pid="0010:")]
    for case, program, chain, confidence in (("own", "Game.exe", "d3d9 > dxvk > vulkan > moltenvk > metal", "high"),
                                             ("nobody", "other.exe", "d3d9 > dxvk > vulkan > moltenvk > metal", "medium")):
        (tmp_path / case).mkdir()
        found = seen(tmp_path / case, mapped, [*launcher, said("d3d9.dll")], files, name=program)
        assert (" > ".join(found["chain"]), found["confidence"]) == (chain, confidence), (case, found)


def test_wines_own_direct3d_gives_way_to_the_one_put_there_to_draw(tmp_path):
    """A program on DXVK's Direct3D 9 that also loads Wine's 11, which it never draws with; and its companions are kept."""
    own = "lib/wine/aarch64-windows/"
    found = seen(tmp_path, [VULKAN[0], MVK[0], own + "d3d9.dll", own + "d3d11.dll", own + "opengl32.dll", own + "dxgi.dll"],
                 files=[VULKAN, MVK, (own + "d3d9.dll", b"DXVK_")])
    assert found["translation_layer"] == "dxvk" and found["also_loaded"] == ["d3d11"] and "dxgi.dll" in found["files"], found


def test_without_wines_word_the_answer_is_not_sure(tmp_path):
    assert seen(tmp_path, ["lib/wine/aarch64-windows/d3d11.dll", "lib/wine/aarch64-windows/opengl32.dll"], log=None)["confidence"] == "medium"


def test_a_32_bit_program_has_its_own_files(tmp_path):
    """It says system32 for a folder that is syswow64: only the length of the address tells."""
    system = tmp_path / "prefix/drive_c/windows"
    for folder, code in (("system32", b"64 DXMT_"), ("syswow64", b"the 32 DXMT_")):
        (system / folder).mkdir(parents=True)
        (system / folder / "dxgi.dll").write_bytes(code)
    found = seen(tmp_path, [WINEMETAL], [said("d3d11.dll", at="7AF60000"), said("dxgi.dll", "native", at="7AF00000")],
                 [(WINEMETAL, b"DXMT_"), ("lib/wine/i386-windows/d3d11.dll", b"DXMT_ of 32")])
    assert (found["files"]["d3d11.dll"]["bytes"], found["files"]["dxgi.dll"]["bytes"]) == (17, 12), found


def test_an_older_direct3d_built_on_a_newer_one_is_the_programs(tmp_path):
    """DXVK's Direct3D 8 loads its 9, and DXMT's 10 its 11: the program asked for the older one."""
    own = "lib/wine/aarch64-windows/"
    for old, new, code, below, chain in (("d3d8", "d3d9", b"DXVK_", [VULKAN, MVK], "d3d8 > dxvk > vulkan > moltenvk > metal"),
                                         ("d3d10core", "d3d11", b"DXMT_", [(WINEMETAL, b"DXMT_")], "d3d10 > dxmt > metal")):
        (tmp_path / old).mkdir()
        found = seen(tmp_path / old, [name for name, _ in below], [said(f"{old}.dll"), said(f"{new}.dll")], [*below, (f"{own}{old}.dll", code), (f"{own}{new}.dll", code)])
        assert (" > ".join(found["chain"]), found["also_loaded"]) == (chain, [new]), found


def test_names_outside_ascii(tmp_path):
    """Wine writes é as a backslash and 00e9, in the game's folder and in its name; macOS may give it in two pieces."""
    game = tmp_path / "prefix" / "drive_c" / "Pok\u00e9mon"
    game.mkdir(parents=True)
    (game / "d3d9.dll").write_bytes(b"MZ DXVK_")
    log = [said("d3d11.dll", wine_pid="0010:"), said("C:\\P\\Pok\u00e9.exe", "native").replace("\u00e9", "\\00e9"), said("C:\\Pok\u00e9mon\\d3d9.dll", "native").replace("\u00e9", "\\00e9")]
    found = seen(tmp_path, [VULKAN[0], MVK[0]], log, [VULKAN, MVK], name="Poke\u0301.exe")
    assert found["chain"][:2] == ["d3d9", "dxvk"] and found["confidence"] == "high" and "d3d11.dll" not in found["files"], found
    assert graphics_stack.plain("a\\\\00e9\\d83c\\df0a") == "a\\00e9\U0001f30a"


def test_native_programs(tmp_path):
    run = tmp_path / "n"
    for path, chain in (("", ["metal"]), ("/x/libMoltenVK.dylib", ["vulkan", "moltenvk", "metal"]), ("/a/libGLESv2.dylib", ["opengles", "angle", "metal"]),
                        ("/System/Library/Extensions/AppleMetalOpenGLRenderer.bundle/Contents/MacOS/AppleMetalOpenGLRenderer", ["opengl", "metal"])):
        (tmp_path / "n.modules.txt").write_text(f"7\t{path}\n")
        found = graphics_stack.read(run, "7", {"PERF_WINE_DIR": "native"})
        assert found["chain"] == chain and (found["confidence"] == "medium") == (chain[0] in ("metal", "vulkan")), (path, found)
    (tmp_path / "n.modules.txt").write_text("")
    assert graphics_stack.read(run, "7", {}) is None and graphics_stack.read(tmp_path / "none", "7", {}) is None, "nobody looked: no claim"


def test_the_sampler_asks_a_process_at_a_few_ages(tmp_path):
    maps, asked = ["/w/lib/libMoltenVK.dylib", "/w/lib/libMoltenVK.dylib", "/w/private/saves.dat"], []
    with mock.patch.object(mac_probes, "mapped_files", lambda pid: asked.append(pid) or (maps if pid == 7 else ["/usr/lib/dyld"])):
        modules = sampler.Modules(tmp_path / "m")
        for t in range(12):
            modules.look(t, None if t == 1 else [7, 9])
        modules.file.close()
    assert len(asked) == 2 * sum(age < 12 for age in modules.AGES), asked
    rows = (tmp_path / "m").read_text().splitlines()
    assert rows.count("7\t/w/lib/libMoltenVK.dylib") == 1 and "9\t" in rows and "saves" not in str(rows), rows


def test_the_sampler_makes_up_for_late_seconds_and_says_nothing_of_what_it_cannot_read(tmp_path):
    asked = []
    with mock.patch.object(mac_probes, "mapped_files", lambda pid: asked.append(pid) or ([] if pid == 1 else ["/usr/lib/dyld"])), \
            mock.patch.object(mac_probes, "command_line", lambda pid: "/p/wine C:\\\\My Games\\\\The Game.exe -x"):
        modules = sampler.Modules(tmp_path / "m")
        for t in (0, 3, 15, 16, 24, 41, 95, 160):
            modules.look(t, [1, 7])
        modules.file.close()
    assert asked.count(7) == 7, asked  # every one but second 0
    assert (tmp_path / "m").read_text() == "7\tThe Game.exe\n"


def test_the_stack_decides_the_layer_and_whether_two_runs_share_it():
    def run(layer, sha, driver=None):
        return {"layer": {"fingerprint": "f", "wine": "w", "wine_version": "1", "overrides": {}, "dlls": {}},
                "graphics_api": {"runtime": "d3d12", "translation_layer": layer, "driver": driver, "confidence": "high", "files": {"d3d12.dll": {"sha256": sha}}}}
    kinds = [metrics.layer_kind(run(layer, "a"))["value"] for layer in ("mullion", "vkd3d-proton", "wined3d")]
    assert kinds == ["mullion", "vkd3d", "wined3d"], kinds
    assert metrics.layer_kind({"layer": {"none": "x"}, "graphics_api": {"runtime": "vulkan", "translation_layer": None, "driver": "moltenvk"}})["value"] == "moltenvk"
    same, other = run_identity.layer_change(run("dxmt", "a"), run("dxmt", "a"), "a", "b"), run_identity.layer_change(run("dxmt", "a"), run("mullion", "b"), "a", "b")
    assert same["same"] and "loaded_differs" not in same and not other["same"] and other["loaded_differs"] == ["d3d12.dll"], (same, other)
    dxgi_a, dxgi_b, idle = run("dxmt", "a"), run("dxmt", "a"), run("dxmt", "a")
    dxgi_a["graphics_api"]["files"]["dxgi.dll"], dxgi_b["graphics_api"]["files"]["dxgi.dll"] = {"sha256": "1"}, {"sha256": "2"}
    assert not run_identity.layer_change(dxgi_a, dxgi_b, "a", "b")["same"]
    idle["layer"]["dlls"] = {"d3d11": {"builtin": {"sha256": "z"}}}
    answer = run_identity.layer_change(run("dxmt", "a"), idle, "a", "b")
    assert answer["same"] and answer["differs"] == ["d3d11"] and "not among the files" in answer["note"], answer
    old = {"layer": {"none": "x"}}
    new = {**old, "graphics_api": {"runtime": "vulkan", "translation_layer": None, "driver": "moltenvk"}}
    assert analysis_compare.setup_mismatch(old, new) == [], "an older version called it native"
    fields = [m["field"] for m in analysis_compare.setup_mismatch(run("vkd3d-proton", "a", "moltenvk"), run("vkd3d-proton", "a", "kosmickrisp"))]
    assert fields == ["graphics_api.driver"], fields


def test_an_old_run_of_an_arm64_wine_is_not_judged():
    """Its fingerprint was one for every layer: the same layer looked different from a new run's, and two layers the same."""
    def run(builtin, env="", version="1", **more):
        dlls = {"d3d11": {"builtin": builtin and {"sha256": builtin}, "prefix": None if builtin else {"sha256": "stand-in"}}}
        return {"layer": {"fingerprint": builtin or "old", "wine": "w", "wine_version": version, "overrides": {}, "dlls": dlls, "program_env": env},
                "common": {"api": {"runtime": "metal", "translation_layer": builtin or "old"}}, **more}
    new, other = run("a", "WINEDLLPATH=dxmt"), run("b", "WINEDLLPATH=dxvk")  # nobody could look at what they loaded
    new["layer"]["dll_path"], other["layer"]["dll_path"] = ["dxmt"], ["dxvk"]
    assert run_identity.layer_change(new, other, "a", "b")["same"] is False
    for old, unknown in ((run(None), True), (run("b", "WINEDLLPATH=dxmt"), True), (run("b"), False), (run(None, version="2"), False)):
        answer, fields = run_identity.layer_change(old, new, "a", "b"), analysis_compare.setup_mismatch(old, new)
        assert (answer["same"], answer.get("unknown_in")) == ((None, ["a"]) if unknown else (False, None)), answer
        assert ("api.translation_layer" in [f["field"] for f in fields]) != unknown, fields
    assert run_identity.layer_change(run(None), run(None), "a", "b")["unknown_in"] == ["a", "b"]


def test_a_direct3d_that_only_one_run_loaded_is_no_other_layer():
    def run(files, driver=None, layer="dxmt", d3d12="x", fingerprint="f"):
        return {"layer": {"fingerprint": fingerprint, "wine": "w", "wine_version": "1", "overrides": {}, "dll_path": [], "dlls": {"d3d12": {"builtin": {"sha256": d3d12}}}},
                "common": {"api": {"runtime": "metal", "translation_layer": fingerprint}},
                "graphics_api": {"translation_layer": layer, "driver": driver, "files": {name: {"sha256": sha} for name, sha in files.items()}}}
    eleven, both = {"d3d11.dll": "a"}, {"d3d11.dll": "a", "d3d12.dll": "x"}
    cases = ((run(eleven), run(both), True), (run(eleven), run(both, d3d12="y"), False), (run(eleven), run({"d3d11.dll": "b"}), False),
             (run(eleven, "moltenvk"), run(eleven, "kosmickrisp"), False), (run({"d3d9.dll": "a"}), run(eleven, layer="dxvk"), False),
             (run(eleven), run(eleven, d3d12="y", fingerprint="g"), True))
    for one, two, same in cases:
        answer = run_identity.layer_change(one, two, "a", "b")
        assert answer["same"] is same and ("loaded_differs" not in answer or not same), (one, two, answer)
        assert not same or analysis_compare.setup_mismatch(one, two) == [], "the two answers agree"


def test_an_old_stand_in_is_not_taken_for_a_layer():
    """DXMT put in Wine's own folder, with Wine's stand-in left in the prefix: older versions read the stand-in."""
    def run(builtin, prefix, new=False):
        return {"layer": {"fingerprint": f"{builtin}{prefix}{new}", "wine": "w", "wine_version": "1", "overrides": {}, "program_env": builtin if new else "",
                          "dlls": {"d3d11": {"builtin": builtin and {"sha256": builtin}, "prefix": {"sha256": prefix}, **({"prefix_is_builtin": True} if new else {})}},
                          **({"dll_path": []} if new else {})}}
    for one, two, same in ((run("dxmt", "stub"), run("dxmt", "stub", True), None), (run("dxmt", "stub"), run("other", "stub"), None),
                           (run("dxmt", "stub"), run("dxmt", "stub"), True), (run("dxmt", "stub"), run("third", "stub", True), False),
                           (run(None, "one"), run(None, "two"), False)):
        assert run_identity.layer_change(one, two, "a", "b")["same"] is same, (one, two)
    seen_a, seen_b = run("dxmt", "stub"), run("dxmt", "stub", True)
    for summary in (seen_a, seen_b):
        summary["graphics_api"] = {"translation_layer": "dxmt", "driver": None, "files": {"d3d11.dll": {"sha256": "dxmt"}}}
    assert run_identity.layer_change(seen_a, seen_b, "a", "b")["same"] is True, "what was loaded settles it"
    native = {"layer": {"none": "x", "program_env": "WINEDLLPATH=dxmt"}}
    assert run_identity.layer_change(native, native, "a", "b")["same"] is True
    answer = run_identity.layer_change(run("dxmt", "stub", True), run("dxmt", "stub"), "a", "b")
    assert answer["unknown_in"] == ["b"] and answer["program_env"], answer


def test_an_arm64_wine_and_its_dll_path_have_a_fingerprint_of_their_own(tmp_path):
    """Every layer of an arm64 Wine had one fingerprint: its DLLs were looked for in x86_64-windows, and the stand-in that
    Wine leaves in the prefix was taken for the DLL loaded."""
    wine = wine_at(tmp_path, [("lib/x/aarch64-windows/d3d11.dll", b"DXMT_")])
    system = tmp_path / "prefix/drive_c/windows/system32"
    system.mkdir(parents=True)
    (system / "d3d11.dll").write_bytes(b"\0" * 64 + b"Wine builtin DLL" + b"\0" * 32)
    plain, dxmt = (run_identity.layer_of(wine, tmp_path / "prefix", env) for env in ("", f"WINEDLLPATH={wine}/lib/x"))
    assert plain["fingerprint"] != dxmt["fingerprint"] and plain["dlls"]["d3d11"]["builtin"] == dxmt["dlls"]["d3d11"]["builtin"] != dxmt["dlls"]["d3d11"]["dll_path"], (plain, dxmt)
    for layer in ("dxvk", "mtld3d"):
        folder = wine / "lib" / layer / "aarch64-windows"
        folder.mkdir(parents=True)
        (folder / "d3d9.dll").write_bytes(layer.encode())
    dxvk, mtld3d = (run_identity.layer_of(wine, tmp_path / "prefix", f"WINEDLLPATH={wine}/lib/{layer}") for layer in ("dxvk", "mtld3d"))
    assert len({plain["fingerprint"], dxvk["fingerprint"], mtld3d["fingerprint"]}) == 3 and "d3d9" not in plain["dlls"], (dxvk, mtld3d)
    assert run_identity.layer_change({"layer": dxvk}, {"layer": mtld3d}, "a", "b")["differs"] == ["d3d9"]
    assert dxvk["dll_path"] == ["dxvk"] and metrics.layer_kind({"layer": dxvk})["basis"] == [], "a stand-in is no layer"
    (system / "d3d11.dll").write_bytes(b"\0" * 64 + b"a native DLL")  # one the user put there wins over both
    one, two = (run_identity.layer_of(wine, tmp_path / "prefix", env) for env in ("", f"WINEDLLPATH={wine}/lib/x"))
    assert run_identity.effective_dlls(one)["d3d11"] == run_identity.effective_dlls(two)["d3d11"] == one["dlls"]["d3d11"]["prefix"]
