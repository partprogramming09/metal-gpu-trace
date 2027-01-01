"""What clients call and read: the tool list, the names that route to each function, and the resources."""
from metal_gpu_trace import analysis, call_context, capture_passes, config, experiments, frame_capture, paths, preflight, project, recording, run_delete, traces, window_watch, winelog, workloads
from metal_gpu_trace import tool_schemas as ts


PAGED_TOOLS = ("perf_runs", "trace_query", "capture_records")  # the tools that return page()


RUN_URI = "metal-trace://runs/"
LIVE_RESOURCES = ("metal-trace://runs/latest", "metal-trace://project", "metal-trace://workloads")  # change as recordings are made


def run_link(run):
    """Returns the resource_link content block that points at the saved summary of `run`."""
    return {"type": "resource_link", "uri": f"{RUN_URI}{run}", "name": run, "mimeType": "application/json",
            "description": "the saved summary of this recording"}


def links_of_record(value):
    """Returns the links of what perf_record just saved: its run."""
    run = getattr(call_context.RUN, "last_run", None)
    return [run_link(run)] if run else []


def links_of_runs(value):
    """Returns the links of the first 20 runs a perf_runs page lists."""
    return [run_link(row["run"]) for row in value.get("rows", [])[:20]]


LINKS = {"perf_record": links_of_record, "perf_runs": links_of_runs}  # tool -> the resource_link blocks added after its text


RESOURCES = {"metal-trace://gpu-families": ("Apple GPU families", config.FAMILIES["about"], lambda: config.FAMILIES)} | {
    f"metal-trace://gpu-families/{key.lower()}": (f"{key} GPU family", f"Apple's published facts for {key}",
                                                  lambda key=key: traces.tool_gpu_family(key))
    for key in config.FAMILIES["families"]} | {
    "metal-trace://runs/latest": ("Newest recording", "The saved summary of the newest recording in the runs folder",
                                  lambda: analysis.latest_summary()),
    "metal-trace://project": ("Active project", "What perf_setup (action=project) says: the active project and its recordings folder",
                              project.tool_project_info),
    "metal-trace://workloads": ("Test programs", "What perf_setup (action=workloads) says: the test programs and whether each is downloaded",
                                workloads.tool_workload_list)}

