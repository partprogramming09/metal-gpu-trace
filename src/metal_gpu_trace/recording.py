"""Recording a run: perf_record and perf_attach, the layer overrides, memory pressure and cancellation."""
import hashlib
import json
import math
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from metal_gpu_trace import app_events, app_metrics, config, crash_reports, disk_io, fingerprint, graphics_stack, metrics, paths, perf_report, preflight, quick_report, retention, workloads
from metal_gpu_trace import background_load as loadgen  # `background_load` is also perf_record's argument


TIERS = ("quick", "light", "standard", "deep")
# a watched recording's window: Windows keeps its 30 s of frames; xctrace kept about 5 s of Metal frames with 30 s or 60 s
# windows in a probe (0.5 s with 5 s)
WATCH_S = 30
LOAD_MARGIN_S = 10  # the load starts before the program and xctrace do; this covers their start-up


def resolve_tier(tier, memory, counters):
    """Returns (memory, counters, keep_trace) for a capture tier: quick and light record neither Metal memory nor counters,
    standard the Metal memory, deep also the GPU counters and keeps the .trace (subject to METAL_TRACE_MAX_DISK_MB).
    A `memory` or `counters` that is not None replaces that part of the tier."""
    if tier not in TIERS:
        raise paths.ToolError(f"tier is one of {', '.join(TIERS)}")
    if not all(value is None or isinstance(value, bool) for value in (memory, counters)):
        raise paths.ToolError("memory and counters are true or false")
    base_memory, base_counters, keep_trace = {"quick": (False, False, False), "light": (False, False, False), "standard": (True, False, False),
                                              "deep": (True, True, True)}[tier]
    return (base_memory if memory is None else memory, base_counters if counters is None else counters, keep_trace)


def check_quick(wine, memory, counters, memory_faults, watch, env):
    """Refuses a quick recording that cannot be made, or asked for something only Instruments records."""
    if sys.platform != "darwin" or not pathlib.Path(quick_report.TOOL).exists():
        raise paths.ToolError("tier quick needs macOS 27 or newer, which brings metalperftrace; use tier light")
    if wine == "attach":
        raise paths.ToolError("tier quick records a program it starts, not a running one; use tier light")
    asked = [name for name, on in (("memory", memory), ("counters", counters), ("memory_faults", memory_faults), ("watch", watch),
                                   ("Metal validation", any(re.match("(MTL_SHADER_VALIDATION|MTL_DEBUG_LAYER)=[^0]", pair) for pair in env.split()))) if on]
    if asked:
        raise paths.ToolError(f"tier quick runs without Instruments, which {', '.join(asked)} needs; use tier light or more")


def tool_perf_record(label, program=None, seconds=20, wine=None, prefix=None, workdir=None, args="", workload=None,
                     api=None, dim=None, memory=None, env="", counters=None, example=None, memory_free_pct=None,
                     background=False, size=None, tier="standard", fingerprint_paths=None, screenshots=None, background_load=None,
                     memory_faults=False, watch=False):
    """Records `program` (an .exe under Wine, or a macOS binary with wine="native") or a test `workload` for `seconds` with
    Metal System Trace and returns its summary: GPU ms per frame, frame intervals, FPS, Metal and resident memory. It
    then stops every program of that Wine prefix (wineserver -k), or with native the program it launched and its children.
    tier sets memory and counters together, and quick records without Instruments; compare recordings of the same tier. `memory_faults` adds Virtual Memory
    Trace: the summary's `memory_faults` and each hitch's `memory_wait_ms` (macOS only). `watch` records up to `seconds`
    keeping only the frames of the last WATCH_S and stops once the program writes a `watchdog` row to its events file."""
    check_memory_faults(memory_faults)
    check_watch(watch)
    memory, counters, keep_trace = resolve_tier(tier, memory, counters)
    if tier == "deep" and sys.platform == "win32":
        raise paths.ToolError("deep needs Metal GPU counters: macOS only")
    check_levers(memory_free_pct, background)
    load_kinds = loadgen.check(background_load)
    shots = check_screenshots(screenshots)
    if shots is not None and (not workload or not workloads.supports_shots(workload, example)):
        raise paths.ToolError(workloads.shots_refusal(workload, example))
    command, wine, prefix, workdir, program_env, layer = program_of(
        program, wine, prefix, workdir, args, env, workload, api, dim, example, size)
    if tier == "quick":
        check_quick(wine, memory, counters, memory_faults, watch, " ".join([os.environ.get("PERF_ENV", ""), program_env]))
    extra = {"env_keys": fingerprint.env_keys(program_env)}
    if fingerprint_paths:
        extra["fingerprint"] = fingerprint.fingerprint_paths(fingerprint_paths)
    return record(label, seconds, wine, prefix, workdir, command, program_env, memory, layer=layer, counters=counters,
                  background=background, memory_free_pct=memory_free_pct, keep_trace=keep_trace, tier=tier,
                  context_extra=extra, shots=shots, shot_lag=workloads.shot_lag(workload, api) if shots else 0,
                  load_kinds=load_kinds, memory_faults=memory_faults,
                  **({"watch": True} if watch else {}))


