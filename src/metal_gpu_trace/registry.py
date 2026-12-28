"""What clients read: the tool list with its schemas, the resources and the prompts."""
import json

from metal_gpu_trace import analysis, background_load as loadgen, capture_passes, config, experiments, frame_capture, paths, preflight, project, recording, run_delete, traces, window_watch, winelog, workloads


OBJECT = {"type": "object"}
PAGED = {"type": "object", "required": ["total", "offset", "rows", "next_offset"],
         "properties": {"total": {"type": "integer"}, "offset": {"type": "integer"}, "rows": {"type": "array"},
                        "next_offset": {"type": ["integer", "null"]}}}
# Output schemas of the tools that judge runs: the keys they really return, none required. `fields` may cut any key
# away and some appear only in some cases (a note, a hint, a flag), so a client that validates structuredContent must
# not fail on a missing one; a type is stated only where the code always gives it.
N, B, NUM, OBJ, ARR = {"type": "string"}, {"type": "boolean"}, {"type": "number"}, {"type": "object"}, {"type": "array"}
NUM_OR_NULL, OBJ_OR_NULL = {"type": ["number", "null"]}, {"type": ["object", "null"]}
STRINGS = {"type": "array", "items": N}
ACTIONS = {"type": "array", "items": {"type": "object", "properties": {"tool": N, "arguments": OBJ, "reason": N}}}
UNPRESENTED = {**OBJ, "description": "stopped presenting"}


def output(properties):
    """Returns an object schema with these properties and no required key."""
    return {"type": "object", "properties": properties}


OUTPUTS = {
    "perf_compare": output({
        "a": N, "b": N, "layer": OBJ, "context": OBJ, "metrics": OBJ, "too_short": STRINGS, "time_apart": OBJ,
        "unpresented": UNPRESENTED, "noisy_environment": OBJ, "screen": OBJ, "power": OBJ, "tier": OBJ, "gpu_state": OBJ,
        "memory_pressure": OBJ, "mismatch": {"type": "array", "items": OBJ}, "measure": OBJ, "encoders": OBJ, "labels": {"type": "array", "items": OBJ},
        "suggested_actions": ACTIONS, "skipped_s": NUM, "suggested_skip_s": OBJ, "markdown": N}),
    "perf_diagnose": output({
        "run": N, "too_many_short_encoders": B, "thresholds": OBJ, "encoders_per_frame_p50": NUM_OR_NULL,
        "command_buffers_per_frame_p50": NUM_OR_NULL, "short_encoder_share": NUM_OR_NULL, "fps": NUM_OR_NULL,
        "bottleneck": N, "stuck": OBJ_OR_NULL, "pauses": ARR, "why": STRINGS, "gpu_limiter": OBJ_OR_NULL, "gpu_start_latency_ms_p50": NUM_OR_NULL,
        "stutter_analysis": OBJ, "recommendations": STRINGS, "hitches": OBJ_OR_NULL,
        "display_synced_hz": NUM_OR_NULL, "gpu_idle": OBJ_OR_NULL, "gpu_activity": OBJ_OR_NULL,
        "by_label": ARR, "too_short": B, "suggested_skip_s": NUM_OR_NULL, "unpresented": UNPRESENTED, "unowned": OBJ, "suggested_actions": ACTIONS}),
    "perf_check": output({
        "run": N, "baseline": N, "verdict": {**N, "enum": ["regressed", "improved", "same"]}, "margin_pct": NUM,
        "regressed": {"type": "array", "items": OBJ}, "improved": {"type": "array", "items": OBJ}, "unchecked": STRINGS,
        "range": OBJ, "comparison": OBJ, "skipped_s": NUM, "unpresented": UNPRESENTED, "note": N, "hint": N,
        "hint_measure": N, "hint_unchecked": N, "noise": OBJ}),
    "perf_gate": output({
        "run": N, "pass": B, "checks": {"type": "array", "items": output(
            {"budget": N, "limit": NUM, "value": NUM_OR_NULL, "ok": B})}, "unpresented": UNPRESENTED,
        "skipped_s": NUM, "hint": N}),
}  # the other tools keep the open OBJECT schema
# optional on every tool; worker.call applies it, so it is added to each inputSchema in tools/list, not to TOOLS
FIELDS = {"type": "array", "items": {"type": "string"},
          "description": "result paths to keep (common.frame_pacing)"}
PAGED_TOOLS = ("perf_runs", "trace_query", "capture_records")  # the tools that return page()


TOP_KEPT = "how many to keep, largest first: passes and memory 10, incidents 3 (max 20) by default"  # perf_diagnose merges the two


RUN_URI = "metal-trace://runs/"
LIVE_RESOURCES = ("metal-trace://runs/latest", "metal-trace://project", "metal-trace://workloads")  # change as recordings are made