BRANCHES = {
    "perf_record": (recording.tool_perf_record, ts.schema(ts.RECORD_PROPS, ["label"]), ts.hints("Record a program", destructive=True)),
    "perf_baseline_record": (experiments.tool_perf_baseline_record, ts.schema(
        {"name": ts.NAME,
         "count": {**ts.I, "description": "equal recordings to make, 1 to 10, default 3"},
         "cooldown_s": ts.COOLDOWN,
                  "skip_s": {"type": "number", "description": ts.SKIP + "; perf_check applies the same cut"},
         **{k: v for k, v in ts.SAME.items() if k != "label"}}, ["name"]),
        ts.hints("Record a reference", destructive=True)),
    "perf_baseline_delete": (analysis.tool_perf_baseline_delete, ts.schema({"name": ts.NAME}, ["name"]),
                             ts.hints("Delete a reference", destructive=True)),
    "perf_sweep": (experiments.tool_perf_sweep, ts.schema(
        {"name": ts.NAME,
         "variable": {**ts.S, "description": "what changes: dim, example, api, size, or env:NAME"},
         "values": {"type": "array", "items": {"type": ["string", "integer"]},
                    "description": "2 to 8 values of the variable, such as [10, 20, 30] for dim"},
         "rounds": {**ts.I, "description": "default 1, at most 5 and 24 recordings in all"},
         "metric": {**ts.S, "description": "app_metrics.<column>, a column of the program's telemetry"},
         "cooldown_s": ts.COOLDOWN,
                  "skip_s": {"type": "number", "description": ts.SKIP},
         **{k: v for k, v in ts.SAME.items() if k != "label"}}, ["name", "variable", "values"]),
        ts.hints("Record one run per value of a variable", destructive=True)),
    "perf_ab": (experiments.tool_perf_ab, ts.schema(
        {"name": ts.NAME,
         "env_a": {**ts.S, "description": "NAME=VALUE pairs for side A, the reference (empty: none)"},
         "env_b": {**ts.S, "description": "NAME=VALUE pairs for side B, the change under test (empty: none)"},
         "rounds": {**ts.I, "description": "A B B A rounds, default 1 (4 recordings), at most 5"},
         "equivalence_pct": {"type": "number", "description": "% band within which B counts as equal to A (TOST over paired rounds), 0.5-50, default 3"},
         "cooldown_s": ts.COOLDOWN,
                  "skip_s": {"type": "number", "description": ts.SKIP},
         "fingerprint_paths": ts.FILES,
         **{k: v for k, v in ts.SAME.items() if k not in ("label", "env")}}, ["name", "env_a", "env_b"]),
        ts.hints("Record two settings in A B B A order", destructive=True)),
    "perf_cold_warm": (experiments.tool_perf_cold_warm, ts.schema(
        {"name": ts.NAME,
         **{k: v for k, v in ts.SAME.items() if k != "label"}}, ["name"]),
        ts.hints("Record a run twice to find first-seen shader stutter", destructive=True)),
    "perf_attach": (recording.tool_perf_attach, ts.schema(
        {"label": ts.NAME,
         "process": {**ts.S, "description": "pid, or a name in the program's command line such as Game.exe"},
         "seconds": ts.RECORD_PROPS["seconds"],
         "wait_s": {"type": "number", "description": "0-120, default 0: seconds to wait for it to start"},
         "memory_faults": ts.MEMORY_FAULTS,
         "tier": ts.RECORD_PROPS["tier"]},
        ["label", "process"]), ts.hints("Record a running program", destructive=False)),
    "perf_capture": (frame_capture.tool_perf_capture, ts.schema(
        {**{k: ts.RECORD_PROPS[k] for k in ("label", "program", "wine", "prefix", "workdir", "args", "workload", "api", "dim",
                                         "env", "example", "size")},
         "seconds": {**ts.I, "description": "drawing time before it, default 5"}}, ["label"]),
        ts.hints("Capture two frames", destructive=True)),
    "perf_doctor": (preflight.tool_perf_doctor, ts.schema({}), ts.hints("Check the recording setup", open_world=True)),
    "project_info": (project.tool_project_info, ts.schema({}), ts.hints("Show the active project")),
    "perf_runs": (analysis.tool_perf_runs, ts.schema(
        {**ts.PAGE,
         "prefix": {**ts.S, "description": "name starts with this"},
         "layer": {**ts.S, "description": "layer label holds this word"},
         "tier": {**ts.S, "enum": list(config.TIERS), "description": "recorded with this tier"},
         "min_frames": {**ts.I, "description": "at least this many GPU frames"},
         "only_clean": {"type": "boolean", "description": "leave out noisy_environment and unpresented runs"}}),
        ts.hints("List recordings")),
    "perf_runs_delete": (run_delete.tool_perf_runs_delete, ts.schema(
        {"runs": {"type": "array", "items": ts.S, "minItems": 1, "maxItems": 50,
                  "description": "1 to 50 run names as perf_runs lists them; none may be in a perf_baseline reference"},
         "dry_run": {"type": "boolean", "description": "default true: list what would go and change nothing; false deletes"}},
        ["runs"]),
        ts.hints("Delete recordings", destructive=True, idempotent=True)),
    "perf_compare": (analysis.tool_perf_compare, ts.schema(
        {"a": {**ts.S, "description": "run name or prev: the reference, such as the run before a change"},
         "b": {**ts.S, "description": "run name or latest: the run to compare against a"},
         "short_us": {**ts.I, "description": "an encoder under this GPU time counts as short: 10, 25 (default), 50, 100, "
                                          "250, 500 or 1000"},
         "markdown": {"type": "boolean", "description": "also return the numbers as Markdown tables, default false"},
         "skip_s": {"type": "number", "description": ts.SKIP}},
        ["a", "b"]),
        ts.hints("Compare two recordings")),
    "perf_matrix": (analysis.tool_perf_matrix, ts.schema(
        {"runs": {"type": "array", "items": ts.S, "minItems": 3, "maxItems": 8,
                  "description": "3 to 8 run names (latest and prev work); one row each"},
         "reference": {**ts.S, "description": "the run every ratio is against (1.00x), one of runs; default the first"},
         "skip_s": {"type": "number", "description": ts.SKIP}}, ["runs"]),
        ts.hints("Compare three or more recordings")),
    "perf_baseline": (analysis.tool_perf_baseline, ts.schema(
        {"name": {**ts.S, "description": "reference name; alone, shows that reference"},
         "runs": {"type": "array", "items": ts.S, "description": "run names to save as this reference, ideally 3 or more equal runs"},
         "skip_s": {"type": "number", "description": ts.SKIP + "; perf_check applies the same cut"}}),
        ts.hints("Name a reference", destructive=False, idempotent=True)),
    "perf_check": (analysis.tool_perf_check, ts.schema(
        {"run": ts.RUN,
         "baseline": {**ts.S, "description": "a reference name from perf_baseline"},
         "margin_pct": {"type": "number", "description": "how far outside the reference's range FPS or GPU ms per "
                                                         "frame may fall before counting, default 3"}},
        ["run", "baseline"]), ts.hints("Check a run against a reference")),
    "perf_export_trace": (traces.tool_perf_export_trace, ts.schema(
        {"run": ts.RUN}, ["run"]),
        ts.hints("Export frames to Perfetto", destructive=False, idempotent=True)),
    "perf_gate": (analysis.tool_perf_gate, ts.schema(
        {"run": ts.RUN,
         "fps_min": {"type": "number", "description": "the FPS must be at least this"},
         "fps_1pct_low_min": {"type": "number", "description": "the 1% low FPS must be at least this"},
         "stutter_rate_pct_max": {"type": "number", "description": "the share of stutter frames, in %, at most this"},
         "gpu_ms_p95_max": {"type": "number", "description": "the p95 GPU ms per frame at most this"},
         "hitches_max": {"type": "number", "description": "the number of hitches at most this"},
         "metal_mib_max": {"type": "number", "description": "the peak Metal memory in MiB at most this"},
         "skip_s": {"type": "number", "description": ts.SKIP}}, ["run"]),
        ts.hints("Check a run against budgets")),
    "perf_history": (analysis.tool_perf_history, ts.schema(
        {"prefix": {**ts.S, "description": "the start of the run names to follow: letters, digits, '.', '_', '-'"},
         "limit": {**ts.I, "description": "newest runs to keep, default 50"},
         "skip_s": {"type": "number", "description": ts.SKIP}}, ["prefix"]),
        ts.hints("Follow a number across runs")),
    "perf_diagnose": (analysis.tool_perf_diagnose, ts.schema(
        {"run": ts.RUN,
         "min_encoders": {**ts.I, "description": "encoders per frame (median) from which the verdict can be yes, default 4"},
         "short_us": {**ts.I, "description": "an encoder under this GPU time counts as short: 10, 25 (default), 50, 100, "
                                          "250, 500 or 1000"},
         "short_share": {"type": "number", "description": "share of short encoders from which the verdict is yes, "
                                                          "default 0.25"}}, ["run"]),
        ts.hints("Diagnose encoder use")),
    "perf_memory_breakdown": (analysis.tool_perf_memory_breakdown, ts.schema(
        {"run": ts.RUN,
         "top": {**ts.I, "description": ts.TOP_KEPT}}, ["run"]),
        ts.hints("Break down Metal allocations by type")),
    "perf_incidents": (analysis.tool_perf_incidents, ts.schema(
        {"run": ts.RUN, "top": {**ts.I, "description": ts.TOP_KEPT}}, ["run"]),
        ts.hints("List the worst hitches as incidents")),
    "perf_passes": (traces.tool_perf_passes, ts.schema(
        {"run": ts.RUN, "top": {**ts.I, "description": ts.TOP_KEPT}}, ["run"]),
        ts.hints("Rank passes by GPU time")),
    "perf_soak": (analysis.tool_perf_soak, ts.schema(
        {"run": ts.RUN, "warmup_s": {"type": "number", "description": "seconds left out at the start, 0-600, default 10"}},
        ["run"]),
        ts.hints("Check a long run for memory growth and slowdown")),
    "trace_tables": (traces.tool_trace_tables, ts.schema({"trace": ts.TRACE}, ["trace"]), ts.hints("List a trace's tables")),
    "trace_count": (traces.tool_trace_count, ts.schema(
        {"trace": ts.TRACE,
         "tables": {"type": "array", "items": ts.S, "description": "table names from trace_query (action=tables); default the tables "
                                                                 "that matter for a translation layer"}}, ["trace"]),
                    ts.hints("Count a trace's rows")),
    "trace_query": (traces.tool_trace_query, ts.schema(
        {"trace": ts.TRACE, "schema": {**ts.S, "description": "a table name that trace_query (action=tables) lists, such as metal-gpu-intervals"},
         "pid": {**ts.I, "description": "keep only this process's rows"},
         "window_ms": {"type": "integer", "description": "1 to 3600000: time windows of this many ms instead of rows (needs a start or time column)"},
         "where": {"type": "array", "description": "tables file only, joined by AND: {column, op, value}, op one of = != < <= > >=; a time or size column holds its number as text: compare with a number",
                   "items": {"type": "object", "properties": {"column": ts.S, "op": {**ts.S, "enum": ["=", "!=", "<", "<=", ">", ">="]},
                                                            "value": {"type": ["string", "number", "null"]}},
                             "required": ["column", "op", "value"]}},
         "columns": {"type": "array", "items": ts.S, "description": "tables file only: keep these columns"},
         "order_by": {**ts.S, "description": "tables file only: a column, or with group_by an aggregate name such as count or sum_duration"},
         "descending": {"type": "boolean", "description": "with order_by, largest first"},
         "group_by": {"type": "array", "items": ts.S, "description": "tables file only: group rows by these columns (each group gets its count)"},
         "aggregates": {"type": "array", "description": "tables file only: {fn, column}, fn count, sum, avg, min or max; named fn_column",
                        "items": {"type": "object", "properties": {"fn": {**ts.S, "enum": ["count", "sum", "avg", "min", "max"]}, "column": ts.S},
                                  "required": ["fn"]}},
         **ts.PAGE}, ["trace", "schema"]),
                    ts.hints("Read a trace table")),
    "capture_summary": (traces.tool_capture_summary, ts.schema({"capture": ts.CAPTURE}, ["capture"]), ts.hints("Summarize a capture")),
    "capture_diff": (traces.tool_capture_diff, ts.schema(
        {"a": {**ts.CAPTURE, "description": "the first .gputrace (usually the one before a change)"},
         "b": {**ts.CAPTURE, "description": "the second .gputrace"}}, ["a", "b"]),
                     ts.hints("Compare two captures")),
    "capture_records": (traces.tool_capture_records, ts.schema({"capture": ts.CAPTURE, **ts.PAGE}, ["capture"]),
                        ts.hints("Read a capture's records")),
    "capture_passes": (capture_passes.tool_capture_passes, ts.schema({
        "capture": ts.CAPTURE, "a": {**ts.CAPTURE, "description": "the good .gputrace"},
        "b": {**ts.CAPTURE, "description": "the faulty .gputrace"}}), ts.hints("Find the pass at fault")),
    "screenshots_check": (window_watch.tool_screenshots_check, ts.schema(
        {"path": {**ts.S, "description": "a PNG or a folder of PNGs (in a readable folder)"},
         "process": {**ts.S, "description": "a running program: pid or text of its command line"},
         "seconds": {"type": "number", "description": "1-600, default 20"},
         "sequence": {"type": "boolean", "description": "true: the PNGs, in name order, are frames of one run"},
         "ignore_rects": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}, "maxItems": 8,
                          "description": "areas to leave out, [x0, y0, x1, y1] as fractions 0 to 1"},
         "reference": {**ts.S, "description": "PNG or folder to compare by file name"},
         "save_diff": {"type": "boolean", "description": "save FLIP maps under METAL_TRACE_OUT"},
         "min_ssim": {"type": "number", "description": "0-1: a pair with an SSIM under it is changed"},
         "grid_cells": {"type": "boolean", "description": "true: checks a 16x16 grid"}}, []),
                          ts.hints("Flag black, flat, frozen or flickering screenshots", destructive=False, idempotent=True)),
    "wine_log_census": (winelog.tool_wine_log_census, ts.schema(
        {"path": {**ts.S, "description": "a Wine debug log, or a folder of logs (in a readable folder), 50 at most"},
         "top": {**ts.I, "description": "messages to list, 1 to 100, default 15"}}, ["path"]),
                        ts.hints("Count what a Wine log says is missing or wrong")),
    "gpu_family": (traces.tool_gpu_family, ts.schema(
        {"name": {**ts.S, "description": "a family (Apple7 to Apple10) or a chip (M1 Pro, M2, M4 Max, A17 Pro)"}},
        ["name"]), ts.hints("Apple GPU family facts")),
    "workload_list": (workloads.tool_workload_list, ts.schema({}), ts.hints("List test programs")),
    "workload_fetch": (workloads.tool_workload_fetch, ts.schema(
        {"name": {**ts.S, "description": "a workload name from perf_setup (action=workloads), such as drawstress"}}, ["name"]),
        ts.hints("Download a test program", destructive=False, idempotent=True, open_world=True)),
    "presentmon_install": (workloads.tool_presentmon_install, ts.schema({}),
                           ts.hints("Install PresentMon (Windows)", destructive=False, idempotent=True, open_world=True)),
}


