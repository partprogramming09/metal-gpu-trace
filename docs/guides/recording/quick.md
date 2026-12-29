# A quick recording, without Instruments

**Reader:** people who want the frame rate of a native Mac program at the lowest cost. Measured 2026-12-28.

macOS 27 keeps the frame rate and GPU time of every program that draws with Metal, whether anyone asks or not. `perf_record`
with `tier=quick` starts the program, lets it run, stops it and then reads those numbers with `metalperftrace`, a tool that comes
with macOS. Nothing records beside the program but the once-a-second sampler, and Xcode is not needed.

## When to use it

| Question | Tier |
|---|---|
| How many FPS, and how many GPU ms per frame on average? | `quick` |
| Does it stutter, what is the 1% low, which pass is slow, does memory grow? | `light`, `standard` or `deep` |

## What it needs

macOS 27 or newer and a native program (`wine=native`) whose window stays visible. It refuses a program under Wine, where the recording
script cannot yet tell which process draws (see [Wine](#wine)). It also refuses `memory`, `counters`, `memory_faults`, `watch` and Metal validation, which need Instruments.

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

Over the same frames, the GPU ms were 1.2 % and 2.9 % under the program's own in two runs. Not measured yet: a visible window with
the screen unlocked, and how much each way slows the program down.

## Wine

`tier=quick` does not record Wine programs yet. macOS does keep their numbers when the layer draws with Metal: checked by hand with
Wine 12.0-rc1, DXMT and the screen locked, 64-bit and 32-bit programs, and one that another program started. What is missing:

- Wine gives a program started by another one a process group of its own, and the script looks only at the first group.
- Wine's start-up took over 10 s of a recording here, and those seconds have no frames.
- A layer that draws with OpenGL (Wine's own Direct3D 11) leaves nothing to read. Layers over MoltenVK are not checked.

## How it works

`perf_record.sh` with `PERF_QUICK=1` takes the same lock and starts the same sampler; `quick_report.py` runs `metalperftrace collect`
from the recording's start, keeps the layer of the program with the most frames and writes the summary. The collected file
names every program that drew, so it stays in a temporary folder and is deleted.
