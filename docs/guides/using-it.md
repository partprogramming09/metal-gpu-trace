---
title: Using it
description: You installed metal-gpu-trace. What now? Five typical jobs, step by step, with the sentence to say to your AI agent.
---

# Using it: "I installed it, now what?"

**Reader:** people who installed the server and want to measure something, with no need to read code. Reviewed 2026-12-29.

**In short:** you do not run commands yourself. You tell your AI agent what you want, in plain words, and it calls the server. Each job below has the sentence to say and how to read the answer. Words in *italics* are explained in the [glossary](https://github.com/partprogramming09/metal-gpu-trace#words-used-here).

Not installed yet? Follow "Start in 4 steps" in the [README](https://github.com/partprogramming09/metal-gpu-trace#start-in-4-steps).

## Before any job

- Keep the program's window **visible** while it records: a hidden window stops drawing and the numbers are wrong.
- Keep the Mac **unlocked** and keep other heavy work (a game, a render, a video call) off it.
- One recording at a time. The server refuses a second one.
- Free disk: a recording needs about 0.8 GB per second while it runs (26 GB for 30 s). The space comes back when it ends. A quick recording (below) needs 1 GB.

## 1. Measure a game under Wine

Say: **"Record my game for 30 seconds and tell me its FPS, how long the GPU takes per frame and whether it stutters."**

Give your agent the program's path (in Finder, hold Option and right-click the file, then choose "Copy as Pathname") (and the Wine you use, if the server does not know it yet). Then play normally, or let the game sit in a busy scene, until the recording ends. Under Wine use **30 seconds or more**: Wine's own start-up eats part of a short recording.

Read the answer like this:

| You see | It means |
|---|---|
| **FPS** | Pictures per second. Higher is smoother, until the screen's refresh rate caps it. |
| **GPU ms per frame** | How long the graphics chip works on one picture. Lower is better, and the screen does not cap it. |
| **1 % low** | The FPS of the slowest 1 % of frames. A big gap from the average means stutter. |
| **frames** | How many pictures were recorded. Under **100** is too few to compare. |
| a note about "another process" or "noisy" | Something else was using the GPU. Repeat the recording before trusting it. |

One recording says little by itself. Jobs 2 and 3 are how you make it mean something.

### Only the FPS, fast and without Xcode

Say: **"Give me a quick recording of my game: only the FPS."**

On macOS 27 the agent uses `tier=quick`, which reads what macOS keeps of every program that draws with Metal. Nothing heavy runs beside the game, and 40 seconds of a real game took 48 in all. It gives FPS and the mean GPU time, and **not** the 1 % low, the stutters or the memory: for those, ask for a normal recording. Compare a quick recording only with other quick ones; the server refuses to mix them. What it needs and how exact it is: [A quick recording](./recording/quick.md).

### What stands between the game and the Mac

Say: **"Which graphics layers does my game go through?"**

A Windows game speaks Direct3D and a Mac speaks Metal, so one or more *translation layers* stand between them. The answer is a chain such as `d3d11 > dxmt > metal`, read from the files the game really loaded, with how sure it is (`high`, `medium` or `low`). It helps when you change the layer and want to know that the game took the new one. [All the layers it can name](./recording/macos-journey.md#which-layers-a-program-draws-through).

## 2. Compare before and after a change

Say: **"I changed my graphics setting (or my code). Record it with and without the change, three times each, and tell me which is better."**

The agent records each side several times and answers **better**, **worse**, **same** or **unknown** for each number. "Same" is a real answer: it means the difference is smaller than the noise between two equal recordings. "Unknown" means there were too few recordings or frames to say.

Rules that keep the answer honest:

- Use the same program, the same scene and the same length for both sides.
- At least two recordings per side; three is better. Repeat a run before calling a difference real.
- On a laptop, ask for a pause between recordings ("wait 60 seconds between runs") so the Mac cools down.
- Name the files that must not change ("fingerprint the game's .exe and the translation layer's DLLs"): the summary keeps a short hash of each, `perf_experiment` stops before the next recording if one changes in the middle (a rebuild would make A and B differ by more than your setting), and a later comparison says which file changed. Only the file's base name, its hash and its size are kept; the folder never is.
- A comparison also lists the names (never the values) of the environment variables each run used, and warns when the two runs were recorded more than 24 hours apart.

To just see how two recordings differ, with no verdict: **"Compare these two recordings."** That lists what moved and warns when the comparison may mean nothing (for example, one run stopped drawing).

## 3. Save a baseline and catch regressions

A *baseline* is a saved reference made of several equal recordings. It shows how much a number moves by itself.

Say once: **"Record my app five times for 30 seconds and save it as the baseline called main."**

Say after each change: **"Record my app and tell me if it got worse than the baseline main."**

The answer is **same**, **improved** or **regressed**. By default it takes a 3 % margin, so a small wobble does not count as a regression. To set hard limits instead, say: **"Fail the run if it is under 60 FPS."** The agent then answers pass or fail against the limits you gave (a minimum FPS, a maximum number of stutters, a memory ceiling).

To make a build server do the same, the `metal-gpu-trace check` command gives the answer as an exit code: 0 same or improved, 1 regressed, 2 could not be judged. See [CI gate](https://github.com/partprogramming09/metal-gpu-trace#ci-gate) in the README.

### Fixed limits in a file

A baseline answers "as good as before". A budget file answers "good enough", the same on any machine. `metal-gpu-trace gate RUN [--budgets FILE]` reads `metal-gpu-trace.budgets.json` from the folder it runs in (version 1) and judges one recording against its numbers:

```json
{"version": 1,
 "budgets": {"fps": {"min": 55}, "gpu_ms_p95": {"max": 12.5}, "stutter_rate_pct": {"max": 1.0}}}
```

Each budget holds `min`, `max` or both, for `fps`, `fps_1pct_low`, `gpu_ms_mean`, `gpu_ms_p95`, `frame_interval_ms_p95`, `stutter_rate_pct`, `hitches` or `metal_mib_peak`. Exit code 0 means every number is within its limit, 1 means one is over its `max` or under its `min`, and 2 means the recording could not be judged: under 100 frames, a program that stopped drawing, no such recording, or a file that is missing or malformed, all with the fix on stderr. A number the recording does not have is never a silent pass: name it in a budget and the answer is 2 until the recording can measure it.

### Importing bench results

`metal-gpu-trace import-bench FILE.json...` reads the result file a `bench.ps1` run leaves for a Windows run and saves it in the runs folder as a recording, so `perf_runs`, `perf_compare` and `perf_history` list it. Only the frame-time jitter is the same measurement in both tools; FPS, the 1 % low and the hitches use other formulas under the same names, so they stay empty and the imported values keep their own names under `vegaflow_bench`. Because of that, `gate` says a metric cannot be measured on an imported run instead of judging it. Importing the same file again prints `same`.

### Catching a drawing fault as it happens

`metal-gpu-trace watch-window PROGRAM [--seconds N]` watches the window of a program that is already running (macOS). `PROGRAM` is its pid or text of its command line, such as `Game.exe`; `N` is 20 by default and 600 at most. It prints a line on stderr the moment a fault begins and the whole result on stdout at the end. Exit code 0: nothing seen; 1: something seen; 2: it could not watch.

| It names | What it means |
|---|---|
| `black`, `uniform` | the whole window is black, or one flat colour |
| `magenta` | an area has the colour engines use for a missing texture; `cells` says where, `[column, row]` of a 16x16 grid |
| `flicker`, `local_flicker` | one picture, or one area of it, differs from the one before and the one after, which agree |
| `stopped_drawing` | the program gave the GPU new work at every reading for 5 s or more and then none for 5 s: a hang, a long load, or a program that waits for its window. Watch 15 s or more to see it. `window_state` says how the window was: `onscreen`, `covered`, `offscreen` (hidden, minimized or on another Space), `no_window`, `screen_locked` or `not_running` |

**It does not detect deformed, missing or misplaced objects, nor wrong colours**, and `ok` does not speak of them. Every watch keeps up to four pictures (`samples`: the first, two on the way and the last) so that you or the agent look, best beside those of a run known to be good.

`still` lists stretches of 5 s or more without any change in the picture. A menu does that and keeps giving the GPU work, so it is not a finding; `gpu_idle_s` is how long ago, at the end, the program last gave it any (`null`: unknown). A program that was already hung when the watch began shows up only there. When `ended` is `window_gone`, `window_state` says why.

Pictures are saved in `live/` of the runs folder: the samples, 1280 pixels at most on the longest side, and 20 pictures with a fault at most. Delete them when you are done. They show whatever the window showed.

- It takes two pictures a second: a flicker that lasts one frame is seen only if a picture falls on it.
- Loading screens, fades, cuts and blinking interface look the same as faults: look at the saved picture. A program that draws only when something changes, such as an editor, can give a `stopped_drawing` when an animation ends. From an agent, `ignore_rects` leaves an area out.
- The first time, macOS asks to allow Screen Recording for the terminal or the app that runs the server. The window may be covered by others, but not minimized or on another Space.
- It can run beside a recording, but its own work (about 0.2 s of one core per picture) then happens on the same Mac: do not compare that recording with one made without it. Through an agent it waits for the recording to end, because the server runs one such call at a time.

Next, capture it as a `.gputrace` ([`perf_record action=capture`](./recording/frame-capture.md) on macOS 27, or Xcode) and ask for `capture_read action=passes`: it names [the pass and the draw where the fault appears](./reading-traces/capture-tools.md#capture_passes).

## 4. When a recording fails

Most failures are a refusal **before** anything starts, and the message says what to do. Nothing was recorded, so there is nothing to clean up.

| The message says | What to do |
|---|---|
| `xctrace` is missing | Install Xcode from the App Store, open it once, then point the Mac at it: `sudo xcode-select --switch /Applications/Xcode.app` (`sudo` runs a command as administrator and asks for your Mac password). The Command Line Tools alone are not enough. On macOS 27, a quick recording works without it. |
| The screen is locked | Unlock the Mac and keep it unlocked. |
| Not enough free disk | Free the space the message names, or ask for a quick recording, which needs 1 GB. |
| `tier quick needs macOS 27` or `runs without Instruments` | Ask for a `light` recording: a quick one cannot give what you asked for. |
| Another recording is running | Wait. If none is running, the message names a folder that marks a recording in progress; delete that folder only if you are sure none is running. |
| No Wine at `bin/wine`, or not an executable file | Check the path you gave. |

To check this computer before a recording, run `uvx metal-gpu-trace doctor`: it lists each thing a recording needs, says what is missing, and ends by saying whether a recording can start. If a recording started but the answer looks wrong, say: **"Why does this recording look wrong?"** The agent reads the summary and the checks. Deeper detail: [Preflight](./recording/preflight.md) and [Failures](./recording/failures.md).

## 5. Windows with PresentMon

On Windows the server records a native Windows program (no Wine, no Metal). The frames come from *PresentMon*, a free tool from Intel.

1. Install and connect: `winget install --id=astral-sh.uv -e`, then `uvx metal-gpu-trace init`.
2. Say: **"Install PresentMon."** The agent downloads it for you.
3. Say: **"Record my game for 30 seconds and tell me its FPS and 1 % low."**

Without PresentMon the server falls back to a coarser source that covers the whole desktop and has no GPU time; the summary says so, and it never invents frames. Jobs 2 and 3 work the same way on Windows. Some numbers exist only on the Mac (the Metal encoders, for one); a number that cannot be measured the same way on both systems is marked as not comparable, never invented. Detail: [Windows engine](./recording/windows-engine.md).

## Where to go next

- What each number means and how it is computed: [How the numbers are computed](./summarizing/how-numbers-are-computed.md).
- Why two runs say "same" or "worse": [Noise and verdicts](./summarizing/noise-and-verdicts.md).
- What a recording leaves on disk, and how to delete it: [Data and its lifecycle](./data-and-lifecycle/index.md).
- The full list of tools your agent can call: [README, Tools](https://github.com/partprogramming09/metal-gpu-trace#tools).