def _doc(text):
    """Returns a tiny placeholder whose __doc__ is `text` for merged entries in TOOLS."""
    def _merged():
        pass
    _merged.__doc__ = text
    return _merged


MERGED = {
    "perf_record": {
        "actions": {"launch": "perf_record", "attach": "perf_attach", "capture": "perf_capture"},
        "default": "launch",
        "hints": ts.hints("Record a program", destructive=True),
        "doc": (
            "Records one run of a program's GPU frames and writes its summary as <label>_YYYYMMDD-HHMMSS.json in the "
            "runs folder (METAL_TRACE_OUT; never overwrites). Use it to measure one setting once; "
            "for equal runs kept as a reference perf_baseline (action=record), to vary one "
            "setting perf_experiment, to find past runs perf_runs. One recording runs at a time. "
            "action=launch (default): starts program (or a test workload) for seconds (1-3600), "
            "then stops every program of its Wine prefix, or the native "
            "program it launched; refused before it starts when the Wine, disk, lock or screen is not ready. The "
            ".trace is kept only with tier deep or KEEP_TRACE=1. "
            "action=attach: records an already-running process without stopping it; no match is an error. "
            "action=capture (macOS 27): launches and stops it the same way, but saves two frames as "
            "<label>_<time>.gputrace (can take GBs) for capture_read and times nothing. Returns the "
            "summary (GPU ms per frame, frame intervals, FPS, Metal and resident memory) and run name, or the "
            "capture's name."
        ),
    },
    "perf_baseline": {
        "actions": {"save": "perf_baseline", "record": "perf_baseline_record", "delete": "perf_baseline_delete"},
        "default": "save",
        "hints": ts.hints("Save or record a reference", destructive=True, idempotent=False),
        "doc": (
            "Saves and reads named references (baselines): the range that several equal runs span, which perf_check "
            "(action=baseline) judges a new run against. Use it once a setting is worth guarding; to compare two runs "
            "once use perf_compare instead. action=save (default): with no arguments lists the references; name alone "
            "shows one (runs, range per metric, spread_pct); name with runs saves those runs under name, "
            "replacing one of that name. action=record: records count equal runs (default 3, "
            "1-10) named name-1 to name-N with perf_record's arguments, stopping the program after each, and saves "
            "them; it takes about count x (seconds + cooldown_s + read-back). action=delete removes the reference "
            "name; its runs stay. References live in the runs folder; an unknown name is an error. Returns the "
            "reference, the list, or what was deleted."
        ),
    },
    "perf_experiment": {
        "actions": {"sweep": "perf_sweep", "ab": "perf_ab", "cold_warm": "perf_cold_warm"},
        "default": None,
        "hints": ts.hints("Run a multi-recording experiment", destructive=True),
        "doc": (
            "Runs a planned set of recordings that vary one thing and reports its effect; for equal repeats use perf_baseline (action=record), and to compare runs already "
            "recorded use perf_compare. Each recording takes perf_record's program arguments, stops the program "
            "afterwards and writes its own summary; cooldown_s (0-600) rests "
            "between recordings and skip_s leaves out start-up. action=sweep: one run per entry of values (2-8, "
            "rounds 1-5, at most 24 recordings) of variable (dim, example, api, size or env:NAME), named name-<value "
            "number>-r<round>; returns per value the median FPS, 1% low, GPU ms and stutter, and with 3 or more "
            "numeric values the fitted GPU ms per unit. action=ab: environments env_a and env_b (NAME=VALUE pairs) in "
            "A B B A order per round (rounds 1-5, 4 recordings each) to cancel drift; refused if a file in "
            "fingerprint_paths changes between recordings; returns per metric whether B is better, worse or the same, "
            "equivalence (within equivalence_pct; null under 3 pairs) and recommended_rounds. "
            "action=cold_warm (macOS only): records twice, saved as name-first and name-second; returns the "
            "shader-compile hitches the first run suffers that the second does not."
        ),
    },
    "perf_install": {
        "actions": {"workload": "workload_fetch", "presentmon": "presentmon_install"},
        "default": None,
        "hints": ts.hints("Download a test program or PresentMon", destructive=False, idempotent=True, open_world=True),
        "doc": (
            "Downloads what recording needs that the package does not ship, from the network into the user cache "
            "(~/Library/Caches/metal-gpu-trace, or %LOCALAPPDATA%\\metal-gpu-trace on Windows); an item already there "
            "is reused. Use it after perf_setup (action=workloads or doctor) says "
            "something is missing; it records nothing (perf_record does). action=workload: fetches a test program by "
            "name from perf_setup (action=workloads); its vk variants need METAL_TRACE_MOLTENVK. action=presentmon: "
            "Windows only, fetches Intel PresentMon, which records native Windows programs. Every download is checked "
            "against a SHA-256 the package pins; a mismatch is an error and nothing is kept. Returns where the "
            "program was installed."
        ),
    },
    "perf_setup": {
        "actions": {"doctor": "perf_doctor", "project": "project_info", "gpu_family": "gpu_family",
                    "workloads": "workload_list"},
        "default": "doctor",
        "hints": ts.hints("Inspect setup, project, GPU family or workloads", open_world=True),
        "doc": (
            "Reads how this machine and project are set up, without recording or writing anything; run it first, and "
            "again when a recording is refused. To list recordings use perf_runs; to download what is missing use "
            "perf_install. action=doctor (default): checks the recording tools, Wine, disk, permissions and the lock, "
            "each check with fatal and a solution, and says whether a newer version is out. action=project: the "
            "active project from metal-gpu-trace.json and its runs folder. action=gpu_family: Apple's published facts "
            "for one GPU family (Apple7) or chip (M1 Pro): its chips, features and limits; an unknown name is an "
            "error. action=workloads: the built-in test programs and whether each is downloaded. Returns the checks, "
            "the project, the family facts or the workload list."
        ),
    },
    "perf_runs": {
        "actions": {"list": "perf_runs", "history": "perf_history"},
        "default": "list",
        "hints": ts.hints("List recordings or follow a trend"),
        "doc": (
            "Lists recordings already saved in the runs folder (METAL_TRACE_OUT, plus METAL_TRACE_READ), read-only; "
            "use it to find run names for perf_compare, perf_check or perf_diagnose, and perf_runs_delete to remove "
            "runs. action=list (default): runs newest first with frames, FPS, GPU ms per frame, memory peaks and "
            "translation layer; prefix, layer, tier, min_frames and only_clean filter by AND; paged with offset "
            "(default 0) and limit (default 50, max 500). action=history: every run whose name starts with prefix "
            "(required), oldest first, with FPS, 1% low, GPU ms, stutter, hitches and peak memory and the change from "
            "first to last; skip_s drops start-up, and no matching run is an error. Returns {total, offset, rows, "
            "next_offset} or the history rows."
        ),
    },
    "perf_compare": {
        "actions": {"pair": "perf_compare", "matrix": "perf_matrix"},
        "default": "pair",
        "hints": ts.hints("Compare two or more recordings"),
        "doc": (
            "Says how much two or more saved runs differ, read-only and recording nothing. Use it for what changed "
            "between runs; for a pass/fail verdict against a reference or limits use perf_check, and for why one run "
            "is slow use perf_diagnose. action=pair (default): a against b (names, or latest and prev) with ratios of "
            "GPU ms, FPS, stutter and memory, the encoder breakdown (short_us, default 25) and suggested_actions; "
            "markdown=true adds a table; skip_s (0-600) leaves out each run's start-up. action=matrix: 3 to 8 runs "
            "side by side against reference (default the first); a repeated name is an error. Runs under 100 frames "
            "or of different tiers compare poorly. Returns the deltas, notes and suggested_actions."
        ),
    },
    "perf_check": {
        "actions": {"baseline": "perf_check", "budgets": "perf_gate"},
        "default": "baseline",
        "hints": ts.hints("Check a run against a reference or budgets"),
        "doc": (
            "Gives a pass/fail verdict on one saved run, read-only; use it after a change, by hand or in CI. To see "
            "how much two runs differ use perf_compare; to save the reference first use perf_baseline. "
            "action=baseline (default): checks run against the perf_baseline reference named baseline; a metric fails "
            "when it leaves the reference range by more than margin_pct (default 3); noise: band from 3+ runs. action=budgets: checks run "
            "against the limits you pass (FPS, stutter, GPU ms, hitches, memory; at least one, nothing else is "
            "assumed); skip_s (0-600) leaves out start-up, and a run whose window stopped presenting fails. An "
            "unknown run or reference is an error. Returns ok with one result per metric, or checks [{budget, limit, "
            "value, ok}]."
        ),
    },
    "perf_diagnose": {
        "actions": {"encoders": "perf_diagnose", "memory": "perf_memory_breakdown", "incidents": "perf_incidents",
                    "soak": "perf_soak", "passes": "perf_passes"},
        "default": "encoders",
        "hints": ts.hints("Diagnose one run"),
        "doc": (
            "Explains why one saved run is slow or stalls, read-only; to compare runs use perf_compare, "
            "for a pass/fail verdict use perf_check. action=encoders (default): whether the GPU work is split into "
            "too many short encoders, as translation layers do, plus bottleneck, stutter, hitches, pauses and "
            "GPU_STUCK_NO_PRESENT. action=passes: the passes with the most GPU time (macOS). "
            "action=memory: Metal allocations and drops per resource type, the top (default 10) types; "
            "refused without resource_allocations (record it with tier standard or deep). "
            "action=incidents: the longest hitches (macOS) with cause, confidence, signals and nearby frames. "
            "action=soak: Metal memory and GPU ms slopes after warmup_s, and the thermal state. Returns findings and suggested_actions; run the first that fits."
        ),
    },
    "trace_query": {
        "actions": {"query": "trace_query", "tables": "trace_tables", "count": "trace_count"},
        "default": "query",
        "hints": ts.hints("Inspect a kept .trace or tables file"),
        "doc": (
            "Reads the raw Instruments tables of one run when its summary is not enough, read-only. It reads the kept "
            ".trace (tier deep or KEEP_TRACE=1), else the run's <run>.tables.sqlite; with neither it is an error. "
            "perf_runs (tables_kept) says which runs have them; perf_diagnose and perf_compare answer the usual "
            "questions first. action=query (default): rows of one schema (letters, digits and -), optionally inside "
            "window_ms (1-3600000); where, columns, group_by, aggregates and order_by work on the tables file only; "
            "paged with offset (default 0) and limit (default 50, max 500). action=tables: the schemas present. "
            "action=count: rows per schema and the busiest processes. Returns {total, offset, rows, next_offset}, the "
            "table list or the counts."
        ),
    },
    "capture_read": {
        "actions": {"summary": "capture_summary", "diff": "capture_diff", "records": "capture_records",
                    "passes": "capture_passes"},
        "default": "summary",
        "hints": ts.hints("Inspect or compare .gputrace captures"),
        "doc": (
            "Reads Metal .gputrace captures (from perf_record action=capture or Xcode), read-only. To time many "
            "frames use perf_record and perf_compare. action=summary (default): command buffers, "
            "encoders, draws, debug groups and the 100 most frequent calls, with calls_total. action=diff: "
            "a against b, totals per Metal call and the 100 debug groups that changed most. "
            "action=passes (macOS 27): the render pass and draw where a black or magenta area first appears in "
            "capture, or where good a and faulty b first differ. action=records: raw command-stream records, paged "
            "with offset (default 0) and limit (default 100, max 500). Returns the summary, the diff, the suspects "
            "or {total, offset, rows, next_offset}."
        ),
    },
}


