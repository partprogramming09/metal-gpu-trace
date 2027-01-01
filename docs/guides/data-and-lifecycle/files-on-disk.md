# Files on disk

**Reader:** people who need to know what a recording leaves on disk and where. Reviewed 2026-12-29.

> **In short:** a run is a handful of files sharing one name start, in one folder. This page says where that folder
> is, what each file holds, who writes it and who reads it, then the two table formats and the once-a-second sampler.

Back to the [index](./index.md). Example: for the run `v070-d3d12_20261018-021158`, the `.rss.csv` is 367 bytes and the `.trace` folder 259 MiB ([E1](./evidence-runs.md#e1-the-files-a-run-leaves), [E2](./evidence-runs.md#e2-size)).

## Where things live

| What | Where | Set by |
|---|---|---|
| Runs folder, MCP server | `./perf-runs` of the server's working directory | `METAL_TRACE_OUT` (`config.py::reload`); a project file overrides it (`project.py::apply`) |
| Runs folder, `perf_record.sh` by hand | `PERF_OUT`, else `<clone>/logs/perf` if it exists, else `./perf-runs` | `perf_record.sh:47-48` |
| Other readable folders | `METAL_TRACE_READ`, separated by `:` | `config.py::reload` |
| Cache of test programs | `~/Library/Caches/metal-gpu-trace` (Windows: `%LOCALAPPDATA%\metal-gpu-trace`) | `config.py::CACHE` |
| Recording lock | `<cache>/recording.lock/` | `METAL_TRACE_LOCK` or `PERF_LOCK` (`config.py::LOCK`, `perf_record.sh:69`) |
| Instruments `.ktrace` temporaries | `$TMPDIR/instruments*.ktrace`, removed when the script ends | `perf_record.sh::cleanup` |

The two defaults for the runs folder differ: a server recording and a hand recording from a clone land in different places (confirmed; known limit 10).

## What a recording leaves on disk

| File | Holds | Written by | Size (E1, E2) | Read by |
|---|---|---|---|---|
| `<run>.json` | The summary ([keys](./json-keys.md)) | `perf_report.py::summarize` or, with `tier` quick, `quick_report.py::summarize`; rewritten by `recording.py::finish` | 4.9 KiB | Every analysis tool (`analysis.py`), `perf_runs` |
| `<run>.frames.csv.gz` | One row per presented GPU frame; plain `.csv` before 0.27.0 | `perf_report.py::summarize` (macOS), `perf_record_windows.py::record_windows` (Windows) | 56 KiB plain, 20 s | `analysis.read_frames` (`analysis.py::read_frames`), Chrome trace export (`traces.py::tool_perf_export_trace`) |
| `<run>.metal_memory.csv.gz` | Metal memory over time | `perf_report.py::summarize` | 418 KiB plain | `analysis.py::read_memory` |
| `<run>.rss.csv` | Resident memory and, on macOS, footprint, once a second | sampler `sampler.py`, started by `perf_record.sh`; `perf_record_windows.py::record_windows` (Windows) | 367 bytes | `perf_report.py::summarize` folds it into `process_rss_mib` and `process_footprint_mib` |
| `<run>.agx.csv` | The GPU driver's counters for the whole GPU, once a second | sampler `sampler.py` | 575 bytes | `perf_report.py::summarize` folds it into `gpu_activity` |
| `<run>.pressure.csv` | The whole Mac's memory pressure level, once a second (from 0.42.0) | sampler `sampler.py` | not measured here | `perf_report.py::summarize` folds it into `system_memory_pressure` and each hitch's `system_pressure` |
| `<run>.window.csv` | The program's window state, once a second (from 0.42.0) | sampler `sampler.py` | not measured here | `perf_report.py::summarize` folds it into `window_visibility` and each hitch's `window` |
| `<run>.trace/` | The Instruments bundle (a folder) | `xctrace`, `perf_record.sh:348-379` | 259 MiB | `trace_query`, `trace_tables`, Instruments |
| `<run>.reread` | What reading the recording again needs: Wine build, prefix and the report's options (macOS, from 0.43.16). It stays only while a recording could not be read | `perf_record.sh`, before the report | not measured here | `reread.py::reread` |
| `<run>.tables.sqlite` | The tables the summary read ([the tables file](../reading-traces/tables-file.md)) | `perf_report.py::summarize` | not measured here | `trace_query` when there is no `.trace` |
| `<run>.chrome-trace` | Frames as a Chrome trace, only when the export tool is called | `traces.py::tool_perf_export_trace` | not measured here | a browser's trace viewer |
| `<run>.presentmon.csv` | PresentMon rows (Windows only) | `perf_record_windows.py::record_windows` | not measured here | `perf_record_windows.py` |
| `<run>.drawstress.log` | The test program's log, one line per batch of frames (Windows only, `drawstress-log` source) | `perf_record_windows.py::record_windows`, kept after a good run (`perf_record_windows.py::record_windows`) | not measured here | `perf_record_windows.py::record_windows`; the quota ignores it, like `.presentmon.csv` (`retention.py::size_of`) |
| `baselines.json` | Named references: copies of several summaries | `analysis.py::tool_perf_baseline` | 10 KiB, 1 baseline of 3 runs ([E7](./evidence-runs.md#e7-the-baselines-file)) | `load_baselines`, `analysis.py::load_baselines` |
| `.metal-gpu-trace-runs` | The folder's mark: a plain file with the project's name | `project.py::adopt` | 8 bytes | `project.mark_owner`, `project.py::mark_owner` |
| `panel.json` | Left by 0.24.0, whose panel was removed ([ADR-0005](../../adr/0005-remove-the-panel.md)) | nobody now | none here | only skipped: `paths.py::LAYOUT_FILE`, `analysis.py::_recordings` |

A `tier` quick run leaves the summary and the once-a-second files alone: no `.trace`, no per-frame, memory or SQLite tables.

Files that exist only while recording: `<run>.validation.log` (Metal validation on) and `<run>.wine.log` with the pipe `<run>.stderr` in the temporary folder that fills it (a Wine launch without validation: only Wine's own lines of the program's stderr: `wine: `, read for `wine_crash`, and the graphics DLLs and `.exe` each process loaded) and `<run>.modules.txt` (the graphics files each process of the program maps), both read for `graphics_api`, all removed by `perf_record.sh` once the summary is written, and leftovers of an interrupted table write (`<table>.csv.gz.<hex>.tmp`, see [When it fails](./when-it-fails.md)).

![A table with one row per kind of file in a run and four columns: who writes it, what happens at the end of a run, what KEEP_RUNS does and what METAL_TRACE_MAX_DISK_MB does. Only KEEP_RUNS ever removes a summary, and only the quota removes a .trace; baselines.json and the folder mark are never removed.](./img/data-files-per-run.png)
*Figure 1. The files of one run and what each pruning removes. HTML source: `docs/guides/data-and-lifecycle/img/data-files-per-run.html`.*

## The tables and the samplers

| File | Header | Notes |
|---|---|---|
| `frames.csv(.gz)` | `frame,start_ms,gpu_ms_<channel>...,gpu_ms_total` | One lower-cased `gpu_ms_<channel>` column per channel in the trace (`perf_report.py::summarize`); the real example ([E4](./evidence-runs.md#e4-the-columns-of-the-tables)) has `compute`, `fragment`, `vertex`. On Windows the only channel is `draw` (`perf_record_windows.py::record_windows`). Unpresented frames are not in it but in `gpu.unpresented` (`perf_report.py::summarize`) |
| `metal_memory.csv(.gz)` | `time_ms,metal_allocated_bytes` | One row per sample of the program's Metal allocations (`perf_report.py::summarize`) |
| `rss.csv` | `time_s,rss_kib,footprint_kib` (`time_s,rss_kib` on Windows and up to 0.43.12) | `sampler.py`, one process for the five files of this table that are sampled, one tick per second up to `seconds + 5`; `time_s` is the whole second since the loop started that the tick began in (a tick slower than a second skips one, so the column keeps to the clock, `disk_io.ticks`); from 0.43.2 a second whose processes could not be listed has no row, while `agx.csv` and `pressure.csv` have theirs, so match them by time and not by row; `footprint_kib` is empty when one of the program's processes could not be read; plain text, never compressed |
| `agx.csv` | `time_s,device_pct,renderer_pct,tiler_pct,split_scenes,recovery_count,in_use_mib` | Same process; an empty cell is a counter the driver lacks |
| `disk.csv` | `time_s,read_bytes,unix_ms` | Same process: `read_bytes` is what the program's processes have read from disk since they started, ended ones included (a second that could not be read has no row), `time_s` the tick as in `rss.csv`, and `unix_ms` the wall clock right after the reading, from which the summary subtracts `started_unix_ms` to match hitches. Files from 0.43.0 or earlier have no `unix_ms`: their `time_s` is counted from `<run>.t0` (`disk_io.py::on_trace_clock`) |
| `pressure.csv` | `unix_ms,level` | Same process; `level` is `sysctl kern.memorystatus_vm_pressure_level` (1 normal, 2 warning, 4 critical, empty when sysctl answers nothing) and `unix_ms` the wall clock (each tick takes longer than its sleep, so a tick count drifts); the summary subtracts `started_unix_ms` |
| `window.csv` | `unix_ms,state,covered_share` | Same process, in a thread of its own so that a window server that hangs holds back no other number: `state` is `no_window`, `onscreen`, `covered` or `offscreen`, `covered_share` the share (0 to 1) of the window under other programs' windows, empty unless on screen; `unix_ms` is the wall clock, as in `pressure.csv`. |

**How a table is written and read** (`tables.py`):

- Written as `<stem>.csv.gz` under a temporary name `<target>.<8 hex>.tmp` in the same folder, then `os.replace`d over the target (`tables.py::write`): a reader never sees half a table, and an exception removes the temporary file (`tables.py::write`).
- Same rows, same bytes: the gzip header has no name and `mtime=0` (`tables.py::write`).
- Read by `tables.find` (`tables.py::find`): `.csv.gz` first, then `.csv`, so runs before 0.27.0 keep working. A link is never a table (`tables.py::find`, `tables.py::open_text`); a zero-byte `.gz` is an error, not an empty table (`tables.py::open_text`).

The real folders here have no `.csv.gz` at all (E1), so the compressed path and its saving were **not reproduced** on a real recording. The ratio comes from [ADR-0006](../../adr/0006-compressed-tables-and-disk-quota.md) and [the 0.27.0 proof](../../evidence/v0.27.0.md#the-runs-folder-compressed-tables-and-a-size-limit).
