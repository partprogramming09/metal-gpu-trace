# A quick recording, without Instruments

**Reader:** people who want the frame rate of a Mac or Wine program at the lowest cost. Measured 2026-12-28.

macOS 27 keeps the frame rate and GPU time of every program that draws with Metal, whether anyone asks or not. `perf_record`
with `tier=quick` starts the program, lets it run, stops it and then reads those numbers with `metalperftrace`, a tool that comes
with macOS. Nothing records beside the program but the once-a-second sampler, and Xcode is not needed.

## When to use it

| Question | Tier |
|---|---|
| How many FPS, and how many GPU ms per frame on average? | `quick` |
| Does it stutter, what is the 1% low, which pass is slow, does memory grow? | `light`, `standard` or `deep` |

## What it needs

macOS 27 or newer and a program that draws with Metal, whose window stays visible. A program under Wine has its own
conditions (see [Wine](#wine)). It refuses `memory`, `counters`, `memory_faults`, `watch` and Metal validation, which need Instruments.

## What the numbers mean

- `gpu.fps_estimate` is frames divided by time. Other tiers take the median time between frames, so the same run gives another
  number (118.3 against 124.3 in the run below). For that reason a quick recording compares only with quick ones.
- `gpu.frames` counts every frame the program sent; `gpu.on_glass_frames` those that reached the display. With the screen locked
  it is 0.
- `gpu.frame_gpu_ms` is how long the GPU was busy with a frame. Other tiers add up the vertex, fragment and compute work, which can
  run at the same time, so they give more for a program whose passes overlap. Under Wine with DXMT the same run gave 3.49 ms here
  and 6.24 ms there; the time the GPU was busy, by that recording's own `gpu_idle`, was 3.47 ms.
- `gpu.frame_gpu_ms` has the mean and the maximum. The 1% low, stutter and percentiles are `null`: macOS keeps no time per frame.
- `noisy_environment` compares the whole GPU's use with the program's frames. GPU work the program does outside its frames counts
  as another program's here, so a program with much of it can be flagged on a quiet Mac.
- `gpu.measured_s` is about 1 s less than the recording: the last second is not kept. Record 10 s or more.

## How close it is

A test program that times its own GPU work, on an Apple M1 Pro with macOS 27.2.1 and the screen locked:

| Measured by | Frames | FPS | GPU ms per frame |
|---|---|---|---|
| the program | 594 | 118.8 | 3.99 |
| `metalperftrace` | 487 | 118.3 | 3.82 |
| Instruments | 594 | 124.3 | 4.14 |

Over the same frames, the GPU ms were 1.2 % and 2.9 % under the program's own in two runs. Not measured yet: a recording made
with the screen unlocked, and how much each way slows the program down. The reading was checked on a session of 201 s that macOS
had kept of a program on a visible window: 9797 frames, 9728 of them on glass, with the FPS and GPU ms that macOS gives.

## Wine

The layer must draw with Metal. DXMT does; Wine's own Direct3D draws with OpenGL, macOS keeps nothing of it, and the recording ends
with an error that says so. Mullion, D3DMetal, mtld3d, and DXVK and vkd3d-proton over
MoltenVK or KosmicKrisp do too (see [the layers](./macos-journey.md#which-layers-a-program-draws-through)).

- **Record 30 s or more.** Wine's start-up is part of the recording: it took over 10 s here. Those seconds have no frames and do not
  lower the FPS, because `gpu.measured_s` starts at the first frame.
- **A launcher is followed.** The recording goes on while any program that started in the prefix runs, and reads the one with the
  most frames. Programs of another prefix are never read, even if they draw at the same time. A program that was already running in
  the prefix is not read either.
- After a launcher, `process.termination-reason` says that the game ended by itself, not its exit code: only the launcher's is known.
- When it ends, every program of the prefix is stopped (`wineserver -k`), as in the other tiers.

The same run read both ways (Wine 12.0-rc1, DXMT, M1 Pro, screen locked), at two loads:

| Measured by | Frames | FPS | GPU busy ms per frame |
|---|---|---|---|
| `metalperftrace` | 728 / 706 | 103.4 / 100.2 | 3.49 / 4.58 |
| Instruments | 729 / 707 | 101.3 / 102.3 | 3.47 / 4.56 (interval less `gpu_idle`) |

A 32-bit program and one started by a launcher were recorded too.

A real game (Direct3D 11, DXMT, 40 s from its start, screen locked) gave 52.9, 51.3 and 55.2 FPS in three recordings. Each took 48 s
in all and left 11 KB. Instruments (`light`) kept 5.2 GB of the same 40 s, beside a temporary file as big, and had not finished
saving after 6 minutes, on a Mac short of memory. Not checked yet: a recording with the screen unlocked.

## How it works

`perf_record.sh` with `PERF_QUICK=1` takes the same lock and starts the same sampler; `quick_report.py` runs `metalperftrace collect`
from the recording's start, keeps the layer of the program with the most frames and writes the summary. The collected file
names every program that drew, so it stays in a temporary folder and is deleted.

## A program that is already running

`perf_record` with `action=attach` and `tier=quick` only watches: it starts nothing and stops nothing, not at the time limit,
nor when the recording is cancelled or the server dies. It reads the frames from the moment you ask until `seconds` pass or the
program ends, and `process.termination-reason` says which of the two happened. It measures the one process it found, so under
Wine give the game's pid or a word that only its command line has. `process.arguments` is empty: the command line is not copied.
