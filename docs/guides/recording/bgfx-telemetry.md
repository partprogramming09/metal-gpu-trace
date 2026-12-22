# Writing bgfx's own numbers into a recording

**Reader:** people who build a bgfx program and want its draw, compute and memory counts next to the GPU numbers of a
recording. Reviewed 2026-11-29. Labels: see [Recording](./index.md#how-to-read-the-labels).

**In short:** a recorded program may write a small CSV file to the path in the environment variable
`METAL_TRACE_APP_METRICS`; the summary reads it into `app_metrics` (`app_metrics.py::read`). bgfx already counts what a
frame submitted (`bgfx::getStats()`), so a few lines in the program's frame loop turn those counts into columns that
`perf_compare`, `perf_sweep metric=app_metrics.<column>` and the encoder numbers can be read against. Example: a column
`draws` next to `encoders_per_frame_p50` says whether more draw calls also mean more encoders.

## The file

First line: `t_ms`, then the columns. Every other line: milliseconds since the program started, then one number per
column. A column name is letters, digits, `_`, `.` and `-` (64 characters at most; 32 columns). An optional text column
called `phase` names what the program is doing (`load`, `steady`, ...); it is not a number, and the summary also
aggregates every other column by phase in `app_metrics.phases` (up to 16 phases). A file without `phase` is read as
before. The summary never has a path: it keeps the statistics of each column only.

## What to write from bgfx

`bgfx::getStats()` returns a pointer to the numbers of the last frame that `bgfx::frame()` finished. These fields
exist in bgfx's `Stats` (not checked against the bgfx version this project ships: read its `bgfx.h`):

| Column | From | Meaning |
|---|---|---|
| `draws` | `stats->numDraw` | draw calls submitted last frame |
| `computes` | `stats->numCompute` | compute dispatches |
| `blits` | `stats->numBlit` | blit operations |
| `gpu_mib` | `stats->gpuMemoryUsed` | GPU memory in use, in MiB; bgfx sets it to a negative number when the backend cannot say, so skip the row's column then |
| `submit_cpu_ms` | `cpuTimeEnd - cpuTimeBegin`, over `cpuTimerFreq` | the CPU time `bgfx::frame()` took to submit: there is no field of this name, it is computed |

## A minimal writer

```cpp
#include <bgfx/bgfx.h>
#include <chrono>
#include <cstdio>
#include <cstdlib>

struct AppMetrics {
	FILE* file = nullptr;
	std::chrono::steady_clock::time_point start = std::chrono::steady_clock::now();

	AppMetrics() {
		const char* path = std::getenv("METAL_TRACE_APP_METRICS"); // unset when nobody is recording
		if (path && (file = std::fopen(path, "w")))
			std::fputs("t_ms,draws,computes,blits,gpu_mib,submit_cpu_ms,phase\n", file);
	}
	~AppMetrics() { if (file) std::fclose(file); }

	// call once per frame, right after bgfx::frame(); `phase` has no spaces
	void write(const char* phase) {
		if (!file) return;
		const bgfx::Stats* s = bgfx::getStats();
		const double t = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - start).count();
		const double cpu = 1000.0 * double(s->cpuTimeEnd - s->cpuTimeBegin) / double(s->cpuTimerFreq);
		const double mib = s->gpuMemoryUsed > 0 ? double(s->gpuMemoryUsed) / (1024.0 * 1024.0) : 0.0;
		std::fprintf(file, "%.3f,%u,%u,%u,%.2f,%.3f,%s\n", t, s->numDraw, s->numCompute, s->numBlit, mib, cpu, phase);
	}
};
```

Write one row per frame, or one per second for a long run: the summary reads at most 8 MiB
(`METAL_TRACE_APP_METRICS_MAX_MB` raises it). A row of another length than the header is dropped and counted in
`app_metrics.issues`, never an error.

## Reading it back

```text
perf_record label=t1 workload=bgfx-examples example=01-cubes api=mtl seconds=30
perf_sweep name=cubes workload=drawstress api=mtl variable=dim values=[10,20,30] metric=app_metrics.draws
```

`app_metrics.columns.draws.mean` is the program's own count; `app_metrics.phases.load` and `.steady` give the same
columns for each phase. The block says `comparable: false`: what a column means belongs to the program, so compare
columns between runs of the same program only.

## Program events (`METAL_TRACE_APP_EVENTS`)

To name what the program was doing during a hitch, write a CSV file to the path in `METAL_TRACE_APP_EVENTS` with header
`unix_ms,kind,label`: wall-clock milliseconds since the Unix epoch (so both sides share one clock, even under Wine), a
short event kind (`[A-Za-z0-9_.-]{1,32}`), and an optional label (directory prefixes are stripped and labels are cut to
64 characters; read is capped at 1 MiB and 10 000 rows).

```csv
unix_ms,kind,label
1765656001200,load,level_03.pak
1765656001450,shader_pso,deferred_lit
```

The summary records `app_events` (`count`, and `kinds`: the 50 most common) and attaches up to 5 matching events (from 1 s before the hitch to
its end) onto each entry of `hitches.worst`.

**Not reproduced:** the real bgfx run that writes this file was not made for this guide (the shipped examples do not
write it); `tests/test_app_metrics.py::test_phase_column_groups_the_other_columns_and_a_file_without_it_is_unchanged`
reads a file of this shape and the C++ above was not compiled.

## Stopping a watched recording (`watchdog`)

`perf_record` with `watch=true` records for up to `seconds` and keeps only the latest frames. When the program notices
the bug it is waiting for, it writes one row of kind `watchdog` to the same file, and the recording stops about 1 s
later (1 to 2 s on Windows, which checks once a second), so the frames just before and during the bug are kept:

```csv
unix_ms,kind,label
1765656001200,load,level_03.pak
1765659603950,watchdog,frame_over_100ms
```

- The header line has to be there, and the time is plain digits (`1765659603950` or `1765659603950.5`; no exponent).
  A file without the header or a row in another shape does not stop the run, and the summary says `triggered: false`.
- The first `watchdog` row counts; later ones are ignored. Rows past the 10 000-row cap of `app_events` still count.
- The summary's `watch` block gives `triggered`, the row's `label`, `at_s` (seconds from the start) and `kept_s`, the
  seconds of frames kept: about 5 s on macOS (xctrace keeps that little however long it waits), up to 30 s on Windows.
- Write the row before the program exits or crashes on purpose: on Windows a program that exits right after the row
  still stops the recording through the row, but a program that never writes it waits out all of `seconds`.

```cpp
// in the frame loop: stop the recording when a frame takes over 100 ms
const char* events = std::getenv("METAL_TRACE_APP_EVENTS");  // unset outside a recording
if (events && frameMs > 100.0 && !watchdogSent) {
    if (std::FILE* f = std::fopen(events, "a")) {
        std::fprintf(f, "%lld,watchdog,frame_over_100ms\n", nowUnixMs());  // header written at start-up
        std::fclose(f);
    }
    watchdogSent = true;
}
```

**Reproduced on macOS** (drawstress `--mtl`, a helper writing the row at about 40 s): `triggered: true`, `at_s` 40.2,
`kept_s` 6.0 and 6.5 s. Windows: `tests/test_perf_record_windows.py` with a stub program and a stub PresentMon; the
real run with PresentMon is pending. The C++ above was not compiled.
