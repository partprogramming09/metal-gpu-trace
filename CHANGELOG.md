# Changelog

Versions follow [Semantic Versioning](https://semver.org); each one is a `vX.Y.Z` tag. `metal-gpu-trace --version`
and the MCP `initialize` answer (`serverInfo.version`) print the installed one.

## 0.44.0 — 2027-01-01

(A program that is already running can be measured without Instruments, and two recordings can be compared pass by pass. Proof: [docs/evidence/v0.44.0.md](docs/evidence/v0.44.0.md).)

### Added

- ✨ `perf_record` with `action=attach` takes `tier`. `quick` (macOS 27) measures a program that is already running without Instruments, and never stops it; `light`, `standard` and `deep` are what they are at launch. The summary of an attached run now says its `tier` (`standard` when none is asked). [proof](docs/evidence/v0.44.0.md#a-running-program-measured-without-instruments)
- 🔍 `perf_compare` compares the two runs' passes: `passes` pairs them by name, or by place for a pass the program did not name, lists the largest changes in GPU ms per frame and the passes only one run has, and the Markdown table shows them too. [proof](docs/evidence/v0.44.0.md#two-recordings-compared-pass-by-pass)

## 0.43.16 — 2027-01-01

(A recording that cannot be read is kept, and two more things no longer get lost or go unsaid. Proof: [docs/evidence/v0.43.16.md](docs/evidence/v0.43.16.md).)

### Fixed

- 🐛 On macOS a recording that was made and could not be read, because reading it failed or ran past the deadline, is no longer deleted. The error names the run, and `metal-gpu-trace reread RUN` writes its summary later; that summary lacks what only a live recording knows (layer, tier, context). Cancelling still saves nothing, and `perf_runs_delete` removes a kept recording. [proof](docs/evidence/v0.43.16.md#a-recording-that-cannot-be-read-is-kept)
- 🐛 A recording refused for lack of disk says what to do: how many seconds would fit, that `tier=quick` needs 1 GB, that `METAL_TRACE_MAX_DISK_MB` limits the runs folder and that `PERF_MIN_FREE_GB` overrides the check. The script's message no longer shows a local folder path. [proof](docs/evidence/v0.43.16.md#a-full-disk-refusal-says-what-to-do)
- 🐛 On macOS a native program recorded with Instruments (`tier` light, standard or deep) has up to 3 s to save as it closes when the recording ends, as with `tier=quick`. Apple's `xctrace` starts a program with `SIGTERM` ignored and kills it at the time limit, so what it was saving was lost; now the recorder undoes the first and asks it to close before the second. What the program does after it was asked is in no number and not in the tables file: `duration_s` ends there, and `process.termination-reason` says `stopped at the time limit` where it said `SIGKILL`. A program that does not close takes about 3 s more to record. Not covered: Wine, `watch`, a `#!` script, and a program started with a `DYLD_` variable that does nothing about `SIGTERM` itself. [proof](docs/evidence/v0.43.16.md#a-program-recorded-with-instruments-has-time-to-save)

## 0.43.15 — 2026-12-30

(A program recorded without Instruments has time to save as it closes. Proof: [docs/evidence/v0.43.15.md](docs/evidence/v0.43.15.md).)

### Changed

- 🧱 Inside the package only, with the same tools, answers and summaries: what identifies a run (`run_identity`), the arguments' schemas (`tool_schemas`), the prompts (`prompts`), the call a client can cancel (`call_context`), the verdict and advice of `perf_diagnose` (`diagnosis`) and what each table of a trace says (`perf_report_tables`) have a module each, and neither reading saved runs, serving a call nor watching a window depends on the recorder's code any more.

### Fixed

- 🐛 On macOS a native program recorded with `tier=quick` has up to 3 s to save as it closes when the recording ends, as it had when one was cancelled. It was killed after 1 s, so a program that takes 2 s lost what it was saving. Both ends now follow one rule (`program_group`), which a second Ctrl-C does not cut short; when that step itself fails, the summary says the program may still be running. In the other tiers Apple's `xctrace` starts the program and kills it at the time limit without asking it to close, so there it still loses what it had not saved. [proof](docs/evidence/v0.43.15.md#a-program-has-time-to-save-as-it-closes)

## 0.43.14 — 2026-12-29

(The agent's skill comes with the server, and a client no longer waits without end after an internal error. Proof: [docs/evidence/v0.43.14.md](docs/evidence/v0.43.14.md).)

### Added

- ✨ The server offers its agent skill, which says which tool fits each job, through the [Skills extension of MCP](https://modelcontextprotocol.io/extensions/skills/overview) (`skills/list`, `skills/get` and `resources/read`, over stdio and HTTP). Clients that take skills from MCP servers find it with nothing to copy, and it is always the one of the version that runs. In Claude Code it is `/metal-trace:metal-gpu-trace`, in the plans and sessions [its documentation](https://code.claude.com/docs/en/mcp#use-skills-from-mcp-servers) lists; not seen there yet. The folder can still be copied by hand. [Guide](docs/guides/server-and-transport/registry.md). [proof](docs/evidence/v0.43.14.md#the-skill-comes-with-the-server)

### Fixed

- 🐛 A request that fails inside the server is answered with its own id, over stdio and HTTP. The answer said `id: null` for every request but a tool call, so the client did not know it was its answer and went on waiting. [proof](docs/evidence/v0.43.14.md#an-internal-error-names-its-request)

## 0.43.13 — 2026-12-29

(How much memory a program really uses, also on a Mac that is short of it. Proof: [docs/evidence/v0.43.13.md](docs/evidence/v0.43.13.md).)

### Added

- 🔍 Summaries say how much memory macOS charges to the program, the number Activity Monitor shows (`process_footprint_mib`, macOS, every tier). `process_rss_mib` counts only what is resident, so on a Mac short of memory it falls while the program keeps all of it: 45 MiB for a program of 784. `perf_runs` and `perf_compare` show it as `footprint_mib_max`, and `perf_diagnose` counts it in the working set, so a run that seemed small may now answer `MEMORY_PRESSURE_SUSPECTED`. No existing key moves; `<run>.rss.csv` gains a third column. Recordings made before have no such number, and Windows ones have none. [Guide](docs/guides/data-and-lifecycle/json-keys.md). [proof](docs/evidence/v0.43.13.md#how-much-memory-a-program-really-uses)

## 0.43.12 — 2026-12-29

(Record FPS without Instruments, see every graphics layer down to Metal, and disturb the program less. Proof: [docs/evidence/v0.43.12.md](docs/evidence/v0.43.12.md).)

### Added

- ⚡ `perf_record` takes `tier=quick` (macOS 27; native programs, and Wine ones whose layer ends in Metal, as DXMT, Mullion or D3DMetal): FPS and the mean time the GPU is busy with a frame without Instruments or Xcode. macOS keeps those numbers of every Metal program by itself, and its own `metalperftrace` reads them once the program has ended. For 5 s of a test program the reading took about 2 s of processor time, where recording and reading with Instruments took about 90. It has no 1% low, stutter, percentiles, passes or Metal memory, and it covers about 1 s less than was recorded; it compares only with other quick recordings. Not checked yet: a recording with the screen unlocked. [Guide](docs/guides/recording/quick.md). [proof](docs/evidence/v0.43.12.md#a-recording-without-instruments)
- 🔍 Summaries say which layers a program draws through, from its API to Metal, as `d3d12 > vkd3d-proton > vulkan > kosmickrisp > metal` (`graphics_api.chain`, macOS, every tier). They are told by the files the program had loaded and not by folders or variables: DXMT, Mullion, D3DMetal, mtld3d, vkd3d-proton, vkd3d, DXVK, Wine's own Direct3D, MoltenVK, KosmicKrisp and ANGLE. `perf_compare` names the files that differ. [Guide](docs/guides/recording/macos-journey.md#which-layers-a-program-draws-through). [proof](docs/evidence/v0.43.12.md#the-layers-down-to-metal)

### Changed

- ⚡ Watching the program while macOS records it takes about a fifth of the processor time: 55 ms a second instead of 257 (M1 Pro, 12 s, twice). One process (`sampler.py`) asks the system directly for the memory, disk reads, window, GPU counters and memory pressure, where `ps`, `ioreg`, `sysctl` and `osascript` were started every second. The files and the summary's keys are the same. Instruments' own cost does not change. [Guide](docs/guides/data-and-lifecycle/files-on-disk.md#the-tables-and-the-samplers). [proof](docs/evidence/v0.43.12.md#watching-the-program-costs-less)
- ⚡ `screenshots_check` with `process` finds the program's window without starting `osascript` for each picture.

### Fixed

- 🐛 When the server is killed while Wine is still starting, `perf_record` ends its recording at once, in every tier. `wineserver -k` fails when no Wine server runs yet, and that failure ended the process that stops the recording, which went on to its time limit. A recording stopped this way no longer leaves its lock behind either. [proof](docs/evidence/v0.43.12.md#a-wine-recording-whose-server-is-killed)
- 🐛 The layer fingerprint of a Wine built for arm64 tells its layers apart. Its DLLs were looked for in the x86-64 folder and `WINEDLLPATH` was not read, so DXMT, vkd3d-proton and no layer at all had the same one, and `perf_compare` called them the same layer. New recordings get another fingerprint, and beside one made before, `perf_compare` answers `same: null` with the run in `unknown_in`. [proof](docs/evidence/v0.43.12.md#the-fingerprint-of-an-arm64-wine)

## 0.43.11 — 2026-12-27

(Nothing left running when a capture's server is killed, and 32-bit layers told from 64-bit ones. Proof: [docs/evidence/v0.43.11.md](docs/evidence/v0.43.11.md).)

### Fixed

- 🐛 When the server is killed during `perf_record action=capture`, the process that stops the program leaves as soon as the program is gone. It always slept 3 s more and then sent a last signal to a process group number that by then could belong to another program. That sleep is also what failed this project's macOS checks now and then. [Guide](docs/guides/recording/frame-capture.md). [proof](docs/evidence/v0.43.11.md#a-capture-whose-server-is-killed)
- 🐛 `perf_compare` never calls a 32-bit and a 64-bit layer the same one. It looked at their Direct3D files and not at `layer.bits`, so with equal files, or with none found, it said `same` for two different fingerprints. [Guide](docs/guides/recording/macos-journey.md#what-identifies-a-run). [proof](docs/evidence/v0.43.11.md#a-32-bit-layer-and-a-64-bit-one)

## 0.43.10 — 2026-12-27

(What takes the GPU time of a recording, without a capture, and two warnings about numbers that mislead. Proof: [docs/evidence/v0.43.10.md](docs/evidence/v0.43.10.md).)

### Added

- 🔍 `perf_diagnose action=passes` ranks the passes of a macOS recording by GPU time: ms per frame, share and in how many frames each runs, with vertex and fragment work apart. A pass the program did not name is followed by its place in its command buffer, so it stays the same pass when the numbers Instruments gives move. It reads the tables file each recording leaves, so it needs no capture and works on recordings you already have. [Guide](docs/guides/summarizing/reading-and-comparing.md#perf_history-and-perf_diagnose). [proof](docs/evidence/v0.43.10.md#the-passes-that-take-the-gpu-time)
- 🩺 `perf_diagnose` says when a program stalls at a steady beat (for example every 5 s) with the GPU idle, and suggests attaching again to tell the program's own stutter from one the recording causes; it works on recordings you already have. [Guide](docs/guides/summarizing/reading-and-comparing.md#perf_history-and-perf_diagnose). [proof](docs/evidence/v0.43.10.md#stalls-at-a-steady-beat)
- 🩺 `perf_diagnose` says when GPU time with no program to its name is a tenth or more of that time and the program's together (`unowned`, macOS), also in `action=passes`: that work may be the program's own, and then its GPU ms per frame reads too low. It works on recordings you already have. [Guide](docs/guides/summarizing/reading-and-comparing.md#perf_history-and-perf_diagnose). [proof](docs/evidence/v0.43.10.md#gpu-time-with-no-owner)
- 🛠️ For people who work on this project: `tools/measure_pr.py PR` records the same program with a pull request's recorder and with its base's, and says whether the numbers or the summary's keys differ. You start it on your Mac; it sends nothing to GitHub and is not in the package. [Guide](docs/guides/what-ci-checks.md#measuring-a-pull-request-on-your-mac). [proof](docs/evidence/v0.43.10.md#measuring-a-pull-request)

## 0.43.9 — 2026-12-27

(32-bit programs can be recorded under a Wine built for Apple silicon. Proof: [docs/evidence/v0.43.9.md](docs/evidence/v0.43.9.md).)

### Fixed

- 🐛 `perf_record` records a 32-bit program under a Wine built for Apple silicon, such as FineWine; it answered `the program did no GPU work`, because that Wine opens the program as another process than the one launched. The recording then holds every process and the summary reads the program's own (`process.recorded` says `all_processes`). Other recordings are made as before. [Guide](docs/guides/recording/macos-journey.md#a-32-bit-program-under-an-arm64-wine). [proof](docs/evidence/v0.43.9.md#a-32-bit-program-under-a-wine-built-for-apple-silicon)
- 🐛 Ctrl-C on a `perf_record.sh` started by hand frees the lock; it stayed behind with the partial files. [proof](docs/evidence/v0.43.9.md#stopping-a-recording-with-ctrl-c)

## 0.43.8 — 2026-12-27

(A test program that stutters on purpose, to measure what building new pipelines costs, and a 32-bit Direct3D 11 one. Proof: [docs/evidence/v0.43.8.md](docs/evidence/v0.43.8.md).)

### Added

- ✨ `pso-churn`, a test program that builds 16 pipelines never used before every 30 frames, to measure the stutter of a pipeline's first use with `perf_experiment` (`action=cold_warm`). `env=DRAWSTRESS_CHURN_START=N` starts from other pipelines, so a cold run can be repeated. [Guide](docs/guides/recording/test-programs.md#measuring-the-stutter-of-new-pipelines). [proof](docs/evidence/v0.43.8.md#measuring-the-stutter-of-new-pipelines)
- ✨ `drawstress` and `pso-churn` take `api=d3d11-x86`: the same Direct3D 11 program built for 32 bits, the path many older games take through Wine. [Guide](docs/guides/recording/test-programs.md#measuring-the-stutter-of-new-pipelines). [proof](docs/evidence/v0.43.8.md#the-32-bit-direct3d-11-program)

### Changed

- 🛠️ `drawstress` comes from a new archive, `workloads-10` (15 MB): install it again with `perf_install` (`action=workload`), and record again the references made with the old program. [Guide](docs/guides/recording/test-programs.md). [proof](docs/evidence/v0.43.8.md#the-new-archive)

### Fixed

- 🐛 A recording of a 32-bit program under Wine now names the 32-bit Direct3D files it loads (`layer.dlls`, with `layer.bits` 32); it named the 64-bit ones, so `perf_compare` could call two different layers the same. The layer's fingerprint of a 32-bit program changes once; those of 64-bit programs do not. [Guide](docs/guides/recording/macos-journey.md#what-identifies-a-run). [proof](docs/evidence/v0.43.8.md#the-direct3d-files-of-a-32-bit-program)

## 0.43.7 — 2026-12-27

(Two frames of a program captured without Xcode, and test screenshots you can compare between native Metal and Direct3D 12. Proof: [docs/evidence/v0.43.7.md](docs/evidence/v0.43.7.md).)

### Added

- ✨ `perf_record` (`action=capture`, macOS 27) launches a program, native or under Wine, lets it draw, saves two of its frames as `<label>_<time>.gputrace` in the runs folder and stops it, with no click in Xcode. `capture_read` takes the bare name it answers with, `perf_runs_delete` removes it and `METAL_TRACE_MAX_DISK_MB` counts it; captures you saved from Xcode are not pruned, unless their name ends in the date and time as ours do. [Guide](docs/guides/recording/frame-capture.md). [proof](docs/evidence/v0.43.7.md#capturing-two-frames)
- ✨ `perf_record` takes `screenshots` in 23 of the 30 `bgfx-examples` (it was 3): the frame you ask for is the same picture in every run. `perf_setup` (`action=workloads`) also gives `shots_ignore`, the rectangles to leave out when comparing two APIs. The `compare-layer` prompt now records a frame both ways and compares it. Asking for screenshots of another example answers with the list of those that take them. [Guide](docs/guides/recording/test-programs.md). [proof](docs/evidence/v0.43.7.md#repeatable-screenshots)

### Fixed

- 🐛 `capture_read` (`action=passes`) reads captures with a command buffer that holds no encoders, as in a native capture of `drawstress`; it stopped with `gpudebug found no /commands/cb1`. When this Mac's GPU cannot replay a capture (one made through D3DMetal asks for a depth format Apple silicon lacks) the error now gives gpudebug's reason instead of only saying there is no picture. [proof](docs/evidence/v0.43.7.md#reading-a-capture-with-empty-command-buffers)
- 🐛 Screenshots of `drawstress` and `bgfx-examples` through D3D12 show the frame asked for; they showed the one before, so a comparison with native Metal found differences that were not there. Record again any D3D12 `.shots` folder you keep as a reference. [Guide](docs/guides/recording/test-programs.md). [proof](docs/evidence/v0.43.7.md#direct3d-12-screenshots)
- 🐛 `screenshots_check` takes the folder name `perf_record` answers with (`<run>.shots`) as `path` and `reference`; it refused it as outside the readable directories unless you wrote the whole path. [Guide](docs/guides/recording/test-programs.md). [proof](docs/evidence/v0.43.7.md#the-folder-name-a-recording-answers-with)

## 0.43.6 — 2026-12-25

(Documentation only: the README starts from what you want to know and how to check your computer. The code is that of 0.43.5. Proof: [docs/evidence/v0.43.6.md](docs/evidence/v0.43.6.md).)

### Changed

- 🛠️ The README, also the page on PyPI, says in plain words what you can ask your agent and what it answers, explains each number of a result in a table, lists only the latest version under "What's new" and folds the long reference parts. [proof](docs/evidence/v0.43.6.md#the-readme)
- 🛠️ The README and the user guide now recommend `metal-gpu-trace doctor` to check a computer before recording, `init` to connect every AI app at once, and state the free disk a recording needs. [proof](docs/evidence/v0.43.6.md#checking-the-computer-first)

## 0.43.5 — 2026-12-25

(Pauses named on macOS: a program that stops drawing for a second or more no longer reads as smooth, and experiments, always-on-top windows and hung exports are reported as they are. Proof: [docs/evidence/v0.43.5.md](docs/evidence/v0.43.5.md).)

### Added

- ✨ `perf_diagnose` names the pauses in which a program draws nothing for a second or more without giving the GPU work (macOS): `pauses` says when, for how long, whether the CPU was idle (a lock, another process, or nothing new to draw) or busy (a loop, a load), whether the GPU was running work with no owner, and whether it ever drew again. Until now such a run could read `SMOOTH`. The summary's new `last_pause` holds the one a recording ends in. Tried on a small Metal program made to wait and to spin, for 2 s and until the end; not on a real game, and it does not name the function at fault. [proof](docs/evidence/v0.43.5.md#pauses)

### Fixed

- 🐛 `perf_experiment` (`ab`, `sweep`, `cold_warm`) names the runs recorded while another process loaded the GPU (`noisy_environment`) or that stopped presenting (`unpresented`), as `perf_compare` already did. No verdict changes. [proof](docs/evidence/v0.43.5.md#runs-that-do-not-compare)
- 🐛 On macOS, `window_visibility` said `no_window` for a visible program whose window is kept above the others; such a window now counts when the program has no ordinary one on screen. [proof](docs/evidence/v0.43.5.md#a-window-above-the-others)
- 🐛 On macOS, an export that runs out of time or a damaged table ends in one line that says so. It ended in a traceback with local paths, and the first left a temporary file behind. [proof](docs/evidence/v0.43.5.md#an-export-that-hangs)

## 0.43.4 — 2026-12-25

(Drawing faults on macOS: a black, magenta or flickering window and a program that stopped drawing are named while they are on screen, and a `.gputrace` tells which pass and draw caused a fault. Proof: [docs/evidence/v0.43.4.md](docs/evidence/v0.43.4.md).)

### Added

- ✨ Drawing faults are named while they are on screen (macOS). `metal-gpu-trace watch-window PROGRAM` takes a picture of a running program's window twice a second and prints a line when it goes black, shows one flat colour or the magenta of a missing texture, or flickers, whole or in one area. The pictures with a fault are saved under `live/` in the runs folder, with up to four of the whole watch (`samples`): deformed or missing objects are not detected, the answer says so (`not_judged`), and those are there to look at. It starts and stops nothing and takes no recording lock, so it can run beside a recording. From an agent: `screenshots_check` with `process` and `seconds` instead of `path`. [proof](docs/evidence/v0.43.4.md#watching-a-window)
- ✨ The same watch tells a program that stopped drawing from a menu that stands still: `stopped_drawing` when it gave the GPU work without a pause for 5 s and then none for 5 s, with `window_state` (on screen, covered, hidden or on another Space, screen locked, ended). `gpu_idle_s` says how long ago it last gave the GPU work. A window that cannot be found or goes away is named the same way instead of listing every possible cause. Tried on a small Metal program that stands still, freezes, hides its window and quits, not on a real hang of a game. [proof](docs/evidence/v0.43.4.md#a-stopped-program-or-a-still-menu)
- ✨ `capture_read action=passes` names the render pass and the draw where a fault appears in a `.gputrace`: the first one with the black or magenta area of the last picture, or, given a good capture `a` and a faulty one `b`, the first that differs. It needs `gpudebug`, part of macOS 27. Tried on captures of a small program, not of a game. [proof](docs/evidence/v0.43.4.md#the-pass-at-fault)

### Changed

- 🛠️ `screenshots_check` also reads grey 8-bit PNGs.
- 🛠️ `tools/list` stays within its 40 900 characters: some descriptions of `screenshots_check`, `capture_read`, `skip_s` and `fields` are shorter.

## 0.43.3 — 2026-12-22

(A fix for macOS recordings: when the process list, `ps`, fails as a recording ends, no other program can be stopped by mistake, and the recording says when its own may still be running. Proof: [docs/evidence/v0.43.3.md](docs/evidence/v0.43.3.md).)

### Fixed

- 🐛 On macOS, a `ps` that fails as a recording ends or is cancelled can no longer make it stop another program. Before stopping what it launched, the recorder asks `ps` whether the process group is still that program's, and took no answer as yes, so a program that had been given the same number would have been stopped too. It is now asked up to three times; when it never answers nothing is stopped, and the summary's new `program_left_running`, or the error of a cancelled recording, says that the program may still be running. Found by reading the code and reproduced with a `ps` made to fail; never seen in a real recording.
- 🐛 On macOS, a child that ignores SIGTERM is also stopped when the program that started it has ended and its own parent has not collected it yet (`ps` lists it as `<defunct>`).

## 0.43.2 — 2026-12-22

(Fixes for macOS recordings on a Mac whose process list, `ps`, fails for a moment: it costs one memory sample and not the rest of them, a second recording no longer takes the lock of the first, and the start is tried again. Proof: [docs/evidence/v0.43.2.md](docs/evidence/v0.43.2.md).)

### Fixed

- 🐛 On macOS, a `ps` that fails once while recording costs one sample of resident memory. It ended the sampler, so `<run>.rss.csv`, `<run>.agx.csv` and `<run>.pressure.csv` stopped there, and `process_rss_mib`, `gpu_activity` and `system_memory_pressure` described only the first part of the recording. The same failure while looking for a launched program's process group ended the search, and the recording then left the program running. In a real recording of a small Metal program whose sixth memory reading failed, `rss.csv` has 13 of 14 samples and the other two files all 14; in 0.43.1 a recording with such a failure kept 13 of 24 in all three.
- 🐛 On macOS, a `ps` that fails while a second recording checks the lock no longer makes it take the lock of the one that is running, which let two recordings run at once and spoil each other. The lock is taken over only when `ps` answers and does not list its owner; when it keeps failing, the second recording is refused (exit 3) as for a live owner.
- 🐛 On macOS, a `ps` that fails as a recording starts, or while `perf_attach` looks for a program by name, is tried up to three times. One failure ended the recording with no message; three now end it with one that says so.

## 0.43.1 — 2026-12-22

(Fixes for macOS recordings: programs whose name holds `awk` or `zsh` are found, and disk reads land on the hitch they caused. Proof: [docs/evidence/v0.43.1.md](docs/evidence/v0.43.1.md).)

### Changed

- 🛠️ For contributors: the cleanup of `test_kill_program_and_watchdog` ends its own recording only. It ended every `perf_record.sh` of the clone, so a recording made meanwhile, or a test group running beside it, stopped with exit 143.

### Fixed

- 🐛 On macOS, a program whose name, folder or arguments hold `awk`, `zsh`, `xctrace` or `perf_record` is found again: `Blackhawk.exe` holds `awk`, so its disk reads and resident memory stayed at 0, its window at `no_window`, and `perf_attach` by name answered that no process matched. The recorder's own processes are now told apart by program name, by one rule in the four places that look for the program; a client whose command names `perf_record` or `perf_attach` beside the program is still left out. Measured beside a small Metal program named `Blackhawk` that reads from disk: the old samplers saw 0 bytes and `no_window`, the new ones its reads and `onscreen`, in the same seconds. `process_rss_mib` of a launched program also counted the recorder's two samplers, about 37 MiB; it no longer does, so it reads that much lower than in earlier runs.
- 🐛 On macOS, a second whose disk reading failed no longer shows as a burst: `<run>.disk.csv` got a 0 and the next row counted everything the program had read so far as read in one second. With `ps` failing once, an idle program that had read 516 MiB was reported at 516 MiB/s; it is 0 now. Such a second has no row, a process that ended keeps its last count (its drop hid what the others read that second), one that was unreadable for two seconds or more counts again from its next reading, and `window.csv` no longer says `no_window` when `ps` fails.
- 🐛 On macOS, disk reads were matched to hitches on the sampler's clock, which starts seconds before the trace's, so `disk_read` could name a later pause that read nothing and miss the hitch that did read. `<run>.disk.csv` gains `unix_ms`, the wall clock of each reading, and the summary matches it from `started_unix_ms`. In a probe on an Apple silicon Mac that reads 2.3 GiB from disk at 5.1 s and only sleeps at 8.1 s and 10.1 s, the 618 ms pause at 8.1 s was named `disk_read` (1156 MiB/s) and the reading hitch `idle_wait`; read again from the same trace, the reading hitch is `disk_read` (771 MiB/s) and both pauses `idle_wait`, and a new recording agrees. A `disk.csv` from 0.43.0 or earlier is counted from `<run>.t0`. `process_disk_read_mib_s` does not change, and runs summarized before keep their causes.

## 0.43.0 — 2026-12-21

(Watched recordings that wait for the program to say a bug happened and keep the frames just before it, how a program crashed on macOS and under Wine, deleting a reference, and a fix to the clock that matches events to hitches. Proof: [docs/evidence/v0.43.0.md](docs/evidence/v0.43.0.md).)

### Added

- ✨ `perf_record` takes `watch=true`: it records for up to `seconds`, keeping only the latest frames, and stops 1 s after the program writes a `watchdog` row (after the file's `unix_ms,kind,label` header) to its `METAL_TRACE_APP_EVENTS` file, so a rare bug is caught with the frames just before it instead of hours of trace. The summary gets `watch` (`triggered`, `label`, `at_s`, `kept_s`). Metal frames keep about 5 s however long the window: 4.9 s and 5.0 s with 30 s and 60 s windows in a probe, and 6.5 s and 6.0 s in two drawstress runs stopped by a row at 40 s. The macOS disk check counts the 30 s window, not the wait. `label` and attach's `seconds` now share perf_record's descriptions, which pays for the argument in the `tools/list` budget. [proof](docs/evidence/v0.43.0.md#watch)
- 🧪 `watch=true` on Windows: the engine checks the events file every second, ends one tick after the row (also when the program exits right after writing it), stops PresentMon through its session name and keeps the frames of the last 30 s. Not tried on a real program with the real PresentMon yet, only with stubs in CI. [proof](docs/evidence/v0.43.0.md#watch-on-windows)
- ✨ `perf_baseline` takes `action=delete` with `name`: it removes that reference and keeps its runs, which `perf_runs_delete` refuses to remove while a reference uses them. Until now the only way was to edit `baselines.json` by hand. When the actions of a tool share an argument with the same meaning, `tools/list` now says it once for all of them, which pays for the new action. [proof](docs/evidence/v0.43.0.md#reference-delete)
- ✨ macOS recordings read the crash reports macOS writes for the program and its children: the summary gets `crash` (each crash's exception, signal, second, whether it ran under Rosetta and the first library outside the system on the crashed thread, such as a translation layer, with no path or address), and `perf_record`'s error for a program that did no GPU work names the crash. A report lands about 5 s after the crash; a run that ended on a crash signal waits up to 10 s for it. Recorded on an Apple silicon Mac, a program that segfaults after 4 s of GPU work gave `EXC_BAD_ACCESS`, `SIGSEGV`, `KERN_INVALID_ADDRESS` in its own `main`, 70 ms from the trace's end. Under Wine a crash usually leaves no report (Wine catches it and its debugger keeps the process alive), so `crash` stays at 0 there. [proof](docs/evidence/v0.43.0.md#crash-reports)
- ✨ Under Wine, where a crash leaves no macOS report, the summary gets `wine_crash`: what Wine caught with no handler in the program or another process of its Wine (`page fault` with `read`, `write` or `execute`, `unimplemented function` with its name, `stack overflow`, an exception code). A Wine launch now passes the program's stderr through a filter that keeps only Wine's own lines, so a program that prints a lot cannot fill the disk. The error for a program that did no GPU work names the exception and says that Wine's debugger keeps that process frozen until the recording ends. Recorded with Wine on an Apple silicon Mac, a program that writes to a null pointer gave `page fault` (`write`), and the 10 s run left no Wine process, pipe or log behind; a run without a crash got no `wine_crash` and took as long as before (55 s against 57 s for 5 s of recording). [proof](docs/evidence/v0.43.0.md#crashes-under-wine)

### Changed

- 🛠️ For contributors: the `watch=true` test no longer depends on the Mac's free disk: it gives `df` and `preflight.free_gb` a stub with 30 GB, enough for the 30 s window (26 GB) and far short of the 600 s wait. On a Mac with 20 GB free it failed on `main` although nothing was wrong.

### Fixed

- 🐛 On macOS, program events (`METAL_TRACE_APP_EVENTS`), the memory pressure and window samples and `watch`'s `at_s` were matched to hitches from `<run>.t0`, which `perf_record.sh` writes before xctrace starts: 1.9 s to 2.5 s before the trace's own start in four runs on an Apple silicon Mac (about 2.9 s in a fifth, derived from a crash time), so an event landed seconds off its hitch, and with the 1 s lead on a later hitch it had nothing to do with. `started_unix_ms` is now the trace's `<start-date>` (`.t0` only when the trace has none). In a probe that writes an event and pauses 600 ms, the event now lands 13 ms into that 616 ms hitch; from `.t0` it fell 1.9 s later, beside another one. A `watch=true` run whose ring buffer dropped 35 of its 46 s keeps the same zero: the event landed 14 ms into its 617 ms hitch at 42.8 s. Runs summarized before keep their matches.

## 0.42.0 — 2026-12-19

(Memory pressure and window visibility sampled during macOS recordings, a noise band in `perf_check`, and two fixes: sampler timestamps and programs started by name. Proof: [docs/evidence/v0.42.0.md](docs/evidence/v0.42.0.md).)

### Added

- ✨ `perf_check` (`action=baseline`) returns `noise` when the reference has 3 or more runs: for FPS and GPU ms, the 90 % band one more equal run would fall in (from the mean and spread of the reference runs, not their lowest and highest) and whether this run falls inside it, worse or better. The verdict does not change; a `regressed` that falls inside the band is a change the reference's own noise could explain. The tool list grows by 55 characters. [proof](docs/evidence/v0.42.0.md#noise-band)
- ✨ macOS recordings sample the whole Mac's memory pressure level (`sysctl kern.memorystatus_vm_pressure_level`) once per second into `<run>.pressure.csv`. The summary gets `system_memory_pressure` (share of samples at `normal`, `warning` and `critical`, and the worst), and each hitch `system_pressure`, the worst level around it, which `perf_diagnose action=incidents` lists with the other signals. A label only: no hitch changes cause, and runs recorded before have neither key. [proof](docs/evidence/v0.42.0.md#memory-pressure)
- ✨ macOS recordings sample the program's window once per second into `<run>.window.csv`: on screen, covered by other windows (half its area or more), off screen (hidden, minimized, another Space) or not there yet. The summary gets `window_visibility` and each hitch `window_state`, which `perf_diagnose action=incidents` lists; like the pressure level, a label that changes no cause. It is meant to tell a window that was not on screen from a hang. Both samplers stamp the wall clock and are matched to hitches through `.t0`. [proof](docs/evidence/v0.42.0.md#window-visibility)

### Changed

- 🛠️ For contributors: `python3 -I tests/run.py --fast` leaves out the tests marked `slow` (21: real processes, a whole-tree scan) for a quick loop, about 60 s instead of about 125 s on an Apple silicon Mac; CI and the release still run everything. The whole suite also got faster (about 210 s before): the test stub of `xcrun` now fails an export at once instead of sleeping like a recording, and the `memory_pressure` stubs no longer leave a `sleep` running for 5 minutes after the tests.
- 🛠️ For contributors: `tests/run.py` fails, naming the module, when a module leaves a process it started running (one left in the run's process group, or carrying the run's mark in its environment), and kills it. It found one more: `wait_for_process`'s test left the `sleep` of its script running for 30 s.
- 🛠️ For contributors: the 40 900-character limit on `tools/list` is a budget: a new argument or action frees its characters elsewhere, and raising it is the owner's decision. Its test now says the size it measured.
- 🛠️ CI runs its tests once per change: on pull requests and on pushes to `main`, no longer again on the push of a branch with a PR or on a tag (`publish.yml` tests the tag). The macOS and Windows jobs stop after 20 minutes instead of GitHub's 6 hours when a test hangs.

### Fixed

- 🐛 The once-per-second samplers of a macOS recording (`rss.csv`, `agx.csv`, `disk.csv`) stamped each row with its tick count, and each tick took its work plus a second: in a test where `ioreg` takes 0.9 s, the fourth row said 3 s when 5.9 s had passed. Each row now carries the second its tick began in (one shared rule, `disk_io.ticks`, in Python and in the shell loop), so `split_scenes_per_min`, `recoveries_per_min`, the disk read rates and the disk reading of each hitch keep to the clock. Runs recorded before keep their files.
- 🐛 On macOS, `perf_record` launches the program through `/bin/sh`, which runs it in place (same process). xctrace had macOS start the program by name, and an app registered under the same name (a Wine wrapper bundle named after an `.exe`) could start instead: the program never ran and the recording failed with `the program did no GPU work`. The summary still names the program and its arguments; a run that sets a `DYLD_` variable (which `/bin/sh` drops) launches the program directly as before.

## 0.41.0 — 2026-12-19

(Hitches one by one with their cause and signals, a soak reading for long runs, and grid checks on screenshots. Proof: [docs/evidence/v0.41.0.md](docs/evidence/v0.41.0.md).)

### Added

- ✨ `perf_diagnose action=incidents`: the longest hitches of a macOS run (default 3, at most 20) one by one, with the cause, a `confidence` (high, medium or low by how the cause is shown), the signals the hitch kept and the frames around it. [proof](docs/evidence/v0.41.0.md#incidents)
- ✨ `perf_diagnose action=soak`: after `warmup_s`, the slope and `r2` of Metal memory (MiB per minute, `growing` above 2 MiB/min with `r2` 0.7) and of GPU ms per frame, read against the thermal state; under 60 s is `too_short`. [proof](docs/evidence/v0.41.0.md#soak)
- ✨ Each hitch carries `gpu_ms` and, in new macOS runs, `gpu_idle_ms`, `encoders` and `short_encoder_share`. A hitch with the GPU idle for 40 % of it and the program's CPU under 25 % is named `idle_wait` instead of `cpu_or_wait`; runs summarized before keep their causes. The tool list grows by 360 characters. [proof](docs/evidence/v0.41.0.md#hitch-signals-and-idle_wait)
- ✨ `screenshots_check` takes `grid_cells`: it checks each screenshot on a 16 x 16 grid and names the cells of `magenta` (the usual missing-texture fill) and, with `sequence`, `local_flicker` (one frame changes a few cells its neighbours agree on) and `black_spread` (black cells growing out of black cells for 3 frames, as a NaN spreads). Off by default, so existing calls answer as before; the tool list grows by 194 characters. [proof](docs/evidence/v0.41.0.md#grid-checks-on-screenshots)

## 0.40.0 — 2026-12-18

(Flags runs recorded on different Macs, counts the program's memory faults, and ships an agent skill. Proof: [docs/evidence/v0.40.0.md](docs/evidence/v0.40.0.md).)

### Added

- ✨ An agent skill, `skills/metal-gpu-trace/SKILL.md`: which tool and action fits each job, the order to call them in, the flags to read before trusting a number and the prompts for longer jobs. `tests/test_skill.py` fails when it names a tool, action, argument or prompt the server does not have, or leaves one out. [proof](docs/evidence/v0.40.0.md#agent-skill)
- ✨ `perf_compare` also returns `mismatch` when two runs were recorded on different Macs: a `machine.*` entry for each of chip, performance and efficiency CPU cores, GPU cores, RAM and macOS version that differs, and its first suggested action asks for both runs on the same Mac. [proof](docs/evidence/v0.40.0.md#different-mac)
- ✨ `perf_record` (also `action=attach`, and the tools that record through it) takes `memory_faults`: it adds Instruments' Virtual Memory Trace, and the summary gets `memory_faults` (the program's faults and ms per operation, and `memory_wait_ms`, the time spent getting memory back from the compressor or swap). Each hitch then carries `memory_wait_ms` (the part of its interval in which at least one thread waited that way), and one where that reaches 25 % of the interval is named `memory_wait` instead of `cpu_or_wait`. Runs recorded without it keep their causes. macOS only; the tool list grows by 279 characters. [proof](docs/evidence/v0.40.0.md#memory-faults)

### Fixed

- 🐛 `perf_record` with `action=attach` refuses an empty or blank `process`: an empty name matched every command line, so it attached to whatever process had started last.
- 🐛 Recording a running program (`action=attach`) now gets the extra Instruments in `PERF_INSTRUMENTS`, as launched programs did; they were dropped.
- 🐛 `memory_free_pct` fails as soon as macOS's `memory_pressure` runs out of memory to allocate, saying which percentage could not be reached and where the Mac started; it used to wait 90 s and then say the Mac might already be below that percentage, which was not the cause. [proof](docs/evidence/v0.40.0.md#memory-lever-that-cannot-be-reached)
- 🐛 The README says the server has 15 tools, as `PUBLIC_ORDER` does, not 14; a test keeps the count in step.

## 0.39.0 — 2026-12-13

(Says when two runs are not comparable, names the cause of a hitch, and records while the machine is busy. Proof: [docs/evidence/v0.39.0.md](docs/evidence/v0.39.0.md).)

### Added

- ✨ `perf_record` (and the experiment tools) take `background_load`, a list of `cpu`, `memory` and `disk`: busy child processes load the machine while it records, to see how a program holds up when the Mac or PC is busy. The summary gets `background_load` (kinds and each child's `mib_s` or `workers`) and `common.background_load`; the load stops 10 s after the recorded seconds, so the read-back runs unloaded, and the children end with the recording even if the server is killed. [proof](docs/evidence/v0.39.0.md#record-under-load)
- ✨ `perf_experiment` (`action=sweep`) over `env:NAME` gives each folder value a `fingerprint` of the files in it, to tell builds of a DLL folder apart. [proof](docs/evidence/v0.39.0.md#builds-told-apart)
- ✨ `perf_compare` now returns `mismatch` when two same-platform runs differ in graphics API (`api.runtime`, `api.translation_layer`), `layer_kind` or dominant `present_mode`, and prepends a setup-mismatch note to `suggested_actions`. [proof](docs/evidence/v0.39.0.md#setup-mismatch)
- ✨ `perf_experiment` (`action=ab`) now returns `equivalence` (paired TOST within `equivalence_pct`, default 3 %, range 0.5–50) and `recommended_rounds` (rounds for 80 % power at zero true difference) per metric. [proof](docs/evidence/v0.39.0.md#equivalence-in-an-ab)
- ✨ Program events (`METAL_TRACE_APP_EVENTS`, CSV `unix_ms,kind,label`) are read into `app_events` and attached (up to 5 per hitch) to matching entries in `hitches.worst` using `started_unix_ms`; `kinds` keeps the 50 most common. [proof](docs/evidence/v0.39.0.md#program-events-in-hitches)
- ✨ Per-process disk read sampling (`disk_io.py`, `<run>.disk.csv`, `process_disk_read_mib_s`) attributes hitches with ≥ 50 MiB/s mean disk reads to `disk_read` (with `disk_read_mib_s` on each hitch) instead of `cpu_or_wait`. [proof](docs/evidence/v0.39.0.md#disk-reads-per-process)

### Fixed

- 🐛 The preflight tests stub the free disk instead of reading the host's, so they pass on a machine with little free space.
- 🐛 The memory load child counts its copies per 8 MiB slice, so one stopped midway through a 128 MiB pass reports what it copied; the test of the load children waits 3 s, as a busy CI runner can take over 1 s to start one.

## 0.38.1 — 2026-12-13

(Screenshots from the published test programs: `drawstress` and `bgfx-examples` now come from `workloads-9`, built with the screenshots patch, so `perf_record` with `screenshots` saves PNGs without a local build. Proof: [docs/evidence/v0.38.1.md](docs/evidence/v0.38.1.md).)

### Changed

- 🛠️ The `drawstress` and `bgfx-examples` test programs now download from the `workloads-9` release, built with the screenshots patch (`BGFX_FIXED_DT`, `BGFX_SHOT_FRAMES`, `BGFX_SHOT_DIR`), so `perf_record` with `screenshots` saves PNGs into `<run>.shots/` on macOS and Windows builds. Same bgfx, bx, bimg and GENie commits as before. [proof](docs/evidence/v0.38.1.md#screenshots-from-the-published-test-programs)

## 0.38.0 — 2026-12-13

(Screenshots you can compare: `screenshots_check` measures how much each screenshot differs from a reference, and `perf_record` can save the same frames of a patched bgfx workload on every run. Proof: [docs/evidence/v0.38.0.md](docs/evidence/v0.38.0.md).)

### Added

- ✨ `screenshots_check` accepts `reference` (a PNG or folder of PNGs to compare against by file name), `min_ssim` (0–1 threshold to flag a pair as `changed` when `ssim_sampled` or `worst_ssim` falls below it) and `save_diff` (writes each pair's FLIP error map PNG under `METAL_TRACE_OUT` when available). Always computes standard-library windowed SSIM on sampled luminance (`ssim_sampled`, `worst_ssim`, `changed_share`, `worst_rect`, `unmatched`); adds NVIDIA FLIP (`flip_mean`) when the optional `[visual]` extra is installed (`pip install metal-gpu-trace[visual]`: `numpy` ~22 MB + `flip-evaluator` ~0.4 MB, prebuilt wheels for Python 3.8–3.13 only; base install keeps zero dependencies). [proof](docs/evidence/v0.38.0.md#screenshots-compared-with-a-reference)
- 🧪 `perf_record` accepts `screenshots` (1 to 8 positive frame numbers) for patched bgfx workloads (`drawstress` and `bgfx-examples` `16-shadowmaps`, `21-deferred`, `48-drawindirect`): sets `BGFX_FIXED_DT`, `BGFX_SHOT_FRAMES` and `BGFX_SHOT_DIR`, saves PNGs to `<run>.shots/`, records the saved and missing frames in the summary's `screenshots` (no folder when the program saved none), deletes `.shots/` with `perf_runs_delete`, and adds a `screenshots_check` step to the `compare-layer` prompt. Experimental: the published workload binaries predate the patch, so a real run saving PNGs was not shown. [proof](docs/evidence/v0.38.0.md#deterministic-screenshots-while-recording)

### Fixed

- 🛠️ On Windows, pruning old runs now removes each run's `<run>.shots/` folder (previously `unlink` failed on directories and left `.shots/` behind). [proof](docs/evidence/v0.38.0.md#windows-prune-removes-screenshot-folders)

## 0.37.1 — 2026-12-13

(Tool descriptions an agent can choose from: each of the 15 tools says which neighbour to use instead, every `action` with its defaults and limits, how it fails and what it returns. Proof: [docs/evidence/v0.37.1.md](docs/evidence/v0.37.1.md).)

### Changed

- 📝 Rewrote the descriptions of the 11 merged tools and of `perf_export_trace`, `screenshots_check` and `wine_log_census`: when to use each tool and which one to use instead (one recording, a reference of equal runs or a varied experiment; how much runs differ, pass/fail, or why one is slow), every `action=` with its defaults and ranges, refusals, overwrite and paging, and the result. No tool name, argument or result changed; `tools/list` grows from 32 970 to 39 696 characters, and a test now holds every description to a neighbour, each action and its return. [proof](docs/evidence/v0.37.1.md#descriptions-name-neighbours-actions-and-returns)

## 0.37.0 — 2026-12-12

(Fewer, better-described tools: the 30 tools are merged into 14, every parameter says what it does, and `perf_runs_delete` clears old recordings; the old names still answer for one minor version. Proof: [docs/evidence/v0.37.0.md](docs/evidence/v0.37.0.md).)

### Added

- 🗑️ `perf_runs_delete` (the 15th tool) deletes recordings from the runs folder: `runs` (1 to 50 names from `perf_runs`) and `dry_run`, true by default, which lists the files and bytes and changes nothing. It removes only each run's own files (`<run>.json`, `.trace`, tables, samplers), never follows a link, and refuses the whole call while a recording runs or when a saved reference lists one of the runs. [proof](docs/evidence/v0.37.0.md#old-recordings-can-be-deleted)

### Changed

- 📝 Every tool parameter has a description in `tools/list`, and `perf_doctor`, `perf_compare`, `perf_cold_warm`, `trace_tables`, `capture_diff`, `capture_records` and `wine_log_census` say when to use them and which sibling to use instead; no tool name, argument or result changed. [proof](docs/evidence/v0.37.0.md#fifteen-tools-every-parameter-described)
- 🔀 Merged the 30 MCP tools into 14; with `perf_runs_delete`, `tools/list` lists 15 tools and shrank from 46 035 to 32 970 characters. All 20 replaced tool names remain callable in `tools/call` for one minor version with their exact old arguments and result, plus `_meta.deprecated`. [proof](docs/evidence/v0.37.0.md#old-tool-names-still-answer)

  | Old tool | New tool | `action` |
  | --- | --- | --- |
  | `perf_attach` | `perf_record` | `attach` |
  | `perf_baseline_record` | `perf_baseline` | `record` |
  | `perf_sweep` | `perf_experiment` | `sweep` |
  | `perf_ab` | `perf_experiment` | `ab` |
  | `perf_cold_warm` | `perf_experiment` | `cold_warm` |
  | `workload_fetch` | `perf_install` | `workload` |
  | `presentmon_install` | `perf_install` | `presentmon` |
  | `perf_doctor` | `perf_setup` | `doctor` |
  | `project_info` | `perf_setup` | `project` |
  | `gpu_family` | `perf_setup` | `gpu_family` |
  | `workload_list` | `perf_setup` | `workloads` |
  | `perf_history` | `perf_runs` | `history` |
  | `perf_matrix` | `perf_compare` | `matrix` |
  | `perf_gate` | `perf_check` | `budgets` |
  | `perf_memory_breakdown` | `perf_diagnose` | `memory` |
  | `trace_tables` | `trace_query` | `tables` |
  | `trace_count` | `trace_query` | `count` |
  | `capture_summary` | `capture_read` | `summary` |
  | `capture_diff` | `capture_read` | `diff` |
  | `capture_records` | `capture_read` | `records` |

### Fixed

- The test that compares `perf_doctor` with the `doctor` command no longer fails when the Mac's GPU load changes
  between its two readings.

## 0.36.0 — 2026-12-12

(A GPU stuck in one submission with no frame is now named, from the work Metal System Trace gives no process; the matrix flags such runs, and the doctor says when PyPI has a newer release. Proof: [docs/evidence/v0.36.0.md](docs/evidence/v0.36.0.md).)

### Added

- ✨ macOS summaries count GPU intervals with no process (`pid` is null) in `gpu_unattributed`, grouped by `gpu-submission-id` (rows, busy seconds, seconds per channel, the longest submission), and report the program's own GPU seconds per channel, unpresented frames included, in `gpu.channel_busy_s`. [proof](docs/evidence/v0.36.0.md#gpu-work-with-no-process-is-counted)
- 🩺 `perf_diagnose` reports `GPU_STUCK_NO_PRESENT` and a `stuck` summary when one GPU submission with no process runs 1 s or more and the program presents no frame, or stops presenting after a GPU recovery, and suggests isolating the translation layer with `perf_ab` instead of keeping the window visible. [proof](docs/evidence/v0.36.0.md#a-gpu-stuck-in-one-submission-is-named)
- ✨ `perf_matrix` rows include `status` (`stuck`, `unpresented`, `gpu_recovered`, `cmd_errors`, or `["ok"]`) and `env_diff` (`only_run` / `only_reference` variable names against the reference, or `null` when `context.env_keys` is missing). [proof](docs/evidence/v0.36.0.md#the-matrix-flags-stuck-runs-and-environment-differences)
- 🔍 `perf_doctor` and `doctor` say whether PyPI has a newer release than the running server (`update`: `available` with the version and the manual fix, `ok`, `unknown` when PyPI cannot be read, `off`). It is only a notice: nothing is downloaded or installed, since a host may pin the files it runs. `METAL_TRACE_NO_UPDATE_CHECK=1` turns the PyPI read off; `perf_doctor` is now marked `openWorldHint`. [proof](docs/evidence/v0.36.0.md#the-doctor-says-when-pypi-has-a-newer-release)

## 0.35.0 — 2026-12-12

(Two additions: the commits of extra source repositories in every recording, and the `presentmon` block of Windows recordings. Proof: [docs/evidence/v0.35.0.md](docs/evidence/v0.35.0.md).)

### Added

- ✨ `metal-gpu-trace.json` accepts an optional `sources` map (`{name: path}`, up to 8 relative or `~/` paths) of extra git repositories; each recording stores their 12-character commit and dirty flag in `context.sources` (without paths), and `perf_compare` reports `sources` changes in `context`, with `unknown` for a source whose commit is missing on either side. [proof](docs/evidence/v0.35.0.md#each-run-records-the-commits-of-extra-source-repos)
- ✨ Windows recordings carry a `presentmon` block: GPU and CPU busy and wait time per frame from PresentMon 2.x (`MsGPUBusy`, `MsGPUWait`, `MsCPUBusy`, `MsCPUWait`) and the share of frames in each `PresentMode`; `perf_compare` of two Windows runs reports the change in busy p50 and both mode shares. It stays outside `common`, since Metal System Trace has no equal ([the Windows engine](docs/guides/recording/windows-engine.md)). [proof](docs/evidence/v0.35.0.md#windows-runs-say-where-the-frame-time-goes)

### Changed

- 📝 How numbers are computed: `cpu_or_wait` stays one cause, because no Metal System Trace table tells waiting for the GPU from other stalls (two 30 s `drawstress` runs checked against `ca-client-buffer-wait-interval`, the only table of main-thread waits).

## 0.34.1 — 2026-12-12

(A fixes-only release: the README shows its links and the flow diagram on PyPI, plus the README, docs-site and test changes since 0.34.0. The package's code does not change.)

### Changed

- 📝 README: badges for the PyPI version, Python 3.11+, the MIT license and Glama beside the CI badge; the flow diagram is an SVG with a light and a dark variant that GitHub picks by colour scheme (it was a PNG on a light background); the pinned-version example says `0.34.1`.
- 📝 README: every link and image is a full GitHub URL, because PyPI shows the README as the project page and cannot open paths inside the repo (the diagram and about 50 links to guides, evidence and ADRs were broken there); a test fails if a relative link or image comes back.
- 🛡️ Docs site: `pnpm-workspace.yaml` overrides `vite` to 6.4.6 and `esbuild` to 0.25.12, because vitepress 1.6.4 (the latest 1.x) still pulls `vite` 5.4.21 and `esbuild` 0.21.5, which carry 9 Dependabot advisories on their development server (no `vite` 5 release fixes them). The site builds and serves as before; a test fails if the lockfile goes back under the patched releases. Only the docs tooling changes: the Python package does not use either.
- 📝 README: a "What works where" table (recording engine, programs, `.gputrace`, CI gate on macOS and on Windows) before the first steps, and a folded example after "A first result" where an agent reads two real recordings with `perf_compare` and `perf_diagnose` and explains why it asks for a repeat.

## 0.34.0 — 2026-12-12

(Reads that do not wait for a recording, `perf_doctor` and `perf_matrix`, summaries that say what layer and workload they saw, and Python 3.11 as the floor. Its proof is [docs/evidence/v0.34.0.md](docs/evidence/v0.34.0.md).)

### Removed (incompatible)

- ⚠️ Python 3.11 is the new floor (3.9 ended in 2025-10, 3.10 in 2026-10; [ADR-0011](docs/adr/0011-python-3-11-floor.md)). On a Mac the recording script now summarises with the Python that runs the server (`METAL_TRACE_PYTHON`) instead of the system `python3` (3.9), and `doctor`, `preflight` and the script say `uvx metal-gpu-trace` when the Python is too old. Run it with `uvx metal-gpu-trace` and nothing else changes. [proof](docs/evidence/v0.34.0.md#python-311-is-the-floor)

### Added

- ✨ Reads without waiting and less friction for the agent. `perf_compare`, `perf_diagnose`, `perf_gate` and `perf_check` take `latest` (the newest recording) and `prev` (the one before) wherever they take a run, and say so clearly when the folder has fewer; `perf_runs` filters by `prefix`, `layer`, `tier`, `min_frames` and `only_clean` (no `noisy_environment`, no `unpresented`); `perf_attach` takes `wait_s` (0 to 120) to wait for a program that is still starting. [proof](docs/evidence/v0.34.0.md#latest-prev-and-perf_runs-filters)
- 🩺 `perf_doctor` is a read-only tool that answers what the `doctor` command prints (what a recording needs here and the exact fix of what is missing), so an agent can check the setup before it records; both share one function. [proof](docs/evidence/v0.34.0.md#perf_doctor-answers-what-doctor-prints)
- ⚡ Read-only tools (`perf_runs`, `perf_compare`, `perf_diagnose`, `trace_query` and the rest marked `readOnlyHint`) now answer while a recording is under way: they run on up to four reader threads of their own, and recordings and the other writing tools stay on one thread, one at a time. A cancel, a queued call and `stop_worker` are safe with reads in flight. Proven by a test that reads with a (simulated) recording running: before, the read waited behind it. [proof](docs/evidence/v0.34.0.md#reads-answer-while-a-recording-runs)
- ✨ `perf_record` and `perf_runs` add `resource_link` blocks to `metal-trace://runs/<run>` after their text (the text and `structuredContent` are unchanged, so a client that does not know `resource_link` loses nothing; `perf_runs` links its first 20 rows). New resources: `metal-trace://runs/latest` (the newest summary), `metal-trace://project` and `metal-trace://workloads`, read with `ttlMs` 0 and `cacheScope` private like a run's summary, because they change. [proof](docs/evidence/v0.34.0.md#links-to-a-runs-summary)
- ✨ `perf_compare`, `perf_diagnose`, `perf_check` and `perf_gate` declare an `outputSchema` with the keys they really return (before: any object). Nothing is `required`, because `fields` can cut any key away and notes such as `unpresented`, `hint` or `markdown` come only in some cases. [proof](docs/evidence/v0.34.0.md#tools-say-what-they-return)
- ✨ Three new prompts: `triage-regression` (is a slower run a real regression, and from where), `audit-bgfx` (drawstress, bgfx's stress test, native against a layer, scaling with draw count, first-seen stutter, memory) and `setup-ci-gate` (a reference, a budgets file and the `check` and `gate` commands for a CI job). They use only tools that exist, and a test keeps every `tool key=` they write in that tool's schema. [proof](docs/evidence/v0.34.0.md#three-new-prompts)
- 🔍 Summaries carry a `detected` block in the backend's own keys (never in `common`): `layer_kind` (`dxmt`, `mullion`, `d3dmetal`, `moltenvk`, `dxvk`, `vkd3d`, `native` or `null`) and, on a Mac, `workload_profile` (`render`, `compute`, `headless`), each with `confidence` and the `basis` that decided it (variable names only, no path). The profile is a label only: `gpu.unpresented` is computed as before and never depends on it, and the recorded layer (`native`, MoltenVK, the Windows modules) wins over an inherited variable name. [proof](docs/evidence/v0.34.0.md#a-summary-says-what-layer-and-workload-it-saw)
- 🔍 `perf_compare` and `perf_diagnose` return `suggested_skip_s`: the whole seconds after which the frame interval settles (its rolling median stays within 10 % of the run's second half), informational only. `perf_ab` adds `cv_pct`, `effect_size_pct` (difference of the medians in %) and `drift_detected` (the runs got worse in the order they were recorded) to each metric, and `perf_sweep` the same to each row under `spread`; the A/B verdict (`min(b) > max(a)`) is unchanged. [proof](docs/evidence/v0.34.0.md#perf_diagnose-explains-its-verdict)
- 🔍 Reading bgfx better. `capture_diff` adds `group_paths` (the full path of a nested debug group, `Frame / Shadow / Cascade0`, per changed label) beside the unchanged `groups`; a macOS summary adds `encoder_switches_per_frame` (how often neighbouring encoders change between render, compute and blit) and `unlabeled_encoder_share` (the share of GPU time in encoders with no label, Instruments' default names included); the program's telemetry file (`METAL_TRACE_APP_METRICS`) may have a `phase` column, and `app_metrics.phases` aggregates the other columns by phase (a file without it reads as before). A [guide](docs/guides/recording/bgfx-telemetry.md) shows how a bgfx program writes `bgfx::getStats()` to that file. [proof](docs/evidence/v0.34.0.md#reading-bgfx-better)
- 🔍 `perf_matrix` is a read-only tool that compares 3 to 8 recordings against one of them (the first, or `reference`) in one table: GPU ms per frame, FPS and encoders per frame, each run's value and its ratio (`1.00x` is the reference). It takes `latest` and `prev`, `skip_s` and `fields` like the others, flags short, unpresented and noisy runs, puts a `warnings` entry when its runs mix tiers or platforms, and judges nothing. [proof](docs/evidence/v0.34.0.md#perf_matrix-compares-three-or-more-runs)

### Changed

- 🧱 A conformance test calls every tool that runs without hardware or network once with sample data through the official MCP SDK, which fails a call whose `structuredContent` does not match the `outputSchema` the tool declared; the tools that need hardware or the network are listed with their reason, and the two lists must cover `registry.TOOLS`, so a new tool cannot skip the check.
- 🧱 A test summarizes the real Metal System Trace export kept in `tests/data/mac_trace/` (trimmed to three tables and anonymized): the `drawstress` recording's process, its 150 GPU intervals in 50 frames, its three channels and its 27.55 MiB memory peak prove the parser on Linux, macOS and Windows with no xcrun and no GPU.
- 🧱 A synthetic PresentMon 1.x CSV fixture (`tests/data/presentmon/sample.csv`, utf-8 BOM and the full 1.x header) proves `read_presentmon_csv` and `compute_precision_telemetry` on Linux, macOS and Windows with no PresentMon and no GPU: 70 of its 72 rows survive, exactly 2 carry no GPU time and 3 injected spikes show, at ~60 FPS.
- 💬 `SCREEN_LOCKED` now explains that `METAL_TRACE_ALLOW_LOCKED=1` belongs in the MCP server environment (not the tool call), and a `"the program did no GPU work"` failure appends up to 5 examples from the summary's `validation` block when it has messages. An overrun message states the limit that applied (no per-second formula), and the overrun cleanup also removes orphan `*.xml` left in `config.OUT / ".tmp"`.
- 🩺 `perf_diagnose` no longer reads every program as a game: `MEMORY_PRESSURE_SUSPECTED` needs a working set above 35 % of the machine's RAM (`device.memory-size`; the old 1 500 MiB when the summary lacks it) and no longer precedes `GPU_BOUND` when the GPU has almost no idle time (`idle_share` 0.15 or less); the advice is neutral (no FSR or shadow settings), and the answer adds `why` (the numbers behind the verdict), `gpu_limiter` and `gpu_start_latency_ms_p50` when the recording has them. A saved real `drawstress` summary keeps its verdict (a test). [proof](docs/evidence/v0.34.0.md#perf_diagnose-explains-its-verdict)
- 🪟 CI's Windows job now also runs `test_analysis`, `test_cli`, `test_init` and `test_server`; the tests that need a POSIX file mode or a `#!/bin/sh` stub say so and skip on Windows.
- ✂️ The server instructions are 2 799 bytes instead of 3 606: the disk need, the tiers and the read-back time moved into the `seconds` and `tier` arguments of `perf_record`; every usage rule (one recording at a time, 30 s under Wine, 100 frames, repeat a run) stays.
- 🧹 The package names no private tool any more: the Windows hardware daemon is any executable that `METAL_TRACE_HW_DAEMON` points at and that prints JSON for `--system-info` (format in the Windows engine guide), and the CPU-submission advice no longer names a driver setting.
- 🔐 CI's gitleaks scan now also refuses an absolute path under a user's home or a mounted volume (`/Users/…`, `/home/…`, `/Volumes/…`, `C:\Users\…`) in the lines a pull request adds, keeping its default secret rules; tests, the changelog and the two files that hold the redaction patterns are allowed (`.gitleaks.toml`). Proven by staging a probe file with such a path in `src/` and in `docs/` (found) and in `tests/` (allowed).
- 📝 Known limits of the reader threads: a slow read in flight (for example `trace_query` on a kept `.trace`) does not stop when cancelled until it ends; and a read that lands in the seconds between `perf_report` writing a run's `<run>.json` and `perf_record` finishing it can see the summary without `layer`, `context`, `tier` and `power`.

### Fixed

- 🛠️ When a recording overruns its time limit, the error now says how long it ran, why nothing was saved (Instruments cannot read a recording cut short, checked with `xctrace export --toc`), and to record fewer seconds; the recording itself is still lost.
- 🛠️ Reading a recording no longer fails with `PermissionError` when the output folder cannot be written: the temporary XML falls back to the system temp folder.
- 🛠️ `perf_report.export` now writes temporary `xctrace export` XML files inside `config.OUT / ".tmp"` instead of the system temp directory (mitigates a disappearing-XML failure observed in real use, whose root cause was an unreproduced suspicion).

## 0.33.0 — 2026-11-26

(Two readers of what a run leaves behind: screenshots that show nothing useful, and what a Wine debug log says is wrong. Its proof is [docs/evidence/v0.33.0.md](docs/evidence/v0.33.0.md).)

### Added

- 🔍 `screenshots_check` flags screenshots of a run that show nothing useful: `black`, `uniform` (one flat colour) and, for the PNGs of a folder taken in turn (`sequence`), `frozen` (3 identical frames in a row) and `flicker`; `ignore_rects` leaves out a clock or the program's own overlay. It reads 8-bit RGB or RGBA PNGs with a decoder of the standard library that refuses oversized or lying files, only in readable folders, and names no folder. It does not take the screenshots: bring your own (`screencapture`, the Snipping Tool, the program's own capture). Proven with three real 2560 x 1440 captures of this Mac (clean) and the same capture three times (`frozen`); `black`, `uniform` and `flicker` are covered by tests only. [proof](docs/evidence/v0.33.0.md#screenshots_check-flags-screenshots-that-show-nothing-useful)
- 🩺 `wine_log_census` reads a Wine debug log (or a folder of them, in a readable folder) and counts what Wine says is missing or wrong: `fixme`, `err` and `warn` by level, channel and message, the HRESULTs, and the longest silence between lines that carry `+timestamp` (a stalled start shows as one big gap, with the messages on each side). Quoted text, paths, GUIDs, addresses and numbers are removed from every message so repeats group, and a raw line never comes back; a bare file or user name in free text, or a hex address written without `0x`, can survive, so read the groups before sharing them. Proven with a real 7899-line log of CrossOver's Wine on a fresh bottle: the largest gap, 5.016 s, equals an independent computation over the same file. [proof](docs/evidence/v0.33.0.md#wine_log_census-counts-what-a-wine-debug-log-says-is-missing-or-wrong)

## 0.32.0 — 2026-11-26

(An A/B that records what it was made with, a sweep over the program's own telemetry, and a warning when the GPU is busy. Its proof is [docs/evidence/v0.32.0.md](docs/evidence/v0.32.0.md).)

### Added

- 🔍 An honest A/B: `fingerprint_paths` on `perf_record` and `perf_ab` hashes the files you name (the program, a layer's DLLs) into the summary's `context`; `perf_ab` stops before the next recording when one changed during the measurement, and `perf_compare` reports `context.fingerprint` and `context.env_keys` (variable names only, never values) beside the unchanged `same`, and a `time_apart` warning when the runs are more than 24 hours apart. Proven with a real A B B A of the `drawstress` test program and a saved run of seven days earlier; the file change during a measurement is covered by tests only. [proof](docs/evidence/v0.32.0.md#an-honest-ab-records-what-it-was-made-with)
- 🩺 Before every recording on a Mac, `preflight` and `doctor` read how much of the GPU the whole machine is using (`ioreg`, up to three readings 0.25 s apart when the first is above 10 %), and the new `gpu` check says `busy` with the percentage when it is 20 % or more (the same threshold the summary's `noisy_environment` uses afterwards). It never refuses a recording, and it is left out where `ioreg` gives no percentage and on Windows. Proven on this Mac: `ok` when idle, `busy` at 67.7 % while a test program ran. [proof](docs/evidence/v0.32.0.md#preflight-says-when-the-gpu-is-busy)
- 🧪 `perf_sweep` takes `metric="app_metrics.<column>"`: each value's row also carries the median, over rounds, of that column's mean from the program's own telemetry file, and `app_fit` is the line it follows (fixed plus per unit, with its r2); the runs are `light` unless you pass a tier, so no memory table is read. Not proven in this release with a real program: only unit tests cover it. [proof](docs/evidence/v0.32.0.md#perf_sweep-measures-a-column-of-the-programs-telemetry)

## 0.31.0 — 2026-11-26

(Two commands for projects that measure: a CI gate with fixed limits, and the import of VegaFlow bench results. Its proof is [docs/evidence/v0.31.0.md](docs/evidence/v0.31.0.md).)

### Added

- ✨ `metal-gpu-trace gate RUN [--budgets FILE]` judges a recording against the fixed limits of a versioned file in the project (`metal-gpu-trace.budgets.json` by default), so CI in any project can require "FPS never below 55, p95 GPU ms never over 12.5" without a baseline saved on the machine; it prints one JSON line and exits 0 (within limits), 1 (a number is over its max or under its min) or 2 (it could not judge, a budgeted metric the recording cannot measure included). [proof](docs/evidence/v0.31.0.md#gate-judges-a-run-against-a-versioned-file-of-limits)
- 📥 `metal-gpu-trace import-bench FILE.json...` reads the results VegaFlow's `bench.ps1` leaves as recordings: `perf_runs`, `perf_compare` and `perf_history` list them, date them by the measurement and compare their frame-time jitter. FPS, the lows and the hitches stay null (VegaFlow's formulas differ from ours under the same names) and keep their own names in a `vegaflow_bench` block; no machine name or path is copied. Proven with a real 3078-frame result (imported, then `same` the second time); comparing two imported results is covered by tests only. [proof](docs/evidence/v0.31.0.md#import-bench-reads-vegaflow-bench-results-as-recordings)

## 0.30.0 — 2026-11-23

(A short command line: `--help`, `doctor`, `runs` and `compare`. Its proof is [docs/evidence/v0.30.0.md](docs/evidence/v0.30.0.md).)

### Changed

- Docs: a user guide (`docs/guides/using-it.md`) and a "Where to start" map; the README and guides explain the terminal steps for newcomers; the guides cite code by function name instead of line number, and a test fails on a relative link or on a cited name its file does not define.
- 🔐 The official MCP SDK the conformance tests run against is pinned in `tests/conformance/requirements.txt`, which Dependabot watches, so a new SDK release now arrives as a pull request instead of going unnoticed; `CONTRIBUTING.md` says how to take it.

### Added

- ✨ `metal-gpu-trace --help` (and `-h`, and `COMMAND --help`) prints the commands in the terminal, and an unknown command answers usage and exits 2; before, both fell through to the stdio server and waited for a client. With no command the server still serves MCP on stdin and stdout, so MCP clients do not change. [proof](docs/evidence/v0.30.0.md#the-command-line-answers-help-instead-of-hanging)
- 🩺 `metal-gpu-trace doctor` prints preflight's report of what a recording needs here (xctrace or PresentMon, disk, screen, lock, Wine), one line per check with the exact fix and no path, and exits 2 when something fatal is missing; it reuses `preflight.environment_report`, the same report a recording refuses on. [proof](docs/evidence/v0.30.0.md#doctor-says-what-a-recording-needs)
- 🔍 `metal-gpu-trace runs [--limit N]` lists the recordings newest first, reusing `perf_runs`: the shell answer and the MCP answer are the same numbers. [proof](docs/evidence/v0.30.0.md#runs-lists-the-recordings)
- 🔍 `metal-gpu-trace compare A B [--markdown]` compares two recordings with `perf_compare`; `--markdown` prints its report for a PR comment. [proof](docs/evidence/v0.30.0.md#compare-compares-two-recordings)
- 📝 The README recommends pinning a version (`uvx metal-gpu-trace@X.Y.Z`) and says what is guaranteed today; [ADR-0010](docs/adr/0010-stability-policy-and-the-road-to-1-0.md) proposes what counts as the public surface and when 1.0 comes (a draft, not decided).

## 0.29.0 — 2026-11-22

(A verdict that tells a display-locked run from a CPU-bound one, summaries written without risk of half a file, and Windows setup and checks. Its proof is [docs/evidence/v0.29.0.md](docs/evidence/v0.29.0.md).)

### Changed

- 🛡️ A recording's summary is written through a unique temporary file in the same folder, flushed to disk and renamed over the previous one: a crash or a full disk leaves the old `.json` or none, never half a file, so `perf_compare`, `perf_history` and `perf_runs` only ever read a whole summary. The macOS summarizer, the Windows engine and `perf_record` write it with `paths.write_file`; a link is still refused. [proof](docs/evidence/v0.29.0.md#a-summary-is-written-atomically)

- 🩺 `perf_diagnose` answers `bottleneck: "DISPLAY_SYNCED"` instead of `CPU_SUBMISSION_BOUND` when the GPU idle share is high but the run is locked to the display (`display_synced_hz` is set): the idle time is the wait for the display, not the CPU, so the CPU advice (instancing, `FlipQueueSize`) is no longer given. Idle without vsync stays `CPU_SUBMISSION_BOUND`. [proof](docs/evidence/v0.29.0.md#perf_diagnose-tells-a-display-locked-run-from-a-cpu-bound-one)

- 🌐 `perf_diagnose`: the `recommendations` text is now in English (it was Spanish); the keys and the verdict values do not change.

### Added

- 🪟 `metal-gpu-trace init` also sets the server up on Windows: it looks for `uvx.exe` (PATH, then `%USERPROFILE%\.local\bin`) and writes Claude Desktop's `%APPDATA%\Claude\claude_desktop_config.json` and Codex's `%USERPROFILE%\.codex\config.toml`, merging each client's file and leaving the others alone. A missing `uvx` names the Windows install command. [proof](docs/evidence/v0.29.0.md#metal-gpu-trace-init-sets-the-server-up-on-windows)

- 🩺 `preflight.environment_report()`: before a recording starts, preflight runs `xcrun --find xctrace`, so a Mac with only the Command Line Tools is told to install Xcode (the tools do not include `xctrace`) instead of the `xcode-select --install` that did not fix it; on Windows the report names a missing PresentMon (with `presentmon_install`) and whether the process is elevated, and `metal-gpu-trace init` prints the same note. Disk, screen, Wine and lock become entries of the same report, which `doctor` reuses. [proof](docs/evidence/v0.29.0.md#preflight-checks-xctrace-and-presentmon-before-a-recording)

- ✅ The Windows engine's pure tests (`tests/test_windows_pure.py`: precision telemetry, PresentMon CSV reading) run on Linux and macOS in every pull request, and the Windows job runs all of `test_perf_record_windows.py` instead of only `cancel or timeout`.

- 📈 `METAL_TRACE_APP_METRICS_MAX_MB` raises how much of the program's telemetry file is read (default 8 MiB), for programs that write more. A value that is not a whole number of 1 or more keeps 8 MiB and says so in `app_metrics.issues.max_mb`.

- 🔐 CI: Dependabot proposes updates to the pip dependencies and the pinned actions every week (`.github/dependabot.yml`), and every pull request's commits are scanned for secrets by the gitleaks CLI 8.30.1, a fixed download checked against its SHA-256 that needs no `GITLEAKS_LICENSE` (`.github/workflows/security.yml`).

- 📈 A recorded program can write its own numbers (VRAM, a frame counter, anything numeric) to the CSV whose path is in `METAL_TRACE_APP_METRICS`, on macOS (the Windows engine passes the same variable; not yet run there); the summary carries them as `app_metrics` (samples, duration and, per column, count, mean, p50, p95, max, min, last), always `comparable: false`, with what was ignored in `issues`. The file is read from a private temporary folder and removed.

- 🩺 On Windows, when a hardware daemon is found but gives no usable answer, the `device` block says why in `daemon_info_error` (`timeout`, `invalid_json` or `missing`), never with its path. `METAL_TRACE_DAEMON_NAMES` adds other daemon file names to look for. [proof](docs/evidence/v0.29.0.md#the-device-block-says-why-a-hardware-daemon-gave-no-answer)

- 🔋 On macOS, `machine.power` says whether low power mode was on and whether the Mac warned of heat or limited its CPU, read when the recording starts and when it ends, with `changed` when a fact moved in between. `perf_compare` adds a `power` note when two runs differ in that (or one changed while recording); a summary without the key gets no note.

- 🧮 On macOS, `graphics_compiler` adds `duration_ms` (count, mean, p50, p95, max of one compile), and `command_buffer_error_codes` counts the errors by `error-code`. `graphics_compiler.startup` and `.in_flight` split the compiles by whether they began before the 10th frame, and the GPU activity block adds `split_scenes_per_min` and `recoveries_per_min`.

- 🪟 On Windows, `common.api.runtime` (`d3d9`, `d3d11`, `d3d12`, `vulkan`, `opengl`, else `unknown`) is read from the graphics DLLs the process has loaded, and `translation_layer` says `dxvk` or `vkd3d-proton` when those DLLs come from outside the system folder (the summary's `graphics_api`; no path is kept).
- 🪟 On Windows, `noisy_environment` and `gpu_noise` (`process_busy_pct`, `external_pct`, `samples`) come from the `GPU Engine` counters, read every 2 s while recording; 20 points or more of other processes' GPU use is the flag, the same threshold as on macOS.

### Removed

- 📝 The Spanish copy of the documentation is gone: `es/README.md` and `docs/es/` (80 files). The guides, the README and the PyPI page are in English only, because the browser translates a page, diagrams included, and a second copy only drifts. Links into `docs/es/` or `es/README.md` no longer work; the English file of the same name holds the same guide.

### Fixed

- 🛠️ `app_metrics.path_for` no longer raises when a base folder cannot hold the private folder (missing, read-only or no permission): it tries the next base and returns None at the end, so `record_run` never fails before the recording starts because of the optional telemetry file.

- 🧪 The recording tests can run twice at once on one machine: the attach test names its fake program with the run's pid and a random token (another suite's command line no longer holds the same name, which the script matched and attached to), and every test that hands `perf_record.sh` a program uses `support.unique_program`, a name only that run has, instead of `/bin/sh` (the stop path used to end a program with `pkill -x`, so `/bin/sh` ended any process named `sh` on the machine, another suite's included)

- 🎯 Cancelling or ending a native recording (or the server dying mid-recording) stopped every process with the program's name, so another copy of Godot or Python the user had open died too. It now stops only the program the recording launched and the children it started: `perf_record.sh` finds that program among its own descendants, keeps its process group in the recording lock, and every stop ends that group (SIGTERM, then SIGKILL for one that ignores it). Before each signal the stop checks that the group's leader still runs the program (or is gone while the group lives on), so a group number since reused by another program is left alone; group 0 or 1, the recording script's group and the server's are never signalled. Known limit: a child that leaves the program's group (`setsid` or `setpgid`) is not stopped, since following it would mean tracking every descendant. Attach recordings still leave their program running, and Wine recordings still end their prefix with `wineserver -k`.

- 🩺 `preflight.environment_report()` asks for PresentMon through the `environ` and `which` it was given (a test or `doctor` no longer has to monkey-patch it), and runs `xcrun --find xctrace` with that environment, so `DEVELOPER_DIR` is obeyed; an environment with a null byte is still a `ToolError`, not a crash.

- 🪟 `metal-gpu-trace init` prefers `uvx.exe` over a plain `uvx` shim in the Windows fallback folders, and runs the `claude` path `which` resolved: a `claude.cmd` that still cannot be started is an error with what to do, not an exception that leaves the other clients unwritten.

- 📝 The public texts (the server's `INSTRUCTIONS`, the PyPI and registry descriptions, the README) name the Windows path: native programs are recorded with PresentMon. `INSTRUCTIONS` keeps its usage rules and stays under 3900 bytes. The README says Xcode (`xctrace`) is needed on macOS only.
- 🧪 The `kill_program` test builds its SIGTERM-ignoring program with `cc` instead of copying `/bin/sleep`: newer macOS kills a copied system binary with SIGKILL as it starts, so the test never saw the process.

- 🩹 `perf_attach` by name no longer attaches to the process that called it when that process's own command line holds the name (it then recorded the caller and failed with «did no GPU work»); the name now skips the caller.

- 🛠️ `command_buffer_errors` counted the errors of every process on the Mac; it now counts only the recorded program's command buffers (matched through `cmdbuffer-id`, since the error table has no process column), and `command_buffer_errors_scope` says `program` (a summary without that key counted every process; with no encoders table it says `all_processes`).
- 🛠️ A daemon that answers a null, blank or non-text `cpu_architecture` or `gpu_architecture` no longer writes the text `None` or an empty value: the key is absent.
- 🛠️ The hardware daemon's memory bus width must be a positive number (no more `bus True-bit`), its output that is not text now counts as `invalid_json`, and `METAL_TRACE_DAEMON_NAMES` ignores `.`, `..` and names with a slash or backslash.
- 🛠️ The first progress line of a Windows recording no longer says "including read-back" (there is none there).
- 🛠️ The README says what the code does for the deadline of a recording: 15 s per recorded second plus 180 (55 with GPU counters), not 10 s plus 120.

### Maintainer tooling (not part of the package or a feature)

Scripts for testing on a Windows PC of your own through a job runner. Nobody needs them to record on Windows, where the package works alone with PresentMon.

- `windows/Update-MetalTraceJobs.ps1`: one command as administrator to update the WinBridge jobs on the Windows PC. It takes the folder of the verified WinBridge bundle (`-Bundle`), reads the `runner.ps1` hash from that bundle's `manifest.json` and runs its `Install-WinBridgeJobs.ps1 -Update`; `-DryRun` prints the resolved command without running it.

- A WinBridge job, `metal-trace-daemon` (`windows/winbridge-job/`), installs the published package and records `drawstress` once with the VegaFlow daemon stopped and once running, then leaves the daemon as it found it. Run on the Windows PC by hand with the same steps (stop, record, start, record): 392 and 388 frames.

## 0.28.0 — 2026-11-16

(Shorter answers from every tool, one command to set the server up, and the recording's tables kept in a SQLite file you can filter. Its proof is [docs/evidence/v0.28.0.md](docs/evidence/v0.28.0.md).)

### Added

- ✨ Every tool takes an optional `fields`: a list of dotted paths (`common.frame_pacing.fps_1pct_low`) that cuts the result before it is sent, in each row on the paged tools, with `total`, `offset`, `rows` and `next_offset` kept; a path that matches nothing is listed in `_meta.fields_missing`, and the cut comes before the size limit, so a big answer can fit. `schema_version` does not change. `tools/list` is shorter (45 186 to about 33 000 characters): the four experiment tools list perf_record's arguments by type only, and the tool texts are tighter. [proof](docs/evidence/v0.28.0.md#every-tool-takes-fields-and-the-tool-list-is-shorter)
- ✨ `metal-gpu-trace init` adds the server to Claude Code, Claude Desktop, Cursor and Codex CLI (and VS Code with `--project`) in one command: absolute paths, `--dry-run`, an existing JSON config merged with a `.bak` copy, Codex's TOML appended or shown, safe to run twice. [proof](docs/evidence/v0.28.0.md#metal-gpu-trace-init-sets-the-server-up-in-one-command)
- ✨ Every recording keeps its tables in `<run>.tables.sqlite`, so `trace_tables`, `trace_count` and `trace_query` still answer after the `.trace` is deleted; `trace_query` gains `where`, `columns`, `order_by`, `descending`, `group_by` and `aggregates` (filters, not SQL), `perf_runs` reports `tables_kept`, the disk quota removes the file after the Chrome trace and before the compressed tables, and `PERF_TABLES=0` skips it ([ADR-0007](docs/adr/0007-sqlite-tables-beside-the-compressed-tables.md)). Home folders are cleaned from the stored text. Tested on a real 15 s Metal recording; not tested on Windows, with the GPU counters of a long recording, or on a Wine/Direct3D 12 `.trace` (see the proof). [proof](docs/evidence/v0.28.0.md#the-tables-are-kept-in-a-sqlite-file-and-queried-with-filters)

- The standard-library-only rule is lifted, the Python 3.9 floor stays ([ADR-0008](docs/adr/0008-lift-the-standard-library-only-rule.md)).

### Fixed

- 🛠️ A `.gputrace` whose `capture` file is a link is refused by `capture_summary`, `capture_diff` and `capture_records`, as a link in the runs folder is (the link could point outside the readable folders); a run or label name that starts with a dot is refused, since it would name a hidden file.

- Test changes (not fixes, so no icon): five tests that assumed macOS now hold on Windows (`perf_cold_warm` refuses there, the import test gives `USERPROFILE` and `SYSTEMROOT`, a bad `TMPDIR` is not an error where preflight does not read it, every file passes the executable check, an NTFS-sized `utime` step), and the `metal-trace-branch` job runs the Windows tests with pytest and also judges two Direct3D 11 runs against each other with `perf_check`. Found by running the suite on a real Windows PC.

## 0.27.3 — 2026-11-16

(A summary both platforms write the same way, a memory breakdown, and fixes. Its proof is [docs/evidence/v0.27.3.md](docs/evidence/v0.27.3.md).)

### Added

- ✨ `schema_version` 3: every new summary, from macOS or Windows, has a `common` block (frame pacing, memory pressure, graphics API) with the same keys and a `source` per number; `perf_compare` reads it and does not subtract memory that was measured differently. Older summaries keep reading. [proof](docs/evidence/v0.27.3.md#a-summary-has-a-common-block-on-both-platforms)
- 🔍 `perf_memory_breakdown`: a saved recording's Metal allocations by type (texture, buffer, heap), what is still live, how much was recycled and the allocation rate after start-up, from the summary and without reading the trace. A recording from before 0.27.0 says it has no live numbers instead of showing zero. [proof](docs/evidence/v0.27.3.md#what-a-recording-allocated-by-type)
- 🩺 `perf_check` against a reference of one run adds a `note` when the verdict is not same: the range is a point, so the noise between equal runs is not measured and a small change may be noise. The verdict is unchanged. [proof](docs/evidence/v0.27.3.md#perf_check-says-when-its-reference-is-one-run)

### Fixed

- 🛠️ Over stdio, a line that is not UTF-8 is answered with `-32700` and the server keeps serving, instead of stopping.

- 🛠️ The error for the removed `profile` key of the project file says it was removed and to delete it, and the hint to set it shows only where the key is listed.

- 🛠️ `KEEP_RUNS` no longer deletes the `.trace` of an older recording, as ADR-0006 says: only `METAL_TRACE_MAX_DISK_MB` frees a `.trace`; without it the `.trace` files stay, and once their `.json` is pruned they no longer show in `perf_runs`. Set the quota if you use `KEEP_TRACE=1` with `KEEP_RUNS`.

- 🛠️ A link in the runs folder is no longer followed: a summary, a table (`.csv`, `.csv.gz`) or a `.trace` that is a link is refused like a run that does not exist, by every tool, the runs resource and `perf_runs`; a link is not written through on Windows either (a runs folder may come from a clone or a download). A summary that is not UTF-8 is an error reply, not an exception.

## 0.27.2 — 2026-11-16

(What the GPU did while it waited, who else loaded it, and what stayed allocated. Its proof is [docs/evidence/v0.27.2.md](docs/evidence/v0.27.2.md).)

### Added

- 🔍 `gpu.start_latency_ms` (`count`, `mean`, `p50`, `p95`, `max`): how long the GPU takes to start the submitted work;
  `perf_compare` compares its p50. [proof](docs/evidence/v0.27.2.md#how-long-the-gpu-takes-to-start)

- 🩺 `noisy_basis.other_processes`: with `noisy_environment` true, how many other processes loaded the GPU, their
  `gpu_ms` and their `share`. It keeps no process name, so no program you run reaches a summary you share. [proof](docs/evidence/v0.27.2.md#how-many-other-processes-load-the-gpu)

- ⚡ `resource_allocations.live`, `.freed` and `.freed_before_recording`: what is still allocated at the end, by mode and
  type (a lower bound), and what was freed. [proof](docs/evidence/v0.27.2.md#what-is-still-allocated-at-the-end)

- 🧪 `shader_spills` (`events`, `bytes`, `encoders`) and a `perf_diagnose` line when a program spills shader registers.
  Tested with synthetic rows: the real recording had no spill events. [proof](docs/evidence/v0.27.2.md#shader-register-spills)

## 0.27.1 — 2026-11-16

(Fixes only, found by running the suite on a real Windows PC.)

### Fixed

- 🛠️ `preflight.process_alive` no longer sends a signal on Windows, where `os.kill(pid, 0)` is `CTRL_C_EVENT`: asked
  about a live pid it interrupted the whole process that called it. It asks `OpenProcess` there, as the lock check
  already did.
- 🛠️ A native recording on Windows no longer fails with a `NameError` when `recording` was first imported under another
  platform: the Windows engine is imported where it is used.
- 🛠️ Workload arguments such as Godot's `--path {dir}/project` stay one argument on Windows: the quotes cover the path
  after `{dir}` too, where before `"C:\x"/project` split into two.
- 🛠️ A `runs` folder with a lone surrogate in its name is refused on Windows, as macOS and Linux already did.
- Test changes (not fixes, so no icon): the PresentMon install test ignores `PRESENTMON_EXE`, and the POSIX liveness
  test sends no real signal on Windows. They were found by running the suite on a real Windows PC.

## 0.27.0 — 2026-11-15

(Memory, disk, agent guidance and thermal care. Its proof is [docs/evidence/v0.27.0.md](docs/evidence/v0.27.0.md).)

### Added

- 🛡️ `preflight`: a recording that cannot work is refused before any process starts, with what to do: a missing Wine
  directory or program, no `xcrun`, too little free disk (the runs folder and `TMPDIR`; under Windows only the runs
  folder), a locked screen (`METAL_TRACE_ALLOW_LOCKED=1` records anyway) and a recording already running. Under Windows it
  never signals the process that owns the lock. [proof](docs/evidence/v0.27.0.md#a-recording-that-cannot-work-is-refused-before-it-starts)
- 🛡️ The runs folder takes less disk: per-frame and Metal memory tables of a new recording are written compressed
  (`<run>.frames.csv.gz`, `<run>.metal_memory.csv.gz`, both engines; old `.csv` runs still read, and a cut or damaged
  `.csv.gz` is a `ToolError` that says to record again), and `METAL_TRACE_MAX_DISK_MB` keeps the folder under a size in MiB
  by removing the oldest `.trace`, then `.chrome-trace`, then tables; summaries (`.json`) and `baselines.json` never, the
  run just recorded last, and nothing while another recording runs. When files went the summary says so in `retention`. [proof](docs/evidence/v0.27.0.md#the-runs-folder-compressed-tables-and-a-size-limit)
- ⚡ Reading a big table takes a fraction of the memory: `rows` frees each row and keeps only the cells that a later row
  refers to, found by a first pass over the exported file. On a real trace two tables of 1.5 and 3 million rows peaked
  at 304 and 196 MiB instead of 5.5 GiB, with the same rows. `perf_report.summarize` still keeps one entry per GPU
  interval, so the whole summary still grows with the trace. [proof](docs/evidence/v0.27.0.md#reading-a-big-table-takes-a-fraction-of-the-memory)
- ✨ `tier` on `perf_record` and the tools that record (`perf_baseline_record`, `perf_sweep`, `perf_ab`, `perf_cold_warm`):
  `light` (no Metal memory, no counters, to iterate), `standard` (the default, what a recording was before) and `deep`
  (also GPU counters, and the `.trace` is kept unless the disk limit drops it; macOS only). `memory` and `counters` given
  on their own replace that part of the tier. The summary records its `tier`, and `perf_compare` says when the two
  recordings differ in it. [proof](docs/evidence/v0.27.0.md#tier-light-standard-and-deep)
- 🩺 Next actions and thermal care: `suggested_actions` in `perf_diagnose` and `perf_compare` (a list of `{tool, arguments,
  reason}` so an agent knows what to call next); `cooldown_s` (0 to 600 seconds) on `perf_baseline_record`, `perf_ab`
  and `perf_sweep`, a rest between any two consecutive recordings, never before the first or after the last; and
  `noisy_environment` in the summary (the GPU's total use exceeded the program's own share by 20 points or more; the
  threshold is provisional). [proof](docs/evidence/v0.27.0.md#next-actions-noisy-environment-and-cooldown)

### Changed

- A locked screen now refuses a recording (it was only a warning in `perf_compare` afterwards).
- `schema_version: 2` in every new summary (first key) and in each `perf_runs` row; a summary without it is version 1 and
  every tool still reads it.
- The first progress notification of a recording says its worst case: `recording: up to N s including read-back`.

## 0.26.0 — 2026-11-15

(The release rule in [docs/evidence/README.md](docs/evidence/README.md) applies from this version on.)

### Removed (incompatible)

- The `profile` key of `metal-gpu-trace.json`: it is now an unknown key and the file is refused, naming it. `project_info`
  no longer returns `profile`. It had no effect since the panel was removed in 0.25.0
  ([ADR-0005](docs/adr/0005-remove-the-panel.md)). The `panel.json` exclusion stays for now: old folders still keep that file.

### Added

- 🔍 `trace_query` takes `window_ms` (1 to 3600000): it returns time windows, each with its `count` and summed duration (`duration_ms`), in the same `rows` page instead of rows, so a long table is summarized without cutting off its middle. It uses the table's `start` or `time` column (nanoseconds), refuses a table that has neither, and counts rows with no usable time in `skipped_rows`. `window_ms` is a whole number. [proof](docs/evidence/v0.26.0.md#trace_query-with-window_ms)

- ✨ Every new run's summary carries `context`: the short commit and dirty flag of the project file's repository (null without a project file or a git repository; `dirty` looks at the tracked files of the whole repository, not at new untracked files) and Instruments' version, and drops the `GIT_*` variables so they cannot point at another repository. `perf_compare` returns `context` saying whether two runs share it (runs from before 0.26.0 are named in `missing_in`). No branch, path, user or machine name. [proof](docs/evidence/v0.26.0.md#run-context-commit-and-instruments-version)

- 🧪 Prompt `diagnose-stutter` (`workload`, `api`): it fetches the workload, records it twice with `perf_cold_warm` and tells first-seen shader stutter (`first_seen_hitches`) from steady stutter (`perf_diagnose`), using only fields those tools return. [proof](docs/evidence/v0.26.0.md#the-diagnose-stutter-prompt)

- 🧪 Prompt `bisect-regression` (`good_rev` and `bad_rev` required, `workload`, `api`): the agent runs `git bisect` with its own permissions and, at each step, `perf_record` and `perf_check` against a baseline, repeating a step before marking it. It records a workload, so a commit must change what the workload runs (its arguments or environment). The server runs no command; a revision that is not a plain name, or starts with `-`, is refused. [proof](docs/evidence/v0.26.0.md#the-bisect-regression-prompt)

- 🧪 `capture_diff` compares two `.gputrace` captures by their confirmed Metal calls: totals per call (`a`, `b`, `delta`) and the debug groups whose calls differ, matched by label so their order does not matter (the 100 largest changes, out of `groups_total`). A capture without debug groups is compared as a whole. Only calls matched one by one against Xcode's command list count. Debug markers are not counted, and calls outside every group are only in the totals. `capture_summary`, `capture_records` and `capture_diff` errors no longer include the capture's folder. [proof](docs/evidence/v0.26.0.md#capture_diff-compares-two-captures)

### Documentation

- Release proof: `docs/evidence/` says how each release proves its improvements, and `tests/test_docs.py` fails when a
  release from 0.26.0 on does not list 1 to 5 improvements, each linking to its proof. `tests/golden/protocol.json`
  changed on purpose: the `project_info` description no longer names `profile`, `prompts/list` has two more prompts, the
  instructions mention them and `tools/list` has `capture_diff`.

## 0.25.0 — 2026-11-15

### Removed (incompatible)

- The HTML panel: the `perf_panel` tool, the `panel.html` page and the `panel.json` layout are gone, and `GET /panel` and
  `GET /panel/data` on the HTTP endpoint now answer 405 like any other GET. The server lists 24 tools, not 25. A
  `panel.json` that 0.24.0 left in a runs folder is still not a recording and `KEEP_RUNS` still keeps it. Why:
  [ADR-0005](docs/adr/0005-remove-the-panel.md).

### Deprecated

- The `profile` key of `metal-gpu-trace.json` has no effect (only the panel read it). It is still accepted; a later
  version will drop it.

### Changed

- Reading a recording's `.frames.csv` again while it has not changed no longer parses it again (the last four files are
  kept, keyed by their time and size).

### Documentation

- Both READMEs (English and Spanish) now open for readers who do not program: a plain-words summary, a diagram of how
  it works, four start-up steps, a glossary of the 15 terms the tools use, and a real, trimmed example result. The
  tools table is grouped in four parts (record, judge and compare, dig deeper, setup and test programs), each row
  starting with a plain sentence. Nothing was removed from them; `tests/test_server.py` checks the order and the
  glossary.

## 0.24.0 — 2026-11-12

- `KEEP_RUNS` no longer removes `baselines.json` (on macOS) or `panel.json` (on macOS and Windows) when it prunes old
  recordings: both are `.json` files but not recordings. The macOS pruning lives in `prune_runs.sh`.
- Recordings take one lock whatever folder they go to (`recording.lock` in the user's cache; `METAL_TRACE_LOCK`
  moves the server's, `PERF_LOCK` the script's), so recordings into different folders still run one at a time.
  Before, the lock was `.recording` beside the recordings.
- Projects: a `metal-gpu-trace.json` in a repository (found from the working directory upwards, or named by
  `METAL_TRACE_PROJECT`) names the project and the folder its recordings go to and are read from, ahead of
  `METAL_TRACE_OUT`. The folder must be new, empty or marked as the server's (a plain file, not a folder or a
  link) by a project of the same name (the mark the server leaves holds the name; an empty mark, written by hand or left
  by an earlier build, takes the name of the first project that uses the folder), and may not be the project's folder, one above it, the home folder or the disk's root under any spelling
  (APFS ignores case) or through a broken link, so `KEEP_RUNS` never prunes other files; a wrong file is reported by every tool, naming the field. The new tool `project_info` says which project is
  active and where its folder comes from, and `perf_runs` names it in `project`.
- The panel's data now carries every decision, so the page only draws it: `perf_panel` opens a recording that has no
  `.frames.csv` (its numbers, no curves); each run says which sections it has (`has`) and why the others are missing
  (`missing`: only in Metal, record with counters, cut by `skip_s`, or not in the recording); the payload names the project, its profile and the main metric (`gpu_ms_mean` for a
  `translation-layer` project, `fps` otherwise) and lists the warnings (`warnings`: few frames, under 30 s under
  Wine, a single run each, different layers, Windows against Metal, FPS worse with GPU ms better, summary only,
  reference cut differently); with a project `baseline` it adds `tests` (`perf_check`'s verdict for each run, or why
  one cannot be judged) and `changes` (each recent build of the same program against the reference, judged by the
  same rule, now `analysis.judge`).
- The panel page is redrawn from that data: the project bar and the reference check come first (the verdict of each run,
  its place inside the reference's range, a heat map and a trend of the newest builds, and a dumbbell for A against B),
  then one page with the warnings as tags, a "go to" index, only the sections the recordings have data for, and a tray
  "Not collected" that says why each missing piece is missing and what to do. A `translation-layer` project leads with GPU ms
  per frame and says why; the definitions say what a 1% low is here. `tests` is a new section id of `panel.json` (first by
  default); a `panel.json` without it is still valid and gains it. Each check in `tests` carries the run's own `values`.
- Files in the runs folder that are cut short or in the wrong form no longer break the panel, `perf_runs` or
  `perf_history`: a `.frames.csv` or `.metal_memory.csv` leaves out the lines it cannot read (a last line cut short, a
  value that is not a finite number), a link to nothing, a summary still being written or one of the wrong type is
  skipped in the listings, and in the panel a summary or `baselines.json` of the wrong form, too deep or not UTF-8 gives
  an error that names the file and not its path. `perf_compare`, `perf_check`, `perf_gate`, `perf_diagnose` and
  `perf_baseline` answer a summary or reference whose sections have the wrong type with an error too, not `internal
  error`. `perf_runs`, `perf_history` and
  the run names no longer take `panel.json` for a recording, whatever its case on a volume that ignores it.
- `perf_panel` checks everything before it writes (a call that fails leaves `panel.json` as it was, and a new `layout`
  replaces a `panel.json` that cannot be read), and turns NaN and infinity into null. `perf_panel`, `perf_baseline` and
  `perf_export_trace` open the file they write without following a link, and refuse a link or a folder there. A
  `baselines.json` that is not a JSON object is an error that names it.
  Its curves now keep at most 5000 points (the step rounds up; before, a recording of fewer than twice the limit kept every point), and with
  `skip_s` the Metal memory curve starts where the cut does, as the numbers do.
- The server starts when `METAL_TRACE_OUT` is a link loop (before Python 3.13 that raised while importing): every tool
  then says the folder cannot be used.
- Run, prefix and panel names hold up to 120 bytes; a recording's label up to 100, so the run it makes (the label,
  the date and the time) stays within the limit.
- A recording whose program stops presenting (its window hidden behind another) no longer turns the rest of the run
  into one frame of seconds: Instruments numbers frames by presents and kept every later command buffer in the last
  frame number (in real runs, 279 frames with a mean of 40 ms where a run that kept presenting had 4 447 at 2.6 ms).
  That work is left out of the frame numbers and reported in `gpu.unpresented` (when it began, how long, its command
  buffers and share of GPU time); `perf_compare`, `perf_check`, `perf_baseline` and `perf_diagnose` say so,
  `perf_gate` fails such a run and `metal-gpu-trace check` exits 2, unless `skip_s` leaves the whole stall out. The
  GPU's idle time still counts that work as busy, and no frame interval spans it. A load of a second or more that
  presents nothing is reported the same way. `INSTRUCTIONS` asks to keep the program's window visible.
- `perf_record` fails when the program did no GPU work (under Wine, a program that ends at start-up), saying how it
  ended and after how long, instead of returning an empty summary as a success; with `KEEP_TRACE=1` its
  `.trace` is kept.
- A recording stopped at its deadline names the likely cause: a hidden window, whose program renders without the
  display's pace (01-cubes: 57 459 command buffers in 15 s), so Instruments took about 23 minutes to close a 20 s
  recording; record with the window visible, or for fewer seconds.
- A CrossOver Wine's version is stored as one line (`CrossOver 26.3.0`) instead of the five lines its `wine --version`
  prints.

## 0.23.0 — 2026-11-11

- Tool descriptions in `tools/list` are the same on every Python: before 3.13 they kept each docstring's four-space
  indent, so clients received extra whitespace on 3.9 to 3.12.
- The self-check runs every `test_*` function it finds (`main()` listed them by hand and had left out two). The pacing
  test that never ran now passes: its scenario was missing the long interval meant for `memory_growth`, and jitter is
  the population standard deviation the code has always reported (1.99 ms in the test, not 2.0).
- Golden files in `tests/golden/` pin the server's replies and the numbers `perf_report` and the Windows recorder compute;
  a `wheel` CI job installs the built package and checks that it starts.
- The code lives in the package folder `src/metal_gpu_trace/` and the tests in `tests/`, split by topic. From a clone,
  the scripts are `src/metal_gpu_trace/perf_record.sh` and its neighbours, the self-check is `python3 -I tests/run.py`,
  and `python3 -I src/metal_gpu_trace/metal_trace_mcp.py` starts the server. The installed package and
  `uvx metal-gpu-trace` are unchanged. The CI gate example in the README now passes the seconds `perf_record.sh`
  requires. `windows/winbridge-run-tests.ps1` now runs `tests\test_perf_record_windows.py`: register its new SHA-256
  again.
- The Python 3.9 CI and publish jobs run on ubuntu-24.04: ubuntu-latest moved to 26.04, which has no Python 3.9.
- The server is split into modules by job (`config`, `recording`, `workloads`, `analysis`, `experiments`, `panel`,
  `traces`, `registry`, `worker`, `protocol`, `stdio`, `http_transport`); `metal_trace_mcp.py` keeps the version, the
  instructions and `main`. Tools, replies and options are unchanged: the golden file of the protocol did not move.
- Windows summaries use the Mac schema for the numbers both share (`metrics.py`). Recordings made with PresentMon or
  DWM have no encoder spans, so their `short_share` is now `{}` instead of every cut at 0.0, and their `gpu_idle` holds
  only `idle_ms_per_frame`, without `gaps_over_1ms: 0` and `idle_share: null`; `idle_share` of a zero-length span is
  `null` instead of 0.0. Drawstress-log recordings are unchanged. `perf_compare`, `perf_check` and `perf_diagnose`
  accept these summaries, also next to older ones, and give no encoder verdict for them.
- Shared summaries no longer show the folders of a Wine program's Windows-path arguments: `C:\Games\x\game.exe` becomes
  `game.exe` on macOS too (it was cut only when recording on Windows).

- MCP 2026-07-28 (stateless): `server/discover`, and every request may carry its version and client capabilities in
  `_meta`. Modern results carry `resultType: "complete"` and the server info, lists and reads carry `ttlMs` and
  `cacheScope` (recordings are private, ttl 0), a missing resource is `-32602`, an unsupported version is `-32022` with
  the supported list, and `ping` is gone. Clients that `initialize` keep the behaviour they had.
- `initialize` now offers `2025-11-25` (the newest version before 2026-07-28), also for an unknown version.
- Each tool carries `title` at the top level, and tools without parameters declare `additionalProperties: false`;
  a test keeps every description and the instructions under the 4096 characters Claude Code reads.
- A cancelled call gets no reply over stdio, as the spec asks; over HTTP with an `initialize` client the POST still
  gets its error result. A modern HTTP client cancels by closing the connection, and that call stops, even when another
  client uses the same request id.
- HTTP follows Streamable HTTP: `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` (Base64 form included) are
  checked against the body (400 with `-32020` when they differ, 404 with `-32601` for an unknown method), an
  unsupported legacy version is 400, `DELETE` is 405 instead of 501, and a notification gets 202 with no body.
- A `conformance` CI job connects the official MCP Python SDK (`mcp` 2.3.0) to the server in both eras: discover,
  initialize, list the tools and call one. MCP Inspector 2.15.0 (`--cli`, `tools/list`) connects too, checked once
  by hand. The same SDK also connects over Streamable HTTP (`--http`, with the bearer token) in the 2026-07-28 era.
- `tools/call` tells a bad call from a server fault: an unknown or missing argument is `bad arguments: unknown
  argument x`, `bad arguments: missing argument y` or `bad arguments: arguments must be an object`; a `TypeError`
  inside a tool (a wrong argument type, too) is `internal error: TypeError`. Arguments a tool used to drop silently
  are now refused: `label` on `perf_ab`, `perf_cold_warm` and `perf_sweep`, and `env` on `perf_ab`.
- JSON-RPC messages are classified before dispatch: a request without a string `method` or without `"jsonrpc": "2.0"`
  gets `-32600` instead of `-32601`, and responses from the client are ignored without a reply.
- Over HTTP, a body that is not UTF-8 or nests too deeply for the parser is answered `400` with `-32700` instead of an
  uncaught exception in the handler thread; a client that closes the connection before the reply costs one log line
  instead of a traceback.
- Over HTTP, a notification under the `2026-07-28` version header gets `202` even without `_meta` (the spec puts
  `_meta` on requests only); before it was refused with `400`. A `notifications/cancelled` under that header is
  accepted and ignored, since a modern client cancels by closing its connection and an id may be shared.
- `prompts/get` renders the prompt it is asked for, and `prompts/list` no longer exposes the internal `render`
  function.
- Requests with params of the wrong type (a `name` or `uri` that is not a string, `prompts/get` arguments that are
  not an object) get `-32602` with their id instead of `-32603` with id `null`, and so does a `resources/read` without
  a `uri` (`-32002` before, in the old era); a `_meta` that is not an object is ignored. Over HTTP
  a `Content-Length` that is not plain ASCII digits (or too long) is refused, and a Base64 `Mcp-Name` is decoded the
  same strict way on every Python. `tests/test_adversarial.py` keeps the cases an adversarial pass found.
- On macOS a `.recording` lock left by a process that no longer exists is taken over by the next recording; a lock
  whose owner is alive (any user's) still refuses with exit 3, and two recordings that find the same dead lock cannot
  both take it. A recording stopped for overrunning or cancelled removes its lock only when the lock holds its pid.
- A typo in the server instructions (`browser.trace_tables`), which changes the `instructions` text in `initialize`
  and `server/discover`.
- `process.arguments` in summaries no longer keeps folder names from paths with spaces (`C:\Users\Ann Lee\save.dat`,
  `/Users/Ann Lee/x`); quoted paths, `--option=path` values, UNC paths, Windows paths without a drive, paths after a
  single-dash flag (`-I/x`, `-isystem/x`), after `name=`, `name:` (`file:///x`), `@`, a comma or a quote glued to a
  word or never closed, and inside a quoted value (`-exec "load /x/y"`) are cut too.
- Internal: the experiments share `recording.record_new_summary`, the panel page is read once and cached, the golden
  file pins the 2026-07-28 replies too, a test checks each tool's schema against its function's arguments, and
  hand-made mutants of the protocol, header, argument, redaction and lock logic are all caught by the tests. Usage texts name
  the scripts by their `src/metal_gpu_trace/` path.
- Documentation for contributors: `docs/architecture.md` (layers and request flow), ADRs 0001 to 0003 (src layout,
  both MCP eras, the Python 3.9 floor), `docs/guides/run-from-a-clone.md`, `CONTRIBUTING.md`; the Spanish README now
  has every section of the English one.
- A `lint` CI job runs ruff 0.14.0 (configured in `pyproject.toml`: Python 3.9, 120-character lines, plus bugbear).
- CI supply chain: every action is pinned to a commit SHA, workflows default to read-only `permissions`, and the
  `mcp-publisher` download is pinned to v1.8.9 and checked against its sha256. `SECURITY.md` says how to report a
  vulnerability; `.gitattributes` keeps every text file in LF, so the PowerShell scripts hash the same on every checkout.
- A tools/call the server answers with an error before any tool runs (unknown tool, wrong era) no longer leaves its id
  among the calls in flight, where a later cancel of that id could have swallowed the reply to a call reusing it. The
  README's CI gate example records into `~/perf-runs` and its check reads the runs and the baseline from there, and
  the clone guide says where `perf_record.sh` writes without `PERF_OUT`.

## 0.22.0 — 2026-11-05

- New workload `godot`: a lit 3D scene Godot 4.7.2 builds from code (400 meshes, 8 omni lights, a shadowed sun, Forward+, no
  imported assets), with `api` mtl (Godot's Metal driver) and d3d12 (under Wine). A workload entry can now list `downloads`:
  `workload_fetch` downloads each zip from its publisher (here godotengine/godot-builds, 171 MB for macOS and 86 MB for
  Windows), checks the SHA-512 `data/workloads.json` pins, refuses links and paths outside the folder, unzips it with its
  file modes, and `args` may use `{dir}` for the workload's folder. The project archive (1.5 KB, release `workloads-9`) is packed
  by the workloads workflow with `only_godot`. Run through the tools: the fetch took 9 s for 257 MB, native Metal 121 FPS and
  Wine D3D12 120 FPS, 14 encoders per frame in both. With `perf_cold_warm` (30 s runs) `first_seen_hitches` was 0 in both
  because Godot's shader-compile hitches (3 in Metal, 7 in Wine) recur identically in the second run.

- `example_traits` also gives `d3d12_encoders_per_frame`, the median under Wine with Mullion's D3D12 layer: 7 to 23 for most
  examples (2 to 14 in native Metal), 16 for 22-windows, 38-bloom, 41-tess and 46-fsr, and 312 for 26-occlusion (106 render, 99 compute and 104 blit
  encoders per frame against 4 in native Metal, at 80 FPS instead of 120). The 21 examples added after the first nine were
  recorded for 30 s each under Wine D3D12 (116 to 124 FPS except 26-occlusion); the first nine's counts are the earlier
  measurements. D3D11 has not been run for the new ones. Encoder labels are the generic "Render Command", "Blit Command" and
  "Compute Command" in both native and Wine runs, with no view names. 30-picking, the read-back example: 4 blit encoders per
  frame under Wine against 1 native, with the same GPU time (1.49 ms Wine, 1.51 native) and a hitch rate in the range of two
  native 10 s runs (48.6 a minute under Wine for 30 s; 17 and 42 native): no read-back stall seen.

## 0.21.0 — 2026-11-05

- `metal_memory_mib.trend_mib_per_min`: the slope of the Metal memory samples of the second half of the recorded time, in MiB
  per minute, to tell a program that keeps growing after start-up from one that settles; `null` with under 5 samples there or
  under 5 s between them. It is in a recording's own summary only: `skip_s` rebuilds `metal_memory_mib` without it, and
  `perf_compare`, the panel and the history do not show it.
  Real 40 s recordings, native: 41-tess (peak 3265 MiB, final 1738) -0.01 and 21-deferred (55 MiB) 0.0, both flat; a growing
  program has only been seen in the unit test, not in a real recording. A first 21-deferred recording of 40 s overran the 780 s
  limit and was stopped; the repeat took 240 s.

- `bgfx-examples` (release `workloads-8`, 55 MiB) holds eleven more examples: 05-instancing, 22-windows, 26-occlusion, 27-terrain,
  33-pom, 37-gpudrivenrendering, 39-assao, 41-tess, 45-bokeh, 50-headless and 51-gpufont, with classes geometry, multi_surface,
  occlusion and offscreen besides the earlier ones. Each ran in native Metal for 15 s and loaded all its files. Six ran paced at
  120 FPS (2 to 4 encoders, 0.17 to 0.74 GPU ms), and 39-assao too but heavier (below); 26-occlusion, 37-gpudrivenrendering, 41-tess and 45-bokeh ran unpaced at 3600,
  3900, 2600 and 700 FPS; 39-assao took a median 6 ms of GPU and 4 encoders per frame (its first 15 s recording had one start-up
  frame of 15 s with 22 475 encoders, which made the mean 31 ms and 41: read medians, or use `skip_s`), and 41-tess peaked at
  3.2 GiB of Metal memory. None has run under Wine yet.

- `perf_cold_warm` records a program twice in a row and returns each run's hitches, hitches per minute and graphics compiler
  time, `first_seen_hitches` (shader_compile hitches only the first run has) and `extra_hitches_in_first` (any cause). It does
  not clear Metal's shader cache, and runs on macOS only. `first_seen_hitches` is the first run's shader_compile hitch count
  minus the second's, never below 0. On 21-deferred, native, 10 s each: the first run 16 hitches (100 a minute), the second 3,
  and `first_seen_hitches` 0 because neither run had a shader_compile hitch (the graphics compiler was busy 0.3 ms in both), so
  that run's first-run cost was not a shader compile. One pair of runs only.
- `hitches.per_minute` in every summary of a recording and in the summaries `skip_s` recomputes: the hitch count over the
  recorded minutes, `null` with under two frames.

## 0.20.0 — 2026-11-05

- `bgfx-examples` (release `workloads-7`, 38 MB) holds ten more examples: 08-update, 10-font, 16-shadowmaps, 19-oit, 20-nanovg,
  30-picking, 32-particles, 40-svt, 46-fsr and 47-pixelformats, with classes ui_text, shadows, overdraw, readback, upscale and
  format_coverage. Each ran in native Metal at about 120 FPS for 10 s (20 s for 20-nanovg): 08-update 14 encoders per frame and
  0.98 GPU ms, 46-fsr 5 and 2.4 ms with 42 hitches in 973 frames, the others 2 to 5 encoders and 0.15 to 1.5 ms; none has run
  under Wine yet. 20-nanovg's first 10 s run, with its images read from disk for the first time, gave 287 frames and 12 ms of
  GPU time per frame, and the 20 s run after it 2344 frames and 0.51 ms: skip the start-up with `skip_s`. 40-svt writes a 370 MB
  tile cache to `temp/` in the workload's folder on its first run (about 1.5 s) and crashes without that folder, which the
  archive now holds; 20-nanovg stops loading at the first missing `images/imageN.jpg`, so the archive holds all twelve.

- `workload_list` gives each bgfx example in `bgfx-examples` an `example_traits` entry: its `class` (cpu_submit, textured,
  postprocess, gpu_bandwidth, compute, gpu_alu, streaming, indirect) and `native_encoders_per_frame`, the count measured in native
  Metal on an M1 Pro, so a recording can be checked against a known answer.

- With `MTL_SHADER_VALIDATION=1` or `MTL_DEBUG_LAYER=1` in `env`, a native or Wine recording keeps the program's output and the
  summary gets `validation`: `messages`, `by_kind` and up to five `examples` of Metal's validation messages. Shader validation
  does report a store outside a buffer (offset 4 000 000 in a 4096-byte buffer, a compute kernel), which the command buffer
  itself finishes without error; `perf_record` turns on `MTL_SHADER_VALIDATION_REPORT_TO_STDERR`, without which the message
  does not reach the program's output. Checked on a real native recording of that kernel (`messages` 2: the layer printed the
  store twice); not checked under Wine. Messages are grouped by kind (20 kinds at most, the rest under `other`) with paths
  replaced by `<path>`. A `DYLD_*` variable in `env` turns the capture off with a warning: the shell that collects the output
  drops it. Validation slows the GPU: do not compare its ms with a normal run.

## 0.19.0 — 2026-11-05

- With `counters=true`, each hitch in `hitches.worst` has `window_ms` (the interval before the late frame) and `top_limiter`:
  the Limiter counter with the highest mean in that window, from the GPU counters kept as means per 10 ms. On a 3 s drawstress
  recording with 61 start-up hitches, the 20 listed ones named Texture Write, GPU Last Level Cache and ALU Limiter depending
  on the window, while the whole run's main limiter was the last level cache. Every hitch has `window_ms`, with or without
  counters.
  The window is read in whole 10 ms bins (the one that starts at its end left out), and `top_limiter` is `null` when no sample
  falls in it.
  Cost, measured on a 20 s drawstress recording with counters (10.4 million samples): 259 s to summarize it, 3.7 GB peak resident
  memory for the process tree (xctrace's export dominates); the extra reading adds about 20 % to the counter parsing itself.

## 0.18.0 — 2026-11-05

- `perf_compare` returns `gpu_state` when two runs spent their time in different GPU performance states (the shares of
  `gpu_performance_state_share` weighted Minimum 0, Medium 1, Maximum 2, a gap of 0.25 or more). Measured with an unlocked
  Mac: a native Metal run paced at 120 FPS sits 100 % in Minimum with the GPU idle 82 to 98 % of the time, and the same
  work takes more GPU ms: 21-deferred 1.75 ms against 0.27 ms unpaced, 01-cubes 0.20 against 0.11. So the 0.17.0 advice
  to compare GPU ms when FPS is paced was incomplete: GPU ms follow the performance state too. The `screen` note and
  the `perf_diagnose` vsync recommendation say so now. Two paced runs, such as native Metal and D3D12 under Wine with
  Mullion (1.75 and 2.11 ms for 21-deferred), do compare.
- Both READMEs document what 0.17.0 added (the `mtl-x64` api, `size` and `example`, the `bgfx-examples` workload, the two
  macOS levers, and a section on reading numbers across runs: screen lock, vsync, GPU performance state), `perf_sweep`
  lists `size`, and `es/README.md` gains the seven tool rows it lacked (`perf_ab`, `perf_sweep`, `perf_gate`,
  `perf_history`, `perf_panel`, `perf_export_trace`, `presentmon_install`). A test now requires a table row for every tool
  in both READMEs.
- The screen lock is confirmed as what left native Metal unpaced: on the same Mac and the same examples the runs went from
  3 000 to 4 000 FPS with the session locked to 120 FPS (vsync) once it was unlocked.

## 0.17.0 — 2026-11-05

- Workloads. `bgfx-examples` (release `workloads-4`, 25.2 MiB) holds nine bgfx examples (01-cubes, 06-bump, 09-hdr,
  21-deferred, 24-nbody, 31-rsm, 35-dynamic, 38-bloom, 48-drawindirect) for native Metal, D3D11 and D3D12:
  `perf_record(workload="bgfx-examples", api=..., example="21-deferred")`; `workload_list` shows the examples. All nine
  ran under Wine with Mullion in D3D11 and D3D12 at about 120 FPS (vsync), for example in D3D12 01-cubes 0.58 GPU ms and
  7 encoders per frame, 21-deferred 2.08 ms and 10, 31-rsm 6.36 ms and 10. drawstress moves to `workloads-3` (9.3 MB):
  it takes `size` and has the api `mtl-x64`, native Metal built for x86_64 and run under Rosetta like Wine's programs
  (its layer is named `rosetta`, so `perf_compare` against `mtl` says it compares two layers: 438 against 735 FPS at
  dim 20). `workloads.yml` builds both archives into the release tag in its `default:` line; run it with a new tag each
  time, because a rebuilt archive has another SHA-256 and would break the installs that pin the old one. `dim` on a
  workload without `dim_variable` is refused instead of failing with `KeyError`.
- `perf_record` and the tools that pass its arguments on take `size` (`"1920x1080"`, for a workload that lists
  `size_variables`: drawstress reads `DRAWSTRESS_WIDTH` and `DRAWSTRESS_HEIGHT`), and two macOS levers.
  `memory_free_pct` (20 to 60) holds the whole Mac at that percentage of RAM free while recording
  (`memory_pressure -p N -y S`) and stops it when the recording ends or fails. `background` runs the program under
  `taskpolicy -b`: at dim 20 FPS fell from 723 to about 108, so it is a throttle, not a switch to the efficiency cores.
  `memory_free_pct=30` left drawstress at 728 FPS and cut its resident memory (p95 165 to 118 MiB). Lower power mode needs
  `sudo pmset` and is not offered. At dim 10, GPU time went from 0.15 ms at 1280x720 to 0.34 ms at 2560x1440.
- `perf_sweep` records one run per value of `dim`, `size`, `example`, `api` or an environment variable (`env:NAME`),
  2 to 8 values and up to 24 recordings, and returns the median FPS, 1 % low, GPU ms and stutter per value; with 3 or
  more numeric values it fits GPU ms per frame on the value (fixed ms and ms per draw for `dim`) with its r2.
- A macOS summary has `machine`: chip, P and E CPU cores, GPU cores and class, RAM in GiB, macOS version and
  `screen_locked`, with no host name or UUID. It is `null` when the Mac that summarizes the trace has other RAM or macOS
  than the trace's device, or a fact cannot be read. `perf_compare` returns `screen` when one run was recorded with the
  screen locked and the other not: a locked session may leave frames unpaced by the display (native Metal ran at 735 to
  4 000 FPS on a locked session, against 120 in vsynced runs), so compare GPU ms per frame, not FPS.
- A macOS summary has `gpu_activity`, from the GPU driver's counters (`ioreg`, no sudo) sampled once a second into
  `<run>.agx.csv`: device, renderer and tiler utilization, the growth of `SplitSceneCount` (`split_scenes`) and of
  `recoveryCount` (`recoveries`, `gpu_recovered`), and the driver's memory in use. The counters cover the whole GPU, not
  only the recorded program.
- A macOS summary has `resource_allocations`, from the `metal-resource-allocations` table every recording already holds
  (the `Metal Resource Events` instrument is not needed): the program's allocation `events`, `mib` allocated (a running
  total, not memory in use), `per_frame`, `by_type`, `after_3s` (past the start-up) and `per_second`; and
  `command_buffer_errors`, the rows of `metal-command-buffer-error`. Reading them adds about 5 s per 8 s of recording.
  Real runs: drawstress native 3.0 allocations per frame (about one a drawable's texture), 48-drawindirect in D3D12 under
  Wine with Mullion 8.0, nearly all buffers (different programs: not a comparison of layers); no command buffer errors.
- `perf_diagnose` returns `display_synced_hz` and `gpu_activity`, and recommends: comparing GPU ms, not FPS, when the FPS
  sits within 1 % of a common display rate (24 to 240 Hz) with a 95th percentile frame interval no more than 30 % above
  the median (D3D11 under Wine at 118.9 FPS gives 120, native Metal at 735 gives none); and a look at the run when the
  GPU recovered during it (a hang or a command that timed out) or split scenes.

## 0.16.0 — 2026-11-02

- GPU counters: `perf_record` takes `counters=true` (or `PERF_INSTRUMENTS="Metal GPU Counters"`), and the summary gets
  `gpu_counters`: mean, p95 and max of the 31 counters (ALU, texture, buffer, last level cache and MMU limiters and
  utilization, occupancy, read and write bandwidth in GB/s) and the `top_limiter`. On a 12 s drawstress run it read
  5 382 127 samples, exactly the table's rows, in 8 s and 87 MB, line by line without building the XML tree; what is slow
  is `xctrace` exporting the table, about 10 s and 64 MB of XML per recorded second (the recording's time limit grows to
  match). The panel has a GPU counters tab. They are whole-run, also with `skip_s`. `perf_report.py --counters` reads them
  from an existing trace.
- Power: the `Power Profiler` instrument is not supported on macOS (xctrace says so), so there is no power data to read.
- `panel.json`: `perf_panel(layout=[...])` saves the tab order in the runs directory, and every panel, the live one too,
  starts from it; the viewer's own changes in the browser still win. The browser's Layout JSON is the same format.
- `perf_baseline` and `perf_baseline_record` take `skip_s`: the reference keeps each run without its start-up and
  `perf_check` applies the same cut to the run it judges (`skipped_s` says so): a steady-state check.

## 0.15.0 — 2026-11-02

- `skip_s` also on `perf_history` and `perf_ab` (which draws its verdicts without the start-up; the recordings stay
  whole). `perf_check` has none: a reference keeps whole-run summaries, so a run without its start-up would not be
  judged against like with like.
- Fix: `skip_s` with a recording that has no Metal memory (a Windows run, or `memory=false`) made `perf_compare` fail with
  `AttributeError`; found comparing a real Windows recording with a Metal one.
- The panel's help for the process memory says it is `ps`'s RSS on macOS and the working set on Windows (the same kind of
  number, counted differently), and the cards and tables show the run name without its long layer label (the header and
  the legends keep it).
- The panel warns when B has worse FPS but better GPU ms per frame than A: the limit is not the GPU. Seen on a real
  drawstress run, native Metal against Wine with Mullion (DXMT) in D3D11: 104 against 50.8 FPS, 5.9 against 4.05 GPU ms,
  and the GPU idle 80% of the time against 39%.

## 0.14.0 — 2026-11-02

- `skip_s` on `perf_compare`, `perf_gate` and `perf_panel` (and `skip_s` in the live panel's URL fragment) leaves out the
  first seconds of each recording, where shaders compile and resources load. FPS and its lows, GPU and interval ms,
  stutter, jitter, hitches and Metal memory are recomputed from the per-frame files; the CPU use is dropped; thermal
  state, process memory, encoders and GPU idle stay whole-run (`steady.whole_run` and the panel say so). Causes are kept
  for the 20 longest hitches the summary lists (`causes_partial` otherwise). On two real drawstress recordings, 2 s
  moved the hitch counts from 9 and 2 to 2 and 0, and the 1% low from 92.5 and 96.7 to 96.3 and 97.6.

## 0.13.0 — 2026-11-02

- `perf_history`: lists the runs whose name starts with a prefix, oldest first, with FPS, 1% low, GPU ms, stutter,
  hitches and peak Metal MiB, and the change from the first to the last. It flags a series that mixes Windows and
  Metal runs, or has under 3 runs.
- A summary now has `cpu` (count, mean, p50, p95 and max of the program's CPU use, from the trace's `ProcessCPUUsage`
  table; 100% is one core, so several threads add up) and each hitch has `cpu_pct`, the mean CPU over the interval before
  it: below the run's mean the program was waiting, above it was busy. `hitches.worst` lists the 20 longest hitches, not
  5. The panel shows the CPU beside each hitch's cause, the mean CPU in its data tab and the hover.

## 0.12.0 — 2026-11-02

- `perf_compare` and the panel say when a Windows run is compared with a Metal run: the result has `measure` (which side
  is which and `not_comparable`: `gpu_ms_mean`, `gpu_ms_p95` and `metal_mib_peak`, since PresentMon and Instruments
  measure GPU time differently and only Metal records memory) and no encoder numbers. The Markdown names the same
  metrics; the panel warns, shows those rows as not comparable and marks a Windows run.
- `perf_gate`: checks a run against budgets you give (`fps_min`, `fps_1pct_low_min`, `stutter_rate_pct_max`,
  `gpu_ms_p95_max`, `hitches_max`, `metal_mib_max`) and returns pass or fail with each limit and value; a number the run
  lacks fails its budget.
- `perf_baseline` also returns `spread_pct`, each range's width as a % of its midpoint: the noise equal runs show, which
  a change has to exceed.
- The panel has an Encoders tab: the encoders with the most GPU time per run and, for two runs, what changed between
  them (not for Windows runs, which have none). Its layout key is now `v3`.
- `perf_check` judges a Windows run against a Metal reference (or the reverse) on FPS alone: GPU ms and the encoder
  numbers go to `unchecked` and `hint_measure` says why. `perf_ab` records both sides on one machine, so it needs no change.
- `perf_panel`: writes `<name>.panel.html`, one file with the data inside, for one or two runs (`preset` `fps` or
  `compare`). It has no server and no network use, carries no path and shows at most 5000 points per series (every
  hitch kept). It has five tabs: a summary with a verdict and the key numbers, the frames with a table of hitches and
  their causes, memory and thermal state, A against B, and the full data. A `?` beside each metric says what it
  measures and a warning says when a comparison is not reliable (under 100 frames, one recording per side, different
  layers). Spanish and English; the viewer hides and reorders tabs and exports the layout as JSON.
- `--http` also serves the panel live: `GET /panel` is the page (no data) and `GET /panel/data?runs=a,b&preset=fps` its
  data, with the same token, Host and Origin checks as `/mcp`. Open `/panel#token=...&runs=a,b`; the token stays in the
  URL fragment, which the browser never sends and the page removes. Without `runs` it shows the newest run, and the
  page asks again every 10 s, so a finished recording appears by itself.

## 0.11.0 — 2026-11-02

- `perf_ab`: records a program with two environments (`env_a`, `env_b`) in the order A B B A and says per metric whether
  B is better, worse or the same, only when every B value is outside A's range. `perf_record` and the tools built on it
  take `env` (`NAME=VALUE` pairs). It works on Windows too, where the pairs reach the program through `PERF_ENV`.

- A Metal summary now carries `fps_1pct_low`, `fps_01pct_low`, `stutter_rate_pct`, `frame_jitter_ms` and
  `throttling_analysis` in `gpu` (the fields `perf_diagnose` reads, which only Windows summaries filled, so its stutter
  verdict was always UNKNOWN), plus `graphics_compiler`, `thermal_state_share` and `hitches`: each frame over 1.5 median
  intervals and over 8 ms (so a 500 FPS program's 3 ms frames are not stutter) named `shader_compile`, `thermal`, `memory_growth`, `gpu_heavy` or `cpu_or_wait` from the trace. `perf_diagnose`
  returns `hitches`, adds a recommendation for the top cause and no longer suggests `FlipQueueSize` for a Metal run.

- `windows/winbridge-run-tests.ps1`: a script that updates a checkout on a real Windows machine and runs
  `test_perf_record_windows.py`, written as a WinBridge `RunTask` task. The README says how to register it.

## 0.10.2 — 2026-11-02

- Workload `drawstress` takes `api=vk`: the same program through Vulkan on MoltenVK (bgfx's Vulkan backend, already in
  the shipped binary). Set `METAL_TRACE_MOLTENVK` to a directory with an arm64 `libMoltenVK.dylib`; the run's `layer`
  names MoltenVK and the library's SHA-256, so `perf_compare` flags a comparison with native Metal as two layers.

- `perf_record.sh` also refuses a native program with the execute bit but no program inside (no Mach-O or `#!` header):
  `X is not a program the system can run`, exit 2, instead of an unclear `No such file ... .xml`.
- The CI runs the self-check on macOS too, but only when `perf_record.sh`, `perf_report.py` or the server change.

## 0.10.1 — 2026-11-02

- `perf_record.sh` refuses a native program that is not an executable file (`X is not an executable file`, exit 2)
  before it starts Instruments, and a failed recording deletes its partial files and frees its lock.
- Stability, from a sweep with real Instruments recordings and fuzzed requests:
  - A game that ignores SIGTERM no longer outlives a cancelled or overrun recording: it gets SIGTERM, then SIGKILL.
    One such game kept running for 40 minutes after its server was killed.
  - `perf_record.sh` stops its recording, program and lock, and deletes the partial files, when the server that started
    it dies (`PERF_PARENT_PID`, set by the server); the resident-memory sampler no longer outlives the script.
  - Tool calls wait in one queue of 64 served by one worker thread, instead of one thread per call; a call past the
    limit is refused at once. Cancelling a call still waiting in the queue answers it at once, not after the call ahead.
  - `--http` drops a client that stalls in the middle of its request after 15 s, so it cannot hold threads forever.
  - A `notifications/cancelled` with a malformed `params` or `requestId` is ignored instead of answered with an error.
- The Windows job of the CI runs only when a file it covers changes.

## 0.10.0 — 2026-11-02

- `metal-gpu-trace --http [--port N]` serves the tools over Streamable HTTP at `POST /mcp` on 127.0.0.1 only. It needs
  `METAL_TRACE_TOKEN` (16+ characters) and a matching bearer token on every request, refuses a foreign Host or Origin,
  and cancels a running call on `notifications/cancelled`. It does not stream progress.

## 0.9.1 — 2026-11-02

- On Windows, `perf_record` and `perf_attach` report progress every 5 s and stop on `notifications/cancelled`, deleting
  the partial files and killing the launched program, as on macOS.

## 0.9.0 — 2026-11-02

- Progress and cancellation. A client that sends a `progressToken` with `tools/call` gets `notifications/progress`
  every 5 s while `perf_record`, `perf_attach` or `perf_baseline_record` run (seconds elapsed of the deadline), instead
  of silence for up to 630 s. `notifications/cancelled` stops the recording, deletes its partial `.trace` and
  `instruments*.ktrace`, and answers the call with an error. Tool calls now run on a worker thread, one at a time, so
  `ping` and cancellation are read while a recording runs. On Windows the recording is not cancellable or reported yet.
- `tools/list` gives every tool an `outputSchema` (an object; `perf_runs`, `trace_query` and `capture_records` name
  their page fields), so clients can validate `structuredContent`. A tool that returns anything but an object is an
  error, not a malformed result.
- `metal-gpu-trace check RUN BASELINE [--margin-pct N]`: `perf_check` for CI, one JSON line and an exit code (0 same or
  improved, 1 regressed, 2 could not be judged). README shows a self-hosted macOS job.
- `perf_compare` takes `markdown=true` and adds the headline, encoder and label numbers as Markdown tables for a PR.
- `perf_export_trace` writes a run's GPU frames as `<run>.chrome-trace` (one slice per frame) for ui.perfetto.dev.
  Per-encoder slices are not available: the summary keeps encoder totals per label, not each encoder.
- Each saved run is an MCP resource: `metal-trace://runs/<run>` (listed as a resource template) reads its summary.

## 0.8.4 — 2026-11-01

- Recording no longer fills the disk. `xctrace record` leaves a temporary `instruments*.ktrace` (5 to 16 GB for a
  Wine D3D12 recording) in `$TMPDIR` that nothing deleted: 14 of them, 65 GB, filled a Mac in one afternoon.
  `perf_record.sh` now deletes the ones its own run created, even when the run fails, and the server does the same
  when it stops a recording that overran its deadline.
- `perf_record.sh` checks the free disk in `$TMPDIR` and beside the recording before it starts, and refuses (exit 4)
  below `2 + 0.8 GB per second` (26 GB for 30 s, 50 GB for 60 s; 48 GB peak measured for 60 s of Wine D3D12).
  `PERF_MIN_FREE_GB` overrides it. The server's instructions say so.
- `perf_report.py` runs at most 2 `xctrace export` at a time (`EXPORT_WORKERS`), not one per table: each keeps a
  temporary store of gigabytes, and running them in parallel saved only about 8 s out of 64.

## 0.8.3 — 2026-11-01

- `perf_record` and `perf_baseline_record` take `memory` (default true): `memory=false` sets `PERF_MEMORY=0` for that
  recording, so a client no longer needs the variable in the server's environment.

## 0.8.2 — 2026-11-01

- `PERF_MEMORY=0` (and `perf_report.py --no-memory`) skips the Metal memory table, the slowest to read: 41 % less time
  to summarize a 626 MB Wine D3D12 trace (about 70 s to 42 s, median of 3). The summary then has no `metal_memory_mib`
  and no `.metal_memory.csv`; everything else is identical. Memory stays on by default.

## 0.8.1 — 2026-11-01

- `perf_record` waits up to 15 s per recorded second plus 180 s (was 10 s plus 120 s) before stopping a recording.
  A 30 s Wine D3D12 recording (a 614 MB trace that `xctrace` takes minutes to close, then 93 s to read) overran the old
  420 s limit and saved nothing; it now has 630 s.

## 0.8.0 — 2026-11-01

- `perf_report.py` exports the table of contents and its tables at the same time instead of one after another, so a
  summary takes about as long as the slowest export; an optional table the trace lacks is skipped, and a failure
  leaves no temporary file behind.

## 0.7.1 — 2026-10-18

- `trace_count` and `trace_query` read an empty table whose export xctrace 27.1 cuts right after the schema
  (`time-profile` under Wine with `PERF_INSTRUMENTS="Time Profiler"`) as 0 rows instead of failing with
  `exit -5: no message`.

## 0.7.0 — 2026-10-18

- `PERF_INSTRUMENTS="Time Profiler;Metal GPU Counters"` adds Instruments to the Metal System Trace recording; their
  tables live in the `.trace`, so it pairs with `KEEP_TRACE=1`.
- `trace_count`: rows of several tables of a kept `.trace`, in all and per process; by default the tables that
  matter for a translation layer. Measured on drawstress d3d12 under Mullion (M1 Pro, 30 s): 2559
  `graphics-compiler-spill-events` and 115 compiled shaders for the Wine process, 0 rows in the GPU counter and
  shader profiler tables.
- `perf_baseline_record`: records the same program `count` times and saves the runs as a reference in one call.
- xctrace 27.1 writes `metal-resource-allocations` and `time-profile` whole and then dies with SIGTRAP (exit 133):
  an export cut at a row boundary is read to its last row instead of failing.

## 0.6.0 — 2026-10-18

- `perf_baseline` and `perf_check`: a regression reference. `perf_baseline` saves copies of several equal recordings
  (ideally 3 or more) as a named reference in `baselines.json` beside the runs, so it outlives `KEEP_RUNS`, and
  returns the range each number spans across them. `perf_check` judges a recording against that range: `regressed`
  when FPS falls under it by more than `margin_pct` (default 3), GPU ms per frame rises over it, or encoders or
  command buffers per frame exceed it; `improved` when a number leaves the range the other way; `same` otherwise.
  The range, not one run, is the reference because 5 equal runs of drawstress d3d12 on an M1 Pro differed by 4.4 %
  in FPS and 6.1 % in GPU ms per frame. Frame pacing, short encoders and GPU idle time are reported but do not
  decide: they varied 13 % and 7 points between equal runs.
- `perf_compare` says what changed in the GPU work and where: encoders and command buffers per frame, the share of
  encoders under `short_us`, the GPU's idle share and idle ms per frame, and `labels`, each encoder label's count and
  GPU ms per frame in both runs, largest change in ms per frame first. Labels compare per frame because two
  recordings of different lengths do not compare by total time; a label missing from a run that holds the full 20
  labels is `outside_top_20`, not `gone`. A run summarized before 0.4.0 is named in `encoders.missing_in`, and the
  headline numbers still compare. Shares (short encoders, GPU idle) give their change in points, without a %.
- The `compare-layer` prompt reports `perf_compare`'s table and labels instead of rebuilding them from two
  `perf_diagnose` calls.
- Each recording names its translation layer in `layer`: the Wine version, the overrides in force (environment and
  the prefix's registry), the size and SHA-256 of `d3d12`, `d3d12core`, `d3d11`, `d3d10core` and `dxgi` in Wine and
  in the prefix, a 12-character `fingerprint` of all of it, and the program's variables (`MULLION_DIAG=profile`) with
  paths cut to file names. Native runs say they have no layer. `perf_runs` shows the fingerprint and Wine;
  `perf_compare` says whether both runs share a layer, which DLLs differ, and that different layers compare layers,
  not one change. Which copy of a DLL Wine loads is not recorded: Instruments does not keep Wine's own log.
- `perf_record.sh` keeps the caller's `WINEDLLOVERRIDES` (a Mullion built for `system32` needs `d3d12,...=n`) and
  adds `mscoree=;mshtml=` after it; before, it replaced them.
- A prefix copy of a Direct3D DLL identical to Wine's own (Wine's first boot makes one) leaves the layer
  fingerprint unchanged: the fingerprint and `differs` look at the copy Wine loads, the prefix's when it exists.
  Measured on an M1 Pro: the first drawstress run on a new prefix got a different fingerprint from the next
  three, with identical DLLs.
- Downloads are hashed in 1 MiB blocks.

## 0.5.0 — 2026-10-17

- `workload_list` and `workload_fetch`: download a test program once from this project's releases, check the
  SHA-256 this package pins and keep it in `~/Library/Caches/metal-gpu-trace`. Claude Code asks before every
  download (`anthropic/requiresUserInteraction`).
- `perf_record` records a fetched test program with `workload`, `api` and `dim`.
- First test program: bgfx 17-drawstress for macOS arm64 and Windows x64, built from source by
  `.github/workflows/workloads.yml` (release `workloads-1`). Recorded on an M1 Pro, it gives the same encoders per
  frame as a local build (2 in native Metal, 7 in D3D12 under Mullion) and FPS within 4 %.
- `compare-layer` prompt: records a test program in native Metal and under a translation layer, then diagnoses and
  compares both runs.

## 0.4.0 — 2026-10-17

- `perf_diagnose`: says whether a recording splits its GPU work into too many short encoders, as translation layers
  do, with encoders and command buffers per frame, the labels with the most GPU time and the GPU's idle time.
  Defaults (4 encoders per frame, 25 µs, 25 % short) come from bgfx 17-drawstress on an M1 Pro: 7 encoders per frame
  and 50 % under 25 µs under Mullion, 2 and 2 % in native Metal.
- Summaries gain `encoders` and `gpu_idle`, from `metal-gpu-intervals` and `metal-application-encoders-list`.
  Summaries written by older versions have neither: record again to diagnose them.
- Every tool parameter has a description; `metal-gpu-trace --version`.
- Registry files: `server.json` (MCP Registry), `glama.json`; `CHANGELOG.md`.
- `trace_tables` and `trace_query` take a run name; `perf_runs` says whether each run kept its `.trace`
  (`trace_kept`).
- A trace without `metal-gpu-intervals` fails with a hint; summaries list other missing tables in `missing_tables`.
- `capture_summary` returns `calls_total`.
- Tools carry `title`, `readOnlyHint`, `destructiveHint`, `idempotentHint` and `openWorldHint`; `initialize`
  returns usage `instructions`.
- A recording's deadline grows with its length (10 s per recorded second plus 120 s), and one that overruns leaves
  no files behind.
- `perf-runs/` is created only when a recording needs it. Tests run under pytest; CI on macOS with Python 3.9 and
  3.13.

## 0.2.0

- First release on GitHub: `perf_record`, `perf_attach`, `perf_runs`, `perf_compare`, `trace_tables`,
  `trace_query`, `capture_summary`, `capture_records`, `gpu_family`, and the GPU family resources.
