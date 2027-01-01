"""The words and shapes of the tools' arguments and answers: the JSON Schema pieces registry builds its tool list from."""
from metal_gpu_trace import background_load as loadgen
from metal_gpu_trace import config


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
        "passes": OBJ,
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
TOP_KEPT = "how many to keep, largest first: passes and memory 10, incidents 3 (max 20) by default"  # perf_diagnose merges the two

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
         "seconds": {**I, "description": "default 20; 30 under Wine; macOS needs ~0.8 GB free disk/s; read-back takes 1-14 s/s"},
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
         "tier": {**S, "enum": list(config.TIERS),
                  "description": "default standard. quick: FPS, GPU ms, no Instruments (macOS 27); light: no memory/counters; standard: memory; deep: counters + kept .trace (macOS). memory/counters override. Compare same tier"},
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
