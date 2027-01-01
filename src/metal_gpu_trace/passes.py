"""The GPU time of each pass of a recording, read from its tables file: ranked for one run, paired between two."""
import collections
import contextlib
import os
import re
import sqlite3

from metal_gpu_trace import paths, tabledb


@contextlib.contextmanager
def tables_file(db):
    """Opens the tables file `db` read-only; its errors (a link, a damaged file) are ToolErrors that never name a path."""
    try:
        conn = tabledb.connect(db)
    except ValueError as error:
        raise paths.ToolError(str(error)) from None
    try:
        yield conn
    except sqlite3.Error:
        raise paths.ToolError(f"{db.name} cannot be read; record the run again") from None
    finally:
        conn.close()


PASS_OWNER = re.compile(r"\s*(\([^()]*\(\d+\)\)\s*)?0x[0-9a-fA-F]+\s*$")  # "   (Game (42)) 0x27a1" after a pass's own name


NUMBERED_BUFFER = re.compile(r"Command Buffer \d+")  # the names Instruments gives what the program did not name
NUMBERED_ENCODER = re.compile(r"(\w+ )+Command \d+")
STEADY_BUFFER = 0.1  # of the frames: a command buffer seen in fewer is not followed from one frame to the next
KINDS_MAX = 200  # kinds of command buffer that others are compared with, so a run where every frame differs stays quick


def buffer_kinds(frames_of):
    """Returns {contents: contents it counts as} from {contents: the frames that have it}. A command buffer that gains or
    loses passes at its end is still the same one: it counts as the most common contents that begin as it does, share more
    than half of the passes and are not in the same frames, since two in one frame are two buffers."""
    kinds, kind_of = {}, {}
    for shape, frames in sorted(frames_of.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        for kind, taken in kinds.items():
            short, long = sorted((shape, kind), key=len)
            if (long[:len(short)] == short and 2 * (len(short) - 1) > len(long) - 1  # the first item is the buffer's name
                    and len(taken & frames) <= 0.1 * len(frames)):
                kind_of[shape] = kind
                taken |= frames
                break
        else:
            kind_of[shape] = shape
            if len(kinds) < KINDS_MAX:
                kinds[shape] = set(frames)
    return kind_of


def pass_places(encoders, left_out):
    """Returns {encoder id: (place, passes in its command buffer)} for the encoders Instruments names by number. The number
    of a command buffer moves when another one appears before it, so a place is the kind of buffer (`buffer_kinds`), which
    of that kind in the frame it is, and the encoder's position in it. A kind in fewer than STEADY_BUFFER of the frames is
    left out."""
    buffers, seen = {}, set()
    for frame, buffer, buffer_label, encoder, label in encoders:
        if all(type(v) is int for v in (frame, buffer, encoder)) and frame not in left_out and encoder not in seen:
            seen.add(encoder)
            buffers.setdefault((frame, buffer), []).append((encoder, label or "", buffer_label or ""))
    shapes, frames_of = {}, collections.defaultdict(set)
    for (frame, buffer), held in buffers.items():
        shape = (NUMBERED_BUFFER.sub("Command Buffer", held[0][2]), *(label for _, label, _ in held))
        shapes[frame, buffer] = shape
        frames_of[shape].add(frame)
    kind_of, kind_frames = buffer_kinds(frames_of), collections.defaultdict(set)
    for shape, frames in frames_of.items():
        kind_frames[kind_of[shape]] |= frames
    total, before, places = len({frame for frame, _ in buffers}), collections.Counter(), {}
    for (frame, buffer), held in buffers.items():  # in the order the program made them
        kind = kind_of[shapes[frame, buffer]]
        nth = before[frame, kind]
        before[frame, kind] += 1
        if len(kind_frames[kind]) < STEADY_BUFFER * total:
            continue
        for position, (encoder, label, buffer_label) in enumerate(held):
            if NUMBERED_BUFFER.fullmatch(buffer_label) or NUMBERED_ENCODER.fullmatch(label):
                places[encoder] = (kind, nth, position), len(kind) - 1
    return places


def of_run(run, summary):
    """Returns ({(place, channel): {frame: GPU ns}}, {place: its usual name}, frames with work) of the program of the saved
    macOS recording `run`. A place is (name, None) for a pass the program named, else what `pass_places` says."""
    process, gpu = (summary.get(k) if isinstance(summary.get(k), dict) else {} for k in ("process", "gpu"))
    pid = str(process.get("pid"))
    db = tabledb.path_for(paths.trace_path(run))
    if not os.path.lexists(db):
        raise paths.ToolError(f"{db.name} is not there: passes come from the tables file, which a macOS recording leaves "
                              "(not a Windows one, one made with --no-tables or one older than that file); record it again")
    if not (pid.isascii() and pid.isdigit()):
        raise paths.ToolError(f"{run} does not say which process it recorded; record it again")
    stalled = gpu.get("unpresented") if isinstance(gpu.get("unpresented"), dict) else {}
    left_out = {f for f in stalled.get("frames") or () if type(f) is int} if isinstance(stalled.get("frames"), list) else set()
    found, names, frames = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter), set()
    with tables_file(db) as conn:
        try:
            places = pass_places(tabledb.encoders(conn, int(pid)), left_out)
            for frame, label, channel, ns, encoder in tabledb.gpu_work(conn, int(pid)):
                if type(frame) is int and type(ns) is int and frame not in left_out:
                    frames.add(frame)
                    name = PASS_OWNER.sub("", label or "") or "?"
                    place = places.get(encoder, (name, None))
                    names[place][name] += 1
                    found[place, channel or "?"][frame] += ns
        except (ValueError, OverflowError) as error:
            raise paths.ToolError(f"{run}: {error}") from None
    if not sum(sum(per.values()) for per in found.values()):
        raise paths.ToolError(f"{run} has no GPU work of its program in {db.name}")
    called = {place: min(seen, key=lambda name: (-seen[name], name)) for place, seen in names.items()}
    return found, called, len(frames)


