# metal-gpu-trace

[![test](https://github.com/partprogramming09/metal-gpu-trace/actions/workflows/test.yml/badge.svg)](https://github.com/partprogramming09/metal-gpu-trace/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/metal-gpu-trace)](https://pypi.org/project/metal-gpu-trace/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/adr/0011-python-3-11-floor.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/partprogramming09/metal-gpu-trace/blob/main/LICENSE)
[![Glama](https://glama.ai/mcp/servers/partprogramming09/metal-gpu-trace/badges/score.svg)](https://glama.ai/mcp/servers/@partprogramming09/metal-gpu-trace)

<!-- mcp-name: io.github.partprogramming09/metal-gpu-trace -->

## In short

metal-gpu-trace measures how hard a game or app works the graphics chip (the GPU) and how smoothly it runs, on a Mac with Apple silicon or on a Windows PC (with PresentMon). You ask your AI agent in plain words; it records the program and answers with numbers.

It is for people who port, test or build games and apps, Windows games under Wine on a Mac included.

Real example: a 20-second recording of the `drawstress` test program ran at 104.5 FPS, and the GPU needed 5.6 ms to draw each picture (see [A first result](#a-first-result)).

Ask your agent to record again after a change, and it says whether the program got faster, slower or stayed the same. A Mac needs Xcode (not for FPS alone, on macOS 27); Windows, PresentMon. It measures the problem; it does not fix it.

## What you can ask

| You notice | Say to your agent | It answers |
|---|---|---|
| It feels slow | "Record my game for 30 seconds. What holds it back?" | FPS, GPU time per picture, and whether the limit is the GPU, the CPU or the screen |
| You only want the FPS | "Give me a quick reading of its FPS" | FPS and GPU time per picture, without Xcode and with almost no disk (macOS 27) |
| It stutters | "Show me the worst stutters" | The worst ones one by one, and what was happening around each |
| It froze for a moment | "Did it stop drawing?" | When, for how long, whether its CPU was idle or busy, and whether it drew again (macOS) |
| It crashed | "Record it while I make it crash. Where did it fail?" | The kind of crash and, when macOS wrote a report, the second and the library it failed in (macOS) |
| Black, magenta or flickering picture | "Watch my game's window for a minute" | What it saw, at which second, with the picture saved (macOS) |
| You changed something | "Record it with and without the change, three times each" | Better, worse, same, or not enough data to say |
| A Windows game runs, and you wonder through what | "Which graphics layers does it go through?" | The road from its API down to Metal, such as `d3d11 > dxmt > metal` (macOS) |
| Memory keeps growing | "Record 90 seconds. Does its memory grow?" | Whether graphics memory kept growing, and whether the program slowed down (macOS) |

It does not detect deformed, missing or misplaced objects: it saves pictures so that you can look. The steps for each job: [Using it](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/using-it.md).

## How it works

1. Your AI agent asks the metal-gpu-trace server for a recording.
2. The server runs the program for the seconds you asked and measures it with one of three tools:
   - **Instruments**, Apple's profiler, installed with Xcode: everything, down to each stutter.
   - **macOS 27 itself**, with `tier=quick`: only FPS and GPU time, but no Xcode and nothing heavy running beside the program.
   - **PresentMon**, on Windows.
3. The server writes a summary (a JSON file with the numbers) and tables beside it.
4. The agent reads the summary, compares it with other recordings or a saved reference, and tells you what it means.

The recordings stay in a folder on your computer.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/partprogramming09/metal-gpu-trace/main/docs/guides/img/readme-flow-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/partprogramming09/metal-gpu-trace/main/docs/guides/img/readme-flow-light.svg">
  <img alt="Flow: the AI agent calls the MCP server, which records the program with Instruments, with the numbers macOS 27 keeps by itself, or with PresentMon on Windows; a JSON summary and CSV tables (plain spreadsheet-style text files) are written, and the agent reads them back" src="https://raw.githubusercontent.com/partprogramming09/metal-gpu-trace/main/docs/guides/img/readme-flow-light.svg" width="700">
</picture>

Details for people who change the code: [How it works](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/how-it-works.md).

## What works where

| | macOS (Apple silicon) | Windows |
|---|---|---|
| Programs | Native apps, and Windows programs under Wine | Native Windows programs |
| Needs | Xcode; macOS 27 alone for [FPS and GPU time](#recording) | [PresentMon](#windows); without it, only the timing of the whole desktop, with no GPU time |
| Speed, stutter, before and after | Yes | Yes |
| Graphics layers down to Metal | Yes | No |
| Pauses and crash reports | Yes | No |
| Black, magenta or flickering window, live | Yes | No |
| `.gputrace` captures (the draw commands of a few frames) | Yes, read without Xcode; taking one, and naming the draw at fault, needs macOS 27 | Not tested |
| [Automatic check on a build server](#ci-gate) | Yes, on your own Mac runner | Reads saved recordings; no example job |

## Start in 4 steps

On a Mac (for Windows see [Windows](#windows)):

1. **Install Xcode** from the App Store and open it once. (On macOS 27 you can skip it if FPS and GPU time are all you want: ask for a "quick" recording.)
2. **Install uv**, the tool that downloads and runs the server. Open the Terminal app (press Cmd+Space, type "Terminal", press Enter) and type `brew install uv`. If `brew` is not found, install Homebrew from brew.sh first.
3. **Connect the server to your AI apps**, then restart them. This finds the ones you have and adds the server to each:

   ```sh
   uvx metal-gpu-trace init
   ```

   For a Windows program under Wine, add `--wine /path/to/wine`. To set up one app by hand, see [MCP server](#mcp-server).
4. **Ask your agent:** "Record my app for 30 seconds, then tell me its FPS and how long the GPU takes per frame." Keep the program's window visible while it records, and have about 26 GB of free disk for those 30 seconds; the space comes back when it ends. A quick recording needs 1 GB.

**Is everything ready?** This checks your computer and names what is missing:

```sh
uvx metal-gpu-trace doctor
```

```text
ok       python
ok       xctrace
ok       disk (temporary folder)
ok       disk (runs folder)
ok       screen
ok       gpu
ok       lock
ok       version 0.43.16
ok: a recording can start
```

Without Xcode it reports `xctrace` as missing; a quick recording works all the same.

If a recording is refused, the message says why and what to do: [When a recording fails](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/using-it.md#4-when-a-recording-fails).

## Words used here

- **frame**: one picture the program draws. A game at 60 FPS draws 60 of them each second.
- **FPS**: frames per second. Higher is smoother, until the screen's refresh rate caps it (the screen cannot show more pictures per second than it refreshes; this limit is called vsync).
- **GPU ms per frame**: the milliseconds the graphics chip works on one frame. Lower is better, and unlike FPS the screen does not cap it.
- **1 % low**: the FPS of the slowest 1 % of frames. It shows the stutter an average hides, and needs at least 100 frames.
- **hitch**: a frame that takes far longer than its neighbours; you see it as a stutter.
- **frame pacing**: how evenly frames arrive. Even gaps look smooth, uneven gaps look like stutter.
- **encoder**: a block of GPU commands the program sends. Too many tiny ones waste GPU time.
- **command buffer**: the package of work a program hands the GPU; it holds one or more encoders.
- **translation layer**: software that lets a program written for another graphics API (Direct3D, Vulkan) run on Metal, such as DXMT, Mullion, D3DMetal, DXVK or MoltenVK. There can be several, one on top of another; the summary lists them in `graphics_api.chain`.
- **Wine**: software that runs Windows programs on a Mac.
- **Metal System Trace**: the Instruments recording template that logs what the GPU does; every tier but `quick` records with it.
- **tier**: how much a recording measures, and what it costs: `quick`, `light`, `standard` (the default) or `deep` ([the four of them](#recording)).
- **.trace**: the file Instruments writes. It is large (tens to hundreds of MB), so it is deleted after the summary unless you set `KEEP_TRACE=1`. The tables the summary read stay in `<run>.tables.sqlite`, which `trace_query` can filter without the `.trace` (`PERF_TABLES=0` skips it).
- **.gputrace**: a Metal capture of the draw commands of a few frames; this tool takes it on macOS 27 and reads it without Xcode. It can take gigabytes.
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

What each number tells you:

| In the summary | Here | What it means |
|---|---|---|
| `fps_estimate` | 104.5 | Pictures per second. It comes from the median gap between frames, so it can differ from frames divided by seconds (about 98). |
| `frame_gpu_ms` | 5.6 ms, `p95` 6.2 | GPU work per picture on average; 95 % of them needed about 6.2 ms or less. |
| `frame_interval_ms` `max` | 22.2 ms | The longest wait between two pictures. A wait far above the others is a stutter you can see. |
| `encoders` `per_frame` | 2 | Blocks of GPU commands per picture (the median). Many tiny ones waste time. |
| `idle_share` | 0.422 | The GPU had nothing to do 42 % of the time, so it was not the limit. |

One recording says little by itself: compare two, and repeat a run before calling a difference real.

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

**Agent:** "The average did not regress: 103.5 → 103.7 FPS, 5.82 → 5.84 ms of GPU per frame (+0.4 %), still 2 encoders per frame. The slowest frames got worse: 1 % low 95.2 → 91.9 FPS, 0.1 % low 68.8 → 53.5, stutter 0.17 → 0.41 % of frames. The GPU sits idle 40 % of the time and `perf_diagnose` says the run is CPU-submission bound, so those frames wait on the CPU, not on GPU work. A handful of frames out of about 1 200 moves the 0.1 % low this much: record again, or save 3 equal runs with `perf_baseline` and use `perf_check`, before calling it a regression."

The agent's reply is written for this example; the calls and numbers are the tools' real output. Both recordings ran the same unchanged program, so the change in the slowest frames is run-to-run noise. That is why the reply asks for a repeat instead of reporting a regression.

</details>

## What's new

Version 0.43.16:

- 🐛 **A recording that cannot be read is no longer lost.** It is kept, and `metal-gpu-trace reread RUN` reads it later. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.43.16.md#a-recording-that-cannot-be-read-is-kept)
- 🐛 **A program recorded with Instruments has time to save as it closes.** It gets up to 3 s when the recording ends (native programs, macOS). [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.43.16.md#a-program-recorded-with-instruments-has-time-to-save)
- 🐛 **A refusal for a full disk says what to do.** How many seconds would fit, and the ways round it. [Proof](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/evidence/v0.43.16.md#a-full-disk-refusal-says-what-to-do)

Earlier versions, such as 0.43.15, which gave that time to recordings without Instruments: [changelog](https://github.com/partprogramming09/metal-gpu-trace/blob/main/CHANGELOG.md).

## For developers

Measures how a Wine or macOS program uses the GPU on an Apple silicon Mac, and how a native Windows program does with PresentMon, from the command line or through an AI coding agent: GPU time per frame, frame pacing, FPS and memory; whether a translation layer splits the work into too many short encoders; `.gputrace` captures read without Xcode; and Apple's published facts per GPU family. It also names the graphics layers between a program and Metal. Python 3.11+ standard library; on macOS `zsh`, and Xcode for `xctrace` (not for `tier=quick`); on Windows [PresentMon](#windows). MIT license ([LICENSE](https://github.com/partprogramming09/metal-gpu-trace/blob/main/LICENSE)).

Architecture, decisions and guides: [`docs/README.md`](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/README.md). Sending a change: [`CONTRIBUTING.md`](https://github.com/partprogramming09/metal-gpu-trace/blob/main/CONTRIBUTING.md).

| File | What it does |
| --- | --- |
| `src/metal_gpu_trace/perf_record.sh` | Records a program for N seconds and writes `<label>_<date>.json` plus per-frame and memory CSVs. Deletes the `.trace` unless `KEEP_TRACE=1`. |
| `src/metal_gpu_trace/perf_report.py` | Summarizes an existing `.trace` the same way. |
| `src/metal_gpu_trace/quick_report.py` | Summarizes a `tier=quick` recording from the numbers macOS 27 keeps, read with its own `metalperftrace`. |
| `src/metal_gpu_trace/sampler.py` | Runs beside a macOS recording: memory, disk reads, window, GPU counters and memory pressure, once a second. |
| `src/metal_gpu_trace/graphics_stack.py` | Names the graphics layers between the program and Metal, from the files it loaded. |
| `src/metal_gpu_trace/gputrace_read.py` | Reads a Metal `.gputrace` without Xcode. Call names marked `probable` are not confirmed. |
| `src/metal_gpu_trace/data/apple-gpu-families.json` | Apple7 to Apple10: chips, what each family adds, limits that differ, with Apple's sources. |
| `src/metal_gpu_trace/metal_trace_mcp.py` | The MCP server over all of the above. |
| `tests/` | Self-check without Instruments: `python3 -I tests/run.py` prints `ok`; `pytest tests` runs the same tests. |

## Recording

How much to measure is the `tier` of `perf_record`. Compare only recordings of the same tier:

| `tier` | Tells you | Needs |
|---|---|---|
| `quick` | FPS and mean GPU time; no 1 % low, stutter, passes or graphics memory | macOS 27; no Xcode, 1 GB of free disk |
| `light` | All of that and each frame: stutter, 1 % low, passes | Xcode, about 0.8 GB of free disk per second |
| `standard` (default) | Also the graphics memory | The same, and more time to read back |
| `deep` | Also the GPU's hardware counters, and keeps the `.trace` | The same, and about 40 s of reading per recorded second |

`quick` also attaches to a program that is already running, and leaves it running. How close its numbers are, and what was not measured: [A quick recording](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/quick.md). By hand, from a clone:

```sh
PERF_OUT=~/perf-runs zsh src/metal_gpu_trace/perf_record.sh game-d3d12 30 /path/to/wine ~/.wine /path/to/game game.exe
PERF_OUT=~/perf-runs zsh src/metal_gpu_trace/perf_record.sh app-metal 30 native - /path/to/app ./app
PERF_QUICK=1 PERF_OUT=~/perf-runs zsh src/metal_gpu_trace/perf_record.sh app-fps 30 native - /path/to/app ./app   # tier quick
```

Arguments: label, seconds, a Wine directory holding `bin/wine` (or `native`), the Wine prefix (the folder holding that Wine's fake Windows drive, `~/.wine` by default), the working directory, the program and its arguments. Without `PERF_OUT`, runs go to `./perf-runs`. With Instruments, reading the trace takes about a minute on an M1 Pro (87 s for a 10 s recording). Through the MCP server the call times out after 15 s per recorded second plus 180 (55 with GPU counters), and an overrun recording leaves no files behind. One recording runs at a time; keep other GPU work off the Mac while it records. Under Wine, record for 30 s: Wine's start-up takes part of the recording. Under 100 frames is too short to compare.

## Disk use

With Instruments, each recording keeps a JSON summary, its tables and small once-a-second CSVs: some MB, most of it `<run>.tables.sqlite` (8.5 MB in one measured run) and the Metal memory samples. A `quick` one keeps the summary and the small CSVs: 11 KB for 40 s of a real game. The `.trace` is deleted unless `KEEP_TRACE=1`. When a recording is made but reading it fails, it is kept and the error names the run: `metal-gpu-trace reread RUN` reads it again. The disk limit never removes a recording that is still unread; `perf_runs_delete` does. `PERF_MEMORY=0` skips the Metal memory table, the slowest to read (41 % faster to summarize a 626 MB trace); the summary then has no `metal_memory_mib`. The MCP tools `perf_record` and `perf_baseline` (`action=record`) offer the same as `memory=false`. What each setting deletes: [Retention](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/data-and-lifecycle/retention.md).

## MCP server

### Install

The server runs with [`uvx`](https://docs.astral.sh/uv/) from [PyPI](https://pypi.org/project/metal-gpu-trace/), with nothing to clone (`brew install uv` installs it). Every recording but a `quick` one also needs Xcode: `xcrun --find xctrace` must find `xctrace`, which the Command Line Tools alone do not include (install Xcode from the App Store and point `xcode-select` at it).

```sh
uvx metal-gpu-trace
```

This is the command each client below runs. Desktop apps do not see Homebrew's `PATH`: give them the full path that `which uvx` prints (`/opt/homebrew/bin/uvx` on Apple silicon). Unpinned, `uvx` keeps the version it first downloaded, and a `--refresh` (or a cache clean) moves you to the latest without warning.

Pin the version you have tested: `uvx metal-gpu-trace@X.Y.Z` (for example `uvx metal-gpu-trace@0.43.16`), in the command each client runs and in a CI job. The project is still 0.x and ships often: an incompatible change is listed under `### Removed (incompatible)` in the [changelog](https://github.com/partprogramming09/metal-gpu-trace/blob/main/CHANGELOG.md), and a recording's summary keeps its old keys, so older `.json` files stay readable. What counts as the public surface, and when 1.0 comes, is a proposal: [ADR-0010](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/adr/0010-stability-policy-and-the-road-to-1-0.md).

Environment variables and project files: [Configuration](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/server-and-transport/configuration.md).

### One command: `init`

`uvx metal-gpu-trace init` finds the AI apps installed on this Mac or PC (Claude Code, Claude Desktop, Cursor, Codex
CLI) and adds the server to each, with the absolute path of `uvx` and `METAL_TRACE_OUT` set to `~/perf-runs`, resolved.

```sh
uvx metal-gpu-trace init --dry-run                       # show what it would write, write nothing
uvx metal-gpu-trace init --client cursor --wine /path/to/wine
```

<details>
<summary>All the options of <code>init</code>, and what it does to an existing config</summary>

<br>

Options: `--client claude-code|claude-desktop|cursor|codex|vscode`, `--wine DIR` (a Wine directory holding
`bin/wine`; `METAL_TRACE_WINE` is used when set), `--out DIR`, `--dry-run`, `--project`. An existing JSON config is
merged (your other servers stay) and copied to `<file>.bak` first; a file that is not valid JSON is refused untouched.
For Codex the block is appended to `config.toml` when missing, and only shown when `[mcp_servers.metal-trace]` is
already there. Claude Code is registered with `claude mcp add`, not by editing its file. VS Code needs `--project`
(it writes `.vscode/mcp.json`); `--project` files hold absolute paths of your machine, so keep them out of git. init is
supported on macOS and Windows; on other systems it says "not supported yet". Restart the app afterwards.

</details>

### Claude Code

```sh
claude mcp add --scope user metal-trace -e METAL_TRACE_OUT=$HOME/perf-runs -e METAL_TRACE_WINE=/path/to/wine \
  -- uvx metal-gpu-trace
claude mcp list
```

`claude mcp list` shows `metal-trace` as connected. `--scope user` makes it available in every project; leave it out to add it to the current project only.

The agent skill in [`skills/metal-gpu-trace`](https://github.com/partprogramming09/metal-gpu-trace/tree/main/skills/metal-gpu-trace) tells the agent which tool and action fits each job, which flags to read before trusting a number, and which prompt runs a longer job. The server offers it by itself to clients that take [skills from MCP servers](https://modelcontextprotocol.io/extensions/skills/overview): in Claude Code it is `/metal-trace:metal-gpu-trace`, and [its documentation](https://code.claude.com/docs/en/mcp#use-skills-from-mcp-servers) says which plans and sessions have them. For any other, copy that folder into `~/.claude/skills/` (or a project's `.claude/skills/`); other clients that read `SKILL.md` files take the same folder.

### Windows

On Windows the server records native programs (`src/metal_gpu_trace/perf_record_windows.py`): no Wine, no Metal, and `METAL_TRACE_WINE` is not needed. Frames come from Intel's [PresentMon](https://github.com/GameTechDev/PresentMon) (MIT), installed with `perf_install` (`action=presentmon`), found on `PATH`, or pointed to with `PRESENTMON_EXE`. Without it the summary falls back to DWM composition intervals (`gpu.source` is `dwm-composition`), which cover the whole desktop and carry no GPU time. With neither source a recording fails; it never invents frames. Details: [Windows engine](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/windows-engine.md).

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

<details>
<summary>The config to paste, and where each app keeps its file</summary>

<br>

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

</details>

### Tools

15 tools in four groups (the 20 older names still work for one minor version with a deprecation notice). Your agent picks them; you rarely call one yourself. Every tool also takes an optional `fields`, a list of dotted paths such as `common.frame_pacing.fps_1pct_low`: the result keeps only those (on a page, in each row), so the agent reads a few numbers instead of a whole summary. A path that matches nothing is listed in `_meta.fields_missing`. Each tool's arguments are in [Server and transport](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/server-and-transport/registry.md).

<details>
<summary>The 15 tools and what each is for</summary>

<br>

| Group | Tools (what each is for) |
| --- | --- |
| Record | `perf_record` (`action=launch` default, with `tier=quick` for FPS without Xcode; `attach` to a running program, or `capture` two of its frames as a `.gputrace` on macOS 27), `perf_baseline` (`action=save` default, `record` several equal runs as a reference, or `delete` one), `perf_experiment` (`action=sweep`, `ab`, or `cold_warm`) |
| Judge and compare | `perf_runs` (`action=list` default, or `history` across a prefix), `perf_compare` (`action=pair` default, or `matrix` for 3–8 runs), `perf_check` (`action=baseline` default, or `budgets` against explicit limits), `perf_diagnose` (`action=encoders` default, `memory` for Metal allocations by type, `incidents` for the worst hitches one by one, or `soak` for memory growth and slowdown over a long run), `perf_runs_delete` (removes recordings you no longer need; `dry_run` is true by default, and runs a reference lists are refused) |
| Dig deeper | `perf_export_trace` (frames for Perfetto or Chrome), `trace_query` (`action=query` default, `tables`, or `count` on a kept `.trace`), `capture_read` (`action=summary` default, `diff`, `records`, or `passes` for the pass and draw where a fault appears, on `.gputrace` captures), `screenshots_check` (black, flat, frozen or flickering PNG screenshots; `grid_cells` adds magenta, local flicker and spreading black; `process` watches a running window instead), `wine_log_census` (what a Wine debug log says is missing or wrong) |
| Setup and test programs | `perf_setup` (`action=doctor` default, `project`, `gpu_family`, or `workloads`), `perf_install` (`action=workload` checked by SHA-256, or `presentmon` on Windows; Claude Code asks first) |

</details>

The test programs, their arguments (`workload`, `api`, `dim`, `size`, `example`) and the Mac levers are in [Test programs](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/test-programs.md). Reading numbers across runs: [Reading and comparing](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/summarizing/reading-and-comparing.md).

## HTTP

`METAL_TRACE_TOKEN=<secret of 16+ characters> metal-gpu-trace --http [--port N]` serves the same tools at `POST http://127.0.0.1:8765/mcp`, for a client on the same Mac that cannot start a stdio server. It listens on 127.0.0.1 only, needs `Authorization: Bearer <token>` on every request, and does not start without the token. It speaks both MCP eras: [HTTP](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/server-and-transport/http.md), and why two: [ADR-0002](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/adr/0002-dual-era-mcp.md).

## CI gate

`metal-gpu-trace check RUN BASELINE [--margin-pct N]` runs `perf_check` without a client and prints one JSON line. Exit code 0: same or improved; 1: regressed; 2: could not be judged (no such run or reference, or under 100 frames). Recording needs the GPU of a real Mac, so the job runs on a self-hosted macOS runner:

```yaml
jobs:
  perf:
    runs-on: [self-hosted, macOS, ARM64]
    steps:
      - run: PERF_OUT=~/perf-runs zsh path/to/metal-gpu-trace/src/metal_gpu_trace/perf_record.sh pr 30 native - . ./app
      - run: METAL_TRACE_OUT=~/perf-runs metal-gpu-trace check "$(ls -t ~/perf-runs/pr_*.json | head -1 | xargs basename -s .json)" main-ref
```

Fixed limits instead of a reference saved on the runner: `metal-gpu-trace gate RUN [--budgets FILE]` reads `metal-gpu-trace.budgets.json` from the project (`{"version": 1, "budgets": {"fps": {"min": 55}, "gpu_ms_p95": {"max": 12.5}}}`) and prints one JSON line with a result per budget, in the file's order. Exit code 0: every number within its limits; 1: one is over its `max` or under its `min`; 2: it could not judge (no budgets file or a malformed one, no such run, under 100 frames, a program that stopped presenting, or a budgeted metric the recording cannot measure). The metrics a file may name are `fps`, `fps_1pct_low`, `gpu_ms_mean`, `gpu_ms_p95`, `frame_interval_ms_p95`, `stutter_rate_pct`, `hitches` and `metal_mib_peak`.

<details>
<summary>Importing the results of a <code>bench.ps1</code> run</summary>

<br>

`metal-gpu-trace import-bench FILE.json...` reads the result file a `bench.ps1` run leaves for a Windows run and saves it in the runs folder as a recording, so `perf_runs`, `perf_compare` and `perf_history` list it. Only the frame-time jitter is the same measurement in both tools; FPS, the 1 % low and the hitches use other formulas under the same names, so they stay empty and the imported values keep their own names under `vegaflow_bench`. Because of that, `gate` says a metric cannot be measured on an imported run instead of judging it. Importing the same file again prints `same`.

</details>

## If you want to understand...

- ...how the code is layered and one request end to end: [How it works](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/how-it-works.md).
- ...how to run or test it from a clone, without PyPI: [Run from a clone](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/run-from-a-clone.md).
- ...what a recording leaves on disk and what deletes what: [Data and its lifecycle](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/data-and-lifecycle/index.md).
- ...why a recording is refused, or why it failed: [Preflight](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/preflight.md), [Failures](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/failures.md).
- ...how to read only the FPS, without Xcode, and how exact it is: [A quick recording](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/quick.md).
- ...which graphics layers are told apart, and how: [Which layers a program draws through](https://github.com/partprogramming09/metal-gpu-trace/blob/main/docs/guides/recording/macos-journey.md#which-layers-a-program-draws-through).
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