def program_of(program, wine, prefix, workdir, args, env, workload, api, dim, example, size):
    """Returns (command, wine, prefix, workdir, program environment, layer) of the program or test workload that the
    arguments of perf_record name, or raises ToolError; the layer is None unless the workload names one."""
    program_env, layer = check_env(env), None
    if workload:
        program, wine, args, workload_env = workloads.workload_command(workload, api, dim, wine, args, example, size)
        program_env = " ".join(filter(None, [workload_env, program_env]))
        layer = workloads.workload_layer(workload, api, dim)
    if size is not None and not workload:
        raise paths.ToolError("size applies to a workload that lists size_variables")
    if not program:
        raise paths.ToolError("pass program, or workload and api (perf_setup action=workloads lists them)")
    wine = wine or os.environ.get("METAL_TRACE_WINE")
    if not wine:
        if sys.platform != "win32":
            raise paths.ToolError("pass wine (a Wine directory holding bin/wine, or native) or set METAL_TRACE_WINE")
        wine = "native"
    program = pathlib.Path(program).expanduser()
    if not program.exists():
        raise paths.ToolError(f"no program at {program.name}")
    workdir = pathlib.Path(workdir).expanduser() if workdir else program.parent
    prefix = pathlib.Path(prefix or os.environ.get("WINEPREFIX", "~/.wine")).expanduser()
    return [str(program.resolve()), *split_args(args)], wine, prefix, workdir, program_env, layer


def check_watch(watch):
    """Refuses a `watch` that is not a boolean."""
    if not isinstance(watch, bool):
        raise paths.ToolError("watch is true or false")


def check_memory_faults(memory_faults):
    """Refuses a `memory_faults` that is not a boolean, or true on Windows, where there is no Virtual Memory Trace."""
    if not isinstance(memory_faults, bool):
        raise paths.ToolError("memory_faults is true or false")
    if memory_faults and sys.platform == "win32":
        raise paths.ToolError("memory_faults needs Instruments' Virtual Memory Trace: macOS only")


def check_screenshots(screenshots):
    """Validates `screenshots` (1 to 8 positive integer frame numbers) or returns None when omitted."""
    if screenshots is None:
        return None
    if not isinstance(screenshots, list) or not (1 <= len(screenshots) <= 8):
        raise paths.ToolError("screenshots must be a list of 1 to 8 positive frame numbers")
    frames = []
    for n in screenshots:
        if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
            raise paths.ToolError(f"screenshots frame {n!r} must be a positive integer")
        frames.append(n)
    return frames


def check_env(env):
    """Returns `env` (NAME=VALUE pairs separated by spaces) after checking each pair, or raises ToolError."""
    for pair in env.split():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=\S*", pair):
            raise paths.ToolError(f"env holds NAME=VALUE pairs separated by spaces; {pair!r} is not one")
    return env


def split_args(text):
    """Splits a program's argument string; on Windows backslashes stay and the quotes around a token go."""
    if sys.platform != "win32":
        return shlex.split(text)
    return [a[1:-1] if len(a) > 1 and a[0] == a[-1] == '"' else a for a in shlex.split(text, posix=False)]


def process_running(process):
    """Returns whether a process matches `process`: a pid that is alive, or a name held by the command line of a running
    process (not this server's own)."""
    text = str(process).strip()
    if text.isdigit():
        return preflight.process_alive(int(text)) if len(text) <= 10 else False
    if sys.platform == "win32":
        from metal_gpu_trace import perf_record_windows_processes
        try:
            perf_record_windows_processes.find_attached_process(text)
        except RuntimeError:
            return False
        return True
    try:
        listing = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    me = str(os.getpid())
    return any(text in line and line.split(None, 1)[0] != me and not re.search(disk_io.HELPERS, line)
               for line in listing.splitlines())


def wait_for_process(process, wait_s):
    """Waits up to `wait_s` seconds for a process that matches `process` to run, in slices of 1 s that send progress and
    end with a ToolError when the call is cancelled; raises ToolError when none appears."""
    end = time.monotonic() + wait_s
    while not process_running(process):
        left = end - time.monotonic()
        if cancelled():
            raise paths.ToolError("cancelled while waiting for the program")
        if left <= 0:
            raise paths.ToolError(f"no running process matched {process} within {wait_s:g} s; start the program, or "
                                  "raise wait_s (at most 120)")
        progress(wait_s - left, wait_s, f"waiting for {process}: {int(left) + 1} s left")
        time.sleep(min(1.0, left))