def _merged_schema(spec):
    """Builds the union inputSchema for a merged public tool from its branches."""
    actions = spec["actions"]
    default = spec["default"]
    action_names = list(actions)
    action_desc = (f"which operation to run (default {default}): {', '.join(action_names)}" if default
                   else f"which operation to run (required): {', '.join(action_names)}")
    props = {"action": {"type": "string", "enum": action_names, "description": action_desc}}
    seen = {}  # prop_name -> list of (action_name, prop_schema)
    for act, branch in actions.items():
        for k, v in BRANCHES[branch][1].get("properties", {}).items():
            seen.setdefault(k, []).append((act, v))
    for k, entries in seen.items():
        # Pick the richest schema (preferring one that doesn't start with "as perf_record's")
        base = next((v for _, v in entries if not v.get("description", "").startswith("as perf_record's")), entries[0][1])
        prop = dict(base)
        if len(entries) < len(actions):
            having = [a for a, _ in entries]
            missing = [a for a in actions if a not in having]
            acts = min(", ".join(having), f"not {missing[0]}" if len(missing) == 1 else ", ".join(having), key=len)
            prop["description"] = f"({acts}) {prop.get('description', '')}".strip()
        elif len({v.get("description") for _, v in entries}) > 1:
            # Shared across all branches with differing descriptions: each meaning once, after the actions that share it
            meanings = {}
            for a, v in entries:
                meanings.setdefault(v.get("description", ""), []).append(a)
            prop["description"] = "; ".join(f"{', '.join(acts)}: {d}" for d, acts in meanings.items())
        props[k] = prop
    required = (["action"] if default is None else [])
    branch_reqs = [set(BRANCHES[b][1].get("required", ())) for b in actions.values()]
    for k in props:
        if k != "action" and all(k in req for req in branch_reqs):
            required.append(k)
    return ts.schema(props, required)


