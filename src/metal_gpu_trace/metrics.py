"""The numbers Mac (perf_report) and Windows (perf_record_windows) summaries share, in one copy so their schema
stays the same: statistics, encoder and idle-gap figures, label grouping and shareable command lines."""
import collections
import pathlib
import re
import statistics

# the generation of the summary files both engines write (2: tables compressed, `tier`, `retention`; 3: the `common`
# block, built by common_block); a summary without `schema_version` is generation 1
SCHEMA_VERSION = 3


def schema_of(summary):
    """Returns a summary's generation: its `schema_version` when that is a whole number of 1 or more, else 1."""
    value = summary.get("schema_version") if isinstance(summary, dict) else None
    return value if type(value) is int and value >= 1 else 1


def layer_label(layer):
    """Returns a short name for a summary's layer: native, attached, or its fingerprint and Wine; None if absent."""
    if not layer:
        return None
    if "none" in layer:
        return "native"
    if "unknown" in layer:
        return "attached"
    if "rosetta" in layer:
        return "rosetta"
    if "moltenvk" in layer:
        return f"moltenvk {((layer.get('dylib') or {}).get('sha256') or '')[:12]}".strip()
    return f"{layer['fingerprint']} {layer['wine']} {layer['wine_version'] or ''}".strip()


# points of GPU use beyond the program's own at which a recording counts as made in a noisy environment; provisional, not
# a measurement: re-fit it on at least 3 quiet runs of the same machine. Both engines use it.
NOISY_EXTERNAL_PCT = 20.0

RUNTIMES = ("d3d9", "d3d11", "d3d12", "vulkan", "opengl")  # what a Windows engine can read from a process's modules

PACING_KEYS = ("fps_estimate", "fps_1pct_low", "fps_01pct_low", "stutter_rate_pct", "frame_jitter_ms")


def _dict(value):
    return value if isinstance(value, dict) else {}


def _layer(layer):
    """Returns layer_label(layer), or None for a layer that is not in the form the recorder writes."""
    try:
        return layer_label(layer) if isinstance(layer, dict) else None
    except (KeyError, TypeError, AttributeError):
        return None


def common_block(summary):
    """Returns the `common` block of a summary (generation 3): what macOS and Windows summaries both say, with the
    same keys. A new key belongs here only when both platforms mean the same by it (see CLAUDE.md); a number that
    cannot be measured the same way is `comparable: false`, never invented. `source` says where a number came from."""
    s = _dict(summary)
    gpu, layer = _dict(s.get("gpu")), s.get("layer")
    windows = _dict(s.get("device")).get("platform") == "Windows"
    found = _dict(s.get("graphics_api"))
    metal_peak, rss_peak = _dict(s.get("metal_memory_mib")).get("peak"), _dict(s.get("process_rss_mib")).get("max")
    memory = ({"peak_mib": metal_peak, "source": "metal-allocated"} if metal_peak is not None
              else {"peak_mib": rss_peak, "source": "process-rss"} if rss_peak is not None
              else {"peak_mib": None, "source": None})
    return {
        "frame_pacing": {**{k: gpu.get(k) for k in PACING_KEYS}, "source": gpu.get("source") or ("xctrace" if gpu else None)},
        "memory_pressure": memory,
        "boundness": {"comparable": False, "reason": "CPU and GPU time are measured differently on each platform"},
        "submission_overhead": {"comparable": False, "reason": "only Metal records command buffers and encoders"},
        # a Windows run's runtime and translation layer are what its engine read from the loaded graphics modules; a Metal
        # trace is always Metal. Anything the engine did not say is `unknown`.
        "api": {"runtime": "metal" if gpu and not windows else (found.get("runtime") if found.get("runtime") in RUNTIMES else "unknown"),
                "translation_layer": (found.get("translation_layer") if windows and isinstance(found.get("translation_layer"), str) else None)
                                     or _layer(layer) or "unknown"},
        "background_load": list(_dict(s.get("background_load")).get("kinds") or []),
    }


# encoder GPU times, in µs, whose share of all encoders each summary keeps
SHORT_US = (10, 25, 50, 100, 250, 500, 1000)


