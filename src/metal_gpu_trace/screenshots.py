"""Reviewing screenshots of a run: black, one flat colour, frozen or flickering frames, read with a PNG decoder of the
standard library (8-bit RGB or RGBA, not interlaced) that refuses oversized or lying files."""
import math
import os
import re
import stat
import struct
import zlib

from metal_gpu_trace import config, paths

STEP = 4  # pixels sampled per axis step: the statistics need no full scan
COMPARE_WINDOW = 4  # sampled pixels per SSIM window side
FLIP_REASON = "pip install metal-gpu-trace[visual] (Python 3.11 to 3.13)"
FLAT_SHARE = 0.999  # share of samples within FLAT_SPREAD of the first one that makes a frame flat
FLAT_SPREAD = 4
BLACK_MEAN = 8  # a flat frame whose first sample averages under this is black
THRESHOLD = 32  # a channel differing by more than this makes two pixels different
CHANGED = 0.05  # share of samples that must differ for two frames to count as different
SAME = 0.005  # share of samples at or under which two frames count as the same picture
MAX_FRAMES = 100
MAX_RECTS = 8
MAX_PIXELS = 8_500_000  # a 4K frame; the pure-Python decoder takes seconds per frame at this size
MAX_FILE_BYTES = 64 * 2**20
MAX_TOTAL_PIXELS = 12_000_000  # across one call: the decoder is pure Python and holds each frame's samples
SIGNATURE = b"\x89PNG\r\n\x1a\n"
GRID = 16  # cells per side for the grid checks
CELL_CHANGED = 0.25  # share of a cell's samples that must differ for the cell to count as changed
STABLE_CELLS = 0.85  # share of cells alike in the two neighbours before one frame's local change counts as flicker
MAGENTA_SHARE = 0.4  # near (255, 0, 255); a magenta-and-black checkerboard, the usual missing-texture fill, covers half a cell
BLACK_CELL = 0.9  # share of a cell's samples under BLACK_MEAN that makes it a black cell
SPREAD_FRAMES = 3  # frames in a row in which the black cells keep growing from the ones before
SPREAD_CELLS = 3  # black cells gained over those frames
MAX_LISTED = 8


def decode(data, name="image"):
    """Returns (width, height, channels, rows) of an 8-bit, non-interlaced RGB, RGBA or grey PNG, `rows` being one bytearray
    per row; grey comes back as RGB. Refuses, naming `name`, a file that is not such a PNG, is cut short, fails its checksums, declares more
    than MAX_PIXELS or holds more pixel data than its header says."""
    bad = lambda why: paths.ToolError(f"{name}: {why}")
    if not data.startswith(SIGNATURE):
        raise bad("not a PNG file")
    pos, header, idat, ended = len(SIGNATURE), None, bytearray(), False
    while pos < len(data) and not ended:
        if pos + 12 > len(data):
            raise bad("the PNG is cut short")
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        if pos + 12 + length > len(data):
            raise bad("the PNG is cut short")
        body = data[pos + 8:pos + 8 + length]
        if zlib.crc32(kind + body) != struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]:
            raise bad("the PNG fails its checksum")
        if kind == b"IHDR":
            if length != 13:
                raise bad("the PNG header is not 13 bytes")
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            if header is None:
                raise bad("the PNG has image data before its header")
            idat += body
        ended = kind == b"IEND"
        pos += 12 + length
    if not ended:
        raise bad("the PNG is cut short")
    if header is None or not idat:
        raise bad("the PNG has no header or no image data")
    width, height, depth, color, _, _, interlace = header
    if depth != 8 or interlace or color not in (0, 2, 6):
        raise bad(f"unsupported PNG (bit depth {depth}, colour type {color}, interlace {interlace}); "
                  "only 8-bit RGB, RGBA or grey without interlacing")
    if not width or not height or width * height > MAX_PIXELS:
        raise bad(f"the PNG declares {width} x {height} pixels; at most {MAX_PIXELS} are read")
    channels = {0: 1, 2: 3, 6: 4}[color]
    stride = width * channels
    expected = height * (stride + 1)
    inflater = zlib.decompressobj()
    try:
        raw = inflater.decompress(bytes(idat), expected + 1)
    except zlib.error:
        raise bad("the PNG's image data is corrupt") from None
    if len(raw) != expected or inflater.unconsumed_tail or not inflater.eof or inflater.unused_data:
        raise bad("the PNG's image data is not the size its header says")
    rows, prev = [], bytearray(stride)
    for y in range(height):
        kind = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if kind > 4:
            raise bad(f"the PNG has an unknown row filter ({kind})")
        unfilter(kind, line, prev, channels)
        rows.append(line)
        prev = line
    if channels == 1:
        channels, rows = 3, [bytearray(v for v in row for _ in range(3)) for row in rows]
    return width, height, channels, rows


