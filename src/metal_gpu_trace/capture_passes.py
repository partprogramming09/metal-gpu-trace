"""The picture each render pass of a .gputrace leaves, through Apple's gpudebug (macOS 27 and later), to name the pass
where a fault appears: the first one with the black or magenta area the last picture shows, or the first one that
differs from the same pass of a good capture."""
import json
import pathlib
import re
import subprocess
import tempfile
import time

from metal_gpu_trace import call_context, paths, screenshots, window_watch

MAX_PASSES = 200  # a pass costs about 0.3 s; the last ones are read, which hold the final picture
BUDGET_S = 240
IDLE_S = 300  # gpudebug ends a session left alone this long, should this process die before it does
SAME_SHAPE = 0.02  # how far two aspect ratios may be for the grids of two passes to cover the same places
STAYS = 0.5  # share of the final picture's faulty cells a pass must show to belong to the fault
ROOT = "/commands"
MAX_ALSO = 8
HINT = "a scene may be black there on purpose; a and b against a good capture settles it"
MAX_DEPTH = 16  # debug groups inside debug groups
MAX_DRAWS = 64  # a draw costs about 0.15 s
NODE = re.compile(r"[a-z]{1,8}\d{1,9}")
SIZE = re.compile(r"\b(\d{1,5})x(\d{1,5})\b(?:\s+(\S+))?")


def gpudebug(*args, timeout=120):
    """Runs gpudebug and returns (exit code, what it printed)."""
    try:
        done = subprocess.run(["gpudebug", *args], capture_output=True, text=True, errors="replace", timeout=timeout)
    except FileNotFoundError:
        raise paths.ToolError("passes needs Apple's gpudebug, part of macOS 27 and later") from None
    except subprocess.TimeoutExpired:
        raise paths.ToolError(f"gpudebug gave no answer in {timeout} s") from None
    return done.returncode, done.stdout + done.stderr


class Unreadable(paths.ToolError):
    """A picture gpudebug wrote that cannot be decoded."""


class Session:
    """One gpudebug session on a capture; ended when the `with` ends."""

    def __init__(self, capture):
        _, said = gpudebug("-t", str(capture), "-q", "--json", "--timeout", str(IDLE_S), "-c", "status")
        found = re.search(r"Session (\d+) created", said)
        if not found:
            raise paths.ToolError(f"gpudebug could not open {capture.name}")
        self.id = found[1]
        self.refusal = None  # the last error gpudebug answered

    def __enter__(self):
        return self

    def __exit__(self, *_):
        # `gpudebug --terminate ID` says it ended the session and may leave it running; this ends it
        gpudebug("-s", self.id, "-q", "-c", "exit --terminate")

    def ask(self, command):
        """Returns the JSON object a command prints, or None when it failed."""
        code, said = gpudebug("-s", self.id, "-q", "--json", "-c", command)
        if code or said.startswith("error"):
            self.refusal = said.strip().partition("\n")[0].removeprefix("error: ")[:200]
            return None
        try:
            return json.JSONDecoder().raw_decode(said, said.index("{"))[0]  # a warning may follow the object
        except ValueError:
            return None

    def go(self, where):
        """Moves to `where`, or raises ToolError: after a failed move gpudebug stays where it was and would answer with
        another node's picture."""
        if self.ask(f"go {where}") is None:
            raise paths.ToolError(f"gpudebug found no {where} in the capture")

    def children(self, where):
        """Returns [(name, [texts])] of what `where` holds."""
        self.go(where)
        rows = (self.ask("list --all") or {}).get("children") or []
        return [(row["name"], [str(v.get("value")) for v in row.get("values") or [] if isinstance(v, dict)])
                for row in rows if NODE.fullmatch(str(row.get("name")))]

    def inside(self, where, kind, depth=0):
        """Returns [(path, texts)] of the `kind` nodes (re, draw) under `where`, in order, debug groups looked into."""
        out = []
        for name, texts in self.children(where):
            if name.startswith(kind):
                out.append((f"{where}/{name}", texts))
            elif name.startswith("grp") and depth < MAX_DEPTH:
                out += self.inside(f"{where}/{name}", kind, depth + 1)
        return out

    def picture(self, where, folder):
        """Returns the first colour attachment as `where` (a pass or a draw) leaves it, decoded, or None without one."""
        self.go(where)
        file = folder / "picture.png"
        self.refusal = None
        self.ask(f"fetch color0 --out {file}")
        try:
            return window_watch.small(file) if file.is_file() else None
        except paths.ToolError as error:
            raise Unreadable(str(error)) from None
        finally:
            file.unlink(missing_ok=True)


