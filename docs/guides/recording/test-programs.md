# The test programs

**Reader:** people who add or change a test program, or who debug `workload_fetch` and `presentmon_install` (`workloads.py`, `data/workloads.json`). Reviewed 2026-11-16. Labels: see [Recording](./index.md#how-to-read-the-labels).

**In short:** the project ships four small graphics programs so two people on two Macs can record the same load and
compare numbers. Each is downloaded once, and accepted only if its fingerprint (SHA-256, a number that changes if a
single byte changes) equals the one written in the project. Example, on a Mac: `workload_fetch drawstress`, then
`perf_record label=t1 workload=drawstress api=mtl seconds=10` (illustrative call). PresentMon, Intel's frame logger for
Windows, is installed the same way. `workload_list` shows them, `workload_fetch` downloads one, `perf_record` with
`workload`, `api` (and `dim`, `example`, `size`) runs it.

## What is in the list (E4)

| Name | What it draws | `api` values | Download | License |
|---|---|---|---|---|
| `drawstress` | bgfx's 17-drawstress: a grid of cubes, `dim`³ draw calls per frame (64 000 at `dim` 40): the cost of one draw, native and through a layer | `mtl`, `mtl-x64` (Metal built for x86_64, run under Rosetta like a Wine program), `vk` (Vulkan through MoltenVK), `d3d11`, `d3d11-x86` (the same as a 32-bit program), `d3d12` | 15 155 506 bytes | BSD-2-Clause (bgfx) |
| `pso-churn` | drawstress with `--pso-churn`: beside 1 000 cubes, 16 pipelines never used before every 30 frames: the stutter of a pipeline's first use | the same as `drawstress` | the same archive, downloaded and kept once more | BSD-2-Clause (bgfx) |
| `bgfx-examples` | 30 bgfx examples, each a different load, chosen with `example` | `mtl`, `d3d11`, `d3d12` | 57 350 072 bytes | BSD-2-Clause (bgfx) |
| `godot` | A Godot 4.7.2 scene built from code (400 shapes, 8 lights, shadows, an orbiting camera), no imported assets | `mtl`, `d3d12` | 1 525 bytes, plus two Godot editor builds of 170 622 178 and 86 013 866 bytes | MIT (Godot); the scene is this repository's |

`example_traits` lists, for each of the 30 examples, a class (`cpu_submit`, `compute`, `postprocess`, ...) and the encoders
per frame to expect native and under D3D12 ([E4](./evidence-data.md): 30 examples, 30 traits), so a recording can be
checked against what the program should do (`tool_workload_list`, `workloads.py::tool_workload_list`).
`shots` marks the programs that accept `perf_record`'s `screenshots` parameter, which saves the frames asked for as PNG
into `<run>.shots/`: `drawstress`, and 23 of the 30 `bgfx-examples`. They are built with
`workloads/bgfx-examples-shots.patch`, which gives the animation a fixed clock, so frame N is the same picture in every
run. On an M1 Pro, frames 60 and 300 of five native runs and frame 600 of two were byte-identical. Seven examples are
left out: the picture of `08-update`, `10-font`, `24-nbody`, `26-occlusion`, `37-gpudrivenrendering` and `41-tess`
changed from run to run, and `32-particles` draws no particles until somebody moves its sliders.

`shots_ignore` lists the rectangles to pass as `ignore_rects` to `screenshots_check` when it compares two APIs or two
computers: bgfx's own panels, which name the API and print live timings and memory. They fit the default window of
1280 x 720; on a screen too small for it macOS shrinks the window, and pictures of different sizes cannot be compared.

bgfx's D3D12 renderer saves the frame it already presented, one before the one asked for. `shot_lag` in
`data/workloads.json` says so, and `perf_record` asks for the next frame and names the file as you asked, so frame N is
the same frame under `mtl`, `d3d11` and `d3d12`. This was measured under Wine; native Windows runs the same bgfx code
but was not measured. D3D12 screenshots saved before this correction show frame N-1: record them again before
using them as a reference.

On Windows native runs, `perf_record` with `screenshots` writes the same `<run>.shots/` folder. To compare a Mac run
against a Windows run, copy the Windows `<run>.shots/` folder to the Mac (or share its parent folder), add that folder
to `METAL_TRACE_READ`, and call `screenshots_check` with `path=<mac run>.shots` and `reference=<windows run>.shots`.
Different GPUs never reach an SSIM of 1.0, so pick `min_ssim` after measuring a baseline pair, and make sure both
captures have the same size in physical pixels (watch macOS Retina scaling and Windows DPI scaling).

`grid_cells=true` also splits every screenshot into a 16 x 16 grid and names the cells (`[column, row]`, 8 at most) of
three local problems (`screenshots.py::grid_findings`): `magenta`, 40 % or more of a cell near (255, 0, 255), the usual
missing-texture fill; with `sequence`, `local_flicker`, a frame that changes a quarter or more of a cell's samples
while the frames around it agree on that cell and on 85 % of all cells; and `black_spread`, black cells (90 % of their
samples under 8) that grow for 3 frames in a row, each new one next to an earlier one, by 3 cells or more, as a NaN
spreads across the picture. They are hints to look at, not proof: a blinking cursor is local flicker (leave it out
with `ignore_rects`) and walking into a shadow can spread black. All the bars are choices, not measured on games.

## Measuring the stutter of new pipelines

A game stutters when it draws something for the first time and the system has to build its pipeline (the shaders plus
how their result is blended). `pso-churn` does that on purpose. It draws with vertical sync, and every 30 frames it adds
16 cubes, each with a blend state no earlier frame used, up to 4 000 (D3D11 allows 4 096 per device): 125 s at 60 fps, 62 s at 120. The shaders are
always the same two, so it measures building pipelines, not translating many different shaders.

macOS keeps the pipelines a program built, so **only the first run is cold**. Install it with
`perf_install action=workload name=pso-churn` and record both with
`perf_experiment action=cold_warm name=churn workload=pso-churn api=mtl seconds=30`. For another cold run pass
`env="DRAWSTRESS_CHURN_START=N"`: there are 10 800 states and N goes from 0 to 10 799 (the program refuses anything else
and ends). A run uses `seconds × fps ÷ 30 × 16` of them, from N on and back to 0 after the last: 30 s are about 1 000 on a
60 Hz screen and 2 000 on a 120 Hz one, so N = 0, 2000, 4000, 6000 and 8000 give five cold runs on either. Compare a cold run only with a cold run.

`d3d11-x86` runs the same source built as a 32-bit program. Many older games are 32-bit and take their own path through
Wine and the layer. It needs a Wine with 32-bit support (a `lib/wine/i386-windows` folder).

Measured on an M1 Pro with the programs of `workloads-10`, 20 s per run (`graphics_compiler.busy_ms` is the time the
compiler worked, `shader_compile` the hitches it explains):

| `api` | Run | Compiler busy | `shader_compile` hitches | Frames |
|---|---|---|---|---|
| `mtl` | first | 3 348 ms | 36 | 1 102 |
| `mtl` | second | 32 ms | 2 | 1 162 |
| `d3d11-x86`, Wine with DXMT | first | 2 943 ms | 4 | 1 217 |
| `d3d11-x86`, Wine with DXMT | second | 33 ms | 2 | 1 203 |

Read both columns: in the 32-bit runs the compiler did nearly as much work as in native Metal, but few frames waited
for it. The first run can also be warm without your knowing: one that started at states an earlier test had used was busy
only 32 ms. If the first run of a pair shows no more compiler time than the second, choose another N.

A Wine built for Apple silicon opens the 32-bit program as another process than the one launched, and `perf_record`
[follows it](./macos-journey.md#a-32-bit-program-under-an-arm64-wine). If it still says `the program did no GPU work`
although it draws, start the program yourself and use `perf_record action=attach` with the pid of the process whose command
line begins with `Z:\`; the 32-bit figures above were recorded that way.

On native Windows the program's own log gives the recording one mean per second, so these hitches do not show there.

## How a request becomes a command

`workload_command`, `workloads.py::workload_command`:

| # | Rule | Message or effect | Line |
|---|---|---|---|
| 1 | The `api` must be in the entry | `api is one of mtl, mtl-x64, vk, d3d11, d3d11-x86, d3d12 for drawstress` | `workloads.py::workload_command` |
| 2 | A workload with `examples` needs `example` to be one of them; one without them refuses it | | `workloads.py::workload_command` |
| 3 | `dim` needs the entry to have a `dim_variable` (`DRAWSTRESS_DIM`); `size` needs `size_variables` (`DRAWSTRESS_WIDTH`, `DRAWSTRESS_HEIGHT`) and is `WIDTHxHEIGHT` from 320x240 to 7680x4320 | | `workloads.py::workload_command`, `workloads.py::check_size` |
| 4 | The folder must be downloaded | `<name> is not downloaded yet; call workload_fetch first` | `workloads.py::workload_command` |
| 5 | `vk` also needs `METAL_TRACE_MOLTENVK`, a folder with `libMoltenVK.dylib` and no spaces, which goes into `DYLD_LIBRARY_PATH` | | `workloads.py::moltenvk_dir`, `workloads.py::workload_command` |
| 6 | The result: the program (`<cache>/<name>-<12 hex>/<dir>/<program>`), `wine` when the api needs it and the platform is not Windows, otherwise `native`; the arguments with each `{dir}` replaced by the quoted folder (`dir_in_args`); the program's environment | | `workloads.py::workload_command`, `workloads.py::dir_in_args` |

`workload_layer` (`workloads.py::workload_layer`) names the layer for the summary: Rosetta for an api marked `rosetta`, MoltenVK (with the
dylib's size and SHA-256) for `moltenvk`, `None` otherwise: Wine and native come from `layer_of`
([The macOS journey](./macos-journey.md#what-identifies-a-run)).

## How a download is verified

`tool_workload_fetch`, `workloads.py::tool_workload_fetch`. A straight line with one refusal at each of 4 and 6, so no figure.

1. If `<cache>/<name>-<first 12 hex of sha256>` already exists, return at once (`workloads.py::tool_workload_fetch`).
2. Otherwise make a temporary folder **inside the cache**, so the final rename stays on one disk (`workloads.py::tool_workload_fetch`).
3. `download` runs `curl -fsSL --proto =https --max-filesize <bytes> --max-time 600` (`workloads.py::download`): https only, never more
   than the size the data file says, at most 10 minutes. curl is used because it uses the system's certificates.
4. The archive's SHA-256 must equal the pinned one, else `<name>'s download does not match the SHA-256 this package
   pins; nothing was saved` (`workloads.py::tool_workload_fetch`).
5. `unpack` refuses any member that is not a plain file or folder, that starts with `/` or holds `..` (`workloads.py::unpack`).
6. For each entry of `downloads` (Godot's two editors), the same with a **SHA-512** pinned in the data file, `unzip`
   refusing links and bad paths and restoring Unix modes (`workloads.py::tool_workload_fetch`, `workloads.py::unzip`).
7. Rename the temporary `out` folder to the final name (`workloads.py::tool_workload_fetch`): the folder appears whole or not at all.

If anything raises, the temporary folder goes with its `with` block (`workloads.py::tool_workload_fetch`) and nothing reaches the cache
(**confirmed by the code**). A failed download or a wrong hash was **not reproduced** (it needs the network and a wrong
archive); `tests/test_recording.py::test_workload_downloads` builds a fake one and pins the refusals (not run).

## The pins

Each archive is pinned by SHA-256 and the cache folder is named with its first 12 characters (`workloads.py::workload_entry`), so a
new release is a new folder, never an overwrite ([E4, E5](./evidence-data.md)):

| Workload | Release tag | SHA-256 (full) |
|---|---|---|
| `drawstress`, `pso-churn` | `workloads-10` | `9c480f5799c6283fea64cad5da24ebb8eceaeb073e21066de41eb14b8fd9699a` |
| `bgfx-examples` | `workloads-9` | `3573ccc5edd7df645e2e5ca2c745c4a2e41d043be0c909fee261c6cd6c8bd0da` |
| `godot` | `workloads-9` | `a85320f08e1ac2721288441a5317796de4673a6df6fc727b71c135503adc09c5` |

- Built from source by `.github/workflows/workloads.yml` and uploaded to the project's GitHub releases with a `.sha256`
  file (the two `Release` steps of `workloads.yml`). Each archive carries a `BUILD.txt` with the commits it was built from (E5) and the license of its contents.
- Whether the published asset's digest today equals the pin was **not verified** (no network call), and a download was **not reproduced**.
- Godot's two editor builds come from the Godot project's releases, pinned by SHA-512 in the same file (first 16 characters in E4: `38aa16e5bba20839` macOS, `83decd58fdf67b9d` Windows).
- A new pin makes a new folder and nothing deletes the old one, so the cache grows: 8 folders for 3 pins on the machine
  checked (E5); see the [data guide](../data-and-lifecycle/cache-and-lock.md#the-cache-is-not-the-recordings).

## PresentMon

`tool_presentmon_install`, `workloads.py::tool_presentmon_install`. Intel's console program (MIT) that logs every `Present()` of a process
on Windows. The package pins version 2.6.0 (980 320 bytes, SHA-256
`b2a706bc6ad475749e3b7e3409263aa1e6906d45bdcf993f6dbc0f660188f1af`, `workloads.py::PRESENTMON`). `presentmon_install`:

1. Refuses on any platform but Windows (`workloads.py::tool_presentmon_install`).
2. Does nothing if the file is already in `%LOCALAPPDATA%\metal-gpu-trace` and its hash matches (`workloads.py::tool_presentmon_install`).
3. Otherwise downloads into a temporary folder (twice the pinned size is the ceiling, `workloads.py::tool_presentmon_install`), checks the SHA-256 and replaces the target (`workloads.py::tool_presentmon_install`).

Running it needs administrator rights or membership of the Performance Log Users group (the tool's own description,
`workloads.py::tool_presentmon_install`: **not verified** against Intel's documentation).

At **recording** time `find_presentmon` (`perf_record_windows_presentmon.py::find_presentmon`; [E10](./evidence.md)) looks in this order: the
file named by `PRESENTMON_EXE` (set but missing means **none**, no fallback), the newest `PresentMon*.exe` in the cache
folder, then `PresentMon` or `PresentMon-x64` on the `PATH`. The hash is checked at install only ([limit 4](./limits.md)).