def unfilter(kind, line, prev, channels):
    """Undoes PNG row filter `kind` on `line` in place, given the row above (`prev`)."""
    if kind == 0:
        return
    if kind == 2:
        line[:] = bytes((x + y) & 255 for x, y in zip(line, prev))
        return
    for i in range(len(line)):
        a = line[i - channels] if i >= channels else 0
        if kind == 1:
            line[i] = (line[i] + a) & 255
            continue
        b, c = prev[i], prev[i - channels] if i >= channels else 0
        if kind == 3:
            line[i] = (line[i] + (a + b) // 2) & 255
        else:
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255


def check_rects(rects):
    """Returns `rects` as a list of (x0, y0, x1, y1) fractions of the width and height, or raises ToolError."""
    if rects is None:
        return []
    ok = isinstance(rects, list) and len(rects) <= MAX_RECTS
    out = []
    for rect in rects if ok else []:
        ok = (isinstance(rect, list) and len(rect) == 4
              and all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 and math.isfinite(v)
                      for v in rect) and rect[0] < rect[2] and rect[1] < rect[3])
        if not ok:
            break
        out.append(tuple(float(v) for v in rect))
    if not ok:
        raise paths.ToolError(f"ignore_rects is up to {MAX_RECTS} rectangles [x0, y0, x1, y1], fractions from 0 to 1 "
                              "of the picture with x0 < x1 and y0 < y1")
    return out


def sample(frame, rects):
    """Returns the sampled (r, g, b) pixels of a decoded frame, those inside an ignored rectangle left out."""
    width, height, channels, rows = frame
    return [tuple(rows[y][x * channels:x * channels + 3])
            for y in range(0, height, STEP) for x in range(0, width, STEP)
            if not any(x0 * width <= x < x1 * width and y0 * height <= y < y1 * height for x0, y0, x1, y1 in rects)]


def share_different(a, b):
    """Returns the share of sample pairs where any channel differs by more than THRESHOLD."""
    return sum(any(abs(p - q) > THRESHOLD for p, q in zip(x, y)) for x, y in zip(a, b)) / len(a)


def single(pixels):
    """Returns "black", "uniform" or None for one frame's samples."""
    first = pixels[0]
    flat = sum(all(abs(p - q) <= FLAT_SPREAD for p, q in zip(px, first)) for px in pixels) / len(pixels)
    if flat < FLAT_SHARE:
        return None
    return "black" if sum(first) / 3 < BLACK_MEAN else "uniform"


