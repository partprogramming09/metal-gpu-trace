"""What identifies a run: the translation layer it ran on and the code it came from, and whether two runs share them.
The analysis reads this without importing the recorder."""
import hashlib
import json
import os
import pathlib
import re
import subprocess

from metal_gpu_trace import config, fingerprint, graphics_stack, metrics, perf_report_host


# the Direct3D DLLs a translation layer replaces (Mullion's README lists the same five for its overrides)
LAYER_DLLS = ("d3d12", "d3d12core", "d3d11", "d3d10core", "dxgi")


def registry_overrides(prefix):
    """Returns the prefix's [Software\\Wine\\DllOverrides] entries for LAYER_DLLS from its user.reg."""
    reg, found, inside = prefix / "user.reg", {}, False
    if not reg.is_file():
        return found
    for line in reg.read_text(errors="replace").splitlines():
        if line.startswith("["):
            inside = line.lower().startswith("[software\\\\wine\\\\dlloverrides]")
        elif inside and line.startswith('"') and "=" in line:
            name, value = (part.strip().strip('"') for part in line.split("=", 1))
            if name.lstrip("*").lower() in LAYER_DLLS:
                found[name] = value
    return found


def wine_version(printed):
    """Returns the one-line version `wine --version` printed: CrossOver's "Product Name" and "Public Version" lines
    joined, a plain Wine's line as is, or None when it printed nothing."""
    lines = [line.strip() for line in printed.splitlines() if line.strip()]
    fields = dict(line.split(": ", 1) for line in lines if ": " in line)
    if "Product Name" in fields and "Public Version" in fields:
        return f"{fields['Product Name']} {fields['Public Version']}"
    return lines[0] if lines else None


def is_32bit(program):
    """Returns whether a Windows program is a 32-bit one, from its PE header. A .NET program says 32 bits also when it
    runs as 64 (AnyCPU), so it counts as 64, and so does a file that is missing or is no PE."""
    try:
        with open(program, "rb") as f:
            head = f.read(64)
            if len(head) < 64 or head[:2] != b"MZ":
                return False
            f.seek(int.from_bytes(head[60:64], "little"))
            pe = f.read(24 + 224)  # signature, file header and the optional header of a 32-bit program
    except OSError:
        return False
    if len(pe) < 24 + 96 or pe[:4] != b"PE\0\0" or pe[4:6] != b"\x4c\x01":
        return False
    directories = int.from_bytes(pe[24 + 92:24 + 96], "little")
    return directories <= 14 or not any(pe[24 + 208:24 + 216])  # data directory 14: the .NET header


