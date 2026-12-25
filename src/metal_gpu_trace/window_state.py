"""Window visibility sampler (macOS): once a second, whether the program's window is on screen, covered by other
windows, off screen (hidden, minimized or on another Space) or not there; runs as
`python -I window_state.py <out_csv> <seconds> <exe> [pid]` beside a recording."""
import csv
import json
import pathlib
import signal
import subprocess
import sys
import time

if __package__ in (None, ""):  # run by path (perf_record.sh does): make the package importable
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from metal_gpu_trace import disk_io  # noqa: E402

# from best to worst: a hitch carries the worst state sampled around it
WINDOW_STATES = ("no_window", "onscreen", "covered", "offscreen")
COVERED_SHARE = 0.5  # share of the window's area under other windows from which it counts as covered
MIN_SIDE = 64  # Wine and toolkits keep tiny helper windows; a window smaller than this on a side is not the program's
GRID = 16  # points per side sampled to measure how much of the window other windows cover
SOURCE = "CGWindowListCopyWindowInfo"
# `on` lists the windows on screen, front to back: the ordinary (layer 0) ones of every owner and those of the given pids
# at a higher level when they have no ordinary one (MIN_SIDE or more) on screen: a program may keep its window above the
# others (full screen, always on top), and one that has both keeps overlays up there. What other programs hold up there
# (menu bar, Dock) spans the screen without covering it. `own` lists those of the pids, on screen or not. Needs no permission: owner pids and bounds are not private, titles are.
JXA = """
ObjC.import('CoreGraphics');
function run(argv) {
  const pids = argv.map(Number);
  const read = opt => ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(opt, 0))) || [];
  const box = w => [w.kCGWindowOwnerPID, w.kCGWindowBounds.X, w.kCGWindowBounds.Y, w.kCGWindowBounds.Width,
                    w.kCGWindowBounds.Height];
  const all = read($.kCGWindowListOptionOnScreenOnly);
  const owned = w => pids.includes(w.kCGWindowOwnerPID);
  const plain = all.some(w => owned(w) && w.kCGWindowLayer === 0 && w.kCGWindowBounds.Width >= 64 && w.kCGWindowBounds.Height >= 64);
  const on = all.filter(w => w.kCGWindowLayer === 0 || (!plain && owned(w) && w.kCGWindowLayer > 0)).map(box);
  const own = read($.kCGWindowListOptionAll).filter(w => owned(w) && w.kCGWindowLayer >= 0).map(box);
  return JSON.stringify({on, own});
}
"""


def snapshot(pids):
    """Returns {"on": [[pid, x, y, w, h], ...], "own": [...]} from the window server, or None when osascript fails."""
    try:
        raw = subprocess.run(["osascript", "-l", "JavaScript", "-e", JXA, *map(str, pids)], capture_output=True,
                             text=True, timeout=5).stdout
        found = json.loads(raw)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def _big(box):
    return box[3] >= MIN_SIDE and box[4] >= MIN_SIDE


def classify(found, pids):
    """Returns (state, covered share or None) of the program's windows in a snapshot: `no_window` with none of its own,
    `offscreen` when none of them is on screen, else its largest window on screen, `covered` when windows of other
    programs in front of it cover COVERED_SHARE of its area or more, `onscreen` otherwise."""
    own = [box for box in found.get("own") or () if box[0] in pids and _big(box)]
    if not own:
        return "no_window", None
    on = found.get("on") or []
    mine = [i for i, box in enumerate(on) if box[0] in pids and _big(box)]
    if not mine:
        return "offscreen", None
    index = max(mine, key=lambda i: on[i][3] * on[i][4])
    _, x, y, w, h = on[index]
    above = [box for box in on[:index] if box[0] not in pids]
    points = [(x + (i + 0.5) * w / GRID, y + (j + 0.5) * h / GRID) for i in range(GRID) for j in range(GRID)]
    hidden = sum(any(bx <= px < bx + bw and by <= py < by + bh for _, bx, by, bw, bh in above) for px, py in points)
    share = round(hidden / len(points), 3)
    return ("covered" if share >= COVERED_SHARE else "onscreen"), share


def read_samples(path):
    """Returns the (Unix ms, state) samples of a .window.csv, keeping rows with a known state, and [] with no file."""
    if not path.is_file():
        return []
    with open(path, encoding="utf-8", errors="replace") as f:
        return [(int(r["unix_ms"]), r["state"]) for r in csv.DictReader(f)
                if (r.get("unix_ms") or "").isdigit() and r.get("state") in WINDOW_STATES]


def summary(samples):
    """Returns the share of `samples` in each state and the source, or {"samples": 0} with none."""
    if not samples:
        return {"samples": 0}
    return {"samples": len(samples),
            "share": {state: round(sum(s == state for _, s in samples) / len(samples), 3) for state in WINDOW_STATES},
            "source": SOURCE}


def main(argv=None):
    """Samples the program's window state once per second for `seconds + 5` seconds into `out_csv`, each row stamped
    with the wall clock in Unix ms (the summary matches it to hitches from started_unix_ms)."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) < 3:
        print("usage: window_state <out_csv> <seconds> <exe> [pid]", file=sys.stderr)
        return 2
    out_csv, seconds, exe = args[0], int(args[1]), args[2]
    fixed_pid = int(args[3]) if len(args) >= 4 and args[3].isdigit() else None
    stop = False

    def _on_term(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    with open(out_csv, "w", encoding="utf-8") as handle:
        handle.write("unix_ms,state,covered_share\n")
        handle.flush()
        for _ in disk_io.ticks(seconds + 5, lambda: stop):
            pids = [fixed_pid] if fixed_pid is not None else disk_io.matching_pids(exe)
            if pids is None:  # ps failed: no row, rather than a no_window nobody saw
                continue
            found = snapshot(pids) if pids else {"on": [], "own": []}
            if found is not None:
                state, share = classify(found, set(pids))
                handle.write(f"{int(time.time() * 1000)},{state},{'' if share is None else share}\n")
                handle.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
