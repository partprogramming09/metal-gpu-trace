# metal-gpu-trace

[![test](https://github.com/partprogramming09/metal-gpu-trace/actions/workflows/test.yml/badge.svg)](https://github.com/partprogramming09/metal-gpu-trace/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/metal-gpu-trace)](https://pypi.org/project/metal-gpu-trace/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/adr/0011-python-3-11-floor.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/partprogramming09/metal-gpu-trace/blob/main/LICENSE)
[![Glama](https://glama.ai/mcp/servers/partprogramming09/metal-gpu-trace/badges/score.svg)](https://glama.ai/mcp/servers/@partprogramming09/metal-gpu-trace)

<!-- mcp-name: io.github.partprogramming09/metal-gpu-trace -->

## In short

metal-gpu-trace measures how hard a program works the graphics chip (the GPU) of a Mac with Apple silicon or of a Windows PC (PresentMon), and whether its pictures come out evenly. It is for people who port or test games and apps on a Mac (Windows games under Wine included), and for the AI coding agents that help them.

Real example: a 20-second recording of the `drawstress` test program ran at 104.5 FPS, and the GPU needed 5.6 ms to draw each picture (see [A first result](#a-first-result)).

Ask your agent to record again after a change, and it says with numbers whether the program got faster, slower or stayed the same. It needs Xcode to record on macOS (on Windows, PresentMon records instead), and it does not fix the program.

## How it works

Your AI agent calls the metal-gpu-trace server. The server starts Instruments (Apple's profiler, installed with Xcode), which records the program for the seconds you asked. It writes a summary (a JSON file with the numbers) and two small tables, one row per frame and one for memory. The agent reads them back and compares them with other recordings or with a saved reference.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/partprogramming09/metal-gpu-trace/main/docs/guides/img/readme-flow-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/partprogramming09/metal-gpu-trace/main/docs/guides/img/readme-flow-light.svg">
  <img alt="Flow: the AI agent calls the MCP server, Instruments records the program, a JSON summary and CSV tables (plain spreadsheet-style text files) are written, and the agent reads them back" src="https://raw.githubusercontent.com/partprogramming09/metal-gpu-trace/main/docs/guides/img/readme-flow-light.svg" width="700">
</picture>

Details for people who change the code: [How it works](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/how-it-works.md).

## What works where

| | macOS (Apple silicon) | Windows |
|---|---|---|
| Recording engine | Instruments' Metal System Trace through `xctrace` (needs Xcode) | [PresentMon](#windows); without it, DWM composition intervals (`gpu.source` is `dwm-composition`: whole desktop, no GPU time) |
| Programs | Native Metal apps, and Windows programs under Wine (DXMT, MoltenVK and other translation layers) | Native Windows programs only, no Wine |
| `.gputrace` captures | Read without Xcode (`capture_summary`, `capture_diff`, `capture_records`) | Not tested: a `.gputrace` is a Metal capture made on a Mac |
| [CI gate](#ci-gate) | `check` and `gate` on a self-hosted macOS runner | `check` and `gate` read saved runs, and their command-line tests run on Windows CI; no example job |

## Start in 4 steps

1. **Install Xcode** from the App Store. Open the Terminal app (press Cmd+Space, type "Terminal", press Enter; it is a window where you type commands) and type `xcrun xctrace version`: it should print a version.
2. **Install uv**, a tool that downloads and runs the server for you. In the Terminal: `brew install uv` (Homebrew is the Mac's usual installer for command-line tools; if `brew` is not found, install it from brew.sh first).
3. **Connect the server to your agent.** An MCP server is a small helper program that gives your AI agent new tools. Run `uvx metal-gpu-trace init` to set up every AI app it finds at once, or, for Claude Code, paste this in the Terminal (`METAL_TRACE_OUT` is the folder where recordings are saved): `claude mcp add --scope user metal-trace -e METAL_TRACE_OUT=$HOME/perf-runs -- uvx metal-gpu-trace`. For other AI apps see [MCP server](#mcp-server).
4. **Ask:** "Record my app for 30 seconds, then tell me its FPS and how long the GPU takes per frame." For a Windows program under Wine (software that runs Windows programs on a Mac), also add `-e METAL_TRACE_WINE=/path/to/wine` to the command of step 3 (see [Install](#install)).

Already installed? [Using it](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/using-it.md) walks through five typical jobs. Not sure what to read? [Where to start](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/README.md#where-to-start) says what to read if you are a user, an AI agent or a contributor.

## Words used here

- **frame**: one picture the program draws. A game at 60 FPS draws 60 of them each second.
- **FPS**: frames per second. Higher is smoother, until the screen's refresh rate caps it (the screen cannot show more pictures per second than it refreshes; this limit is called vsync).
- **GPU ms per frame**: the milliseconds the graphics chip works on one frame. Lower is better, and unlike FPS the screen does not cap it.
- **1 % low**: the FPS of the slowest 1 % of frames. It shows the stutter an average hides, and needs at least 100 frames.
- **hitch**: a frame that takes far longer than its neighbours; you see it as a stutter.
- **frame pacing**: how evenly frames arrive. Even gaps look smooth, uneven gaps look like stutter.
- **encoder**: a block of GPU commands the program sends. Too many tiny ones waste GPU time.
- **command buffer**: the package of work a program hands the GPU; it holds one or more encoders.
- **translation layer**: software that lets a program written for another graphics API (Direct3D, Vulkan) run on Metal, such as DXMT, Mullion or MoltenVK.
- **Wine**: software that runs Windows programs on a Mac.
- **Metal System Trace**: the Instruments recording template that logs what the GPU does; this tool records with it.
- **.trace**: the file Instruments writes. It is large (tens to hundreds of MB), so it is deleted after the summary unless you set `KEEP_TRACE=1`. The tables the summary read stay in `<run>.tables.sqlite`, which `trace_query` can filter without the `.trace` (`PERF_TABLES=0` skips it).
- **.gputrace**: a Metal capture of the draw commands of a few frames; this tool reads it without Xcode.
- **baseline**: a saved reference made of several equal recordings. It shows how much a number moves by itself, so a later run can be judged against it.
- **regression**: a change that makes the program worse than its baseline, for example FPS falling under the baseline's range by more than the margin.

## A first result

A trimmed summary of a real 20-second recording of the `drawstress` test program in native Metal (the file holds many more fields):

```json
{
  "process": {"name": "drawstress", "arguments": "--mtl"},
  "duration_s": 20.78,
  "gpu": {
    "frames": 2034,
    "fps_estimate": 104.5,
    "frame_gpu_ms": {"mean": 5.564, "p95": 6.16},
    "frame_interval_ms": {"p95": 10.017, "max": 22.189}
  },
  "encoders": {"per_frame": {"p50": 2}},
  "gpu_idle": {"idle_share": 0.422}
}
```

Read it like this: 2 034 frames in 20.8 s. `fps_estimate` is 104.5: it comes from the median gap between frames, so it can differ from frames divided by seconds (about 98). The GPU needed 5.6 ms per frame on average, and under 6.2 ms for 95 % of them (`p95`). The longest wait between two frames was 22.2 ms. The program sent 2 encoders per frame (the median, `p50`), and the GPU sat idle 42 % of the time. One recording says little by itself: compare two, and repeat a run before calling a difference real.

<details>
<summary>See an AI agent check a new recording in 2 tool calls</summary>

<br>

Real calls and real numbers from two recordings of `drawstress` in native Metal, made one after the other (the runs of the [v0.34.0 proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md)); outputs are trimmed to the keys the reply uses.

**You:** "I recorded my app again. Compare it with the run before: did it regress, or does it stutter more?"

**1. `perf_compare`** with `{"a": "prev", "b": "latest"}`:

```json
{
  "layer": {"same": true, "a": "native", "b": "native"},
  "metrics": {
    "fps":              {"a": 103.5, "b": 103.7, "change_pct": 0.2},
    "fps_1pct_low":     {"a": 95.2,  "b": 91.9,  "change_pct": -3.5},
    "fps_01pct_low":    {"a": 68.8,  "b": 53.5,  "change_pct": -22.2},
    "stutter_rate_pct": {"a": 0.17,  "b": 0.41,  "change": 0.24},
    "gpu_ms_mean":      {"a": 5.816, "b": 5.838, "change_pct": 0.4}
  },
  "encoders": {
    "encoders_per_frame_p50": {"a": 2, "b": 2},
    "gpu_idle_share":         {"a": 0.401, "b": 0.399}
  }
}
```

**2. `perf_diagnose`** with `{"run": "latest"}`:

```json
{
  "too_many_short_encoders": false,
  "encoders_per_frame_p50": 2,
  "short_encoder_share": 0.003,
  "bottleneck": "CPU_SUBMISSION_BOUND",
  "why": ["GPU idle share 40%; GPU 5.8 ms against 9.7 ms between frames.",
          "The GPU took a median 0.51 ms to start a frame after it was submitted."]
}
```

**Agent:** "The average did not regress: 103.5 → 103.7 FPS, 5.82 → 5.84 ms of GPU per frame (+0.4 %), still 2 encoders per frame. The slowest frames got worse: 1 % low 95.2 → 91.9 FPS, 0.1 % low 68.8 → 53.5, stutter 0.17 → 0.41 % of frames. The GPU sits idle 40 % of the time and `perf_diagnose` says the run is CPU-submission bound, so those frames wait on the CPU, not on GPU work. A handful of frames out of about 1 200 moves the 0.1 % low this much: record again, or save 3 equal runs with `perf_baseline_record` and use `perf_check`, before calling it a regression."

The agent's reply is written for this example; the calls and numbers are the tools' real output. Both recordings ran the same unchanged program, so the change in the slowest frames is run-to-run noise. That is why the reply asks for a repeat instead of reporting a regression.

</details>

## What's new

Version 0.34.1 fixes this README on PyPI (its links and the diagram); what follows came in 0.34.0. Older versions: [changelog](https://github.com/partprogramming09/metal-gpu-trace/blob/main/CHANGELOG.md).

- ⚠️ **Python 3.11 or newer.** Python 3.9 and 3.10 no longer get security fixes; `doctor` says so on an older Python and tells you to run `uvx metal-gpu-trace`, which brings its own. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#python-311-is-the-floor)
- ⚡ **Reads do not wait for a recording.** Listing, comparing and diagnosing runs answer at once while a recording is still under way. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#reads-answer-while-a-recording-runs)
- 🩺 **`perf_doctor`.** Your agent can check what a recording needs on this machine before it records, the same checks as `metal-gpu-trace doctor`. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#perf_doctor-answers-what-doctor-prints)
- ✨ **`latest` and `prev`.** Say "compare the last two runs" without names; `perf_runs` filters by prefix, layer, tier, frames and clean runs. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#latest-prev-and-perf_runs-filters)
- ✨ **Links to each run.** `perf_record` and `perf_runs` link the saved summary, and the newest run, the project and the test programs can be read as resources. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#links-to-a-runs-summary)
- ✨ **Tools say what they return.** The compare, diagnose, check and gate tools declare their output, checked through the official MCP SDK. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#tools-say-what-they-return)
- ✨ **Three new prompts.** Triage a regression, audit a bgfx program, and set up a CI gate. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#three-new-prompts)
- 🔍 **What it saw.** A summary says which translation layer and which kind of workload (render, compute, headless) it recorded, and how sure it is. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#a-summary-says-what-layer-and-workload-it-saw)
- 🔍 **Where start-up ends.** `perf_compare` and `perf_diagnose` suggest how many seconds to skip, and `perf_diagnose` shows the numbers behind its verdict. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#perf_diagnose-explains-its-verdict)
- 🔍 **Reading bgfx better.** Encoder switches per frame, the share of unlabeled GPU time, full debug-group paths and per-phase telemetry. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#reading-bgfx-better)
- 🔍 **`perf_matrix`.** Compare 3 to 8 runs against one of them in one table. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.34.0.md#perf_matrix-compares-three-or-more-runs)

## For developers

Measures how a Wine or macOS program uses the GPU on an Apple silicon Mac, and how a native Windows program does with PresentMon, from the command line or through an AI coding agent: GPU time per frame, frame pacing, FPS and memory; whether a translation layer splits the work into too many short encoders; `.gputrace` captures read without Xcode; and Apple's published facts per GPU family. Python 3.11+ standard library; on macOS `zsh` and Xcode (for `xctrace`); on Windows [PresentMon](#windows). MIT license ([LICENSE](https://github.com/partprogramming09/metal-gpu-trace/blob/main/LICENSE)).

Architecture, decisions and guides: [`docs/README.md`](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/README.md). Sending a change: [`CONTRIBUTING.md`](https://github.com/partprogramming09/metal-gpu-trace/blob/main/CONTRIBUTING.md).

| File | What it does |
| --- | --- |
| `src/metal_gpu_trace/perf_record.sh` | Records a program for N seconds and writes `<label>_<date>.json` plus per-frame and memory CSVs. Deletes the `.trace` unless `KEEP_TRACE=1`. |
| `src/metal_gpu_trace/perf_report.py` | Summarizes an existing `.trace` the same way. |
| `src/metal_gpu_trace/gputrace_read.py` | Reads a Metal `.gputrace` without Xcode. Call names marked `probable` are not confirmed. |
| `src/metal_gpu_trace/data/apple-gpu-families.json` | Apple7 to Apple10: chips, what each family adds, limits that differ, with Apple's sources. |
| `src/metal_gpu_trace/metal_trace_mcp.py` | The MCP server over all of the above. |
| `tests/` | Self-check without Instruments: `python3 -I tests/run.py` prints `ok`; `pytest tests` runs the same tests. |

## Recording

```sh
PERF_OUT=~/perf-runs zsh src/metal_gpu_trace/perf_record.sh game-d3d12 30 /path/to/wine ~/.wine /path/to/game game.exe
PERF_OUT=~/perf-runs zsh src/metal_gpu_trace/perf_record.sh app-metal 30 native - /path/to/app ./app
```

Arguments: label, seconds, a Wine directory holding `bin/wine` (or `native`), the Wine prefix (the folder holding that Wine's fake Windows drive, `~/.wine` by default), the working directory, the program and its arguments. Without `PERF_OUT`, runs go to `./perf-runs`. Reading the trace takes about a minute on an M1 Pro (87 s for a 10 s recording). Through the MCP server the call times out after 15 s per recorded second plus 180 (55 with GPU counters), and an overrun recording leaves no files behind. One recording runs at a time; keep other GPU work off the Mac while it records. Under Wine, record for 30 s: Wine's start-up takes part of the recording. Under 100 frames is too short to compare.

## Disk use

Each recording keeps a JSON summary and three CSVs, about 2 MB for 10 s (most of it the Metal memory samples). The `.trace` is deleted unless `KEEP_TRACE=1`. `PERF_MEMORY=0` skips the Metal memory table, the slowest to read (41 % faster to summarize a 626 MB trace); the summary then has no `metal_memory_mib`. The MCP tools `perf_record` and `perf_baseline_record` offer the same as `memory=false`. What each setting deletes: [Retention](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/data-and-lifecycle/retention.md).

## MCP server

### Install

The server runs with [`uvx`](https://docs.astral.sh/uv/) from [PyPI](https://pypi.org/project/metal-gpu-trace/), with nothing to clone (`brew install uv` installs it). Recording also needs Xcode: `xcrun --find xctrace` must find `xctrace`, which the Command Line Tools alone do not include (install Xcode from the App Store and point `xcode-select` at it).

```sh
uvx metal-gpu-trace
```

This is the command each client below runs. Desktop apps do not see Homebrew's `PATH`: give them the full path that `which uvx` prints (`/opt/homebrew/bin/uvx` on Apple silicon). Unpinned, `uvx` keeps the version it first downloaded, and a `--refresh` (or a cache clean) moves you to the latest without warning.

Pin the version you have tested: `uvx metal-gpu-trace@X.Y.Z` (for example `uvx metal-gpu-trace@0.34.1`), in the command each client runs and in a CI job. The project is still 0.x and ships often: an incompatible change is listed under `### Removed (incompatible)` in the [changelog](https://github.com/partprogramming09/metal-gpu-trace/blob/main/CHANGELOG.md), and a recording's summary keeps its old keys, so older `.json` files stay readable. What counts as the public surface, and when 1.0 comes, is a proposal: [ADR-0010](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/adr/0010-stability-policy-and-the-road-to-1-0.md).

Environment variables and project files: [Configuration](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/server-and-transport/configuration.md).

### One command: `init`

`uvx metal-gpu-trace init` finds the AI apps installed on this Mac or PC (Claude Code, Claude Desktop, Cursor, Codex
CLI) and adds the server to each, with the absolute path of `uvx` and `METAL_TRACE_OUT` set to `~/perf-runs`, resolved.

```sh
uvx metal-gpu-trace init --dry-run                       # show what it would write, write nothing
uvx metal-gpu-trace init --client cursor --wine /path/to/wine
```

Options: `--client claude-code|claude-desktop|cursor|codex|vscode`, `--wine DIR` (a Wine directory holding
`bin/wine`; `METAL_TRACE_WINE` is used when set), `--out DIR`, `--dry-run`, `--project`. An existing JSON config is
merged (your other servers stay) and copied to `<file>.bak` first; a file that is not valid JSON is refused untouched.
For Codex the block is appended to `config.toml` when missing, and only shown when `[mcp_servers.metal-trace]` is
already there. Claude Code is registered with `claude mcp add`, not by editing its file. VS Code needs `--project`
(it writes `.vscode/mcp.json`); `--project` files hold absolute paths of your machine, so keep them out of git. init is
supported on macOS and Windows; on other systems it says "not supported yet". Restart the app afterwards.

### Claude Code

```sh
claude mcp add --scope user metal-trace -e METAL_TRACE_OUT=$HOME/perf-runs -e METAL_TRACE_WINE=/path/to/wine \
  -- uvx metal-gpu-trace
claude mcp list
```

`claude mcp list` shows `metal-trace` as connected. `--scope user` makes it available in every project; leave it out to add it to the current project only.

### Windows

On Windows the server records native programs (`src/metal_gpu_trace/perf_record_windows.py`): no Wine, no Metal, and `METAL_TRACE_WINE` is not needed. Frames come from Intel's [PresentMon](https://github.com/GameTechDev/PresentMon) (MIT), installed with `presentmon_install`, found on `PATH`, or pointed to with `PRESENTMON_EXE`. Without it the summary falls back to DWM composition intervals (`gpu.source` is `dwm-composition`), which cover the whole desktop and carry no GPU time. With neither source a recording fails; it never invents frames. Details: [Windows engine](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/windows-engine.md).

```powershell
winget install --id=astral-sh.uv -e
uvx metal-gpu-trace init
claude mcp list
```

`init` writes the server into Claude Desktop (`%APPDATA%\Claude\claude_desktop_config.json`), Cursor
(`%USERPROFILE%\.cursor\mcp.json`) and Codex (`%USERPROFILE%\.codex\config.toml`), and finds `uvx.exe` on `PATH` or in
`%USERPROFILE%\.local\bin`; without uv it names the `winget` command. In JSON clients use `"command": "uvx"` (or the
full path `where uvx` prints) and Windows paths with doubled backslashes. Run the Windows tests with
`python -m pytest tests/test_perf_record_windows.py`.

### Claude Desktop, Cursor and other JSON clients

These apps do not expand `~` or `$HOME`: write absolute paths.

```json
{
  "mcpServers": {
    "metal-trace": {
      "command": "/opt/homebrew/bin/uvx",
      "args": ["metal-gpu-trace"],
      "env": {
        "METAL_TRACE_OUT": "/absolute/path/to/perf-runs",
        "METAL_TRACE_WINE": "/absolute/path/to/wine"
      }
    }
  }
}
```

| Client | File |
| --- | --- |
| Claude Desktop | `~/Library/Application Support/Claude/claude_desktop_config.json` (Settings, Developer, Edit Config); restart the app |
| Cursor | `~/.cursor/mcp.json` |
| VS Code | `.vscode/mcp.json` in the project; the top key is `servers`, and the server adds `"type": "stdio"` |
| Codex CLI | `~/.codex/config.toml`: a `[mcp_servers.metal-trace]` table with the same `command`, `args` and `env` |

### Tools

30 tools in four groups. Your agent picks them; you rarely call one yourself. Every tool also takes an optional `fields`, a list of dotted paths such as `common.frame_pacing.fps_1pct_low`: the result keeps only those (on a page, in each row), so the agent reads a few numbers instead of a whole summary. A path that matches nothing is listed in `_meta.fields_missing`. Each tool's arguments are in [Server and transport](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/server-and-transport/registry.md).

| Group | Tools (what each is for) |
| --- | --- |
| Record | `perf_record` (one run and its summary), `perf_attach` (a program already running), `perf_baseline_record` (several runs saved as a reference), `perf_ab` (two environments, which is better), `perf_sweep` (one run per value of a setting), `perf_cold_warm` (first start-up against the second, shader-compile hitches) |
| Judge and compare | `perf_compare` (two recordings, what got faster or slower), `perf_matrix` (three or more recordings against one, as ratios), `perf_check` (same, better or regressed against a reference), `perf_gate` (pass or fail against your limits), `perf_baseline` (saves equal runs and shows their spread), `perf_history` (one number across many runs), `perf_diagnose` (too many tiny GPU pieces, as translation layers cause), `perf_memory_breakdown` (Metal allocations by type) |
| Dig deeper | `perf_export_trace` (frames for Perfetto or Chrome), `trace_tables`, `trace_count`, `trace_query` (tables of a kept `.trace`), `capture_summary`, `capture_diff`, `capture_records` (`.gputrace` captures), `screenshots_check` (black, flat, frozen or flickering PNG screenshots), `wine_log_census` (what a Wine debug log says is missing or wrong) |
| Setup and test programs | `perf_doctor` (what a recording needs here and what is missing, as `doctor` says), `project_info` (active project), `perf_runs` (recordings, newest first), `gpu_family` (Apple's facts per chip), `workload_list`, `workload_fetch` (test programs, checked by SHA-256; Claude Code asks first), `presentmon_install` (Windows only) |

The test programs, their arguments (`workload`, `api`, `dim`, `size`, `example`) and the Mac levers are in [Test programs](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/test-programs.md). Reading numbers across runs: [Reading and comparing](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/summarizing/reading-and-comparing.md).

## HTTP

`METAL_TRACE_TOKEN=<secret of 16+ characters> metal-gpu-trace --http [--port N]` serves the same tools at `POST http://127.0.0.1:8765/mcp`, for a client on the same Mac that cannot start a stdio server. It listens on 127.0.0.1 only, needs `Authorization: Bearer <token>` on every request, and does not start without the token. It speaks both MCP eras: [HTTP](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/server-and-transport/http.md), and why two: [ADR-0002](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/adr/0002-dual-era-mcp.md).

## CI gate

`metal-gpu-trace check RUN BASELINE [--margin-pct N]` runs `perf_check` without a client and prints one JSON line. Exit code 0: same or improved; 1: regressed; 2: could not be judged (no such run or reference, or under 100 frames). Recording needs Instruments, so the job runs on a self-hosted macOS runner:

```yaml
jobs:
  perf:
    runs-on: [self-hosted, macOS, ARM64]
    steps:
      - run: PERF_OUT=~/perf-runs zsh path/to/metal-gpu-trace/src/metal_gpu_trace/perf_record.sh pr 30 native - . ./app
      - run: METAL_TRACE_OUT=~/perf-runs metal-gpu-trace check "$(ls -t ~/perf-runs/pr_*.json | head -1 | xargs basename -s .json)" main-ref
```

Fixed limits instead of a reference saved on the runner: `metal-gpu-trace gate RUN [--budgets FILE]` reads `metal-gpu-trace.budgets.json` from the project (`{"version": 1, "budgets": {"fps": {"min": 55}, "gpu_ms_p95": {"max": 12.5}}}`) and prints one JSON line with a result per budget, in the file's order. Exit code 0: every number within its limits; 1: one is over its `max` or under its `min`; 2: it could not judge (no budgets file or a malformed one, no such run, under 100 frames, a program that stopped presenting, or a budgeted metric the recording cannot measure). The metrics a file may name are `fps`, `fps_1pct_low`, `gpu_ms_mean`, `gpu_ms_p95`, `frame_interval_ms_p95`, `stutter_rate_pct`, `hitches` and `metal_mib_peak`.

`metal-gpu-trace import-bench FILE.json...` reads the result file a `bench.ps1` run leaves for a Windows run and saves it in the runs folder as a recording, so `perf_runs`, `perf_compare` and `perf_history` list it. Only the frame-time jitter is the same measurement in both tools; FPS, the 1 % low and the hitches use other formulas under the same names, so they stay empty and the imported values keep their own names under `vegaflow_bench`. Because of that, `gate` says a metric cannot be measured on an imported run instead of judging it. Importing the same file again prints `same`.

## If you want to understand...

- ...how the code is layered and one request end to end: [How it works](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/how-it-works.md).
- ...how to run or test it from a clone, without PyPI: [Run from a clone](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/run-from-a-clone.md).
- ...what a recording leaves on disk and what deletes what: [Data and its lifecycle](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/data-and-lifecycle/index.md).
- ...why a recording is refused, or why it failed: [Preflight](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/preflight.md), [Failures](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/failures.md).
- ...how FPS, 1 % low, stutter and hitches are computed: [How the numbers are computed](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/summarizing/how-numbers-are-computed.md).
- ...why two runs say same, better or worse: [Noise and verdicts](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/summarizing/noise-and-verdicts.md).
- ...how a `.trace` or a `.gputrace` is read: [Reading traces](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/reading-traces/index.md).
- ...HTTP, the two MCP eras and the tool registry: [Server and transport](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/server-and-transport/index.md).
- ...the Windows recording path: [Windows engine](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/windows-engine.md).
- ...why each decision was made: [`docs/README.md`](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/README.md) (the ADR index).
- ...the proof behind each release: [docs/evidence/](https://github.com/partprogramming09/metal-gpu-trace/tree/main/docs/evidence/).

## Credits

- The record layout of a `.gputrace` command stream follows [tmc/gputrace](https://github.com/tmc/gputrace) (MIT); no code is copied. The call ids were matched against Xcode's command list on macOS 27.0.1.
- GPU family facts: Apple's documents, restated, not quoted.
