---
name: metal-gpu-trace
description: Measure and compare a program's GPU performance with the metal-gpu-trace MCP server (Metal System Trace or macOS's own numbers on Apple silicon, PresentMon on Windows, games under Wine). Use when the user asks to record a game or app, check its FPS or GPU time per frame, find why it stutters, hitches or is slow, compare before and after a change, save a baseline, catch a regression or gate CI on performance, or compare native Metal with a translation layer.
---

# metal-gpu-trace

Picks the server's tool for each job and the order to call them in. The server's instructions hold the limits
(seconds under Wine, minimum frames, cooldown): follow them. Tool calls below are written `tool action=… key=value`.

## Before the first recording

1. `perf_setup action=doctor`: fix every check marked fatal, using its solution, before recording (`xctrace` missing does not stop
   `tier=quick`).
2. `perf_setup action=project` says which runs folder is active.
3. No program of the user's own: `perf_setup action=workloads`, then `perf_install action=workload name=<workload>`.
4. Ask for the program's path. Tell the user to keep its window visible, the screen unlocked and other GPU work off.

## Pick the tool

| The user wants | Call |
|---|---|
| One measurement | `perf_record label=<name> program=<path> seconds=<s>`; a program already running: `perf_record action=attach process=<name or pid>` |
| Only FPS and GPU time, or a Mac without Xcode | `perf_record tier=quick label=<name> program=<path> seconds=<s>` (macOS 27; no 1 % low, stutter or passes; compare only with quick runs) |
| Which graphics layers it draws through | `graphics_api.chain` and `confidence` in the summary of any macOS run |
| Why one run is slow | `perf_diagnose run=<run>`; memory grows or the run stalls: `perf_diagnose action=memory run=<run>`; the worst hitches one by one: `perf_diagnose action=incidents run=<run>`; a long run that leaks or slows: `perf_diagnose action=soak run=<run>` |
| How two runs differ | `perf_compare a=<run> b=<run>` (`a=prev b=latest` for the last two); 3 to 8 runs: `perf_compare action=matrix runs=[…]` |
| Better or worse with a setting | `perf_experiment action=ab name=<name> env_a=<NAME=VALUE> env_b=<NAME=VALUE> rounds=<n>`; add `fingerprint_paths=[…]` when a rebuild must not slip in |
| GPU time across values of a setting | `perf_experiment action=sweep name=<name> variable=<var> values=[…]` |
| Stutter only the first time a scene shows | `perf_experiment action=cold_warm name=<name>`, or the `diagnose-stutter` prompt |
| A reference to guard | `perf_baseline action=record name=<name> count=3`, later `perf_check run=<run> baseline=<name>` |
| Fixed limits | `perf_check action=budgets run=<run> fps_min=<n> gpu_ms_p95_max=<ms>` |
| Find run names | `perf_runs prefix=<start of label>` |
| Trend over many runs | `perf_runs action=history prefix=<start of label>` |
| Raw Instruments tables | `trace_query action=tables trace=<run>`, then `trace_query action=query trace=<run> schema=<schema>` |
| Inside one frame (.gputrace) | `capture_read capture=<file>`; two captures: `capture_read action=diff a=<file> b=<file>` |
| A timeline to open in Perfetto | `perf_export_trace run=<run>` |
| Black, frozen or flickering screenshots | `screenshots_check path=<folder> sequence=true` (`grid_cells=true` for magenta, local flicker, spreading black) |
| What a Wine log says is missing | `wine_log_census path=<log>` |
| Free disk | `perf_runs_delete runs=[…]` (a dry run by default; read it, then pass `dry_run=false`) |

On a laptop set `cooldown_s` on `perf_baseline action=record` and `perf_experiment` (`action=ab` or `action=sweep`). Use tier light to iterate
(quick when FPS is enough) and standard to decide. To read a few numbers, pass `fields` with dotted paths such as `common.frame_pacing.fps_1pct_low`.

## Prompts for longer jobs

Fetch one with prompts/get and follow its steps: `compare-layer` (native Metal against a translation layer),
`diagnose-stutter`, `triage-regression` (is a slower run real), `bisect-regression` (which commit slowed it),
`audit-bgfx`, `setup-ci-gate` (reference, budgets file and the CI commands).

## Before trusting a number

- Read the flags first: `too_short`, `noisy_environment`, `unpresented` (the window was hidden) and, in a comparison,
  `mismatch` (different API, layer, present mode or Mac). A flagged run is recorded again before it counts.
- One run proves nothing. Repeat it, or use `perf_baseline action=record` or `perf_experiment action=ab`.
- When `suggested_actions` is not empty, run the first one that fits before guessing.
- Many `cpu_or_wait` hitches on a Mac short of memory: record again with `memory_faults` (`perf_record`, also with
  `action=attach`); a hitch spent getting memory back from the compressor or swap is then `memory_wait`.
- A recording that is refused says why and how to fix it; run `perf_setup action=doctor` again after the fix.

## Report to the user

A table of the numbers that decide (FPS, 1 % low, GPU ms per frame, stutter, memory), the verdict (better, worse,
same or unknown), the flags you saw and the one thing to try next. "Same" means within the noise of equal runs.