def grid(frame, rects):
    """Returns GRID x GRID lists (row by row) of the sampled (r, g, b) pixels in each cell, ignored rectangles left out."""
    width, height, channels, rows = frame
    cells = [[] for _ in range(GRID * GRID)]
    for y in range(0, height, STEP):
        row, cell_row = rows[y], y * GRID // height * GRID
        for x in range(0, width, STEP):
            if not any(x0 * width <= x < x1 * width and y0 * height <= y < y1 * height for x0, y0, x1, y1 in rects):
                cells[cell_row + x * GRID // width].append(tuple(row[x * channels:x * channels + 3]))
    return cells


def _named(indexes):
    """Returns up to MAX_LISTED cells as [column, row]."""
    return [[i % GRID, i // GRID] for i in sorted(indexes)[:MAX_LISTED]]


def _magenta(cell):
    return bool(cell) and sum(r >= 240 and g <= 16 and b >= 240 for r, g, b in cell) / len(cell) >= MAGENTA_SHARE


def _black(cell):
    return bool(cell) and sum(max(px) < BLACK_MEAN for px in cell) / len(cell) >= BLACK_CELL


def _touches(i, cells):
    """True when cell i is one of `cells` or next to one of them (diagonals count)."""
    col, row = i % GRID, i // GRID
    return any((row + dy) * GRID + col + dx in cells for dy in (-1, 0, 1) for dx in (-1, 0, 1)
               if 0 <= row + dy < GRID and 0 <= col + dx < GRID)


def grid_findings(files, grids, sequence, flickered):
    """Returns magenta cells per frame and, for a sequence, local_flicker (one frame changes a few cells its
    neighbours agree on) and black_spread (black cells growing out of black cells, as a NaN spreads)."""
    findings = []
    for file, cells in zip(files, grids):
        hit = [i for i, cell in enumerate(cells) if _magenta(cell)]
        if hit:
            findings.append({"file": file.name, "problem": "magenta", "cells": _named(hit)})
    if not sequence or len(grids) < 3:
        return findings
    for k in range(1, len(grids) - 1):
        if files[k].name in flickered:
            continue
        prev, cur, nxt = grids[k - 1], grids[k], grids[k + 1]
        filled = [i for i in range(GRID * GRID) if prev[i]]
        alike = [i for i in filled if share_different(prev[i], nxt[i]) <= CHANGED]
        flips = [i for i in alike if share_different(prev[i], cur[i]) > CELL_CHANGED
                 and share_different(cur[i], nxt[i]) > CELL_CHANGED]
        if flips and len(alike) >= STABLE_CELLS * len(filled):
            findings.append({"file": files[k].name, "problem": "local_flicker", "cells": _named(flips)})
    black = [{i for i, cell in enumerate(cells) if _black(cell)} for cells in grids]
    filled = sum(bool(cell) for cell in grids[0])
    spreading = False
    for k in range(SPREAD_FRAMES, len(black)):
        window = black[k - SPREAD_FRAMES:k + 1]
        grows = all(a and a < b and all(_touches(i, a) for i in b - a) for a, b in zip(window, window[1:]))
        spreading = spreading and grows
        if grows and len(window[-1]) - len(window[0]) >= SPREAD_CELLS and len(window[-1]) < filled and not spreading:
            findings.append({"file": files[k].name, "problem": "black_spread", "cells": _named(window[-1] - window[0])})
            spreading = True
    return findings


def natural(name):
    """Returns a sort key that puts shot-2 before shot-10."""
    return [int(part) if re.fullmatch(r"[0-9]+", part) else part.lower() for part in re.split(r"([0-9]+)", name)]


def read_file(path):
    """Returns the bytes of a regular file of at most MAX_FILE_BYTES, never through a link, or raises ToolError."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        raise paths.ToolError(f"{path.name} cannot be opened (missing, a link or no permission)") from None
    try:
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise paths.ToolError(f"{path.name} is not a regular file")
            data = handle.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise paths.ToolError(f"{path.name} cannot be read") from None
    if len(data) > MAX_FILE_BYTES:
        raise paths.ToolError(f"{path.name} is over {MAX_FILE_BYTES // 2**20} MiB")
    return data


def files_of(path):
    """Returns the PNG files `path` names (one file, or the PNGs of a folder, not looking into folders below), in
    natural order, or raises ToolError."""
    where = paths.run_file(path)
    if where.is_dir():
        found = sorted((p for p in where.iterdir() if p.suffix.lower() == ".png" and p.is_file() and not p.is_symlink()),
                       key=lambda p: natural(p.name))
        if not found:
            raise paths.ToolError("no PNG files in that folder")
        if len(found) > MAX_FRAMES:
            raise paths.ToolError(f"at most {MAX_FRAMES} screenshots are read at once")
        return found
    if where.suffix.lower() != ".png" or not where.is_file():
        raise paths.ToolError("path is a PNG file or a folder of PNG files in a readable folder")
    return [where]


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def encode_png(width, height, rgb_rows):
    """Encodes an 8-bit RGB PNG from a sequence of `height` rows of `width * 3` bytes."""
    raw = bytearray()
    for row in rgb_rows:
        raw.append(0)
        raw += row
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return SIGNATURE + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(bytes(raw))) + _chunk(b"IEND", b"")


def _load_flip():
    """Imports numpy before flip_evaluator; importing flip_evaluator without numpy aborts the process."""
    try:
        import numpy
        import flip_evaluator
    except Exception:
        return None, None
    return numpy, flip_evaluator


def _to_rgb_float(frame, np):
    width, height, channels, rows = frame
    arr = np.frombuffer(b"".join(rows), dtype=np.uint8).reshape((height, width, channels))
    if channels == 4:
        arr = arr[:, :, :3]
    return arr.astype(np.float32) / 255.0


def _in_rects(x, y, width, height, rects):
    return any(x0 * width <= x < x1 * width and y0 * height <= y < y1 * height for x0, y0, x1, y1 in rects)


def ssim_sampled(test_frame, ref_frame, rects=(), step=STEP):
    """Returns (mean_ssim, worst_ssim, worst_rect) over non-overlapping windows of sampled Rec.601 luminance."""
    width, height, t_ch, t_rows = test_frame
    _, _, r_ch, r_rows = ref_frame
    xs = list(range(0, width, step))
    ys = list(range(0, height, step))
    win = COMPARE_WINDOW
    c1, c2 = (0.01 * 255.0) ** 2, (0.03 * 255.0) ** 2
    scores = []
    worst_score = 2.0
    worst_rect = [0.0, 0.0, 0.0, 0.0]
    for wy in range(0, len(ys), win):
        y_slice = ys[wy:wy + win]
        for wx in range(0, len(xs), win):
            x_slice = xs[wx:wx + win]
            n = 0
            sx = sy = sxx = syy = sxy = 0.0
            for y in y_slice:
                t_row, r_row = t_rows[y], r_rows[y]
                for x in x_slice:
                    if rects and _in_rects(x, y, width, height, rects):
                        continue
                    ti, ri = x * t_ch, x * r_ch
                    lx = 0.299 * t_row[ti] + 0.587 * t_row[ti + 1] + 0.114 * t_row[ti + 2]
                    ly = 0.299 * r_row[ri] + 0.587 * r_row[ri + 1] + 0.114 * r_row[ri + 2]
                    sx += lx
                    sy += ly
                    sxx += lx * lx
                    syy += ly * ly
                    sxy += lx * ly
                    n += 1
            if not n:
                continue
            mx, my = sx / n, sy / n
            vx = max(0.0, sxx / n - mx * mx)
            vy = max(0.0, syy / n - my * my)
            cov = sxy / n - mx * my
            score = ((2.0 * mx * my + c1) * (2.0 * cov + c2)) / ((mx * mx + my * my + c1) * (vx + vy + c2))
            scores.append(score)
            if score < worst_score:
                worst_score = score
                x0 = x_slice[0] / width
                y0 = y_slice[0] / height
                x1 = min(1.0, (x_slice[-1] + step) / width)
                y1 = min(1.0, (y_slice[-1] + step) / height)
                worst_rect = [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]
    if not scores:
        return 1.0, 1.0, [0.0, 0.0, 0.0, 0.0]
    return round(sum(scores) / len(scores), 4), round(worst_score, 4), worst_rect


def _pair_files(path_files, path_is_dir, ref_files, ref_is_dir):
    if not path_is_dir and not ref_is_dir:
        return [(path_files[0], ref_files[0])], []
    ref_by_name = {f.name: f for f in ref_files}
    test_names = {f.name for f in path_files}
    pairs, unmatched = [], []
    for f in path_files:
        if f.name in ref_by_name:
            pairs.append((f, ref_by_name[f.name]))
        else:
            unmatched.append(f.name)
    for r in ref_files:
        if r.name not in test_names:
            unmatched.append(r.name)
    unmatched.sort(key=natural)
    return pairs, unmatched


def _save_flip_map(stem, error_map, np):
    # flip_evaluator returns the map already colour-coded (height x width x 3); a single-channel map is spread to RGB.
    rgb = (np.clip(error_map, 0.0, 1.0) * 255.0).astype(np.uint8)
    if rgb.ndim == 2:
        rgb = np.repeat(rgb[:, :, None], 3, axis=2)
    height, width = rgb.shape[:2]
    rows = [rgb[y].tobytes() for y in range(height)]
    return _write_diff(f"{stem}-flip.png", encode_png(width, height, rows))


def _write_diff(name, data):
    """Writes `data` as METAL_TRACE_OUT/diffs/`name` and returns its relative path."""
    target = config.OUT / "diffs"
    if os.path.islink(target):
        raise paths.ToolError("METAL_TRACE_OUT/diffs is a link; remove it to save diff maps")
    target.mkdir(parents=True, exist_ok=True)
    # an exclusive temporary name, never through a link, renamed over the old map: two calls never mix their bytes,
    # and a link left at the map's name is replaced rather than followed
    temporary = target / f".{name}.{os.urandom(4).hex()}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o666)
    try:
        with os.fdopen(descriptor, "wb") as out:
            out.write(data)
        os.replace(temporary, target / name)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return f"diffs/{name}"


def tool_screenshots_check(path, sequence=False, ignore_rects=None, reference=None, save_diff=False, min_ssim=None,
                           grid_cells=False):
    """Flags black or flat screenshots and, with `sequence` (frames of one run in name order), frozen and flicker.
    `grid_cells` adds hints with their `cells` [column, row]: magenta (missing texture), local_flicker, black_spread.
    `reference` (PNG or folder, paired by name) adds per pair `ssim_sampled`, `worst_ssim`/`worst_rect` (most changed
    block) and `flip_mean` ([visual] extra); `min_ssim` makes pairs below it `changed`. Reads 100 PNGs at most in
    METAL_TRACE_OUT or METAL_TRACE_READ, writes only with save_diff. Checks a run drew, or drew as before; timing:
    perf_diagnose; Wine draws nothing: wine_log_census. Returns {"frames", "ok", "findings"}, + "pairs", "flip",
    "unmatched"."""
    rects = check_rects(ignore_rects)
    if not isinstance(sequence, bool):
        raise paths.ToolError("sequence is true or false")
    if not isinstance(save_diff, bool):
        raise paths.ToolError("save_diff is true or false")
    if not isinstance(grid_cells, bool):
        raise paths.ToolError("grid_cells is true or false")
    if min_ssim is not None and (
        isinstance(min_ssim, bool) or not isinstance(min_ssim, (int, float)) or not math.isfinite(min_ssim)
        or not 0 <= min_ssim <= 1
    ):
        raise paths.ToolError("min_ssim is a number from 0 to 1")
    where = paths.run_file(path)
    files = files_of(path)
    decoded_by_name, frames, sizes, total = {}, [], set(), 0
    for file in files:
        decoded = decode(read_file(file), file.name)
        total += decoded[0] * decoded[1]
        if total > MAX_TOTAL_PIXELS:
            raise paths.ToolError(f"{file.name}: at most {MAX_TOTAL_PIXELS} pixels are read in one call; check fewer or smaller screenshots")
        sizes.add(decoded[:2])
        decoded_by_name[file.name] = decoded
        frames.append(sample(decoded, rects))
    if sequence and len(sizes) > 1:
        raise paths.ToolError("the screenshots of a sequence share one size; these do not")
    findings = []
    for file, pixels in zip(files, frames):
        problem = single(pixels) if pixels else "nothing_to_check"
        if problem:
            findings.append({"file": file.name, "problem": problem})
    if sequence and all(frames) and len(frames) >= 3:
        diffs = [share_different(a, b) for a, b in zip(frames, frames[1:])]
        run = 0
        for i, d in enumerate(diffs):
            run = run + 1 if d <= SAME else 0
            if run == 2:
                findings.append({"file": files[i - 1].name, "problem": "frozen"})
        for i in range(1, len(frames) - 1):
            if diffs[i - 1] > CHANGED and diffs[i] > CHANGED and share_different(frames[i - 1], frames[i + 1]) <= SAME:
                findings.append({"file": files[i].name, "problem": "flicker"})
    if grid_cells:
        flickered = {f["file"] for f in findings if f["problem"] == "flicker"}
        grids = [grid(decoded_by_name[file.name], rects) for file in files]
        findings += grid_findings(files, grids, sequence and len(sizes) == 1, flickered)
    result = {"frames": len(files), "ok": not findings, "findings": findings}
    if reference is None:
        return result
    ref_where = paths.run_file(reference)
    ref_files = files_of(reference)
    paired, unmatched = _pair_files(files, where.is_dir(), ref_files, ref_where.is_dir())
    np, flip_mod = _load_flip()
    flip_info = {"available": True} if flip_mod is not None else {"available": False, "reason": FLIP_REASON}
    samples_by_name = {f.name: px for f, px in zip(files, frames)}
    pairs_out = []
    for test_file, ref_file in paired:
        test_dec = decoded_by_name[test_file.name]
        ref_dec = decode(read_file(ref_file), ref_file.name)
        total += ref_dec[0] * ref_dec[1]
        if total > MAX_TOTAL_PIXELS:
            raise paths.ToolError(f"{ref_file.name}: at most {MAX_TOTAL_PIXELS} pixels are read in one call; check fewer or smaller screenshots")
        if test_dec[:2] != ref_dec[:2]:
            raise paths.ToolError(
                f"{test_file.name}: size {test_dec[0]}x{test_dec[1]} differs from reference {ref_dec[0]}x{ref_dec[1]}"
            )
        ssim_val, worst_ssim, worst_rect = ssim_sampled(test_dec, ref_dec, rects)
        test_px = samples_by_name[test_file.name]
        ref_px = sample(ref_dec, rects)
        changed = round(share_different(test_px, ref_px), 4) if test_px else 0.0
        entry = {
            "file": test_file.name,
            "ssim_sampled": ssim_val,
            "worst_ssim": worst_ssim,
            "flip_mean": None,
            "changed_share": changed,
            "worst_rect": worst_rect,
        }
        if min_ssim is not None and (ssim_val < min_ssim or worst_ssim < min_ssim):
            findings.append({"file": test_file.name, "problem": "changed"})
        if flip_mod is not None:
            ref_arr = _to_rgb_float(ref_dec, np)
            test_arr = _to_rgb_float(test_dec, np)
            width, height = test_dec[:2]
            for x0, y0, x1, y1 in rects:
                test_arr[int(y0 * height):int(y1 * height), int(x0 * width):int(x1 * width)] = (
                    ref_arr[int(y0 * height):int(y1 * height), int(x0 * width):int(x1 * width)]
                )
            error_map, mean, _ = flip_mod.evaluate(ref_arr, test_arr, "LDR")
            entry["flip_mean"] = round(float(mean), 4)
            if save_diff:
                entry["flip_map"] = _save_flip_map(test_file.stem, error_map, np)
        pairs_out.append(entry)
    result["ok"] = not findings
    result["pairs"] = pairs_out
    result["flip"] = flip_info
    result["unmatched"] = unmatched
    return result