def tool_perf_attach(label, process, seconds=20, wait_s=0, memory_faults=False):
    """Records a program that is already running, by pid or by a name in its command line, for `seconds`, and returns
    perf_record's summary; the program keeps running. For games from Steam, CrossOver or any launcher: start the game
    first, or give `wait_s`. `memory_faults` adds Virtual Memory Trace, as in perf_record."""
    check_memory_faults(memory_faults)
    # an empty name is found in every command line: perf_record.sh would attach to the newest process of the Mac
    if not isinstance(process, (str, int)) or isinstance(process, bool) or not str(process).strip():
        raise paths.ToolError("process is a pid or a name in the program's command line, such as Game.exe")
    if isinstance(wait_s, bool) or not isinstance(wait_s, (int, float)) or not 0 <= wait_s <= 120:
        raise paths.ToolError("wait_s is 0 to 120, the seconds to wait for the program to start")
    if wait_s:
        wait_for_process(process, wait_s)
    return record(label, seconds, "attach", "-", "-", [str(process)], memory_faults=memory_faults)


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
        "dlls": {name: {"builtin": workloads.file_id(folders[-1] / f"{name}.dll"),
                        **({"dll_path": given} if (given := next(filter(None, (workloads.file_id(folder / f"{name}.dll") for folder in folders[:-1])), None)) else {}),
                        "prefix": workloads.file_id(system / f"{name}.dll"),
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


layer_label = metrics.layer_label  # one copy, shared with the engines (metrics cannot import this module)


def run_context(read=perf_report.read_command):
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
        return (layer_label(layer).split(" ", 1)[-1], layer.get("overrides"), effective_dlls(layer), layer.get("bits"))
    same = layer_label(la) == layer_label(lb) if "fingerprint" not in la or "fingerprint" not in lb \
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
        return {"same": None, "unknown_in": [{"a": a, "b": b}[run] for run in unknown], "a": layer_label(la), "b": layer_label(lb),
                "note": "not known: those runs are from a version that could not tell the layers of this Wine apart; record again to compare", **env}
    out = {"same": same, "a": layer_label(la), "b": layer_label(lb),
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
RUN = threading.local()  # the cancel event and progress sender of the tool call this thread is serving


def cancelled():
    """Returns whether the client cancelled the tool call this thread is serving."""
    event = getattr(RUN, "cancel", None)
    return bool(event and event.is_set())


def progress(done, total, message):
    """Tells the client how far the running tool call is, when it asked for progress; a no-op otherwise."""
    send = getattr(RUN, "progress", None)
    if send:
        send(done, total, message)


def cooldown(seconds):
    """Rests for `seconds` between two recordings, a laptop cooling off, in slices of at most 1 s: each sends a progress
    line, and a cancelled call ends it with a ToolError, so no further recording starts."""
    total = left = float(seconds)
    while True:
        if cancelled():
            raise paths.ToolError("cancelled while cooling down")
        if left <= 0:
            return
        progress(total - left, total, f"cooling down: {math.ceil(left)} s left")
        step = min(1.0, left)
        time.sleep(step)
        left -= step


LEFT_RUNNING = "ps failed three times, so {} may still be running"  # perf_record.sh prints the same line


def holds_program(group, name):
    """Returns whether process group `group` is still the one of the program `name`: its leader runs that program, or
    the leader is gone while the group lives on (a pid is not reused while a process group holds its number; a
    leader in state Z ended and still holds it). None when ps fails three times: it is asked for launchd (pid 1) too, which
    always runs, so a failure is not taken for a leader that is gone."""
    for _ in range(3):
        try:
            listed = subprocess.run(["ps", "-o", "pid=,stat=,comm=", "-p", f"1,{group}"], capture_output=True,
                                    text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            listed = ""
        rows = {row[0]: row[1:] for line in listed.splitlines() if len(row := line.split(None, 2)) == 3}
        if "1" in rows:
            state, leader = rows.get(str(group), ("Z", ""))
            return state.startswith("Z") or pathlib.PurePath(leader.strip()).name == name
        time.sleep(0.2)
    return None


def leader_name(group):
    """Returns the name of the program that leads process group `group`, or None. A quick recording's group is the one the
    script made, and its leader may be the shell of a #! script instead of the program's name."""
    try:
        found = subprocess.run(["ps", "-o", "comm=", "-p", str(group)], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return pathlib.PurePath(found.strip()).name or None


def kill_program(group, name):
    """Stops the process group `group`, the program `name` a recording launched and the children it started, never
    another process with its name: SIGTERM first, then SIGKILL when it ignores it (a game that catches SIGTERM kept
    running for 40 minutes after its recording was cancelled). A group that is gone, 0 or the caller's own, 1 and
    below, or whose leader now runs another program, is left alone. shortcut: a child that leaves the group (setsid
    or setpgid) is out of reach; following it means tracking every descendant, worth it only if a program does that.
    Returns "", or LEFT_RUNNING for `name` when ps could not say whose the group is, which leaves it alone too."""
    if group <= 1 or group == os.getpgrp():
        return ""
    try:
        os.killpg(group, 0)  # gone already: nothing to stop, nor to ask ps
        if not (held := holds_program(group, name)):
            return LEFT_RUNNING.format(name) if held is None else ""
        os.killpg(group, signal.SIGTERM)
        for _ in range(6):
            time.sleep(0.5)
            os.killpg(group, 0)
        if held := holds_program(group, name):
            os.killpg(group, signal.SIGKILL)
        elif held is None:
            return LEFT_RUNNING.format(name)
    except (ProcessLookupError, PermissionError):
        pass
    return ""


def worst_case_message(limit, windows):
    """Returns the first progress line: the worst case in seconds, with read-back only where there is one."""
    return f"recording: up to {limit} s" + ("" if windows else " including read-back")


def deadline(seconds, counters=False):
    """Returns the seconds a recording of `seconds` may take in all; closing and reading back a Wine D3D12 trace takes
    up to 14 s per recorded second on an M1 Pro, and the GPU counters table about 40 more (an M-series Mac, native)."""
    return int(seconds) * (55 if counters else 15) + 180
# xctrace --launch takes an absolute path only
BACKGROUND_PREFIX = "/usr/sbin/taskpolicy -b"


def check_levers(memory_free_pct=None, background=False):
    """Refuses a memory_free_pct outside 20 to 60, and either lever under Windows."""
    if memory_free_pct is not None:
        try:
            ok = 20 <= int(memory_free_pct) <= 60
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise paths.ToolError("memory_free_pct is 20 to 60, the percentage of RAM left free; lower values can freeze the Mac")
    if (memory_free_pct or background) and sys.platform == "win32":
        raise paths.ToolError("memory_free_pct and background work on macOS only")


def hold_memory_pressure(free_pct, hold_s, wait_s=90):
    """Starts memory_pressure to hold the Mac at `free_pct` percent free for `hold_s` seconds and returns the process
    once it reports stable; stops it and raises ToolError when it does not within `wait_s` seconds."""
    log = tempfile.TemporaryFile("w+")
    try:
        proc = subprocess.Popen([*config.MEMORY_PRESSURE, "-p", str(int(free_pct)), "-y", str(int(hold_s)), "-Q"],
                                stdout=log, stderr=subprocess.STDOUT)
    except OSError as error:
        log.close()
        raise paths.ToolError("memory_pressure is not available") from error
    end, said = time.monotonic() + wait_s, ""
    while time.monotonic() < end and proc.poll() is None:
        log.seek(0)
        said = log.read()
        if "Stable at percent free" in said:
            return proc
        if "Run out of allocable memory" in said:  # it gives up here but keeps running, so stop waiting now
            break
        time.sleep(0.5)
    proc.terminate()
    proc.wait()
    log.close()
    if "Run out of allocable memory" in said:
        started = re.search(r"from (\d+)% to", said)
        raise paths.ToolError(f"memory_pressure could not take the Mac down to {int(free_pct)}% free"
                              + (f" (it started at {started.group(1)}%)" if started else "")
                              + ": it ran out of memory to allocate; use a higher memory_free_pct")
    raise paths.ToolError(f"memory_pressure did not reach {int(free_pct)}% free within {wait_s} s; the Mac may already "
                          "be below it, or use a higher memory_free_pct")


def record(label, seconds, wine, prefix, workdir, command, *args, memory_free_pct=None, load_kinds=None, **options):
    """Runs record_run, holding the Mac at `memory_free_pct` percent free meanwhile when it is given and running the
    `load_kinds` of loadgen, and stopping both whatever happens."""
    if not paths.name_ok(label, 100):
        raise paths.ToolError("label holds up to 100 letters, digits, '.', '_' and '-'")
    check_levers(memory_free_pct, options.get("background", False))
    # xctrace keeps only its window on disk however long it waits; on Windows PresentMon writes the whole wait
    watched_mac = options.get("watch") and sys.platform != "win32"
    preflight.check(wine=wine, command=command, seconds=min(int(seconds), WATCH_S) if watched_mac else seconds,
                    **({"quick": True} if options.get("tier") == "quick" else {}))
    hold = hold_memory_pressure(memory_free_pct, int(seconds) + 120) if memory_free_pct else None
    load = None
    try:
        if load_kinds:
            load = loadgen.start(load_kinds, int(seconds) + LOAD_MARGIN_S)
            options["load"] = (load, load_kinds)
        return record_run(label, seconds, wine, prefix, workdir, command, *args, **options)
    finally:
        loadgen.stop(load)  # finish() already did on success; it is idempotent
        if hold:
            hold.terminate()
            hold.wait()



def free_lock(pid):
    """Removes the recording lock (config.LOCK) of a recording that was killed, when it holds `pid` (perf_record.sh's
    own pid): a lock with another pid, or with none yet, may belong to another recording and stays."""
    lock = config.LOCK
    try:
        owner = (lock / "pid").read_text().strip()
    except OSError:
        return
    if owner == str(pid):
        shutil.rmtree(lock, ignore_errors=True)


def launched_group(pid):
    """Returns the process group of the program that perf_record.sh (pid `pid`) launched, which the script keeps in
    its lock, or None when the lock belongs to another recording or names no program yet."""
    try:
        if (config.LOCK / "pid").read_text().strip() != str(pid):
            return None
        text = (config.LOCK / "program").read_text().strip()
    except OSError:
        return None
    # a pid has at most 10 digits; int() raises on a string of over 4300
    return int(text) if len(text) <= 10 and text.isascii() and text.isdigit() and int(text) > 1 else None

def renumber(shot_dir, shots, lag):
    """Gives the pictures a renderer saved `lag` frames late the numbers of `shots`. Returns None, or why it could not:
    then none of them can be trusted to show the frame its name says."""
    try:
        for n in sorted(shots) if lag else ():  # in ascending order each name is free by the time it is taken
            if (late := shot_dir / f"frame-{n + lag}.png").is_file():
                late.replace(shot_dir / f"frame-{n}.png")
    except OSError as error:
        return f"the PNGs could not be given the numbers asked for: {error.strerror}"
    return None


def finish(summary, json_path, layer, tier, app_file=None, context_extra=None, shots=None, shot_dir=None, events_file=None, load=None,
           watch=False, shot_lag=0):
    """Adds `layer`, the run's `context` and `tier` to the summary, applies METAL_TRACE_MAX_DISK_MB (the run just recorded
    is `json_path`'s; not while another recording runs, whose .trace is being written into the same folder): when files
    had to go, notes it in the summary's `retention`; writes the JSON and returns the summary. Both engines end here."""
    summary["layer"], summary["context"] = layer, run_context()
    if load:  # stopped here so the stats are in the summary; the recording is over by now
        summary["background_load"] = {"kinds": list(load[1]), "children": loadgen.stop(load[0])}
    # fingerprint is left out when empty; env_keys is kept even then, so a run with no variables still compares to one with some
    summary["context"].update({k: v for k, v in (context_extra or {}).items() if v or k == "env_keys"})
    if app_file and (block := app_metrics.safe_read(app_file)):  # the program's own telemetry, when it wrote any
        summary["app_metrics"] = block
    events = app_events.safe_read(events_file) if events_file else None
    if events:
        app_events.attach(summary, events)
    if watch:
        summary["watch"] = app_events.watch(events_file, summary.get("started_unix_ms"),
                                            json_path.with_name(f"{json_path.stem}.frames.csv.gz"))
    if shots and shot_dir and shot_dir.is_dir():
        problem = renumber(shot_dir, shots, shot_lag)
        saved = [] if problem else [n for n in shots if (shot_dir / f"frame-{n}.png").is_file()]
        missing = [n for n in shots if n not in saved]
        if saved:
            dest = json_path.parent / f"{json_path.stem}.shots"
            shutil.move(str(shot_dir), str(dest))
            summary["screenshots"] = {"dir": dest.name, "frames": saved,
                                      **({"missing": missing} if missing else {})}
        else:
            summary["screenshots"] = {"frames": [], "missing": missing,
                                      "reason": problem or "the program saved no PNG: it ended before those frames, or "
                                                           "its build predates the shots patch"}
    if "common" in summary:  # built before the layer was known
        summary["common"] = metrics.common_block(summary)
    summary["detected"] = {**(summary.get("detected") or {}), "layer_kind": metrics.layer_kind(summary)}
    if tier:
        summary["tier"] = tier
    if config.MAX_DISK_MB and not preflight.recording_running():
        removed = retention.prune_to_quota(config.OUT, config.MAX_DISK_MB, json_path.stem)
        if removed["removed"]:
            summary["retention"] = removed
    paths.write_file(json_path, json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    RUN.last_run = json_path.stem  # perf_record's reply links to it
    return summary


def shot_dir_for(bases):
    """Creates a temporary screenshot folder under the first base in `bases` with no whitespace in its path, because
    PERF_ENV is split on whitespace by perf_record.sh; raises ToolError when none works."""
    for base in bases:
        if not base or any(c.isspace() for c in str(base)):
            continue
        try:
            pathlib.Path(base).mkdir(parents=True, exist_ok=True)
            created = pathlib.Path(tempfile.mkdtemp(prefix="shots-", dir=base))
        except OSError:
            continue
        if not any(c.isspace() for c in str(created)):
            return created
        shutil.rmtree(created, ignore_errors=True)
    raise paths.ToolError("cannot create a screenshot folder without spaces in its path")


def record_run(label, seconds, wine, prefix, workdir, command, program_env="", *args, shots=None, shot_lag=0, **options):
    """Runs the recording (see run_recording) with METAL_TRACE_APP_METRICS pointing at a private file the program may
    write its telemetry to; the file is read into the summary's `app_metrics` and always removed."""
    app_file = app_metrics.path_for([tempfile.gettempdir(), config.OUT])
    if app_file:
        program_env = " ".join(filter(None, [program_env, f"{app_metrics.ENV}={app_file}"]))
    events_file = app_events.path_for([tempfile.gettempdir(), config.OUT])
    if options.get("watch") and not events_file:
        raise paths.ToolError("watch needs a temporary folder without spaces in its path for the program's events file")
    if events_file:
        program_env = " ".join(filter(None, [program_env, f"{app_events.ENV}={events_file}"]))
    shot_dir = None
    if shots:
        shot_dir = shot_dir_for([tempfile.gettempdir(), config.OUT])
        frames_csv = ",".join(str(n + shot_lag) for n in shots)
        program_env = " ".join(filter(None, [program_env, f"BGFX_FIXED_DT=0.016 BGFX_SHOT_FRAMES={frames_csv} BGFX_SHOT_DIR={shot_dir}"]))
    try:
        return run_recording(label, seconds, wine, prefix, workdir, command, program_env, *args,
                             app_file=app_file, events_file=events_file, shots=shots, shot_dir=shot_dir, shot_lag=shot_lag, **options)
    finally:
        app_metrics.discard(app_file)
        app_events.discard(events_file)
        if shot_dir and shot_dir.exists():
            shutil.rmtree(shot_dir, ignore_errors=True)


def run_recording(label, seconds, wine, prefix, workdir, command, program_env="", memory=True, layer=None, counters=False,
                  background=False, keep_trace=False, tier=None, app_file=None, context_extra=None,
                  shots=None, shot_dir=None, shot_lag=0, events_file=None, load=None, memory_faults=False,
                  watch=False):
    """Runs perf_record.sh and returns the summary it wrote, stopping the whole recording and deleting its files if
    it overruns; `program_env` adds NAME=VALUE pairs to PERF_ENV, `memory` false sets PERF_MEMORY=0, and `layer`
    names the translation layer a native run goes through (MoltenVK) instead of "native Metal"; `keep_trace` sets KEEP_TRACE=1
    for the script; `tier` is written into the summary."""
    env = dict(os.environ, PERF_OUT=str(config.OUT), PERF_LOCK=str(config.LOCK), PERF_PARENT_PID=str(os.getpid()),
               PERF_ENV=" ".join(filter(None, [os.environ.get("PERF_ENV", ""), program_env])))
    env["METAL_TRACE_PYTHON"] = sys.executable  # perf_record.sh summarises with this Python, not the system's python3
    if not memory:
        env["PERF_MEMORY"] = "0"
    if keep_trace:
        env["KEEP_TRACE"] = "1"
    if background:
        env["PERF_PREFIX"] = BACKGROUND_PREFIX
    env.pop("PERF_FOLLOW", None)
    env.pop("PERF_QUICK", None)
    if tier == "quick":
        env["PERF_QUICK"] = "1"
    if wine not in ("native", "attach") and is_32bit(pathlib.Path(workdir, command[0])) and runs_on_arm64(wine):
        env["PERF_FOLLOW"] = "1"  # this Wine opens a 32-bit program as another process than the launched one
    if watch:
        env["PERF_WATCH"], env["PERF_WATCH_S"] = str(events_file), str(WATCH_S)
    added = [name for name, on in (("Metal GPU Counters", counters), (perf_report.VM_INSTRUMENT, memory_faults)) if on]
    if added:
        env["PERF_INSTRUMENTS"] = ";".join(filter(None, [os.environ.get("PERF_INSTRUMENTS", ""), *added]))
    layer = layer or layer_of(wine, prefix, env["PERF_ENV"], pathlib.Path(workdir, command[0]))
    # Virtual Memory Trace adds a long export like the counters' (about 1 000 rows per recorded second)
    limit = deadline(seconds, True) if (counters or memory_faults) and sys.platform != "win32" else deadline(seconds)
    progress(0, limit, worst_case_message(limit, sys.platform == "win32"))
    if sys.platform == "win32":
        from metal_gpu_trace import perf_record_windows  # here, not at import: the module may have been imported elsewhere
        try:
            summary, json_path = perf_record_windows.record_windows(
                label, int(seconds), wine, prefix, workdir, command, env["PERF_ENV"],
                out_dir=config.OUT, timeout=deadline(seconds), cancelled=cancelled, progress=progress,
                lock_path=config.LOCK, **({"watch": events_file, "watch_s": WATCH_S} if watch else {})
            )
        except (RuntimeError, ValueError) as error:
            raise paths.ToolError(str(error)) from error
        except OSError as error:
            raise paths.ToolError(f"recording failed: {error}") from error
        return finish(summary, json_path, layer, tier, app_file, context_extra, shots=shots, shot_dir=shot_dir,
                      events_file=events_file, load=load, watch=watch, shot_lag=shot_lag)
    power_start = perf_report.power_state()
    before = set(config.OUT.glob(f"{label}_*"))
    tmp = pathlib.Path(os.environ.get("TMPDIR", "/tmp"))
    ktraces = set(tmp.glob("instruments*.ktrace"))
    proc = subprocess.Popen(["zsh", str(config.PACKAGE_DIR / "perf_record.sh"), label, str(int(seconds)), str(wine),
                             str(prefix), str(workdir), *command],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                            start_new_session=True)
    started, ticks = time.monotonic(), 0
    while True:
        left = limit - (time.monotonic() - started)
        if left <= 0 or cancelled():
            # read while the script still holds its lock: once it is dead, another recording may take the lock
            group = launched_group(proc.pid) if wine == "native" or tier == "quick" else None
            leads = (tier == "quick" and group and leader_name(group)) or (pathlib.Path(command[0]).name if command else "")
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            unsure = ""
            if group and (said := kill_program(group, leads)):
                unsure = f"; {said}"
            if wine not in ("native", "attach"):
                subprocess.run([str(pathlib.Path(wine) / "bin" / "wineserver"), "-k"],
                               env=dict(env, WINEPREFIX=str(prefix)), capture_output=True, timeout=30)
            free_lock(proc.pid)
            # the partial .trace and CSVs of this run
            # SIGKILL leaves the XML that perf_report.export was writing, and the disk limit would count it forever
            orphans = set((config.OUT / ".tmp").glob("*.xml"))
            for path in (set(config.OUT.glob(f"{label}_*")) - before) | (set(tmp.glob("instruments*.ktrace")) - ktraces) | orphans:
                shutil.rmtree(path) if path.is_dir() else path.unlink()
            if left > 0:
                raise paths.ToolError(f"the recording was cancelled; nothing was saved{unsure}")
            # a .trace cut by SIGKILL has no template and Instruments cannot export it, so no partial summary exists
            recorded = int(time.monotonic() - started)
            raise paths.ToolError(f"the recording took over {limit} s and was stopped after {recorded} s; nothing was "
                                  f"saved, because Instruments cannot read a recording that was cut short. Record "
                                  f"for fewer seconds (the limit was {limit} s) and, if the program has a window, keep it visible: "
                                  "a hidden window makes the program stop presenting, render without the display's "
                                  "pace, and Instruments take minutes to close that much data. This only explains "
                                  f"the loss; the recording itself is still lost{unsure}")
        try:
            _, stderr = proc.communicate(timeout=min(1, left))
            break
        except subprocess.TimeoutExpired:
            ticks += 1
            if ticks % config.PROGRESS_TICKS == 0:
                done = time.monotonic() - started
                progress(done, limit, f"recording and reading back: {int(done)} s of up to {limit} s")
    new = sorted(set(config.OUT.glob(f"{label}_*.json")) - before)
    if proc.returncode or not new:
        reason = (stderr.strip().splitlines() or ["no summary was written"])[-1]
        raise paths.ToolError(f"recording failed (exit {proc.returncode}): {reason}")
    summary = json.loads(new[-1].read_text(encoding="utf-8"))
    unsure = LEFT_RUNNING.format(pathlib.Path(command[0]).name) if command else ""
    unsure = unsure if unsure in stderr.splitlines() else ""
    if unsure:
        summary["program_left_running"] = unsure
    crash = crash_block(summary)
    if crash:
        summary["crash"] = crash
    if tier != "quick" and not (summary.get("gpu") or {}).get("intervals"):  # quick_report.py refuses a run with no frame
        run, keep = new[-1].stem, keep_trace or os.environ.get("KEEP_TRACE") == "1"
        hints = _validation_hints(summary.get("validation"))
        for path in set(config.OUT.glob(f"{run}.*")) - before:
            if not (keep and path.suffix == ".trace"):
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        ended = (summary.get("process") or {}).get("termination-reason") or "unknown"
        kept = f"; {run}.trace is kept (KEEP_RUNS does not remove it; METAL_TRACE_MAX_DISK_MB, when set, prunes it at the next recording)" if keep and (config.OUT / f"{run}.trace").exists() else ""
        hint_text = f"; validation: {'; '.join(hints)}" if hints else ""
        hint_text += crash_text(crash) + wine_crash_text(summary.get("wine_crash")) + (f"; {unsure}" if unsure else "")
        raise paths.ToolError(f"the program did no GPU work: it ended ({ended}) after {summary.get('duration_s', 0):.1f} s "
                              f"of recording, and its summary was not saved{kept}; check that it starts (under Wine: "
                              f"the Wine build, the prefix and the program's own log){hint_text}")
    if isinstance(summary.get("machine"), dict):  # the machine is known: say its power state at both ends
        summary["machine"]["power"] = perf_report.power_block(power_start, perf_report.power_state())
    return finish(summary, new[-1], layer, tier, app_file, context_extra, shots=shots, shot_dir=shot_dir, events_file=events_file, load=load,
                  watch=watch, shot_lag=shot_lag)


CRASH_WAIT_S = 10  # macOS writes a crash report about 5 s after the crash


def crash_block(summary):
    """The `crash` block of a macOS summary from the crash reports of its program and direct children, or None when the summary
    does not say the program's pid and recording time, or there is no report folder."""
    process = summary.get("process") if isinstance(summary.get("process"), dict) else {}
    pid = process.get("pid")
    start, duration = summary.get("started_unix_ms"), summary.get("duration_s")
    if not (isinstance(pid, str) and pid.isascii() and pid.isdigit() and len(pid) <= 10
            and isinstance(start, int) and isinstance(duration, (int, float)) and duration >= 0):
        return None
    # only the launched process's own crash is waited for; summarizing usually takes longer than macOS's ~5 s anyway
    wait = CRASH_WAIT_S if crash_reports.crashed(process.get("termination-reason")) else 0
    return crash_reports.find(config.CRASH_REPORTS, int(pid), start, start + int(duration * 1000), wait_s=wait,
                              sleep=lambda s: None if cancelled() else time.sleep(s))


def crash_text(crash):
    """A clause naming the first crash of a `crash` block for an error message, or "" without one."""
    if not crash or not crash.get("reports"):
        return ""
    first = crash["reports"][0]
    where = f" in {first['image']}" + (f" ({first['symbol']})" if first.get("symbol") else "") if first.get("image") else ""
    return (f"; {first.get('process', 'the program')} crashed at {first['at_s']} s: {first.get('exception', 'unknown')}"
            f" ({first.get('signal', 'no signal')}){where}")


def wine_crash_text(caught):
    """A clause naming the first exception of a `wine_crash` block for an error message, or "" without one."""
    if not isinstance(caught, dict) or not caught.get("reports"):
        return ""
    first = caught["reports"][0]
    detail = first.get("access") or first.get("function") or first.get("code")
    what = f"{first.get('exception', 'other')}" + (f" ({detail})" if detail else "")
    # Wine's line names a thread, not a process: a helper of the prefix (winedevice, explorer) writes the same line
    return (f"; Wine reported an unhandled exception in the program or another process of its Wine: {what}; its"
            " debugger keeps that process frozen until the recording ends")


def _validation_hints(validation, limit=5):
    """Up to `limit` example messages of the summary's `validation` block (perf_report already replaced the paths), else []:
    the .validation.log itself is deleted by perf_record.sh before this runs."""
    if not isinstance(validation, dict) or not validation.get("messages"):
        return []
    return [str(example) for example in (validation.get("examples") or [])[:limit]]


def record_new_summary(label, **record):
    """Records with tool_perf_record(label, **record) and returns (run name, summary) of the summary that recording
    wrote: experiments that record several runs read each one back through here."""
    known = set(config.OUT.glob(f"{label}_*.json"))
    tool_perf_record(label, **record)
    new = sorted(set(config.OUT.glob(f"{label}_*.json")) - known)
    if not new:
        raise paths.ToolError(f"the recording of {label} wrote no summary")
    return new[-1].stem, json.loads(new[-1].read_text(encoding="utf-8"))
