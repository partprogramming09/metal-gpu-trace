# The summary, key by key

**Reader:** people who add, read or change a key of the summary JSON. Reviewed 2026-11-18.

> **In short:** the summary is the small file with the numbers of one recording. Three pieces of code add keys one after
> another, and some keys depend on what the recording captured, so a reader must treat conditional keys as optional.

Back to the [index](./index.md). Example: a real summary here has `label`, `trace`, `process`, `device`, `gpu`, `encoders` and a few more, but no `machine` or `context` ([E3](./evidence-runs.md#e3-keys-of-real-summaries)).

Keys are written in sequence by:

1. `perf_report.summarize` builds it from the `.trace` (`perf_report.py::summarize`) and writes the first `.json`.
2. `recording.finish` adds `layer`, `context`, `tier`, `retention`, `app_metrics` (when the program wrote its file), rebuilds `common` and rewrites the file (`recording.py::finish`).
3. On Windows, `perf_record_windows.py` builds a smaller object (`perf_record_windows.py::record_windows`), then `finish` does step 2 on it.

## The generations

`schema_version` says the generation (`metrics.py::SCHEMA_VERSION`, read by `metrics.schema_of`, `metrics.py::schema_of`). Without it a summary is generation 1, and every tool still reads 1, 2 and 3 (`CHANGELOG.md`, 0.27.0, Changed).

| Generation | What it added | Shipped in |
|---|---|---|
| 1 | The original keys | before 0.27.0 |
| 2 | Compressed tables, `tier`, `retention` (`metrics.py::SCHEMA_VERSION`) | 0.27.0 (`CHANGELOG.md`) |
| 3 | The `common` block (`metrics.py::SCHEMA_VERSION`) | 0.27.3; the code writes it |

**Every real summary here is generation 1** (E3: no `schema_version`, `common`, `tier` or `retention`), recorded before 0.27.0. The key lists below come from the code; a generation 3 summary was recorded on macOS and on Windows for 0.27.3 (see [its proof](../../evidence/v0.27.3.md)); the real files in this repository's runs folder are still older. Every key in a real file is in these tables (E3, known limit 11).

## Keys of a macOS summary: always present

| Key | Holds | Written at; read by |
|---|---|---|
| `schema_version` | The generation (first key) | `perf_report.py::summarize`; `analysis.py::tool_perf_runs` via `metrics.schema_of` |
| `label`, `template`, `duration_s` | Recording label, Instruments template name, seconds recorded | `perf_report.py::summarize`; `analysis_advice.py::suggested_actions`, `analysis.py::tool_perf_diagnose`, `analysis_advice.py::_startup_skip_s` |
| `trace` | Name of the `.trace`, kept after the file is deleted | `perf_report.py::summarize`; nothing in `src/` reads it (`rg`); `perf_runs` tests the file (`analysis.py::tool_perf_runs`) |
| `process` | `name`, `pid`, `termination-reason`, `arguments` (shareable via `public_arguments`) | `perf_report.py::summarize`; `analysis.py::tool_perf_runs` (`arguments`), `recording.py::run_recording` (`termination-reason`) |
| `device` | `platform`, `model`, `memory-size`, `os-version`; machine name and UUID left out on purpose | `perf_report.py::summarize`; `analysis_compare.py::measurement`, `metrics.py::common_block` |
| `machine` | Chip, cores, RAM, macOS, `screen_locked`, and `power` (low power mode and heat at the start and the end, see [power and heat](../summarizing/power-and-heat.md)). **It can be `null`**: when this Mac is not the one that recorded the trace, or a fact cannot be read; then there is no `power` either | `perf_report.py::summarize` (`perf_report_host.py::machine_info`); `recording.py::run_recording` (`power`); `analysis_compare.py::compare_summaries` (locked screen), `analysis_compare.py::compare_summaries` (`power`) |
| `missing_tables` | Instruments tables the trace did not have | `perf_report.py::summarize`; no reader in `src/` (`rg`) |
| `gpu` | `intervals`, `frames`, `frame_gpu_ms`, `per_channel_ms`, `frame_interval_ms`, `start_latency_ms`, `fps_estimate`, pacing keys below | `perf_report.py::summarize`; `perf_runs`, compare, diagnose, gates (`analysis.py`) |
| `encoders` | Encoders and command buffers per frame, shortest encoders, top 20 labels | `perf_report.py::summarize`; `analysis_compare.py::compare_summaries`, `analysis.py::tool_perf_diagnose` |
| `gpu_idle` | When the GPU waited | `perf_report.py::summarize`; `analysis_compare.py::compare_summaries`, `analysis.py::tool_perf_diagnose` |
| `gpu_performance_state_share` | Time share per GPU clock state; `{}` if none | `perf_report.py::summarize`; `analysis_compare.py::gpu_state_level` |
| `hitches` | `count`, `per_minute`, `threshold_ms`, `causes` (`shader_compile`, `thermal`, `memory_growth`, `gpu_heavy`, `disk_read`, `memory_wait`, `idle_wait`, `cpu_or_wait`), 20 `worst` (each carries `gpu_ms`, the GPU ms of the frame that ran during it, from 0.41.0; each may also carry `gpu_idle_ms`, `encoders` and `short_encoder_share` (from 0.41.0: the time inside the interval the GPU ran none of the program's work, and that frame's encoders and share under 25 µs), `cpu_pct`, `disk_read_mib_s`, `system_pressure` (from 0.42.0, macOS: the worst memory pressure level, `normal`, `warning` or `critical`, sampled in `(lo - 1000, hi + 1000]`, null with no sample; a label, never a cause), `window_state` (from 0.42.0, macOS: the worst state of the program's window over the same span, as in `window_visibility`; a label too), `memory_wait_ms` (with `memory_faults`: ms of the interval in which at least one thread waited on the compressor or swap), `top_limiter`, and `events` from `METAL_TRACE_APP_EVENTS`) | `perf_report.py::summarize`; `analysis.py::steady_summary`, `analysis.py::tool_perf_diagnose` |
| `memory_faults` | only when recorded with `memory_faults`: `faults` (the program's virtual-memory faults), `memory_wait_ms` (time in Decompress Memory, Decompress Memory from Swap and Anonymous Memory Page In, summed over threads), `by_operation` (`{operation: {count, ms}}`); the table is not kept in `<run>.tables.sqlite` (its rows carry the program's stacks) | `perf_report.py::memory_fault_summary` |
| `common` | `frame_pacing`, `memory_pressure`, `boundness`, `submission_overhead`, `api` (its `runtime` is `metal` on macOS and `unknown` on Windows, which does not read it from PresentMon yet), `background_load` (the kinds of busy children the recording ran, from `cpu`, `memory`, `disk`; `[]` when none, the same on both platforms), from `metrics.common_block` | `perf_report.py::summarize`, rebuilt `recording.py::finish`; `analysis_compare.py::memory_pressure_change` |
| `layer` | Translation layer: Wine with overrides and DLL hashes, `none` (native), `unknown` (attached), MoltenVK, Rosetta | `recording.py::finish`; `recording.py::identity`, `metrics.layer_label` |
| `context` | `git` (short commit and `dirty`, or null) and `instruments` (version, or null); since 0.32 also `env_keys` (the sorted names, never the values, of the variables the run was given) and, when `fingerprint_paths` was passed, `fingerprint` (per file: base name, first 16 hex digits of its SHA-256, size) | `recording.py::finish`, `recording.py::run_context`; `recording.py::context_change` |

A summary from a hand-run `perf_report.py` has no `layer` or `context`: they come from `recording.finish` (confirmed: assigned only at `recording.py::finish`).

The pacing keys in `gpu` come from `frame_pacing` (`perf_report_frames.py::frame_pacing`), only when there are frame gaps: `fps_1pct_low` and `fps_01pct_low` (null unless 100 and 1000 frames), `stutter_rate_pct` and `frame_jitter_ms` (more than one gap), `throttling_analysis` (five gaps or more).

## Keys of a macOS summary: present only on a condition

| Key | Condition (from the `if` around the assignment) | Written at |
|---|---|---|
| `tier` | `recording.finish` got a tier: `perf_record` passes one, `perf_attach` does not | `recording.py::finish` |
| `retention` | `METAL_TRACE_MAX_DISK_MB` set, no other recording running, at least one file removed: `{freed_mb, removed, trace_dropped}` | `recording.py::finish` |
| `app_metrics` | The program wrote a file at the path in `METAL_TRACE_APP_METRICS`. The recording sets that variable only when some temporary folder has a path without spaces; the file must be a plain file (not a link or a folder); an empty file gives `samples: 0`. See [Program telemetry](../recording/macos-journey.md#program-telemetry) | `recording.py::finish` (`app_metrics.safe_read`); `app_metrics.py::read` |
| `app_events` | The program wrote a CSV (`unix_ms,kind,label`) at the path in `METAL_TRACE_APP_EVENTS`: `{source, count, kinds}` (plus `truncated` / `issues` when any). When `started_unix_ms` and `hitches.worst` exist, each hitch also gets up to 5 matching `events` (`{t_ms, kind, label}`) in `[window_ms[0] - 1000, window_ms[1]]` | `recording.py::finish` (`app_events.safe_read`, `app_events.attach`); `app_events.py::read` |
| `watch` | from 0.43.0, macOS and Windows, only in a run recorded with `perf_record` `watch=true`: `triggered` (`METAL_TRACE_APP_EVENTS` holds the `unix_ms,kind,label` header and a `<digits>,watchdog` row, the rule the recording stopped on 1 s after the first such row), with that row's `label` and `at_s` (seconds from the start, as `started_unix_ms` counts; left out when the row's time is before the start, as with a seconds clock), and `kept_s`, the seconds of frames the run kept: about 5 s on macOS (xctrace's ring buffer, whatever the wait), up to 30 s on Windows (the engine keeps the frames of the last 30 s, so `gpu` and `common` describe them; `duration_s`, `process_rss_mib`, `process_disk_read_mib_s`, `gpu_noise` and `presentmon` cover the whole wait). `triggered: false` means the run waited all of `seconds`. | `recording.py::finish` (`app_events.watch`) |
| `gpu.unpresented` | The program stopped presenting; later work is left out of the frames | `perf_report.py::summarize` |
| `gpu.channel_busy_s` | macOS only: `{channel: seconds}` of own GPU work that has a frame number, across presented and unpresented frames | `perf_report.py::summarize` |
| `detected.workload_profile` | macOS only: `{value, confidence, basis}`; `compute` (half or more of the GPU time), `headless` (always `low`: 0 presented frames and no render channel) or `render` (`low` with 2 presented frames or fewer). A label only: `gpu.unpresented` does not depend on it | `metrics.py::workload_profile` |
| `detected.layer_kind` | `{value, confidence, basis}`; `dxmt`, `mullion`, `d3dmetal`, `moltenvk`, `dxvk`, `vkd3d`, `native`, or `null` when it cannot be told. It comes first from the layer block and the Windows engine's modules, and only then from the variable names the run set (`MULLION_`, `DXMT_`, `D3DM_`, `DXVK_`, `VKD3D_`, `MVK_`); `basis` names what decided it, never a value or a path. Never in `common`: the two platforms do not detect the same things | `metrics.py::layer_kind` |
| `encoder_switches_per_frame` | macOS only: stats of how often neighbouring encoders of a frame change kind (render, compute, blit; from the GPU channel of their intervals), so a pass-heavy translation layer shows more | `metrics.py::encoder_switches` |
| `unlabeled_encoder_share` | macOS only, with the encoders table: the share (0 to 1) of encoder GPU time in encoders with no label or Instruments' default name (`Render Command`, `Blit Command`) | `metrics.py::unlabeled_encoder_share` |
| `app_metrics.phases` | only when the program's telemetry file has a `phase` column: each column's stats per phase ([the guide](../recording/bgfx-telemetry.md)) | `app_metrics.py::by_phase` |
| `metal_memory_mib` | Metal memory table read (`memory` true: not `light` tier, not `PERF_MEMORY=0`); `{"samples": 0}` if no sample | `perf_report.py::summarize` |
| `process_rss_mib` | `<run>.rss.csv` exists beside the trace. On macOS, up to 0.43.0 a launched program's value also held the recorder's two samplers, about 37 MiB | `perf_report.py::summarize` |
| `process_disk_read_mib_s` | `<run>.disk.csv` exists beside the trace (macOS) or sampled per second on Windows: stats of per-second disk read rates in MiB/s (`{"count": 0}` when empty). On macOS, a hitch whose mean disk read rate in `(lo - 1000, hi + 1000]` is at least 50 MiB/s is attributed to `disk_read` and carries `disk_read_mib_s`; the samples are matched on the trace's clock (`started_unix_ms`), up to 0.43.0 on the sampler's, seconds off. A second that could not be read joins the next one in a single sample. The stats divide by whole seconds and the hitch by the real time between readings, so a late reading can make them differ | `perf_report.py::summarize`; `perf_record_windows.py::record_windows`; `perf_report_frames.py::attribute_hitches` |
| `system_memory_pressure` | from 0.42.0, macOS: `<run>.pressure.csv` exists beside the trace (`sysctl kern.memorystatus_vm_pressure_level` once per second, stamped in Unix ms): `samples`, `share` of samples at `normal`, `warning` and `critical`, the `worst` level and `source`; `{"samples": 0}` when sysctl answered nothing. The whole Mac's level, not the program's own memory (that is `common.memory_pressure`) | `perf_report.py::summarize`; `perf_report_frames.py::pressure_summary` |
| `window_visibility` | from 0.42.0, macOS: `<run>.window.csv` exists beside the trace (the window server's list of windows once per second): `samples`, `share` of samples per state and `source`. States, best to worst: `no_window` (the program has no window of 64 x 64 points or more), `onscreen`, `covered` (windows of other programs in front cover half its area or more) and `offscreen` (hidden, minimized or on another Space). Under Wine the window's owner is the `.exe` process (seen with `drawstress`). What a program does when its window is not on screen is its own: native `drawstress` stops presenting and keeps drawing (`gpu.unpresented`). Both samplers stamp the wall clock and the summary matches them to hitches from `started_unix_ms`, as `app_events` | `perf_report.py::summarize`; `window_state.py::classify` |
| `crash` | from 0.43.0, macOS, when the crash report folder exists: the program's crash reports (`.ips`, bug type 309) and its direct children's, captured from 1 s before the trace's start to 5 s after its end: `source` (`macos_crash_report`), `count`, `reports` (the first 5 by time: `process`, `relation` `program` or `child`, `at_s` since `started_unix_ms`, `exception`, `signal`, `subtype` without its address, `translated` under Rosetta, and `image` and `symbol` of the crashed thread's first frame outside the system libraries), `unreadable` when some report could not be read, and `error` when the folder could not be read. Matched by pid only; a grandchild's crash is not seen. A report is waited for (up to 10 s) only when the launched process itself ended on a crash signal. A program that crashes under Wine usually leaves no report: Wine catches the fault, and `wine_crash` says so | `crash_reports.py::find`; `recording.py::crash_block` |
| `wine_crash` | from 0.43.0, macOS, a program launched under Wine whose output has Wine's `wine: ... at address ... (thread ...), starting debugger...` line: the exceptions Wine caught with no handler, in the program or another process of its Wine (the line names a thread, not a process). `source` (`wine_log`), `count`, `reports` (the first 5 in order: `exception` such as `page fault`, `division by zero`, `stack overflow`, `unimplemented function`, `exception`, or `other` for a message this version does not know, with `access` `read`, `write` or `execute` for a page fault, `function` for an unimplemented one and `code` for an exception code). No time and no address: Wine's line has no time. Wine's debugger then keeps that process frozen until the recording ends. Read from `<run>.wine.log`, or `<run>.validation.log` in a validation run; a program started by `attach` or with a `DYLD_` variable has its output read by nobody, so it has no `wine_crash` | `crash_reports.py::wine_unhandled`; `perf_report.py::summarize` |
| `program_left_running` | from 0.43.3, macOS, a launched native program, only when `ps` failed three times as the recorder was about to stop it while its process group still existed: a text that says the program may still be running. Nothing was stopped, since the group could be another program's; close the program by hand before the next recording | `perf_record.sh`; `recording.py::run_recording` |
| `started_unix_ms` | macOS: the trace's own `<start-date>` (the zero of its timestamps), or `<run>.t0` when the trace has none; Windows: recorded at start. Wall-clock start time in Unix milliseconds, used to align `METAL_TRACE_APP_EVENTS`, the disk, pressure and window samples and `watch` with trace timestamps. Before 0.43.0 it was always `.t0`, written about 2 s before xctrace starts | `perf_report.py::summarize`; `perf_record_windows.py::record_windows` |
| `gpu_activity` | `<run>.agx.csv` gave rows. Its `split_scenes_per_min` and `recoveries_per_min` are the growth of `split_scenes` and `recoveries` per minute of the samples' time span (null when the span is zero or the counter is missing) | `perf_report.py::summarize`; `perf_report.py::agx_summary` |
| `gpu_unattributed` | `metal-gpu-intervals` had rows with no process (`pid` is null): `{rows, busy_s, by_channel_s, longest_submission}` grouped by `gpu-submission-id` | `perf_report.py::summarize`; `perf_report.py::unattributed` |
| `noisy_environment`, `noisy_basis` | `noisy_environment()` returned something (`true` or `false`); the basis (with `other_processes`) only when `true` | `perf_report.py::summarize` |
| `graphics_compiler` | The `graphics-compiler-activity-intervals` table exists. `intervals`, `busy_ms`, and `duration_ms` (count, mean, p50, p95, max of one compile). `startup` and `in_flight` (each with `intervals` and `busy_ms`) split the compiles by whether they began before the 10th frame; they are absent when the program has fewer than 10 frames | `perf_report.py::summarize`; `perf_report.py::compiler_summary` |
| `thermal_state_share` | The `device-thermal-state-intervals` table exists | `perf_report.py::summarize` |
| `cpu` | `ProcessCPUUsage` had rows for the program | `perf_report.py::summarize` |
| `resource_allocations` | The allocations table exists and has events | `perf_report.py::summarize` |
| `shader_spills` | The `graphics-compiler-spill-events` table exists (a count) | `perf_report.py::summarize` |
| `command_buffer_errors`, `command_buffer_errors_scope`, `command_buffer_error_codes` | The `metal-command-buffer-error` table exists. `command_buffer_errors` counts the errors of the program's command buffers (matched by `cmdbuffer-id` to the encoders table of the program's pid) and `command_buffer_errors_scope` is `program`; with no encoders table it counts every process's errors and the scope is `all_processes`. `command_buffer_error_codes` maps each `error-code` to its count, only when there is at least one error | `perf_report.py::summarize` (scope), `perf_report.py::command_buffer_errors` (count), `perf_report.py::summarize` (buffers) |
| `validation` | `<run>.validation.log` exists (Metal validation was on) | `perf_report.py::summarize` |
| `gpu_counters` | Both counter tables exist and gave samples (`counters=true`, the `deep` tier) | `perf_report.py::summarize` |

`background_load` also sits at the top level, only when `perf_record` was given `background_load`: `{"kinds": [...], "children": {kind: {"mib_s": x} or {"workers": n}}}`, what each child reported when it stopped (`recording.py::finish`, `background_load.py`). It adds a key and does not raise `schema_version`.

`app_metrics` sits at the top level of the summary, not in `common`: each program decides what its columns mean, so the block carries `comparable: false` and is not compared across programs. It does not raise `schema_version`; readers of generations 1 to 3 do not change.

## A Windows summary

`perf_record_windows.py::record_windows` writes a smaller object:

| Part | Content |
|---|---|
| Written by the engine | `schema_version`, `label`, `trace` (the name `<run>.trace`, a file that never exists on Windows), `process`, `device`, `template` (`Windows Native Trace`), `duration_s`, `missing_tables` (three fixed names), `gpu`, `encoders`, `gpu_idle`, `metal_memory_mib` (`{"samples": 0}`), `process_rss_mib`, `layer`, `common` |
| `gpu` | Has `source` (`drawstress-log`, `presentmon`, `dwm-composition` or `vegaflow-bench-json`), the pacing keys and `throttling_analysis` |
| Added by `finish` | `context`, and `tier`, `retention`, `app_metrics` under the same conditions |
| Absent | `machine`, `hitches`, `gpu_performance_state_share` and every conditional Metal key: treat each as optional (confirmed: not in the dict at those lines) |

`finish` replaces `layer` with the one `record_run` computed (`recording.py::finish`, `recording.py::record_run`): for a native Windows run `native Metal, no translation layer` (`recording.py::layer_of`) instead of the engine's `native Windows`; `layer_label` calls both `native`, so no reader notices (confirmed by the code, not reproduced).

## Results imported from `bench.ps1` (`import-bench`)

`metal-gpu-trace import-bench FILE.json...` (`bench_import.py::from_json`) writes a summary from a `bench.ps1` result. Only `gpu.frame_jitter_ms` is filled (`gpu.source` is `vegaflow-bench-json`); the other pacing keys are `null` because `bench.ps1`'s FPS, 1 % low and hitches use other formulas. Its own numbers sit in `vegaflow_bench` under their original names (`avg_fps`, `fps_1pct_low`, `present_mode`, `clean`, `errors`, ...). `clean` says whether the present mode held; it is not `noisy_environment`. `skip_s` does not work on these runs: there is no per-frame file.