# one-sided Student t critical values at 95 % and 90 % for 1 to 30 degrees of freedom
T95 = (6.314, 2.920, 2.353, 2.132, 2.015, 1.943, 1.895, 1.860, 1.833, 1.812, 1.796, 1.782, 1.771, 1.761, 1.753,
       1.746, 1.740, 1.734, 1.729, 1.725, 1.721, 1.717, 1.714, 1.711, 1.708, 1.706, 1.703, 1.701, 1.699, 1.697)
T90 = (3.078, 1.886, 1.638, 1.533, 1.476, 1.440, 1.415, 1.397, 1.383, 1.372, 1.363, 1.356, 1.350, 1.345, 1.341,
       1.337, 1.333, 1.330, 1.328, 1.325, 1.323, 1.321, 1.319, 1.318, 1.316, 1.315, 1.314, 1.313, 1.311, 1.310)


def t_crit(table, df, z):
    """Returns the table's t for `df` degrees of freedom, or the normal `z` past 30."""
    return table[df - 1] if df <= len(table) else z


def line_fit(points):
    """Returns (intercept, slope, r2) of the least-squares line through [(x, y)], or None when x never changes."""
    mx, my = sum(x for x, _ in points) / len(points), sum(y for _, y in points) / len(points)
    sxx = sum((x - mx) ** 2 for x, _ in points)
    if not sxx:
        return None
    slope = sum((x - mx) * (y - my) for x, y in points) / sxx
    total = sum((y - my) ** 2 for _, y in points)
    resid = sum((y - my - slope * (x - mx)) ** 2 for x, y in points)
    return my - slope * mx, slope, 1 - resid / total if total else 1.0


