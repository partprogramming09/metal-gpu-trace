# The macOS journey

**Reader:** people who change `recording.py` or `perf_record.sh`. Reviewed 2026-12-29. Labels: see [Recording](./index.md#how-to-read-the-labels).

**In short:** a recording request goes through five stages: it becomes a command, a wrapper checks and prepares the Mac,
a script is started with a clean environment, the server watches it once a second, and when the script returns the
server completes the summary. Cancelling or running past the deadline follows a fixed kill sequence that deletes
everything the run created. Every run also records which translation layer it ran on and where the code came from.

Everything below is **confirmed** by the lines named. The files it leaves are in the
[data guide](../data-and-lifecycle/files-on-disk.md#what-a-recording-leaves-on-disk).

![Boxes left to right: request, tool checks, wrapper with preflight, script in its own process group (which runs the program with Instruments or, with tier quick, without), watch loop every second, finish and reply. Below the watch loop an arrow for cancel or overrun leads to the kill sequence.](./img/macos-journey.png)
*Figure 1. One macOS recording and the exit by cancel or overrun. HTML source: `img/macos-journey.html`.*

## Step 1: the request becomes a command

`tool_perf_record`, `recording.py::tool_perf_record`.

1. `resolve_tier` turns `tier` into three settings (`recording.py::resolve_tier`):

   | Tier | Metal memory | GPU counters | `.trace` kept | What it costs |
   |---|---|---|---|---|
   | `quick` (macOS 27) | no | no | none is made | no Instruments: FPS and mean GPU time only ([A quick recording](./quick.md)) |
   | `light` | no | no | no | seconds of read-back: to iterate |
   | `standard` (default) | yes | no | no | the memory table is the slowest to read |
   | `deep` | yes | yes | yes (unless the disk limit drops it) | counters add about 40 s of read-back per recorded second (`recording.py::tool_perf_record`) |

   A `memory` or `counters` passed on its own replaces that part of the tier, except in `quick`, which refuses both (`recording.py::check_quick`). `deep` is refused on Windows (`recording.py::tool_perf_record`).
2. `check_levers` refuses a `memory_free_pct` outside 20 to 60 and either lever on Windows (`recording.py::check_levers`).
3. `check_env` accepts only space-separated `NAME=VALUE` pairs (`recording.py::check_env`): the script splits on spaces.
4. With `workload`, `workloads.workload_command` supplies the program, Wine mode, arguments and environment
   (`recording.py::tool_perf_record`; [The test programs](./test-programs.md)). `size` without a workload is refused (`recording.py::tool_perf_record`); no `program` is refused (`recording.py::tool_perf_record`).
5. Without `wine`, `METAL_TRACE_WINE` is used; on macOS with neither, the call is refused (`recording.py::tool_perf_record`). The program must
   exist (`recording.py::tool_perf_record`); the error names the file, not the path.
6. `perf_attach` skips most of that: `record(label, seconds, "attach", "-", "-", [process])` (`recording.py::tool_perf_attach`). It
   takes the same `tier` as `perf_record`; with `quick` the script only watches the process, and Instruments is not run.
   The program keeps running afterwards.

## Step 2: the wrapper

`record`, `recording.py::record`. In this order:

| # | What | Line |
|---|---|---|
| 1 | The label: letters, digits, `.`, `_`, `-`, at most 100 | `recording.py::record` |
| 2 | The levers | `recording.py::record` |
| 3 | **Preflight** ([Preflight](./preflight.md)) | `recording.py::record` |
| 4 | `memory_pressure` if `memory_free_pct` was given: waits up to 90 s for "Stable at percent free" and refuses if it never comes (`hold_memory_pressure`) | `recording.py::record`, `recording.py::hold_memory_pressure` |
| 5 | `record_run`. A `finally` stops the pressure whatever happens | `recording.py::record` |

Preflight goes before the pressure on purpose: a refused run must start nothing. `test_record_runs_preflight_before_memory_pressure`
and `test_preflight_failure_starts_no_process` (`tests/test_preflight.py::test_preflight_failure_starts_no_process`, `tests/test_preflight.py::test_preflight_failure_starts_no_process`) pin that (not run for this guide).

## Step 3: the environment the script gets

`record_run` builds it at `recording.py::run_recording` ([E6](./evidence.md)).

| Variable | Set when | Meaning for the script |
|---|---|---|
| `PERF_OUT` | always | the runs folder (`config.OUT`) |
| `PERF_LOCK` | always | the lock folder (`config.LOCK`), shared with the server |
| `PERF_PARENT_PID` | always | the server's pid: the script stops its program if the server dies (`perf_record.sh:174-187`) |
| `PERF_ENV` | always | the program's `NAME=VALUE` variables, from the environment plus `env` and the workload |
| `PERF_MEMORY=0` | `memory` is false | skip the Metal memory table |
| `KEEP_TRACE=1` | tier `deep` | keep the `.trace` |
| `PERF_QUICK=1` | tier `quick` | run the program without Instruments |
| `PERF_PREFIX` | `background` | run the program under `taskpolicy -b` (`recording.py::BACKGROUND_PREFIX`) |
| `PERF_INSTRUMENTS` | counters | add the `Metal GPU Counters` instrument |
| `PERF_FOLLOW` | a 32-bit program under a Wine built for arm64 | record every process, and summarize the program's ([below](#a-32-bit-program-under-an-arm64-wine)) |

`KEEP_RUNS` and `PERF_MIN_FREE_GB` are read by the script from the environment the server passed on (`dict(os.environ, ...)`, `recording.py::run_recording`).
Then `layer_of` runs (`run_identity.py::layer_of`): it asks Wine for its version (`wine --version`, timeout 30 s, `run_identity.py::layer_of`) and
fingerprints the layer ([What identifies a run](#what-identifies-a-run)).

## Which layers a program draws through

![Six roads from a program to Metal: Direct3D through a layer that draws with Metal (DXMT, Mullion, D3DMetal, mtld3d); Direct3D through DXVK, vkd3d or vkd3d-proton, then Vulkan with MoltenVK or KosmicKrisp; Direct3D through Wine's own wined3d, then OpenGL; Vulkan through MoltenVK or KosmicKrisp; OpenGL ES through ANGLE; and Metal itself.](./img/graphics-layers.png)
*Figure 2. The layers told apart. HTML source: `img/graphics-layers.html`.*

The summary's `graphics_api.chain` says it from the program's API down to Metal. Checked on 2026-12-29 (M1 Pro, macOS 27.2):

| Chain | Seen with |
|---|---|
| `d3d11 > dxmt > metal` | an arm64 Wine, 64-bit and 32-bit programs |
| `d3d11 > mullion > metal`, `d3d12 > mullion > metal` | an arm64 Wine; Direct3D 11 also with an x86-64 one |
| `d3d12 > vkd3d-proton > vulkan > moltenvk > metal`, and with `kosmickrisp` | an arm64 Wine |
| `d3d11 > d3dmetal > metal`, `d3d12 > d3dmetal > metal` | CrossOver, whose `wine` drops `WINEDEBUG`, so the answer is `medium`; with Direct3D 12 the layer was told, but the test program did not draw |
| `d3d9 > dxvk > vulkan > kosmickrisp > metal`, and with `d3d11` | an arm64 Wine; Direct3D 11 from a DLL beside the program |
| `d3d9 > mtld3d > metal` | an arm64 Wine; mtld3d stops drawing when its window is covered or the screen locked, unless its `debug.presentOccluded` is on |
| `d3d11 > wined3d > opengl > metal` | Wine's own Direct3D |
| `vulkan > moltenvk > metal`, `opengles > angle > metal`, `metal` | native programs |

A real game (Direct3D 11) gave `d3d11 > dxmt > metal` and `d3d11 > mullion > metal`, both `medium`: it also loads Wine's Direct3D 9.

- **By what is loaded, not by folders.** `sampler.py` lists the graphics files each process maps, and Wine names the DLLs it loads
  (`WINEDEBUG=-all,+loaddll,+pid`; a `WINEDEBUG` of your own wins). A launcher and its game write to one log: the `.exe` each Wine
  process loaded says whose a DLL is. Layers share file names, so each is told by a word its code holds
  (`graphics_stack.py::MARKS`).
- **Another layer is not guessed.** It gives `unknown` with `low`, and `files` still tells one build from another.
- **`medium` is a guess**: two Direct3D that could both draw, a Wine that told nothing (an attached program), DLLs that may be another
  process's, or a native program. A Direct3D put there beats Wine's own.
- **A Direct3D 8 or 10 program is named by its own API**, though DXVK and DXMT load their 9 or 11 to answer it.
- Two runs share a layer when the files both loaded are the same (`perf_compare`: `layer.loaded_differs` names the ones that are
  not). A Direct3D that only one of them loaded is no other layer.
- Not seen: a MoltenVK or ANGLE linked into the program itself, as Chrome's, which looks like plain Metal: a native `metal` is
  `medium`.
- A recording older than this block cannot tell the layers of a Wine built for arm64, of one given `WINEDLLPATH`, or of
  one whose own DLLs were replaced:
  `perf_compare` answers `layer.same: null` and names it in `layer.unknown_in`.

## A 32-bit program under an arm64 Wine

An arm64 process cannot become a 32-bit x86 program, so a Wine built for Apple silicon opens it through `start.exe` as
another process. Instruments gives the memory, encoder and CPU tables of a launched program for the launched process only,
which here just waits. For that pair (`run_identity.py::is_32bit` and `run_identity.py::runs_on_arm64`) `perf_record.sh`:

1. records every process, and starts the program once Instruments says the recording has begun, so its first frames are in it;
2. keeps the pids of the program's process group, and ends the recording when the launched process ends;
3. summarizes the pid of that group with the most GPU work (`perf_report.py::busiest`).

`process.recorded` is `all_processes` in such a summary and `termination-reason` is null: Instruments says it only of a
program it launched. The rows of other programs stay out of the summary and, except for the GPU and compiler tables, which
always hold them, out of the tables file; a `.trace` kept with `KEEP_TRACE=1` does name every process of the Mac. A
`bin/wine` that is a script is not recognized, and a game that its launcher opens detached leaves the process group: start
the program yourself and use `action=attach`.

## Step 4: the watch loop

`record_run`, `recording.py::record_run`.

- **Before starting**, the server remembers which `<label>_*` files and `instruments*.ktrace` already exist (`recording.py::run_recording`), so it never deletes a file it did not create.
- **The start**: `start_new_session=True` (`recording.py::run_recording`) makes the script lead its own process group, which `os.killpg` kills.
- **The loop** (`recording.py::run_recording`) turns at most once a second. If time is over or the client cancelled, it goes to the kill
  sequence; otherwise it waits up to a second for the script and, every `PROGRESS_TICKS` (5, `config.py::PROGRESS_TICKS`) turns,
  sends "recording and reading back: N s of up to M s".

## How a recording ends

At its time limit `xctrace` kills the program it launched, which it had started with `SIGTERM` ignored, and what the program
was saving is lost. So for a native program with Instruments `perf_record.sh`:

1. starts it through `zsh`, which puts `SIGTERM` back as the system has it (`/bin/sh` cannot);
2. gives `xctrace` a limit 5 s longer, and once `seconds` have passed since the recording began notes the moment
   (`<run>.closing`) and asks the program to close: `SIGTERM`, up to 3 s, then `SIGKILL` (`perf_record.sh`, `close_at_limit`);
3. lets `xctrace` end the recording when the program exits. `perf_report.py::closing_s` leaves out of the summary and of the
   tables file what came after that moment. A `.trace` kept with `KEEP_TRACE=1` does hold it.

`process.termination-reason` is then `stopped at the time limit`, however the program closed, a crash included; one that ended
before the limit keeps its own.

Not covered: `watch` and Wine, which end as before; a `#!` script, whose process has the name of its shell, so `xctrace` kills
it 5 s later, with the same numbers; and a program started with a `DYLD_` variable, which `zsh` would drop: `SIGTERM` stays
ignored unless the program handles it.

## Step 5: when the script returns

| The script ends with | The server does | Line |
|---|---|---|
| A non-zero exit, or no new `.json` | `recording failed (exit N): <last line of stderr>` | `recording.py::run_recording` |
| A summary with no GPU intervals | The program did no GPU work: the run's files are deleted and the error says how it ended ([When it fails](./failures.md)) | `recording.py::run_recording` |
| Otherwise | `finish` adds `layer`, `context`, `tier`, applies the disk limit and rewrites the summary. Key tables: [data guide](../data-and-lifecycle/json-keys.md#the-summary-key-by-key) | `recording.py::finish`, `recording.py::run_recording` |
| The summary has a `machine` block | `machine.power` gets the two power readings: one taken before the script starts, one after the summary is written ([power and heat](../summarizing/power-and-heat.md)) | `recording.py::run_recording` |

## The kill sequence

Cancel and overrun end the same way, in this order (`recording.py::run_recording`):

1. `os.killpg(proc.pid, SIGKILL)`: the script and everything it started (`recording.py::run_recording`). `SIGKILL` cannot be caught, so the script's trap does not run and the server cleans up itself.
2. Stop the program: `native`, the process group the recording launched, never another copy of the same name (`program_group.py::kill_program`: `SIGTERM`, up to 3 s, then `SIGKILL`; the script ends the program of a finished recording by the same rule: see [how a recording ends](#how-a-recording-ends)); Wine, `wineserver -k` for the prefix (`recording.py::run_recording`); `attach`, nothing: the program was not ours (`recording.py::run_recording`).
3. `free_lock(proc.pid)`: remove the lock only if it still holds the script's pid (`recording.py::free_lock`).
4. Delete the files this run created: new `<label>_*` entries and new `instruments*.ktrace` (`recording.py::run_recording`).
5. Raise `the recording was cancelled; nothing was saved`, or, for an overrun, the message naming the likely cause (a hidden window) (`recording.py::run_recording`).

`test_overrun`, `test_overrun_removes_lock_with_pid` and `test_free_lock_only_frees_its_own`
(`tests/test_recording.py::test_overrun`, `tests/test_recording.py::test_overrun_removes_lock_with_pid`, `tests/test_recording.py::test_free_lock_only_frees_its_own`) pin this (not run for this guide).

## Program telemetry

**In short:** a program you record can write its own numbers (graphics memory, a frame counter, anything numeric) to a
file. The recording tells it where with an environment variable (a setting the system hands to the program when it
starts), reads the file when the run ends, and summarises it under the `app_metrics` key of the summary.

Example: the program writes one row per second to a text file with this content:

```text
t_ms,vram_mb,uma_mb
0,500,100
1000,600,110
2000,690,119
```

The first column is `t_ms`, the time in milliseconds since the start; the others are named numbers. The format (CSV:
comma-separated columns) opens in any spreadsheet.

What the recording does, with nothing more from the program:

1. It creates a private temporary folder and puts `METAL_TRACE_APP_METRICS=<file path>` in the program's environment.
   If no temporary folder has a path without spaces, it does not set the variable and the summary has no such key.
2. When the run ends, it reads the file and adds the `app_metrics` block. Then it deletes the file and its folder, also when the run failed.

Rules for the file:

- UTF-8. A BOM (the invisible mark some editors put at the start) and CRLF line breaks are accepted.
- The first column must be `t_ms`. Any other header gives `samples: 0` and `issues.header`.
- The other column names have 1 to 64 characters: letters, digits, `_`, `.` or `-`. Up to 32 columns.
  An invalid name is left out; a repeated column keeps the first one (`ignored_columns`).
- Rows out of order are sorted by `t_ms` and counted (`out_of_order_rows`).
- A cell that is not a number, or is NaN or infinite, is skipped (`bad_cells`). A row with a different number of cells,
  or with `t_ms` outside ±1e12 ms, is dropped (`dropped_rows`).
- Only the first 8 MiB are read. A larger file is cut at its last complete line and the block gets `truncated: true`.
  `METAL_TRACE_APP_METRICS_MAX_MB` in the server's environment raises that limit (a whole number of MiB, 1 or more;
  the whole part read is held in memory). Any other value keeps 8 MiB and adds `max_mb` to `issues`.
- A huge cell or an unclosed quote counts as one bad cell (`bad_cells`); it does not hide the rows after it.
- A missing file, a symbolic link (a system shortcut) or a folder: no key. An empty file: `samples: 0`.

The block:

| Field | Content |
|---|---|
| `source`, `comparable`, `reason` | Always `app-file`, `false` and one sentence: each program decides what its columns mean, so programs are not compared |
| `samples` | Valid rows kept |
| `duration_ms` | Time between the first and the last row (only when there are rows) |
| `columns` | Per column: `count`, `mean`, `p50` (median), `p95`, `max`, `min` and `last` (the last value). Only when there are rows |
| `issues` | Only the non-zero items: `dropped_rows`, `bad_cells`, `out_of_order_rows`, `ignored_columns`, `header`, or `max_mb` (the size limit given was not valid) |
| `truncated` | `true` only when the file was cut for its size |

`app_metrics` sits at the top level of the summary, not in `common`. See [the summary keys](../data-and-lifecycle/json-keys.md).

`perf_sweep` can sweep one of these columns: pass `metric="app_metrics.<column>"` and each value's row carries the median, over rounds, of that column's mean, with `app_fit` (fixed plus per unit, and r2) over the swept variable. The runs are `light` unless you pass a tier. Recording still goes through xctrace; the sweep only skips the memory table.

**Not reproduced on Windows:** the Windows engine takes the same path (the variable reaches the program through
`PERF_ENV`), but there is no real Windows recording yet with a program that writes this file.

## What identifies a run

Computed in the server, not the script, because it must read the machine and the repository. Example: two runs of the
same game, one on CrossOver and one on a newer Wine, get different fingerprints, so `perf_compare` says "different
layers" before it says one is faster (`run_identity.py::layer_change`).

| Piece | What it records | Line |
|---|---|---|
| **`layer_of`** | The translation layer the recording ran on. `native` gives `{"none": "native Metal, no translation layer"}`, `attach` gives `{"unknown": ...}` | `run_identity.py::layer_of` |
| (with Wine) version | `wine_version`, which joins CrossOver's "Product Name" and "Public Version" lines | `run_identity.py::wine_version` |
| (with Wine) overrides | The `WINEDLLOVERRIDES` the script will pass, and the prefix's DLL overrides read from `user.reg` (`registry_overrides`) | `run_identity.py::registry_overrides` |
| (with Wine) DLLs | Size and SHA-256 of five DLLs (`d3d12`, `d3d12core`, `d3d11`, `d3d10core`, `dxgi`, `LAYER_DLLS`; and `d3d8` and `d3d9` when `WINEDLLPATH` brings them) in Wine and in the prefix, plus a 12-character fingerprint of all of it. For a 32-bit program they are the 32-bit files (`i386-windows`, `syswow64`) and `bits` is 32; a .NET program counts as 64-bit | `run_identity.py::LAYER_DLLS` |
| **`run_context`** | The short commit and whether tracked files changed, of the repository holding the project file, and `xctrace`'s version. It drops every `GIT_*` variable so none can point git elsewhere, and leaves out branch, path and user name: summaries are shared | `run_identity.py::run_context` |

- The fingerprint is read before the program runs, so it is where Wine is **expected** to look: the prefix's copy when it exists and is not a stand-in for Wine's own (`prefix_is_builtin`), else that of `WINEDLLPATH` (`dll_path`, in each DLL and with the folders' names), else Wine's (`builtin`) (`run_identity.py::effective_dlls`). What was loaded is in [`graphics_api.files`](#which-layers-a-program-draws-through).
- A workload through MoltenVK or Rosetta passes its own `layer` (`workloads.workload_layer`, `workloads.py::workload_layer`), so a comparison against native says "different layers".
