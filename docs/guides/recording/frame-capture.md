# Capturing two frames

**Reader:** people who need the draw commands of a program and not its times, and people who change `frame_capture.py`. Reviewed 2026-12-27.

**In short:** `perf_record action=capture` starts a program, lets it draw for some seconds, saves two of its frames as a
`.gputrace` and stops it. Nobody has to press the capture button in Xcode. Read the result with
[`capture_read`](../reading-traces/capture-tools.md). It needs macOS 27, which brings Apple's `gpucapture`. Example:

```text
perf_record  action=capture  label=demo  program=/path/to/game.exe  wine=/path/to/wine  prefix=/path/to/prefix  seconds=10
-> capture: demo_20260101-120000.gputrace, mib: 290.1
capture_read  action=passes  capture=demo_20260101-120000.gputrace
```

`program`, `wine`, `prefix`, `args`, `env` and the test programs (`workload`) mean what they mean in a recording. `seconds`
counts from the first frame the program draws, 5 by default and 600 at most.

## What it does

1. Checks the program, the Wine, the screen and 5 GB of free disk (`PERF_MIN_FREE_GB` changes it), and takes the recording lock.
2. Starts the program with `MTL_CAPTURE_ENABLED=1`, which lets macOS capture it, and waits up to 90 s for its first frame.
3. After `seconds`, picks the window that drew the most in one second, so a launcher left open is not captured by mistake. Under Wine it also
   finds a game its launcher opened on its own, as long as both run in the same prefix.
4. Captures two frames, reads the file back to check it, and stops the program; under Wine, every program of its prefix.
5. Deletes the first copy, which Apple's tool leaves in the Mac's temporary folder. Captures you take with `gpucapture` by
   hand leave theirs there too: `ls -d "$TMPDIR"/*.gputrace` lists them.

## Why two frames

A frame starts and ends when a window shows a picture. A layer that shows it from another queue has already sent the work of
the next frame by then. With one frame of a Direct3D 12 test program that makes 1000 draws, the capture held only the last copy
to the screen (one draw); with two it held the 1000. The first and last command buffers may still belong to a frame cut in half.

## Limits

- **It measures no time.** Apple's capture layer slows the program. For FPS or GPU time, record without it.
- **It is large**: the same small test program took 33 MB as a native app and 290 MB to 2.2 GB under Wine. Remove one with
  `perf_runs_delete`. With `METAL_TRACE_MAX_DISK_MB` set the oldest go first; a capture you saved from Xcode is not pruned,
  unless its name ends in the date and time as ours do.
  A capture in progress is stopped, and deleted, when less than 3 GB of disk are left: one of eight captures under Game Porting
  Toolkit 1.1 grew to 13 GB instead of 2.2 GB. Why is not known; the next try was normal.
- **It launches the program**; it cannot capture one that is already open, because the permission is read when it starts.
- **The program must draw with Metal**, directly or through a layer. A program signed with a hardened runtime may refuse.
- **Not every capture can be replayed.** `capture_read action=summary` reads them all; `action=passes` needs the GPU of this Mac
  to repeat it, and one made through D3DMetal was refused for a depth format Apple silicon lacks.

Back to [Recording](./index.md).
