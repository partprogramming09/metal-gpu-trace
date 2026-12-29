"""The state of a program's window (macOS): on screen, covered by other windows, off screen (hidden, minimized or on
another Space) or not there. sampler.py writes it once a second beside a recording."""
import csv

from metal_gpu_trace import mac_probes

# from best to worst: a hitch carries the worst state sampled around it
WINDOW_STATES = ("no_window", "onscreen", "covered", "offscreen")
COVERED_SHARE = 0.5  # share of the window's area under other windows from which it counts as covered
MIN_SIDE = 64  # Wine and toolkits keep tiny helper windows; a window smaller than this on a side is not the program's
GRID = 16  # points per side sampled to measure how much of the window other windows cover
SOURCE = "CGWindowListCopyWindowInfo"


def own_windows(listed, pids):
    """Returns the windows of `pids` among those on screen: the ordinary (layer 0) ones, or those at a higher level when
    none of the ordinary is MIN_SIDE or more on a side. A program may keep its window above the others (full screen,
    always on top), and one that has both keeps overlays up there."""
    mine = [w for w in listed if w[1] in pids and w[2] >= 0]
    plain = any(w[2] == 0 and min(w[5:7]) >= MIN_SIDE for w in mine)
    return [w for w in mine if w[2] == 0 or not plain]


def snapshot(pids):
    """Returns {"on": [[pid, x, y, w, h], ...], "own": [...]}, or None when the window server does not answer. `on` holds the
    windows on screen, front to back: own_windows() and the ordinary ones of the others, whose higher levels (menu bar,
    Dock) span the screen without covering it. `own` holds those of `pids`, on screen or not."""
    listed = mac_probes.windows()
    if listed is None:
        return None
    mine = set(own_windows(listed, pids))
    on = [w for w in listed if w in mine or (w[2] == 0 and w[1] not in pids)]
    own = [w for w in listed if w in mine]
    if not any(min(w[5:7]) >= MIN_SIDE for w in own):  # the full list is long and only this question needs it
        everything = mac_probes.windows(mac_probes.ALL_WINDOWS)
        if everything is None:
            return None
        own = [w for w in everything if w[1] in pids and w[2] >= 0]
    return {"on": [[w[1], *w[3:]] for w in on], "own": [[w[1], *w[3:]] for w in own]}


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