ROWS = 10  # paired passes listed, the largest changes first
UNPAIRED_ROWS = 5
UNPAIRED_SHARE = 0.01  # of its run's GPU time: less than this is not listed as a pass only one run has
NAMES_DIFFER = 50  # under this paired share the two runs do not name or arrange their passes alike


def compare(a, sa, b, sb):
    """Returns the passes of two saved recordings side by side: a pass the program named is paired by its name, another by
    its place (`pass_places`). What has no pair is listed apart, never guessed. `not_compared` says why when a run cannot
    be read."""
    try:
        runs = [of_run(run, summary) for run, summary in ((a, sa), (b, sb))]
    except paths.ToolError as error:
        return {"not_compared": str(error)}
    (found_a, called_a, frames_a), (found_b, called_b, frames_b) = runs

    def per_frame(found, frames):
        return {key: sum(per.values()) / frames / 1e6 for key, per in found.items()}

    ms_a, ms_b = per_frame(found_a, frames_a), per_frame(found_b, frames_b)
    both = ms_a.keys() & ms_b.keys()

    def row(key, called, **numbers):
        place, channel = key
        return {"pass": called[place], **({"buffer_passes": place[1]} if place[1] else {}), "channel": channel, **numbers}

    changed = sorted(both, key=lambda k: (-abs(ms_b[k] - ms_a[k]), called_a[k[0]], k[1]))
    out = {"paired_share_pct": round(100 * sum(ms_a[k] + ms_b[k] for k in both) / (sum(ms_a.values()) + sum(ms_b.values())), 1),
           "paired": [row(k, called_a, ms_per_frame_a=round(ms_a[k], 3), ms_per_frame_b=round(ms_b[k], 3),
                          ms_per_frame_change=round(ms_b[k] - ms_a[k], 3)) for k in changed[:ROWS]]}
    for name, ms, called in (("only_a", ms_a, called_a), ("only_b", ms_b, called_b)):
        alone = sorted((k for k in ms.keys() - both if ms[k] >= UNPAIRED_SHARE * sum(ms.values())),
                       key=lambda k: (-ms[k], called[k[0]], k[1]))
        out[name] = [row(k, called, ms_per_frame=round(ms[k], 3)) for k in alone[:UNPAIRED_ROWS]]
    if out["paired_share_pct"] < NAMES_DIFFER:
        out["note"] = ("most of the GPU time has no pair: the two runs name or arrange their passes differently (another "
                       "API, layer or program), so compare their totals")
    return out
