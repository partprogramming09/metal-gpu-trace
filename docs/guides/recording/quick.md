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

macOS 27 or newer and a native program (`wine=native`) whose window stays visible. It refuses a program under Wine: that has not
been verified. It also refuses `memory`, `counters`, `memory_faults`, `watch` and Metal validation, which need Instruments.

## What the numbers mean

- `gpu.fps_estimate` is frames divided by time. Other tiers take the median time between frames, so the same run gives another
  number (118.3 against 124.3 in the run below). For that reason a quick recording compares only with quick ones.
- `gpu.frames` counts every frame the program sent; `gpu.on_glass_frames` those that reached the display. With the screen locked
  it is 0.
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

## How it works

`perf_record.sh` with `PERF_QUICK=1` takes the same lock and starts the same sampler; `quick_report.py` runs `metalperftrace collect`
from the recording's start, keeps the layer of the program with the most frames and writes the summary. The collected file
names every program that drew, so it stays in a temporary folder and is deleted.
