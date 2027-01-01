# When it fails, and touching it without breaking it

**Reader:** people who debug a refused, stopped or empty recording, and people who change the recorder. Reviewed 2026-11-16. Labels: see [Recording](./index.md#how-to-read-the-labels).

**In short:** a recording gives a summary or leaves no half-finished results and no stuck lock. The one thing kept without
a summary is a recording that was made and could not be read. This page lists, for each failure, the message seen and what is left on disk, then the rules for
changing the recorder so the cleanup keeps working. Example: if the client cancels, the answer is
`the recording was cancelled; nothing was saved` and the runs folder is as it was.

## macOS

| What goes wrong | What they get | What is left | Line |
|---|---|---|---|
| A preflight check fails | The message in the [table](./preflight.md) | Nothing: no process was started | `preflight.py::check` |
| `memory_pressure` is missing, or does not reach the percentage in 90 s | `memory_pressure is not available`, or `memory_pressure did not reach that free percentage; the Mac may already be below it` | Nothing; the helper is stopped | `recording.py::hold_memory_pressure` |
| The script itself refuses (label, program header, no process to attach to, disk, lock) | `recording failed (exit N): <the script's last line>`; exit 2 for arguments, 4 for disk, 3 for the lock | Nothing: the script exits before it takes the lock or writes | `perf_record.sh:14-43`, `:64`, `::busy`; `recording.py::run_recording` |
| Instruments fails or dies at once | `recording failed (exit 1): no recording at <path>` | Nothing: the trap deletes the run's files | `perf_record.sh:348-390`; `test_script_failure_cleanup` |
| The recording is made and reading it fails (macOS) | `recording failed (exit N): <why>; kept: the recording is <run>.trace in the runs folder; read it again with 'metal-gpu-trace reread <run>', or delete it with perf_runs_delete` | The `.trace`, the once-a-second files and `<run>.reread`; no summary, tables or per-frame files | `perf_record.sh::cleanup`; `test_a_recording_that_cannot_be_read_is_kept` |
| Reading it takes longer than the deadline (macOS) | `the recording was made, but reading it took over N s and was stopped; it is kept as <run>.trace ...` | The same; `reread` has no time limit, and `METAL_TRACE_MAX_DISK_MB` never removes an unread recording | `recording.py::run_recording`, `retention.py::prune_to_quota` |
| Instruments dies **part-way** | See [below](#what-happens-if-instruments-dies-part-way) | | |
| The client cancels | `the recording was cancelled; nothing was saved` | Nothing (the [kill sequence](./macos-journey.md#the-kill-sequence)) | `recording.py::run_recording` |
| The recording runs past its deadline | `the recording took over N s and was stopped; nothing was saved. The likely cause is a hidden window: ...` | Nothing | `recording.py::run_recording` |
| The program does no GPU work | `the program did no GPU work: it ended (<reason>) after N s of recording, and its summary was not saved; check that it starts (under Wine: the Wine build, the prefix and the program's own log)` | The `.trace` only if it was asked to be kept; the message says so | `recording.py::run_recording` |
| The server dies mid-recording | Nothing to see | A watcher loop in the script stops the program and Instruments | `perf_record.sh:174-187` |
| `wine --version` hangs | The layer's version is `null`; the recording goes on | | `run_identity.py::layer_of` |
| Two recordings race for a lock whose owner is dead | One takes it, the other gets `another recording is running` | | `perf_record.sh::dead_owner`, [data guide](../data-and-lifecycle/cache-and-lock.md#the-lock) |

### What happens if Instruments dies part-way

`xcrun xctrace record ... || true` ignores the exit status on purpose (`perf_record.sh:348-379`), so the script always
continues to `kill $sampler` (`:380`) and then:

- **No** `.trace` folder: exit 1 with `no recording at <path>` (`:390`), and the `EXIT` trap deletes the run's files
  (`::cleanup`). Pinned by `test_script_failure_cleanup`, where a stub `xcrun` exits at once.
- A `.trace` folder **exists** (partial): the script runs the report on it (`:396`). **Not reproduced**: no real `xctrace`
  was killed. By the code, either `perf_report.py` exits non-zero (`set -e`, `:6`), the trap keeps the run to be read again and the
  error is `recording failed (exit N): <why>; kept: ...`, or it writes a summary of what was readable; with no GPU intervals the
  server turns it into `the program did no GPU work` and deletes the run (`recording.py::run_recording`). Which happens depends
  on `perf_report.py`, the subject of a later guide.
- **The server** is killed, not Instruments: the script's watcher loop notices (`kill -0 $PERF_PARENT_PID`, `:177`), stops
  the program, kills `xctrace` and the report, and ends the script, whose trap cleans up (`:174-187`).
- **Another app started instead of the program**: xctrace has macOS start what it launches, and macOS can pick an app
  registered under the same name, such as a Wine wrapper bundle named after an `.exe`. That app ends in a second
  with `exit(0)` and the run has no GPU work. `perf_record.sh` launches `/bin/sh`, which runs the program in place, so
  the name is never looked up; a run with a `DYLD_` variable (dropped by `/bin/sh`) still launches by name.
  Pinned by `test_a_launched_program_starts_through_the_shell_not_by_name`.

## The Windows engine

| What goes wrong | The message | Line |
|---|---|---|
| Bad label or seconds (run by hand) | `label may hold only letters, digits, '.', '_' and '-'`, `seconds must be 1 to 3600` | `perf_record_windows.py::record_windows` |
| A live recording holds the lock | `another recording is running (<lock>); remove it if none is` | `perf_record_windows.py::record_windows` |
| No process matches the attach target | `no running process matches <target>` | `perf_record_windows.py::find_attached_process` |
| The program cannot be started | `recording failed: <the OS's message>` (an `OSError`) | `recording.py::run_recording` |
| Cancel or overrun | the two messages of [step 5](./windows-engine.md#step-by-step-figure-1) | `perf_record_windows.py::record_windows` |
| No frames, PresentMon ran | `no frame data: PresentMon saw no Present() calls from this process; it is idle, minimized, or a launcher whose game runs in another process (use perf_attach on the game)` plus PresentMon's last stderr line | `perf_record_windows.py::record_windows` |
| No frames, no PresentMon | `no frame data: the program wrote no DRAWSTRESS_LOG, PresentMon is not installed (call presentmon_install) and DWM gave no samples (DwmGetCompositionTimingInfo needs the interactive desktop session, not SSH or a service)` | `perf_record_windows.py::record_windows` |

A `RuntimeError` or `ValueError` from the engine becomes a `ToolError` with the same text (`recording.py::run_recording`). All
**not reproduced** (no Windows machine); `test_no_frame_data_is_an_error`, `test_timeout_and_cleanup` and
`test_lock_handling` (`tests/test_perf_record_windows.py::test_lock_handling`, `tests/test_perf_record_windows.py::test_timeout_and_cleanup`, `tests/test_perf_record_windows.py::test_lock_handling`) pin them (not run for this guide).

## Touching it without breaking it

| You add | Do this |
|---|---|
| A new refusal | Put it in `preflight.check` **before** anything that starts a process, make the message say what to do, keep paths out, add the test beside its siblings in `tests/test_preflight.py` (each asserts the wording). If the script should refuse too, repeat it there with its exit code and update the [table](./preflight.md#what-each-layer-repeats) |
| A new variable for the script | Set it in `record_run` (`recording.py::record_run`), read it in `perf_record.sh`, document it in the [table](./macos-journey.md#step-3-the-environment-the-script-gets). `PERF_ENV` pairs are split on spaces: no value may hold one (`check_env`) |
| Anything the server kills on cancel | List it **before** it starts, as `record_run` does with `before` and `ktraces` (`recording.py::record_run`): a cleanup that deletes what it did not create deletes a person's file |
| A new field in the summary | Write it in the shared code in `metrics.py` for both engines (see the [data guide](../data-and-lifecycle/limits.md#touching-it-without-breaking-it)) |
| A new test program | See [To add a program](./data-files.md#the-workloads-file). Never pin by tag or name: the hash is the identity |
| Windows code that asks whether a process is alive | Not `os.kill` (it ends the process there): use `is_process_alive` (`preflight.py::process_alive`) |
| A new file for a Windows run | The engine's `finally` deletes every file starting with the run's name (`perf_record_windows.py::record_windows`): keep it as prefix so it is cleaned and pruned with the run |
