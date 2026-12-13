"""MCP server (stdio, JSON-RPC 2.0, standard library only) that records Wine or macOS programs with Instruments'
Metal System Trace and reads the recordings and Metal .gputrace captures.

A metal-gpu-trace.json in the working directory or a folder above it (below the home folder) names the project and
the folder its recordings go to and are read from; METAL_TRACE_PROJECT names that file (or its folder) instead.

Environment: METAL_TRACE_OUT is where recordings go without a project file (default ./perf-runs); METAL_TRACE_READ lists more directories,
separated by ':', whose files the tools may read; METAL_TRACE_WINE is the default Wine directory; KEEP_RUNS caps the
recordings kept; METAL_TRACE_MAX_DISK_MB caps the size of the recordings folder (the oldest .trace and per-frame tables go first,
summaries never); METAL_TRACE_ALLOW_LOCKED=1 records with the screen locked (it is refused otherwise); METAL_TRACE_LOCK moves the lock that keeps recordings one at a time (in the cache folder below);
METAL_TRACE_LOG=off silences the one stderr line per call. Test programs that workload_fetch
downloads go to ~/Library/Caches/metal-gpu-trace.
"""
import pathlib
import sys

__version__ = "0.38.1"
if __package__ in (None, ""):  # run by path: make the package importable
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from metal_gpu_trace import cli, config, protocol, stdio, worker  # noqa: E402

INSTRUCTIONS = (
    "Records GPU use on Apple silicon with Metal System Trace, and native Windows programs with PresentMon. A metal-gpu-trace.json in the repository gives each "
    "project its own recordings folder; perf_setup (action=project) says which project is active. One recording runs at a time; keep other GPU work off "
    "the Mac while it records, and keep the program's window visible: a hidden window stops presenting, and the work "
    "after that is left out of the frames (gpu.unpresented; perf_check action=budgets fails such a run). Under Wine record 30 s or more: Wine's start-up takes part of the recording. "
    "Compare only recordings with 100 frames or more, and repeat a run before calling a change real. "
    "perf_baseline (action=save or action=record) saves several equal runs as a named reference and perf_check says whether a new run regressed against their range. "
    "perf_diagnose says whether a run splits its GPU work into too many short encoders, as translation layers do, and flags GPU_STUCK_NO_PRESENT when a program hangs in one long GPU submission with no frames; perf_compare says how much two runs differ; "
    "skip_s on perf_compare and perf_check (action=budgets) leaves out the start-up of each run; perf_runs (action=history) follows FPS, hitches and memory across runs with one name prefix; "
    "perf_check (action=budgets) says whether a run meets budgets you set. trace_query (action=tables, count or query) "
    "reads the .trace when KEEP_TRACE=1 kept it, else the run's tables file (<run>.tables.sqlite, written at every recording: perf_runs tables_kept). "
    "When perf_record ends it stops every program of its Wine prefix, or the native program it launched and that program's children. "
    "To compare native Metal with a translation layer without a game of one's own: perf_setup (action=workloads), perf_install (action=workload), then perf_record with workload and api, "
    "or the compare-layer prompt. The diagnose-stutter prompt tells first-seen shader stutter from steady stutter; bisect-regression finds the commit that slowed a program. "
    "perf_experiment (action=sweep) records one run per value of a setting and fits GPU ms per frame on the value. "
    "perf_diagnose and perf_compare return suggested_actions: when it is not empty, run the first one that fits. "
    "On a laptop set cooldown_s on perf_baseline (action=record) and perf_experiment (action=ab, sweep); use tier light to iterate, standard to decide. "
    "perf_runs_delete removes recordings you no longer need (dry_run by default; keep runs a reference uses). "
    "A run whose summary has noisy_environment (another process was loading the GPU) is repeated before it is trusted. A "
    "recording is refused before it starts when its program, xcrun, the disk or the lock is not ready, or when the "
    "screen is locked (METAL_TRACE_ALLOW_LOCKED=1 allows that). When memory spikes or a run stalls, "
    "perf_diagnose (action=memory) says which resource types it allocates and drops. A program may write its own numbers to the "
    "CSV named in METAL_TRACE_APP_METRICS (first column t_ms, then numeric columns); they come back as the summary's "
    "app_metrics, never comparable between programs. Events it writes to METAL_TRACE_APP_EVENTS (unix_ms,kind,label) are "
    "listed on the hitches they fall in; a hitch while the process reads 50 MiB/s or more from disk is disk_read. Each "
    "tool's arguments say their limits (disk, tier, cooldown)."
)

protocol.configure(instructions=INSTRUCTIONS, version=__version__)
config.VERSION = __version__
worker.configure(send=stdio.send, answer=protocol.answer, finish=protocol.finish)


def check_cli(args):
    """Runs `check RUN BASELINE [--margin-pct N]` for CI (the command lives in cli.py; kept here for callers and docs)."""
    return cli.check_cli(args)


def main():
    """Runs the command in sys.argv: with none it serves newline-delimited JSON-RPC on stdin and stdout until stdin
    closes (what MCP clients start), and --version, init, check, gate, --http, doctor, runs and compare answer in
    the terminal (see cli.py)."""
    return cli.main(sys.argv[1:], __version__)


if __name__ == "__main__":
    sys.exit(main())