def runs_on_arm64(wine):
    """Returns whether a Wine's own program is built for arm64, from its Mach-O header; False for a script."""
    try:
        with open(pathlib.Path(wine, "bin", "wine"), "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    arm64 = 0x0100000C
    if head[:4] == b"\xcf\xfa\xed\xfe":
        return int.from_bytes(head[4:8], "little") == arm64
    if head[:4] != b"\xca\xfe\xba\xbe":
        return False
    count = min(int.from_bytes(head[4:8], "big"), 16)  # a universal program: 20 bytes per architecture
    return any(int.from_bytes(head[8 + 20 * i:12 + 20 * i], "big") == arm64 for i in range(count))


def layer_of(wine, prefix, program_env="", program=None):
    """Returns what identifies the translation layer a recording runs on: the Wine version, the overrides in force
    and the size and SHA-256 of LAYER_DLLS in Wine and in the prefix, with a short fingerprint of all of it. A 32-bit
    `program` loads other files than a 64-bit one: its own are read, and `bits` says so. It is read before the
    program runs, so it is where Wine is expected to look: `graphics_api.files` has what was loaded."""
    # NAME=/an/absolute/path keeps only the file name, so summaries can be shared
    pairs = [pair.partition("=") for pair in program_env.split()]
    env = " ".join(f"{k}={pathlib.Path(v).name}" if s and v.startswith("/") else k + s + v for k, s, v in pairs)
    if wine == "native":
        return {"none": "native Metal, no translation layer", "program_env": env}
    if wine == "attach":
        return {"unknown": "an attached process's Wine and prefix are not known", "program_env": env}
    wine, prefix = pathlib.Path(wine), pathlib.Path(prefix)
    try:
        version = wine_version(subprocess.run([str(wine / "bin" / "wine"), "--version"], capture_output=True, text=True,
                                              timeout=30).stdout)
    except (OSError, subprocess.TimeoutExpired):
        version = None
    caller = os.environ.get("WINEDLLOVERRIDES")
    windows, bits32 = prefix / "drive_c" / "windows", program is not None and is_32bit(program)
    dll_path = graphics_stack.variable("WINEDLLPATH", program_env, os.environ) or ""
    folders = graphics_stack.dll_folders(wine, bits32, dll_path)
    # Direct3D 8 and 9 count where WINEDLLPATH brings them (DXVK, mtld3d): on every run they would change old fingerprints
    names = [*LAYER_DLLS, *(name for name in ("d3d8", "d3d9") if any((folder / f"{name}.dll").is_file() for folder in folders[:-1]))]
    # a prefix made for 32 bits only has no syswow64
    system = windows / ("syswow64" if bits32 and (windows / "syswow64").is_dir() else "system32")
    identity = {
        "wine": wine.name, "wine_version": version, **({"bits": 32} if bits32 else {}),
        # what perf_record.sh passes, then the prefix's registry entries
        "overrides": {"environment": f"{caller};mscoree=;mshtml=" if caller else "mscoree=;mshtml=",
                      "registry": registry_overrides(prefix)},
        "dlls": {name: {"builtin": graphics_stack.file_id(folders[-1] / f"{name}.dll"),
                        **({"dll_path": given} if (given := next(filter(None, (graphics_stack.file_id(folder / f"{name}.dll") for folder in folders[:-1])), None)) else {}),
                        "prefix": graphics_stack.file_id(system / f"{name}.dll"),
                        **({"prefix_is_builtin": True} if graphics_stack.stands_for_builtin(system / f"{name}.dll") else {})}
                 for name in names},
    }
    # a prefix copy identical to Wine's (Wine's first boot makes one) is the same DLL, so it changes nothing
    layer_hash = hashlib.sha256(json.dumps({**identity, "dlls": effective_dlls(identity)},
                                            sort_keys=True).encode()).hexdigest()[:12]
    return {"fingerprint": layer_hash, **identity, "dll_path": [pathlib.Path(folder).name for folder in dll_path.split(":") if folder],
            "program_env": env}


def effective_dlls(layer):
    """Returns, per DLL, the copy Wine most likely loads: the prefix's when it exists and is not a stand-in for Wine's own,
    else that of WINEDLLPATH, else Wine's."""
    def pick(copies):
        own = copies.get("dll_path") or copies.get("builtin")
        return own if own and copies.get("prefix_is_builtin") else copies.get("prefix") or own
    return {name: pick(copies) for name, copies in (layer.get("dlls") or {}).items()}


def run_context(read=perf_report_host.read_command):
    """Returns where a run came from: `git` (the 12-character commit and whether any tracked file of the whole
    repository had changes; new untracked files do not count) of the repository that holds the project file, null when
    there is no project file or its folder is not a git repository, `instruments` (xctrace's version), null where
    xctrace is missing, and, when the project declares `sources`, a `sources` map of `{name: {commit, dirty} | null}`.
    The GIT_* variables of the environment are dropped so they cannot point at another repository. No branch, path,
    user or machine name: summaries are shared."""
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def ask(*argv):
        try:
            return read(argv, env=clean_env).strip()
        except (OSError, subprocess.SubprocessError):
            return None

    def git_state(folder):
        git = ("git", "--no-optional-locks", "-C", str(folder))
        commit = ask(*git, "rev-parse", "--short=12", "HEAD")
        changes = ask(*git, "status", "--porcelain", "--untracked-files=no") if commit else None
        return {"commit": commit, "dirty": bool(changes)} if commit and changes is not None else None

    project = config.PROJECT or {}
    root = project.get("root")
    xctrace = ask("xcrun", "xctrace", "version") or ""
    version = re.search(r"version (\S+(?: \(\w+\))?)", xctrace)
    out = {"git": git_state(root) if root else None,
           "instruments": version.group(1) if version else None}
    sources = project.get("sources")
    if sources:
        out["sources"] = {name: git_state(folder) for name, folder in sources.items()}
    return out


def context_change(sa, sb, a, b):
    """Returns whether two runs share a context (commit, dirty flag, Instruments version); a run recorded before
    0.26.0 is named in missing_in, and a run whose commit is unknown (no project file or no git repository) in
    unknown_in: `same` is then null, because nothing says the code is the same. `same` keeps that meaning; when both
    runs name their declared files (`fingerprint`) or variable names (`env_keys`), or when either run records extra
    `sources`, the answer adds a `fingerprint`, `env_keys` or `sources` block of its own."""
    ca, cb = sa.get("context"), sb.get("context")
    missing = [r for r, context in ((a, ca), (b, cb)) if not context]
    if missing:
        return {"missing_in": missing}
    unknown = [r for r, context in ((a, ca), (b, cb)) if not context.get("git")]
    code = lambda c: {k: c.get(k) for k in ("git", "instruments")}
    if unknown and code(ca) == code(cb):
        out = {"same": None, "unknown_in": unknown}
    elif code(ca) == code(cb):
        out = {"same": True}
    else:
        out = {"same": False, "a": ca, "b": cb, **({"unknown_in": unknown} if unknown else {})}
    files = fingerprint.compare(ca.get("fingerprint"), cb.get("fingerprint"))
    if files:
        out["fingerprint"] = files
    if "env_keys" in ca and "env_keys" in cb:
        ka, kb = set(ca["env_keys"]), set(cb["env_keys"])
        out["env_keys"] = {"same": ka == kb, "only_a": sorted(ka - kb), "only_b": sorted(kb - ka)}
    if "sources" in ca or "sources" in cb:
        sa_src, sb_src = ca.get("sources") or {}, cb.get("sources") or {}
        ka, kb = set(sa_src), set(sb_src)
        # A source with no commit on either side (folder missing, not a repository) is unknown, not the same.
        unknown = sorted(name for name in ka & kb if sa_src[name] is None or sb_src[name] is None)
        changed = sorted(name for name in ka & kb if name not in unknown and sa_src[name] != sb_src[name])
        only_a, only_b = sorted(ka - kb), sorted(kb - ka)
        differs = bool(changed or only_a or only_b)
        out["sources"] = {"same": False if differs else (None if unknown else True),
                          "changed": changed, "only_a": only_a, "only_b": only_b, "unknown": unknown}
    return out


def layer_untold(summary):
    """Whether the `layer` of a recording made before `dll_path` was kept may be another one: no DLL of a Wine built for
    arm64 was found, and WINEDLLPATH was not read, so its fingerprint is the same for several layers."""
    layer = summary.get("layer") or {}
    copies = [found for found in (layer.get("dlls") or {}).values() if found]
    blind = any(found.get("prefix") for found in copies) and not any(found.get("builtin") for found in copies)
    return "dll_path" not in layer and bool(copies) and (blind or "WINEDLLPATH=" in (layer.get("program_env") or ""))


def unknown_layers(runs):
    """Returns the names of the `runs` ({name: summary} of two with equal Wine, overrides and bits) whose layer cannot be
    compared: a version before `dll_path` took a prefix's stand-in for the DLL loaded, and did not say so."""
    old = {run: s for run, s in runs.items() if "dll_path" not in s["layer"] and s["layer"].get("dlls")}
    untold = [run for run, s in runs.items() if layer_untold(s)]
    one, two = (s["layer"] for s in runs.values())
    ea, eb = effective_dlls(one), effective_dlls(two)
    differs = {name for name in {*ea, *eb} if ea.get(name) != eb.get(name)}

    def wines(layer, name):
        """Wine's own copy of a DLL, where the prefix has another that may be a stand-in for it."""
        copies = (layer.get("dlls") or {}).get(name) or {}
        return copies.get("builtin") if copies.get("prefix") else None
    if len(old) == 2:
        hidden = any(wines(one, name) != wines(two, name) for name in {*ea, *eb})
        return [] if differs else untold or (list(old) if hidden else [])
    if len(old) == 1 and not untold:
        (run, summary), new = next(iter(old.items())), eb if next(iter(old)) == next(iter(runs)) else ea
        return [run] if differs and all(new.get(name) and wines(summary["layer"], name) == new[name] for name in differs) else []
    return untold


def same_files(ga, gb, la, lb):
    """Returns whether two runs that say which files they loaded used one layer, and the names of the files that are not the
    same. A DLL that only one of them loaded is no other layer: a program may take another Direct3D, or end before it."""
    fa, fb = ga["files"], gb["files"]
    other = {name for name in {*fa, *fb} if fa.get(name) != fb.get(name)}
    ea, eb = effective_dlls(la), effective_dlls(lb)
    same = all((name in fa) != (name in fb) and ea.get(name.removesuffix(".dll")) == eb.get(name.removesuffix(".dll")) for name in other)
    for key in ("translation_layer", "driver"):
        same = same and ga.get(key) == gb.get(key)
    return same, [] if same else sorted(other)


def layer_change(sa, sb, a, b):
    """Returns whether two runs share a translation layer, which DLLs differ and whether the program's variables
    differ; a run recorded before 0.6.0, or with perf_record.sh by hand, is named in missing_in, and one whose layer was not
    well told (layer_untold) in unknown_in: `same` is then null, unless something else already tells the two apart."""
    la, lb = sa.get("layer"), sb.get("layer")
    missing = [r for r, layer in ((a, la), (b, lb)) if not layer]
    if missing:
        return {"missing_in": missing, "hint": "runs recorded before version 0.6.0, or with perf_record.sh by hand, "
                                               "do not name their layer"}
    def identity(layer):
        return (metrics.layer_label(layer).split(" ", 1)[-1], layer.get("overrides"), effective_dlls(layer), layer.get("bits"))
    same = metrics.layer_label(la) == metrics.layer_label(lb) if "fingerprint" not in la or "fingerprint" not in lb \
        else identity(la) == identity(lb)
    # the files each program had loaded, when both runs say: they also tell a Vulkan driver, and a DLL outside LAYER_DLLS
    ga, gb = (s.get("graphics_api") or {} for s in (sa, sb))
    other_files, alike = [], all(la.get(key) == lb.get(key) for key in ("wine_version", "overrides", "bits"))
    env = {"program_env": {"a": la.get("program_env"), "b": lb.get("program_env")}} if la.get("program_env") != lb.get("program_env") else {}
    if ga.get("files") and gb.get("files"):
        # what was loaded settles it: the DLLs of `layer` are where Wine was expected to look before the program ran
        same, other_files = same_files(ga, gb, la, lb)
        same, unknown = same and alike, []
    else:
        unknown = unknown_layers({"a": sa, "b": sb}) if alike else []
    if unknown:
        return {"same": None, "unknown_in": [{"a": a, "b": b}[run] for run in unknown], "a": metrics.layer_label(la), "b": metrics.layer_label(lb),
                "note": "not known: those runs are from a version that could not tell the layers of this Wine apart; record again to compare", **env}
    out = {"same": same, "a": metrics.layer_label(la), "b": metrics.layer_label(lb),
           "differs": [d for d in (*LAYER_DLLS, "d3d8", "d3d9") if effective_dlls(la).get(d) != effective_dlls(lb).get(d)],
           "note": "same layer: the change comes from the program, its settings or run-to-run noise" if same else
                   "different layers: this compares two layers, not one change"}
    if same and out["differs"]:
        out["note"] += "; the DLLs in `differs` are not among the files either program loaded"
    if other_files:
        out["loaded_differs"] = other_files
    if not same and la.get("bits") != lb.get("bits"):
        out["note"] += "; one runs a 32-bit program and the other does not"
    return {**out, **env}