def run_link(run):
    """Returns the resource_link content block that points at the saved summary of `run`."""
    return {"type": "resource_link", "uri": f"{RUN_URI}{run}", "name": run, "mimeType": "application/json",
            "description": "the saved summary of this recording"}


def links_of_record(value):
    """Returns the links of what perf_record just saved: its run."""
    run = getattr(recording.RUN, "last_run", None)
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

S, I = {"type": "string"}, {"type": "integer"}
RUN = {**S, "description": "a run name from perf_runs, latest or prev"}
PAGE = {"offset": {**I, "description": "default 0"},
        "limit": {**I, "description": f"default 50, at most {config.MAX_LIMIT}"}}
TRACE = {**S, "description": "a run name from perf_runs with trace_kept or tables_kept true, or a .trace path"}
CAPTURE = {**S, "description": "a .gputrace in the runs folder, or a path inside METAL_TRACE_READ"}


def schema(properties, required=()):
    """Returns a JSON Schema object with these properties."""
    return {"type": "object", "properties": properties, "required": list(required)}


def hints(title, destructive=None, idempotent=False, open_world=False):
    """Returns a tool's MCP annotations: read-only unless `destructive` says whether its writes stop programs."""
    if destructive is None:
        return {"title": title, "readOnlyHint": True, "openWorldHint": open_world}
    return {"title": title, "readOnlyHint": False, "destructiveHint": destructive, "idempotentHint": idempotent,
            "openWorldHint": open_world}


MEMORY_FAULTS = {"type": "boolean", "description": "macOS: adds memory_faults, hitch memory_wait_ms (compressor/swap)"}
FILES = {"type": "array", "items": {"type": "string"}, "maxItems": 32,
         "description": "files to hash into the summary; compare shows changes"}
NAME = {**S, "description": "name: letters, digits, '.', '_', '-'"}
RECORD_PROPS = {"label": NAME,
         "program": {**S, "description": "path of the .exe, or macOS binary with wine=native"},
         "seconds": {**I, "description": "default 20; 30 under Wine; macOS needs ~0.8 GB free disk/s or refuses; read-back takes 1-14 s/s"},
         "wine": {**S, "description": "Wine directory holding bin/wine, or native"},
         "prefix": {**S, "description": "Wine prefix, default WINEPREFIX or ~/.wine; ignored with native"},
         "workdir": {**S, "description": "start directory, default the program's own"},
         "args": {**S, "description": "program arguments as in a shell"},
         "workload": {**S, "description": "a test program (perf_setup action=workloads); perf_install it first"},
         "api": {**S, "description": "with workload: mtl, mtl-x64 (Metal under Rosetta), vk (needs METAL_TRACE_MOLTENVK), d3d11, d3d11-x86 (32-bit) or d3d12 (under wine)"},
         "dim": {**I, "description": "drawstress, pso-churn: cube grid side, dim^3 draws a frame"},
         "example": {**S, "description": "which example, with a workload that lists them"},
         "size": {**S, "description": "where dim works: window size, 1920x1080"},
         "memory": {"type": "boolean", "description": "default true; false skips the slowest table, Metal memory (no metal_mib_peak)"},
         "env": {**S, "description": "space-separated NAME=VALUE pairs; MTL_SHADER_VALIDATION=1 or MTL_DEBUG_LAYER=1 adds `validation`"},
         "memory_free_pct": {**I, "description": "macOS, 20 to 60: holds the Mac at this % RAM free while recording; lower can freeze it; repeat the run"},
         "background": {"type": "boolean", "description": "macOS, default false; true throttles the program hard and unevenly (taskpolicy -b): repeat the run"},
         "counters": {"type": "boolean", "description": "default false; true adds gpu_counters; not on Windows; about 40 s of read-back per second"},
         "memory_faults": MEMORY_FAULTS,
         "watch": {"type": "boolean", "description": "wait up to seconds, stop 1 s after a watchdog row in METAL_TRACE_APP_EVENTS, keep the last 30 s of frames (macOS ~5 s)"},
         "tier": {**S, "enum": list(recording.TIERS),
                  "description": "default standard. light: no memory/counters; standard: memory; deep: counters + kept .trace (macOS). memory/counters override. Compare same tier"},
         "screenshots": {"type": "array", "items": I, "maxItems": 8,
                         "description": "frame numbers to save into <run>.shots/ (patched bgfx workloads)"},
         "background_load": {"type": "array", "items": {"type": "string", "enum": list(loadgen.KINDS)}, "maxItems": 3,
                             "description": "cpu, memory, disk: busy children load the machine while recording (`background` throttles the program)"},
         "fingerprint_paths": FILES}

# the experiment tools take perf_record's arguments: the full text is in perf_record, so each one says where it is
SAME = {k: {**{t: v[t] for t in ("type", "enum", "items", "maxItems") if t in v}, "description": "as in perf_record"}
        for k, v in RECORD_PROPS.items() if k not in ("fingerprint_paths", "screenshots", "watch")}