def quoted(texts):
    """Returns the label among a node's texts: gpudebug prints it in quotes."""
    return next((t[1:-1] for t in texts if len(t) > 1 and t[0] == t[-1] == '"'), None)


def in_time(end):
    """Raises ToolError once the call is cancelled or `end` has passed."""
    if call_context.cancelled():
        raise paths.ToolError("the call was cancelled")
    if time.monotonic() > end:
        raise paths.ToolError(f"reading the passes took over {BUDGET_S} s; capture fewer frames")


def listed(session, end):
    """Returns [(path, texts)] of every render pass of a capture, in order."""
    found = []
    for buffer, texts in session.children(ROOT):
        in_time(end)
        # gpudebug refuses to enter a command buffer without encoders, which most real frames have
        if buffer.startswith("cb") and "0 encoders" not in texts:
            found += session.inside(f"{ROOT}/{buffer}", "re")
    return found


def read(session, found, folder, end, done=0, total=0):
    """Returns the render passes of `found`, each {"pass", "label", "target", "size", "format"} plus
    `picture`, its first colour attachment decoded, or None with `unread` saying why. `done` of `total`
    passes were read before these."""
    out = []
    for number, (where, texts) in enumerate(found):
        in_time(end)
        target = dict(session.children(where)).get("color0")
        if target is None:  # depth only, such as a shadow map
            continue
        size = SIZE.search(" ".join(target))
        entry = {"pass": where.removeprefix(f"{ROOT}/"), "label": quoted(texts), "target": quoted(target),
                 "size": [int(size[1]), int(size[2])] if size else None, "format": size[3] if size else None}
        try:
            entry["picture"] = session.picture(where, folder)
        except Unreadable as error:  # one odd format must not hide the fault of another pass
            entry.update(picture=None, unread=str(error))
        out.append(entry)
        call_context.progress(done + number + 1, total or len(found), where)
    return out


def named(draw, number, total):
    """Returns a draw as the answer shows it: its path, its shaders and its place in the pass, from 1."""
    return {"draw": draw[0].removeprefix(f"{ROOT}/"), "shaders": quoted(draw[1]), "number": number + 1, "of": total}


def draw_that_marks(session, entry, problem, area, folder, end):
    """Returns the draw of a pass after which the faulty `area` shows, reading back from the last draw; {"why"} when the
    area was so before every draw (cleared so, or nothing drew there) or the pass has too many draws to tell."""
    draws = session.inside(f"{ROOT}/{entry['pass']}", "draw")
    for number in range(len(draws) - 1, -1, -1):
        in_time(end)
        if len(draws) - number > MAX_DRAWS:
            return {"why": f"not among the last {MAX_DRAWS} of {len(draws)} draws"}
        picture = session.picture(draws[number][0], folder)
        if picture is None:
            return {"why": "the draws keep no picture"}
        if len(area & faulty(picture)[problem]) < STAYS * len(area):
            return named(draws[number + 1], number + 1, len(draws)) if number + 1 < len(draws) else \
                {"why": "shown at the end of the pass but not after its last draw"}
    return {"why": "the area is so from the first draw on: cleared to that colour, nothing draws there, or the first "
                   "draw does it"}