PUBLIC_ORDER = (
    "perf_record", "perf_baseline", "perf_experiment", "perf_install", "perf_setup",
    "perf_runs", "perf_runs_delete", "perf_compare", "perf_check", "perf_diagnose", "trace_query",
    "capture_read", "perf_export_trace", "screenshots_check", "wine_log_census",
)

TOOLS = {
    name: ((_doc(MERGED[name]["doc"]), _merged_schema(MERGED[name]), MERGED[name]["hints"])
           if name in MERGED else BRANCHES[name])
    for name in PUBLIC_ORDER
}

# branches added after the tools merged: reachable only as an action, never as an old name of their own
ACTION_ONLY = {"perf_incidents", "perf_soak", "perf_passes", "capture_passes", "perf_capture"}

# old tool name -> (public tool name, action) for the 20 old names not in TOOLS
DEPRECATED = {
    branch: (pub, act)
    for pub, spec in MERGED.items()
    for act, branch in spec["actions"].items()
    if branch not in TOOLS and branch not in ACTION_ONLY
}

# Claude Code asks the user before every call of these tools
META = {"perf_install": {"anthropic/requiresUserInteraction": True}}


def deprecation_notice(name):
    """Returns the deprecation message when `name` is an old tool name, else None."""
    if name not in DEPRECATED:
        return None
    pub, act = DEPRECATED[name]
    return f"{name} is now {pub} with action={act}; the old name goes in the next minor version"