SKIP = "seconds to leave out at the start (shader compiles, loading), default 0"
COOLDOWN = {"type": "number", "description": "seconds to rest between recordings, 0-600, default 0; 60 on a laptop"}

BRANCHES = {
    "perf_record": (recording.tool_perf_record, schema(RECORD_PROPS, ["label"]), hints("Record a program", destructive=True)),
    "perf_baseline_record": (experiments.tool_perf_baseline_record, schema(
        {"name": NAME,
         "count": {**I, "description": "equal recordings to make, 1 to 10, default 3"},
         "cooldown_s": COOLDOWN,
                  "skip_s": {"type": "number", "description": SKIP + "; perf_check applies the same cut"},
         **{k: v for k, v in SAME.items() if k != "label"}}, ["name"]),
        hints("Record a reference", destructive=True)),
    "perf_baseline_delete": (analysis.tool_perf_baseline_delete, schema({"name": NAME}, ["name"]),
                             hints("Delete a reference", destructive=True)),
    "perf_sweep": (experiments.tool_perf_sweep, schema(
        {"name": NAME,
         "variable": {**S, "description": "what changes: dim, example, api, size, or env:NAME"},
         "values": {"type": "array", "items": {"type": ["string", "integer"]},
                    "description": "2 to 8 values of the variable, such as [10, 20, 30] for dim"},
         "rounds": {**I, "description": "default 1, at most 5 and 24 recordings in all"},
         "metric": {**S, "description": "app_metrics.<column>, a column of the program's telemetry"},
         "cooldown_s": COOLDOWN,
                  "skip_s": {"type": "number", "description": SKIP},
         **{k: v for k, v in SAME.items() if k != "label"}}, ["name", "variable", "values"]),
        hints("Record one run per value of a variable", destructive=True)),
    "perf_ab": (experiments.tool_perf_ab, schema(
        {"name": NAME,
         "env_a": {**S, "description": "NAME=VALUE pairs for side A, the reference (empty: none)"},
         "env_b": {**S, "description": "NAME=VALUE pairs for side B, the change under test (empty: none)"},
         "rounds": {**I, "description": "A B B A rounds, default 1 (4 recordings), at most 5"},
         "equivalence_pct": {"type": "number", "description": "% band within which B counts as equal to A (TOST over paired rounds), 0.5-50, default 3"},
         "cooldown_s": COOLDOWN,
                  "skip_s": {"type": "number", "description": SKIP},
         "fingerprint_paths": FILES,
         **{k: v for k, v in SAME.items() if k not in ("label", "env")}}, ["name", "env_a", "env_b"]),
        hints("Record two settings in A B B A order", destructive=True)),
    "perf_cold_warm": (experiments.tool_perf_cold_warm, schema(
        {"name": NAME,
         **{k: v for k, v in SAME.items() if k != "label"}}, ["name"]),
        hints("Record a run twice to find first-seen shader stutter", destructive=True)),
    "perf_attach": (recording.tool_perf_attach, schema(
        {"label": NAME,
         "process": {**S, "description": "pid, or a name in the program's command line such as Game.exe"},
         "seconds": RECORD_PROPS["seconds"],
         "wait_s": {"type": "number", "description": "0-120, default 0: seconds to wait for it to start"},
         "memory_faults": MEMORY_FAULTS},
        ["label", "process"]), hints("Record a running program", destructive=False)),
    "perf_capture": (frame_capture.tool_perf_capture, schema(
        {**{k: RECORD_PROPS[k] for k in ("label", "program", "wine", "prefix", "workdir", "args", "workload", "api", "dim",
                                         "env", "example", "size")},
         "seconds": {**I, "description": "drawing time before it, default 5"}}, ["label"]),
        hints("Capture two frames", destructive=True)),
    "perf_doctor": (preflight.tool_perf_doctor, schema({}), hints("Check the recording setup", open_world=True)),
    "project_info": (project.tool_project_info, schema({}), hints("Show the active project")),
    "perf_runs": (analysis.tool_perf_runs, schema(
        {**PAGE,
         "prefix": {**S, "description": "name starts with this"},
         "layer": {**S, "description": "layer label holds this word"},
         "tier": {**S, "enum": list(recording.TIERS), "description": "recorded with this tier"},
         "min_frames": {**I, "description": "at least this many GPU frames"},
         "only_clean": {"type": "boolean", "description": "leave out noisy_environment and unpresented runs"}}),
        hints("List recordings")),
    "perf_runs_delete": (run_delete.tool_perf_runs_delete, schema(
        {"runs": {"type": "array", "items": S, "minItems": 1, "maxItems": 50,
                  "description": "1 to 50 run names as perf_runs lists them; none may be in a perf_baseline reference"},
         "dry_run": {"type": "boolean", "description": "default true: list what would go and change nothing; false deletes"}},
        ["runs"]),
        hints("Delete recordings", destructive=True, idempotent=True)),
    "perf_compare": (analysis.tool_perf_compare, schema(
        {"a": {**S, "description": "run name or prev: the reference, such as the run before a change"},
         "b": {**S, "description": "run name or latest: the run to compare against a"},
         "short_us": {**I, "description": "an encoder under this GPU time counts as short: 10, 25 (default), 50, 100, "
                                          "250, 500 or 1000"},
         "markdown": {"type": "boolean", "description": "also return the numbers as Markdown tables, default false"},
         "skip_s": {"type": "number", "description": SKIP}},
        ["a", "b"]),
        hints("Compare two recordings")),
    "perf_matrix": (analysis.tool_perf_matrix, schema(
        {"runs": {"type": "array", "items": S, "minItems": 3, "maxItems": 8,
                  "description": "3 to 8 run names (latest and prev work); one row each"},
         "reference": {**S, "description": "the run every ratio is against (1.00x), one of runs; default the first"},
         "skip_s": {"type": "number", "description": SKIP}}, ["runs"]),
        hints("Compare three or more recordings")),
    "perf_baseline": (analysis.tool_perf_baseline, schema(
        {"name": {**S, "description": "reference name; alone, shows that reference"},
         "runs": {"type": "array", "items": S, "description": "run names to save as this reference, ideally 3 or more equal runs"},
         "skip_s": {"type": "number", "description": SKIP + "; perf_check applies the same cut"}}),
        hints("Name a reference", destructive=False, idempotent=True)),
    "perf_check": (analysis.tool_perf_check, schema(
        {"run": RUN,
         "baseline": {**S, "description": "a reference name from perf_baseline"},
         "margin_pct": {"type": "number", "description": "how far outside the reference's range FPS or GPU ms per "
                                                         "frame may fall before counting, default 3"}},
        ["run", "baseline"]), hints("Check a run against a reference")),
    "perf_export_trace": (traces.tool_perf_export_trace, schema(
        {"run": RUN}, ["run"]),
        hints("Export frames to Perfetto", destructive=False, idempotent=True)),
    "perf_gate": (analysis.tool_perf_gate, schema(
        {"run": RUN,
         "fps_min": {"type": "number", "description": "the FPS must be at least this"},
         "fps_1pct_low_min": {"type": "number", "description": "the 1% low FPS must be at least this"},
         "stutter_rate_pct_max": {"type": "number", "description": "the share of stutter frames, in %, at most this"},
         "gpu_ms_p95_max": {"type": "number", "description": "the p95 GPU ms per frame at most this"},
         "hitches_max": {"type": "number", "description": "the number of hitches at most this"},
         "metal_mib_max": {"type": "number", "description": "the peak Metal memory in MiB at most this"},
         "skip_s": {"type": "number", "description": SKIP}}, ["run"]),
        hints("Check a run against budgets")),
    "perf_history": (analysis.tool_perf_history, schema(
        {"prefix": {**S, "description": "the start of the run names to follow: letters, digits, '.', '_', '-'"},
         "limit": {**I, "description": "newest runs to keep, default 50"},
         "skip_s": {"type": "number", "description": SKIP}}, ["prefix"]),
        hints("Follow a number across runs")),
    "perf_diagnose": (analysis.tool_perf_diagnose, schema(
        {"run": RUN,
         "min_encoders": {**I, "description": "encoders per frame (median) from which the verdict can be yes, default 4"},
         "short_us": {**I, "description": "an encoder under this GPU time counts as short: 10, 25 (default), 50, 100, "
                                          "250, 500 or 1000"},
         "short_share": {"type": "number", "description": "share of short encoders from which the verdict is yes, "
                                                          "default 0.25"}}, ["run"]),
        hints("Diagnose encoder use")),
    "perf_memory_breakdown": (analysis.tool_perf_memory_breakdown, schema(
        {"run": RUN,
         "top": {**I, "description": TOP_KEPT}}, ["run"]),
        hints("Break down Metal allocations by type")),
    "perf_incidents": (analysis.tool_perf_incidents, schema(
        {"run": RUN, "top": {**I, "description": TOP_KEPT}}, ["run"]),
        hints("List the worst hitches as incidents")),
    "perf_passes": (traces.tool_perf_passes, schema(
        {"run": RUN, "top": {**I, "description": TOP_KEPT}}, ["run"]),
        hints("Rank passes by GPU time")),
    "perf_soak": (analysis.tool_perf_soak, schema(
        {"run": RUN, "warmup_s": {"type": "number", "description": "seconds left out at the start, 0-600, default 10"}},
        ["run"]),
        hints("Check a long run for memory growth and slowdown")),
    "trace_tables": (traces.tool_trace_tables, schema({"trace": TRACE}, ["trace"]), hints("List a trace's tables")),
    "trace_count": (traces.tool_trace_count, schema(
        {"trace": TRACE,
         "tables": {"type": "array", "items": S, "description": "table names from trace_query (action=tables); default the tables "
                                                                 "that matter for a translation layer"}}, ["trace"]),
                    hints("Count a trace's rows")),
    "trace_query": (traces.tool_trace_query, schema(
        {"trace": TRACE, "schema": {**S, "description": "a table name that trace_query (action=tables) lists, such as metal-gpu-intervals"},
         "pid": {**I, "description": "keep only this process's rows"},
         "window_ms": {"type": "integer", "description": "1 to 3600000: time windows of this many ms instead of rows (needs a start or time column)"},
         "where": {"type": "array", "description": "tables file only, joined by AND: {column, op, value}, op one of = != < <= > >=; a time or size column holds its number as text: compare with a number",
                   "items": {"type": "object", "properties": {"column": S, "op": {**S, "enum": ["=", "!=", "<", "<=", ">", ">="]},
                                                            "value": {"type": ["string", "number", "null"]}},
                             "required": ["column", "op", "value"]}},
         "columns": {"type": "array", "items": S, "description": "tables file only: keep these columns"},
         "order_by": {**S, "description": "tables file only: a column, or with group_by an aggregate name such as count or sum_duration"},
         "descending": {"type": "boolean", "description": "with order_by, largest first"},
         "group_by": {"type": "array", "items": S, "description": "tables file only: group rows by these columns (each group gets its count)"},
         "aggregates": {"type": "array", "description": "tables file only: {fn, column}, fn count, sum, avg, min or max; named fn_column",
                        "items": {"type": "object", "properties": {"fn": {**S, "enum": ["count", "sum", "avg", "min", "max"]}, "column": S},
                                  "required": ["fn"]}},
         **PAGE}, ["trace", "schema"]),
                    hints("Read a trace table")),
    "capture_summary": (traces.tool_capture_summary, schema({"capture": CAPTURE}, ["capture"]), hints("Summarize a capture")),
    "capture_diff": (traces.tool_capture_diff, schema(
        {"a": {**CAPTURE, "description": "the first .gputrace (usually the one before a change)"},
         "b": {**CAPTURE, "description": "the second .gputrace"}}, ["a", "b"]),
                     hints("Compare two captures")),
    "capture_records": (traces.tool_capture_records, schema({"capture": CAPTURE, **PAGE}, ["capture"]),
                        hints("Read a capture's records")),
    "capture_passes": (capture_passes.tool_capture_passes, schema({
        "capture": CAPTURE, "a": {**CAPTURE, "description": "the good .gputrace"},
        "b": {**CAPTURE, "description": "the faulty .gputrace"}}), hints("Find the pass at fault")),
    "screenshots_check": (window_watch.tool_screenshots_check, schema(
        {"path": {**S, "description": "a PNG or a folder of PNGs (in a readable folder)"},
         "process": {**S, "description": "a running program: pid or text of its command line"},
         "seconds": {"type": "number", "description": "1-600, default 20"},
         "sequence": {"type": "boolean", "description": "true: the PNGs, in name order, are frames of one run"},
         "ignore_rects": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}, "maxItems": 8,
                          "description": "areas to leave out, [x0, y0, x1, y1] as fractions 0 to 1"},
         "reference": {**S, "description": "PNG or folder to compare by file name"},
         "save_diff": {"type": "boolean", "description": "save FLIP maps under METAL_TRACE_OUT"},
         "min_ssim": {"type": "number", "description": "0-1: a pair with an SSIM under it is changed"},
         "grid_cells": {"type": "boolean", "description": "true: checks a 16x16 grid"}}, []),
                          hints("Flag black, flat, frozen or flickering screenshots", destructive=False, idempotent=True)),
    "wine_log_census": (winelog.tool_wine_log_census, schema(
        {"path": {**S, "description": "a Wine debug log, or a folder of logs (in a readable folder), 50 at most"},
         "top": {**I, "description": "messages to list, 1 to 100, default 15"}}, ["path"]),
                        hints("Count what a Wine log says is missing or wrong")),
    "gpu_family": (traces.tool_gpu_family, schema(
        {"name": {**S, "description": "a family (Apple7 to Apple10) or a chip (M1 Pro, M2, M4 Max, A17 Pro)"}},
        ["name"]), hints("Apple GPU family facts")),
    "workload_list": (workloads.tool_workload_list, schema({}), hints("List test programs")),
    "workload_fetch": (workloads.tool_workload_fetch, schema(
        {"name": {**S, "description": "a workload name from perf_setup (action=workloads), such as drawstress"}}, ["name"]),
        hints("Download a test program", destructive=False, idempotent=True, open_world=True)),
    "presentmon_install": (workloads.tool_presentmon_install, schema({}),
                           hints("Install PresentMon (Windows)", destructive=False, idempotent=True, open_world=True)),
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
        "hints": hints("Record a program", destructive=True),
        "doc": (
            "Records one run of a program's GPU frames and writes its summary as <label>_YYYYMMDD-HHMMSS.json in the "
            "runs folder (METAL_TRACE_OUT; never overwrites). Use it to measure one setting once; "
            "for equal runs kept as a reference perf_baseline (action=record), to vary one "
            "setting perf_experiment, to find past runs perf_runs. One recording runs at a time. "
            "action=launch (default): starts program (or a test workload) for seconds (1-3600) at tier "
            "light, standard or deep (deep is macOS only), then stops every program of its Wine prefix, or the native "
            "program it launched; refused before it starts when the Wine, disk, lock or screen is not ready. The "
            ".trace is kept only with tier deep or KEEP_TRACE=1. "
            "action=attach: records an already-running process without stopping it; no matching process is an error. "
            "action=capture (macOS 27): launches and stops it the same way, but saves two frames as "
            "<label>_<time>.gputrace (can take GBs) for capture_read and times nothing. Returns the "
            "summary (GPU ms per frame, frame intervals, FPS, Metal and resident memory) and run name, or the "
            "capture's name."
        ),
    },
    "perf_baseline": {
        "actions": {"save": "perf_baseline", "record": "perf_baseline_record", "delete": "perf_baseline_delete"},
        "default": "save",
        "hints": hints("Save or record a reference", destructive=True, idempotent=False),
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
        "hints": hints("Run a multi-recording experiment", destructive=True),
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
        "hints": hints("Download a test program or PresentMon", destructive=False, idempotent=True, open_world=True),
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
        "hints": hints("Inspect setup, project, GPU family or workloads", open_world=True),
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
        "hints": hints("List recordings or follow a trend"),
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
        "hints": hints("Compare two or more recordings"),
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
        "hints": hints("Check a run against a reference or budgets"),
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
        "hints": hints("Diagnose one run"),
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
        "hints": hints("Inspect a kept .trace or tables file"),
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
        "hints": hints("Inspect or compare .gputrace captures"),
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
    return schema(props, required)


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
    return PAGED if branch_name in PAGED_TOOLS else OUTPUTS.get(branch_name, OBJECT)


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

PROMPTS = {
    "compare-layer": {
        "description": "Records a test program in native Metal and under a translation layer, then diagnoses and "
                       "compares both runs",
        "arguments": [{"name": "workload", "description": "a workload from perf_setup (action=workloads), default drawstress"},
                      {"name": "api", "description": "the API run under Wine: d3d12 (default), d3d11 or d3d11-x86"}],
    },
    "diagnose-stutter": {
        "description": "Records a program twice to tell first-seen shader stutter from steady stutter, then diagnoses it",
        "arguments": [{"name": "workload", "description": "a workload from perf_setup (action=workloads), default drawstress"},
                      {"name": "api", "description": "the API the workload runs: mtl (default, native Metal), d3d12, d3d11 or d3d11-x86"}],
    },
    "bisect-regression": {
        "description": "Finds the commit that made a workload slower: git bisect, with a recording and a check at each step. "
                       "The recordings use a workload, so a commit must change what the workload runs (its arguments or "
                       "environment)",
        "arguments": [{"name": "good_rev", "required": True,
                       "description": "a commit, tag or branch name that was fast (letters, digits, . _ -)"},
                      {"name": "bad_rev", "required": True,
                       "description": "a commit, tag or branch name that is slow (letters, digits, . _ -)"},
                      {"name": "workload", "description": "the workload to record, default drawstress"},
                      {"name": "api", "description": "the API the workload runs: mtl (default, native Metal), d3d12, d3d11 or d3d11-x86"}],
    },
    "triage-regression": {
        "description": "Decides whether a slower run is a real regression, and where it comes from: checks it against a "
                       "reference or the run before, diagnoses it and follows the number across runs",
        "arguments": [{"name": "run", "description": "the run to triage, default latest (the newest recording)"},
                      {"name": "baseline", "description": "a reference name from perf_baseline; without it the run is "
                                                           "compared with an earlier run"}],
    },
    "audit-bgfx": {
        "description": "Audits a bgfx program on Metal with the drawstress workload (bgfx's own stress test): native "
                       "Metal against a translation layer, scaling with draw count, first-seen shader stutter and memory",
        "arguments": [{"name": "api", "description": "the API run under Wine: d3d12 (default), d3d11 or d3d11-x86"}],
    },
    "setup-ci-gate": {
        "description": "Sets up a CI gate for a workload: a reference of equal runs, a budgets file and the two commands "
                       "a job runs",
        "arguments": [{"name": "workload", "description": "a workload from perf_setup (action=workloads), default drawstress"},
                      {"name": "api", "description": "the API the workload runs: mtl (default, native Metal), d3d12, d3d11 or d3d11-x86"},
                      {"name": "name", "description": "the reference's name, default ci-baseline"}],
    },
}  # each prompt also holds "render", the function that builds its text from the arguments; prompts/list leaves it out


def prompt_compare_layer(workload="drawstress", api="d3d12"):
    """Returns the steps of the compare-layer prompt for `workload` and `api`."""
    entry = config.WORKLOADS.get(workload) or {}
    panel = entry.get("shots_ignore")
    more = " example=<the same one in both runs, from the workload's shots>" if entry.get("examples") else ""
    more += " screenshots=[60]" if entry.get("shots") else ""
    ignore = (f" ignore_rects={json.dumps(panel)} (bgfx's own panels, which name the API and print live figures)"
              if panel else "")
    return (
        f"Compare {workload} in native Metal with {workload} through {api} under the Wine in METAL_TRACE_WINE, with "
        "the metal-trace tools:\n"
        f"1. perf_install action=workload name={workload} (it is skipped when already downloaded).\n"
        f"2. perf_record label={workload}-mtl workload={workload} api=mtl{more} seconds=20.\n"
        f"3. perf_record label={workload}-{api} workload={workload} api={api}{more} seconds=30.\n"
        "4. perf_compare a=<the mtl run> b=<the other run>, and perf_diagnose on the other run for its verdict.\n"
        "5. If both runs saved screenshots, screenshots_check path=<the other run>.shots reference=<the mtl run>.shots"
        f"{ignore}.\n"
        "Report perf_compare's metrics and encoders as one table (a, b, change), then its labels with the largest "
        "change in GPU ms per frame, then the verdict. Say which runs are in too_short, and that one pair of runs is "
        "not enough to call a difference real: repeat both before concluding."
    )


PROMPTS["compare-layer"]["render"] = prompt_compare_layer


def prompt_diagnose_stutter(workload="drawstress", api="mtl"):
    """Returns the steps of the diagnose-stutter prompt for `workload` run with `api`."""
    # its second pair would find the pipelines of the first one built
    again = (" from other pipelines, adding env=DRAWSTRESS_CHURN_START=2000 (then 4000, 6000 and 8000) to step 2, because "
             "those already built are not slow again" if workload == "pso-churn" else "")
    return (
        f"Find out whether {workload} stutters because pipelines are built while it runs, with the metal-trace tools:\n"
        f"1. perf_install action=workload name={workload} (it is skipped when already downloaded).\n"
        f"2. perf_experiment action=cold_warm name={workload}-stutter workload={workload} api={api} seconds=30. It records the program twice.\n"
        "3. Read first_seen_hitches (shader_compile hitches only the first run had), extra_hitches_in_first (hitches of "
        "any cause the first run had more) and compiler_busy_ms of both runs.\n"
        "4. perf_diagnose run=<the first run's name> and perf_diagnose run=<the second run's name>: its stutter_analysis "
        "is the steady state.\n"
        "Say which case it is: first_seen_hitches above 0 means the first frames compile shaders (cache them or build "
        "the pipelines at load); hitches in both runs with causes other than shader_compile mean steady stutter, and "
        "the stutter_analysis of perf_diagnose says where to look. Name the cause counts you read. A run with `unpresented` in "
        "perf_diagnose had its window hidden: record it again with the window visible before concluding. A run under 100 frames is "
        "too_short to trust, and one pair of runs is not enough to call a cause real: repeat before concluding"
        f"{again}."
    )


def prompt_bisect_regression(good_rev, bad_rev, workload="drawstress", api="mtl"):
    """Returns the steps of the bisect-regression prompt. A revision that starts with '-' would be read by git as an
    option, so it is refused (the protocol answers with an invalid-params error)."""
    good_rev, bad_rev = str(good_rev), str(bad_rev)  # the protocol passes a number as it came
    if good_rev.startswith("-") or bad_rev.startswith("-"):
        raise TypeError("a revision does not start with '-'")
    return (
        f"Find the commit that made {workload} slower, between {good_rev} (fast) and {bad_rev} (slow). You run git with "
        "your own permissions: this server runs no commands. Work in the program's repository, with a clean tree.\n"
        f"1. perf_install action=workload name={workload} (it is skipped when already downloaded).\n"
        f"2. git checkout {good_rev}, then perf_baseline action=record name=bisect-good workload={workload} api={api} seconds=30.\n"
        f"3. git bisect start {bad_rev} {good_rev}\n"
        f"4. At each step perf_record label=bisect-<short commit> workload={workload} api={api} seconds=30, then "
        "perf_check run=<that run> baseline=bisect-good. It is good when perf_check does not report a regression.\n"
        "5. Repeat step 4 once before you mark the commit: one run is not enough to call it slow. If the two "
        "disagree, record a third and take the majority; a run under 100 frames is too_short, record it again longer.\n"
        "6. git bisect good or git bisect bad, and go on until git names the first bad commit. Then git bisect reset.\n"
        "Report that commit, and the perf_check numbers of the last good and the first bad step."
    )


PROMPTS["diagnose-stutter"]["render"] = prompt_diagnose_stutter
PROMPTS["bisect-regression"]["render"] = prompt_bisect_regression


def prompt_triage_regression(run="latest", baseline=None):
    """Returns the steps of the triage-regression prompt for `run`, checked against the reference `baseline` when given."""
    judge = (f"1. perf_check run={run} baseline={baseline}: its verdict, regressed reasons and range say whether the run "
             "is outside the reference's noise." if baseline else
             "1. perf_runs limit=10 and pick the run just before the one you triage (same tier and layer); perf_compare "
             f"a=<that run> b={run}.")
    return (
        f"Decide whether the run {run} is a real regression, and where it comes from, with the metal-trace tools:\n"
        f"{judge}\n"
        "2. Before you believe a number, read its flags: too_short (under 100 frames), noisy_environment, unpresented, "
        "layer, tier and measure differences. A flagged run is recorded again before it counts.\n"
        f"3. perf_diagnose run={run}: the bottleneck, the stutter_analysis and the suggested_actions; run the first "
        "suggested action that fits.\n"
        "4. perf_runs action=history prefix=<the start of the run's name> shows the trend: a change smaller than the spread_pct of "
        "the reference is noise.\n"
        f"5. If Metal memory moved, perf_diagnose action=memory run={run} says which resource types grew.\n"
        "Report: real regression, noise or unknown, with the numbers that decide it and the one thing to try next. One "
        "pair of runs is not enough: repeat before calling it real."
    )


def prompt_audit_bgfx(api="d3d12"):
    """Returns the steps of the audit-bgfx prompt: drawstress, bgfx's stress test, in native Metal and through `api`."""
    return (
        f"Audit a bgfx program's Metal path with drawstress, through {api} under the Wine in METAL_TRACE_WINE, with the "
        "metal-trace tools:\n"
        "1. perf_setup action=doctor: fix what it says is missing before you record. perf_install action=workload name=drawstress (it is skipped "
        "when already downloaded).\n"
        f"2. perf_record label=audit-mtl workload=drawstress api=mtl seconds=20, then perf_record label=audit-{api} "
        f"workload=drawstress api={api} seconds=30.\n"
        "3. Right after step 2: perf_compare a=prev b=latest (a run's name is its label with the date and time added, so "
        "take the names from perf_runs if you recorded anything since), then perf_diagnose run=prev and run=latest: "
        "encoders and command buffers per frame, the share of short encoders, the bottleneck.\n"
        f"4. perf_experiment action=sweep name=audit-dim variable=dim values=[10, 20, 30] workload=drawstress api={api} seconds=30: does GPU "
        "ms per frame grow with the draw count as a straight line, or does a step show a limit?\n"
        f"5. perf_experiment action=cold_warm name=audit-cold workload=drawstress api={api} seconds=30: first_seen_hitches above 0 means "
        "pipelines are built while it runs.\n"
        "6. perf_diagnose action=memory run=<the layer run of step 2, named in perf_runs>: resource types allocated and dropped.\n"
        "Report one table per step and the three changes most likely to help, ordered by the evidence. Runs under 100 "
        "frames are too_short, and one pair of runs is not enough to call a difference real: repeat before concluding."
    )


def prompt_setup_ci_gate(workload="drawstress", api="mtl", name="ci-baseline"):
    """Returns the steps of the setup-ci-gate prompt for `workload` run with `api`, the reference being `name`."""
    return (
        f"Set up a CI gate for {workload} with the metal-trace tools; the job needs a self-hosted macOS runner, because "
        "recording needs Instruments:\n"
        "1. perf_setup action=doctor: fix what it says is missing on the runner's Mac.\n"
        f"2. perf_install action=workload name={workload} (it is skipped when already downloaded), then perf_baseline action=record "
        f"name={name} workload={workload} api={api} seconds=30 count=3 cooldown_s=60.\n"
        f"3. perf_baseline name={name}: read spread_pct; a reference whose spread is wide cannot catch a small change, "
        "so record it again on a quieter Mac.\n"
        "4. Write metal-gpu-trace.budgets.json in the repository (version 1) with limits a little outside the range "
        "of the reference, for example fps min and gpu_ms_p95 max; perf_check action=budgets run=<one of the reference's runs> with "
        "the same numbers tells you they hold.\n"
        "5. The job records the program, then runs `metal-gpu-trace check <run> "
        f"{name}` (exit 1 means regressed) and `metal-gpu-trace gate <run>` (exit 1 means a budget failed); exit 2 "
        "means it could not be judged, such as under 100 frames.\n"
        "Report the reference's range, the budgets you chose and why, and the two commands for the job."
    )


PROMPTS["triage-regression"]["render"] = prompt_triage_regression
PROMPTS["audit-bgfx"]["render"] = prompt_audit_bgfx
PROMPTS["setup-ci-gate"]["render"] = prompt_setup_ci_gate