def draw_that_differs(good, bad, a, b, folder, end):
    """Returns the draw after which the same pass of two captures parts, found by halving, or {"why"}."""
    ours, theirs = good.inside(f"{ROOT}/{a['pass']}", "draw"), bad.inside(f"{ROOT}/{b['pass']}", "draw")
    if [quoted(t) for _, t in ours] != [quoted(t) for _, t in theirs]:
        return {"why": f"the passes do not make the same draws ({len(ours)} and {len(theirs)})"}
    low, high = 0, len(ours) - 1  # the first draw that differs is in low..high
    while low < high:
        in_time(end)
        middle = (low + high) // 2
        x, y = good.picture(ours[middle][0], folder), bad.picture(theirs[middle][0], folder)
        if x is None or y is None:
            return {"why": "the draws keep no picture"}
        if changed(x, y):
            high = middle
        else:
            low = middle + 1
    if not theirs:
        return {"why": "the pass draws nothing"}
    x, y = good.picture(ours[low][0], folder), bad.picture(theirs[low][0], folder)
    if x is None or y is None:
        return {"why": "the draws keep no picture"}
    if not changed(x, y):
        return {"why": "the passes differ at their end, but not after any draw"}
    found = named(theirs[low], low, len(theirs))
    if low == 0:
        found["note"] = "the first draw of the pass: what it was cleared to or loaded may differ instead"
    return found


def searched(search, *args):
    """Returns the draw `search` finds, or {"why"} when it fails or runs out of time: the pass is known by then and must
    not be lost. A cancelled call still ends."""
    try:
        return search(*args)
    except paths.ToolError as error:
        if call_context.cancelled():
            raise
        return {"why": f"the draw was not found: {error}"}


def span(first, second):
    """Returns (start, stop) of the at most MAX_PASSES passes to compare of two lists, the same ones in both to stay in
    step: they end at the last pass or, when the labels part or a list ends before that, reach the place where it does."""
    longest = max(len(first), len(second))
    parts = next((i for i, (x, y) in enumerate(zip(first, second)) if quoted(x[1]) != quoted(y[1])),
                 min(len(first), len(second)))
    start = max(0, min(parts + 1, longest) - MAX_PASSES)
    return start, min(start + MAX_PASSES, longest)


def faulty(picture):
    """Returns {"black": cells, "magenta": cells} of a picture's grid, as sets."""
    cells = screenshots.grid(picture, [])
    return {"black": {i for i, c in enumerate(cells) if screenshots._black(c)},
            "magenta": {i for i, c in enumerate(cells) if screenshots._magenta(c)}}


def shown(entry):
    """Returns a pass without its pixels."""
    return {k: v for k, v in entry.items() if k != "picture"}


def alike(a, b):
    """Returns whether two passes draw at the same shape, so that a grid cell is the same place in both."""
    (w, h), (v, g) = a["picture"][:2], b["picture"][:2]
    return abs(w / h - v / g) <= SAME_SHAPE * w / h


def suspects(passes):
    """Returns, for the black and the magenta area of the last picture, the first pass of the unbroken run that shows it
    and the last pass before that one that does not. `also_in` lists earlier passes whose texture has the area and was
    not drawn over since: the fault may come from there when the clean pass drew something unrelated, such as a mask."""
    drawn = [p for p in passes if p["picture"]]
    out = []
    if not drawn:
        return out
    marks = {id(p): faulty(p["picture"]) for p in drawn}
    last = drawn[-1]
    same = [p for p in drawn if alike(p, last)]
    for problem in ("black", "magenta"):
        area = marks[id(last)][problem]
        if not area:
            continue
        first, clean, also, mended = last, None, [], set()
        for entry in reversed(same[:-1]):
            texture = (entry["target"], entry["format"], *entry["picture"][:2])
            if len(area & marks[id(entry)][problem]) < STAYS * len(area):
                clean = clean or entry
                mended.add(texture)
            elif clean is None:
                first = entry
            elif texture not in mended:
                also.insert(0, shown(entry))
        out.append({"problem": problem, "cells": screenshots._named(area), "cells_total": len(area), "area": area,
                    "first_pass": shown(first), "last_clean_pass": shown(clean) if clean else None,
                    **({"also_in": also[:MAX_ALSO]} if also else {})})
    return out


def changed(a, b):
    """Returns {"changed_share", "cells"} when two pictures differ, or None: a grid cell with a quarter of its samples
    changed, or over SAME of the whole picture."""
    if a[:2] != b[:2]:
        return {"changed_share": 1.0, "cells": []}
    cells = [i for i, (x, y) in enumerate(zip(screenshots.grid(a, []), screenshots.grid(b, [])))
             if x and screenshots.share_different(x, y) > screenshots.CELL_CHANGED]
    share = screenshots.share_different(screenshots.sample(a, []), screenshots.sample(b, []))
    if not cells and share <= screenshots.SAME:
        return None
    return {"changed_share": round(share, 4), "cells": screenshots._named(cells)}