def route(name, arguments):
    """Routes a public or old tool call to (branch_name, arguments_without_action)."""
    if name in MERGED:
        spec = MERGED[name]
        if arguments and not isinstance(arguments, dict):
            raise paths.ToolError("bad arguments: arguments must be an object")
        args = dict(arguments) if isinstance(arguments, dict) else arguments
        action = args.pop("action", spec["default"]) if isinstance(args, dict) else spec["default"]
        if action is None and not (isinstance(arguments, dict) and "action" in arguments):
            raise paths.ToolError(f"bad arguments: missing argument action (one of {', '.join(spec['actions'])})")
        if not isinstance(action, str) or action not in spec["actions"]:
            raise paths.ToolError(f"bad arguments: unknown action {action!r} (one of {', '.join(spec['actions'])})")
        return spec["actions"][action], args
    if (name in BRANCHES and name not in ACTION_ONLY) or name in TOOLS:
        return name, dict(arguments) if isinstance(arguments, dict) else arguments
    raise paths.ToolError(f"unknown tool {name}")


def entry_for(branch_name):
    """Returns the (fn, schema, hints) tuple for a resolved branch or dynamically-registered tool."""
    return BRANCHES.get(branch_name) or TOOLS.get(branch_name)


def _branch_output_schema(branch_name):
    return ts.PAGED if branch_name in PAGED_TOOLS else ts.OUTPUTS.get(branch_name, ts.OBJECT)


def output_schema(name):
    """Returns the outputSchema for `name` in tools/list (anyOf when a merged tool's branches differ)."""
    if name not in MERGED:
        return _branch_output_schema(name)
    schemas = []
    for branch in MERGED[name]["actions"].values():
        s = _branch_output_schema(branch)
        if s not in schemas:
            schemas.append(s)
    return schemas[0] if len(schemas) == 1 else {"type": "object", "anyOf": schemas}