def stats(values):
    """Returns count, mean, median, 95th percentile and maximum of `values`, rounded to microseconds when in ms."""
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {
        "count": len(ordered),
        "mean": round(statistics.fmean(ordered), 3),
        "p50": round(ordered[len(ordered) // 2], 3),
        "p95": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 3),
        "max": round(ordered[-1], 3),
    }


def label_name(label):
    """Returns an encoder label without Instruments' "[n] " prefix and trailing index, so the same pass groups."""
    return re.sub(r" \d+$", "", re.sub(r"^\[\d+\] ", "", label)) or "?"


def encoder_stats(spans, labels):
    """Returns encoders and command buffers per frame, each encoder's GPU time, the share of encoders shorter than
    each of SHORT_US and the 20 labels with the most GPU time. `spans` holds (frame, start ns, duration ns, encoder
    id, command buffer id) and `labels` maps an encoder id to its label."""
    encoders, buffers, busy = collections.defaultdict(set), collections.defaultdict(set), collections.Counter()
    for frame, _, duration, encoder, buffer in spans:
        if encoder:
            encoders[frame].add(encoder)
            busy[encoder] += duration
        if buffer:
            buffers[frame].add(buffer)
    us = [ns / 1000 for ns in busy.values()]
    grouped = collections.defaultdict(list)
    for encoder, ns in busy.items():
        grouped[label_name(labels.get(encoder, ""))].append(ns / 1000)
    frames = len({s[0] for s in spans}) or 1
    top = sorted(grouped.items(), key=lambda kv: -sum(kv[1]))[:20]
    return {
        "per_frame": stats([len(e) for e in encoders.values()]),
        "command_buffers_per_frame": stats([len(b) for b in buffers.values()]),
        "encoder_us": stats(us),
        "short_share": {str(cut): round(sum(u < cut for u in us) / len(us), 3) for cut in SHORT_US} if us else {},
        "by_label": [{"label": name, "per_frame": round(len(v) / frames, 2), "total_ms": round(sum(v) / 1000, 3),
                      "mean_us": round(statistics.fmean(v), 1), "stdev_us": round(statistics.pstdev(v), 1)}
                     for name, v in top],
    }


def idle_gaps(spans, unframed=()):
    """Returns the time the GPU ran none of the process's work between its first and last interval: per frame (each
    gap counts in the frame of the work that ends it; frames in `unframed` count in the whole only), gaps over 1 ms
    and share of the whole span. `spans` as in encoder_stats."""
    ordered = sorted((start, start + duration, frame) for frame, start, duration, _, _ in spans)
    if not ordered:
        return {"idle_ms_per_frame": {"count": 0}}
    idle, gaps, end = collections.Counter({frame: 0 for _, _, frame in ordered}), [], ordered[0][1]
    for start, stop, frame in ordered[1:]:
        if start > end:
            gaps.append((start - end) / 1e6)
            idle[frame] += (start - end) / 1e6
        end = max(end, stop)
    whole = (end - ordered[0][0]) / 1e6
    per_frame = [v for frame, v in idle.items() if frame not in unframed]
    return {"idle_ms_per_frame": stats(per_frame), "gaps_over_1ms": sum(g > 1 for g in gaps),
            "idle_share": round(sum(gaps) / whole, 3) if whole else None}


# one argument: an optional `--name=` prefix, then a "quoted", 'quoted' or bare value
_ARGUMENT = re.compile(r"""(?=\S)(?P<option>-[^\s=]*=)?(?:"(?P<double>[^"]*)"|'(?P<single>[^']*)'|(?P<bare>\S*))""")
# C:\ or C:/ (a Wine program's paths), a UNC path, or a Windows path rooted without a drive (\users\name\x)
_WINDOWS_PATH = re.compile(r"^(?:[a-zA-Z]:[\\/]|\\\\|\\[^\\\s]+\\)")  # a lone \n or \d+ is not a path
# where a path starts inside a word: after a single-dash flag (-I/x, -isystem/x), after `name=`, `name:`, `@` (a
# response file), a comma (-Wl,-rpath,/x) or a quote glued to a word (-I"/x"); `://host` is a URL, not a path
_INNER_PATH = re.compile(r"""(?:^-[A-Za-z]+(?=/(?!/[^/])|\\\\)|^-[A-Za-z](?=[a-zA-Z]:[\\/])|[=:@,"'](?=/(?!/[^/])|[a-zA-Z]:[\\/]|\\\\))""")


def public_arguments(arguments):
    """Returns a command line with each absolute path cut to its file name, so summaries can be shared: POSIX paths,
    Windows drive and UNC paths (as a Wine program gets them) and the value of `--option=path`, on every platform.

    The line comes without quoting that can be trusted, so a folder name with spaces (`C:\\Users\\Ann Lee\\save.dat`)
    cannot be told from two arguments. The rule is that an unquoted absolute path runs from its first word to the next
    argument that starts with `-`, a quote or a new absolute path; the words in between belong to it and only the name
    after its last separator stays, so no folder name is left. A quoted path is one argument, ended by its quote.
    Consequences: a plain word that follows a path with no flag between them is read as part of the path, and its
    file name keeps it (`/opt/a/game.exe level1` gives `game.exe level1`); a file name with spaces
    stays whole; a path that ends in a separator names a folder and leaves nothing; and a space followed by `/` or
    `C:\\` always starts a new path. A path inside a word is cut the same way: after a single-dash flag (`-I/x`),
    after `name=`, `name:` (`file:///x`), `@` or a comma, after a quote glued to a word or never closed, and inside a
    quoted value (`-exec "load /x/y"`). Relative paths and URLs with a host are not cut: they hold no user's folder."""
    def is_path(text):
        return text.startswith("/") or bool(_WINDOWS_PATH.match(text))

    def file_name(path):
        if path.endswith(("/", "\\")):
            return ""
        name = (pathlib.PureWindowsPath if _WINDOWS_PATH.match(path) else pathlib.PurePosixPath)(path).name
        return name.rsplit("\\", 1)[-1].strip()  # /out:C:\x\y.log is one POSIX name that holds a Windows path
    out, run = [], None  # run: [option prefix, the words of the path so far]

    def end_run():
        nonlocal run
        if run is not None:
            out.append(run[0] + file_name(" ".join(run[1])))
            run = None
    for match in _ARGUMENT.finditer(arguments or ""):
        option = match["option"] or ""
        quoted = match["double"] if match["double"] is not None else match["single"]
        value = match["bare"] if quoted is None else quoted
        if is_path(value):
            end_run()
            if quoted is None:
                run = [option, [value]]
            else:
                out.append(option + file_name(value))
        elif run is not None and quoted is None and not option and not value.startswith("-"):
            run[1].append(value)
        elif quoted is not None:  # a quoted value that is not a path may still hold one: `-exec "load /x/y"`
            end_run()
            mark = '"' if match["double"] is not None else "'"
            out.append(option + mark + public_arguments(quoted) + mark)
        elif (inner := _INNER_PATH.search(value)) is not None:  # -I/x, name=/x, file:///x
            end_run()
            run = [option + value[:inner.end()], [value[inner.end():]]]
        else:
            end_run()
            out.append(match[0])
    end_run()
    return " ".join(word for word in out if word)


# the shells perf_record.sh starts a program through (exec keeps the pid, so the trace follows the program)
# a Wine launch sends stderr to the pipe <run>.stderr, whose path takes the place of `sh` and may hold spaces
LAUNCH_SHELL = re.compile(r'-c exec "\$@" (?:(?:2>&1 )?sh|2>"\$0" .*?\.stderr) ')


def launched_program(name, arguments):
    """Returns the name and shareable arguments of the program xctrace launched. perf_record.sh launches it through
    /bin/sh, which execs it, and the trace still names the shell: the program is then the first word after the shell's
    own arguments, up to the next argument that starts with `-`, a quote or `/` (a file name with spaces stays whole;
    a plain word right after it is read as part of the name)."""
    arguments = arguments or ""
    shell = LAUNCH_SHELL.match(arguments) if name == "sh" else None
    if shell is None:
        return name, public_arguments(arguments)
    program, *rest = re.split(r" (?=[-/\"'])", arguments[shell.end():], maxsplit=1)
    return program.rsplit("/", 1)[-1], public_arguments(rest[0] if rest else "")


# what the summary's `detected` block says; the keys are the backend's own, never in `common` (the two platforms do not
# detect the same things)
LAYER_ENV_PREFIXES = (("DXMT_", "dxmt"), ("MULLION_", "mullion"), ("D3DM_", "d3dmetal"), ("DXVK_", "dxvk"),
                      ("VKD3D_", "vkd3d"), ("MVK_", "moltenvk"))
LAYER_DLL_NAMES = ("d3d12", "d3d12core", "d3d11", "d3d10core", "dxgi")  # the DLLs a layer replaces (run_identity.LAYER_DLLS)


def layer_kind(summary):
    """Returns {"value", "confidence", "basis"} for a summary: which translation layer the program ran on, as `value` (dxmt, mullion,
    d3dmetal, mtld3d, moltenvk, kosmickrisp, dxvk, vkd3d, wined3d, angle, native), or None when it cannot be told. `basis` names what decided it
    (a variable name, never a value; no path). A layer that replaced Wine's DLLs but left no mark is `None` with `low`."""
    s = _dict(summary)
    layer, api = _dict(s.get("layer")), _dict(s.get("graphics_api"))
    names = [k for k in (_dict(s.get("context")).get("env_keys") or []) if isinstance(k, str)]
    over = _dict(layer.get("overrides"))
    overrides = " ".join(str(v) for v in (over.get("environment"), *_dict(over.get("registry")).values()) if v).lower()
    if "moltenvk" in layer:
        return {"value": "moltenvk", "confidence": "high", "basis": ["layer.moltenvk"]}
    mapped = {"vkd3d-proton": "vkd3d"}.get(api.get("translation_layer"), api.get("translation_layer"))
    if mapped:
        return {"value": mapped, "confidence": api.get("confidence", "high"), "basis": ["graphics_api.translation_layer"]}
    if api.get("driver"):  # Vulkan with no Direct3D above
        return {"value": api["driver"], "confidence": api.get("confidence", "high"), "basis": ["graphics_api.driver"]}
    if "none" in layer:
        return {"value": "native", "confidence": "high", "basis": ["layer.none"]}
    for prefix, kind in LAYER_ENV_PREFIXES:
        marks = [n for n in names if n.startswith(prefix)]
        if marks:
            return {"value": kind, "confidence": "medium", "basis": [f"env:{marks[0]}"]}
    for dll in LAYER_DLL_NAMES:
        if f"{dll}=n" in overrides or f"{dll}.dll" in overrides:
            return {"value": None, "confidence": "low", "basis": [f"override:{dll}"]}
    builtin_or_prefix = [d for d in _dict(layer.get("dlls")).values() if isinstance(d, dict)]
    if any(d.get("prefix") and not d.get("prefix_is_builtin") and d.get("prefix") != d.get("builtin") for d in builtin_or_prefix):
        return {"value": None, "confidence": "low", "basis": ["prefix_dll_differs"]}
    return {"value": None, "confidence": "low", "basis": []}


def workload_profile(channel_ms, presented):
    """Returns {"value", "confidence", "basis"} (value render, compute or headless) from the program's GPU ms per channel
    (name -> ms) and the number of frames it presented, or None when it had no GPU time. `compute` when compute is half or
    more of the GPU time; `headless` (always `low`) only with 0 presented frames and no render channel (only compute or
    blit work); otherwise `render`, `low` when 2 frames or fewer presented (a covered window looks the same). It is a
    label only: nothing else, `gpu.unpresented` included, depends on it."""
    total = sum(v for v in channel_ms.values() if isinstance(v, (int, float)) and v > 0)
    if total <= 0:
        return None
    compute = sum(v for k, v in channel_ms.items() if "compute" in str(k).lower() and v > 0) / total
    basis = {"compute_share": round(compute, 3), "frames": presented}
    if compute >= 0.5:
        return {"value": "compute", "confidence": "high" if compute >= 0.8 else "medium", "basis": basis}
    has_render = any(encoder_kind(k) == "render" and isinstance(v, (int, float)) and v > 0 for k, v in channel_ms.items())
    if presented == 0 and not has_render:
        return {"value": "headless", "confidence": "low", "basis": basis}
    if presented <= 2:
        return {"value": "render", "confidence": "low", "basis": basis}
    return {"value": "render", "confidence": "high" if presented >= 30 and compute < 0.2 else "medium", "basis": basis}


ENCODER_KINDS = (("compute", "compute"), ("blit", "blit"), ("vertex", "render"), ("fragment", "render"), ("tile", "render"),
                 ("mesh", "render"), ("object", "render"))  # a GPU channel name contains one of these words


def encoder_kind(channel):
    """Returns "render", "compute" or "blit" for the name of a GPU channel (Vertex, Fragment, Compute, ...), or None for one
    that is none of them."""
    name = str(channel).lower()
    return next((kind for word, kind in ENCODER_KINDS if word in name), None)


def encoder_switches(spans, kinds):
    """Returns the figures of how often the GPU changes kind of work within a frame (Render to Compute to Blit): for each
    frame, the encoders in the order they started, each with its kind from `kinds` (encoder id -> kind), and the number
    of times two neighbours differ; stats() over the frames. None when no encoder has a kind. `spans` as in
    encoder_stats."""
    first = {}
    for frame, start, _, encoder, _ in spans:
        if encoder in kinds:
            first[(frame, encoder)] = min(first.get((frame, encoder), start), start)
    per_frame = collections.defaultdict(list)
    for (frame, encoder), start in first.items():
        per_frame[frame].append((start, kinds[encoder]))
    if not per_frame:
        return None
    changes = [sum(a[1] != b[1] for a, b in zip(seq, seq[1:])) for seq in (sorted(v) for v in per_frame.values())]
    return stats(changes)


DEFAULT_ENCODER_LABELS = ("render command", "compute command", "blit command")  # what Instruments calls an encoder with no label


def unlabeled_encoder_share(spans, labels):
    """Returns the share (0 to 1, 3 decimals) of the GPU time of encoders that have no label of their own: the encoders
    list gives none, an empty one, or Instruments' default name (a real drawstress run lists "Render Command" and "Blit
    Command"; "Compute Command" is the same pattern, not seen). None when there is no encoder time. `spans` and `labels` as in encoder_stats."""
    busy = collections.Counter()
    for _, _, duration, encoder, _ in spans:
        if encoder:
            busy[encoder] += duration
    total = sum(busy.values())
    if not total:
        return None
    return round(sum(ns for e, ns in busy.items() if label_name(labels.get(e, "")).lower() in ("?", *DEFAULT_ENCODER_LABELS)) / total, 3)