def first_difference(good, bad):
    """Returns the first pass where two captures of the same frame part: `kind` is "structure" (another pass, size or
    format, or one more or fewer) or "picture" (with the `cells` that changed), or None when all are alike."""
    for a, b in zip(good, bad):
        if any(a[k] != b[k] for k in ("label", "size", "format")) or bool(a["picture"]) != bool(b["picture"]):
            return {"kind": "structure", "a": shown(a), "b": shown(b)}
        if a["picture"] and (how := changed(a["picture"], b["picture"])):
            return {"kind": "picture", "a": shown(a), "b": shown(b), **how}
    if len(good) != len(bad):
        longer = good if len(good) > len(bad) else bad
        extra = shown(longer[min(len(good), len(bad))])
        return {"kind": "structure", "a": extra if longer is good else None, "b": extra if longer is bad else None}
    return None


def tool_capture_passes(capture=None, a=None, b=None):
    """Names the render pass and the draw where a drawing fault appears in a .gputrace, by the picture each
    pass leaves (macOS 27, replays the capture on this Mac's GPU). With `capture`: the pass that first
    shows the black or magenta area of the last picture. With `a` (good) and `b` (bad), the same frame captured twice:
    the first pass that differs."""
    pair = a is not None or b is not None
    if pair == (capture is not None) or (pair and (a is None or b is None)):
        raise paths.ToolError("pass capture, or a and b")
    files = [paths.run_file(p) for p in ((a, b) if pair else (capture,))]
    for file in files:
        if file.suffix != ".gputrace" or not file.exists():
            raise paths.ToolError(f"no .gputrace at {file.name}")
    # gpudebug reads the target path from a command line of its own, which a space would split
    base = None if not re.search(r"\s", tempfile.gettempdir()) else "/tmp"
    end = time.monotonic() + BUDGET_S
    with tempfile.TemporaryDirectory(prefix="mtm-passes-", dir=base) as folder:
        folder = pathlib.Path(folder)
        if pair:
            with Session(files[0]) as good, Session(files[1]) as bad:
                first, second = listed(good, end), listed(bad, end)
                skipped, stop = span(first, second)
                later = max(len(first), len(second)) - stop
                both_go_on = min(len(first), len(second)) > stop
                first, second = first[skipped:stop], second[skipped:stop]
                total = len(first) + len(second)
                ours = read(good, first, folder, end, 0, total)
                theirs = read(bad, second, folder, end, len(first), total)
                if both_go_on:  # a depth-only pass in one of them leaves the lists uneven where they were cut
                    common = min(len(ours), len(theirs))
                    ours, theirs = ours[:common], theirs[:common]
                found = first_difference(ours, theirs)
                if found and found["kind"] == "picture":
                    found["first_draw"] = searched(draw_that_differs, good, bad, found["a"], found["b"], folder, end)
            unread = [p["pass"] for p in (*ours, *theirs) if "unread" in p]
            return {"same": found is None, "first_difference": found, "passes": [len(ours), len(theirs)],
                    **({"unread": unread} if unread else {}), **left(skipped),
                    **({"last_passes_left_out": later} if later else {})}
        with Session(files[0]) as session:
            found = listed(session, end)
            skipped = max(0, len(found) - MAX_PASSES)
            passes = read(session, found[skipped:], folder, end)
            if not any(p["picture"] for p in passes):
                # a capture made through D3DMetal asks for a depth format Apple silicon lacks: the passes are there
                why = f"; gpudebug could not replay it here: {session.refusal}" if passes and session.refusal else ""
                raise paths.ToolError(f"{files[0].name} has no render pass that keeps a colour picture{why}")
            found = suspects(passes)
            for suspect in found:
                suspect["first_draw"] = searched(draw_that_marks, session, suspect["first_pass"],
                                                 suspect["problem"], suspect.pop("area"), folder, end)
    return {"ok": not found, "suspects": found, "passes": [shown(p) for p in passes], **left(skipped),
            **({"hint": HINT} if found else {})}


def left(count):
    """Returns the note that the first `count` passes were not read, when there are any."""
    return {"first_passes_left_out": count} if count else {}
