"""Watching the window of a running program (macOS): a picture of it every fraction of a second, judged as it is taken,
so a drawing fault is named while it is on screen, and so is a program that stops drawing. The pictures of a finding
are kept, and a few of the whole watch for the faults no rule here can see."""
import json
import math
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

from metal_gpu_trace import config, disk_io, paths, perf_report_host, preflight, recording, screenshots, window_state

EVERY_S = 0.5
MIN_EVERY_S, MAX_EVERY_S = 0.25, 10  # taking, shrinking and reading one picture costs about 0.2 s
SECONDS = 20
MAX_SECONDS = 600
SIDE = 640  # the longest side judged: the decoder is pure Python and must keep up with the clock
TITLE_BAR = 32  # points at the top left out: a title bar would keep a black picture from counting as black
EDGE = 0.01  # share left out at the other sides: the window's border line and round corners
SIDES = ((0, 0, EDGE, 1), (1 - EDGE, 0, 1, 1), (0, 1 - EDGE, 1, 1))
STILL_S = 5  # an unchanged picture this long is noted, not a finding: a menu looks the same as a hang
MAX_FINDINGS = 50
MAX_KEPT = 20
STEADY_S = 5  # a program with new GPU work at every reading for this long was drawing by itself, not on demand
STOPPED_S = 5  # and stopped when it then gives none for this long
SAMPLES = 4  # pictures kept of every watch, faults or not
SAMPLE_SIDE = 1280
LOST = 3  # tries in a row without a picture before the window counts as gone
# lists the windows on screen of the given pids: the ordinary ones, or those at a higher level when there is none, as
# window_state.JXA does; needs no permission
JXA = """
ObjC.import('CoreGraphics');
function run(argv) {
  const pids = argv.map(Number);
  const read = opt => ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(opt, 0))) || [];
  const all = read($.kCGWindowListOptionOnScreenOnly);
  const owned = w => pids.includes(w.kCGWindowOwnerPID);
  const plain = all.some(w => owned(w) && w.kCGWindowLayer === 0 && w.kCGWindowBounds.Width >= 64 && w.kCGWindowBounds.Height >= 64);
  return JSON.stringify(all.filter(w => owned(w) && (plain ? w.kCGWindowLayer === 0 : w.kCGWindowLayer >= 0))
    .map(w => [w.kCGWindowNumber, w.kCGWindowBounds.Width, w.kCGWindowBounds.Height, w.kCGWindowOwnerPID]));
}
"""
NO_PICTURE = ("the window could not be pictured: allow Screen Recording for the app that runs this (System Settings, "
              "Privacy & Security), then start it again")
NOT_JUDGED = ("deformed, missing or misplaced objects and wrong colours are not detected: look at the pictures in samples, "
              "best beside those of a good run")
STATES = {
    "not_running": "the program is not running",
    "screen_locked": "the screen is locked",
    "no_window": "the program is running but has no window",
    "offscreen": "its window is hidden, minimized or on another Space",
}
STOPPED_HINT = ("stopped_drawing: the program gave the GPU no work; window_state says how its window was then. A loading "
                "screen or a program that draws only when something changes does the same: compare to_s and the picture")
HINT = ("loading, fades, cuts and blinking interface look the same as faults: look at the saved pictures, and leave "
        "blinking areas out with ignore_rects")


class Judge:
    """Judges the pictures of one window as they come: feed() returns the findings that start with each."""

    def __init__(self, rects=()):
        self.rects = list(rects)
        self.last = []  # the last three (seconds, samples, grid, problems seen in that picture alone)
        self.size = None
        self.open = {}  # problem -> its finding, while it lasts
        self.findings, self.dropped = [], 0
        self.still, self.since = [], None  # [from, to] of each long unchanged stretch, and when the current one began

    def leave_out(self, rects):
        """Changes the areas left out; the pictures before do not compare with the ones that follow."""
        self.rects, self.last = list(rects), []

    def feed(self, seconds, picture):
        """Takes a decoded picture; returns the findings that begin. A flicker is known one picture late: its
        `from_s` is the time of the picture that differed."""
        if self.size != picture[:2]:  # resized: its pictures do not compare with the ones before
            self.size, self.last = picture[:2], []
        pixels = screenshots.sample(picture, self.rects)
        if not pixels:
            raise paths.ToolError("ignore_rects leaves nothing of the window to check")
        cells = screenshots.grid(picture, self.rects)
        new, now = [], {}
        if flat := screenshots.single(pixels):
            now[flat] = None
        if magenta := [i for i, cell in enumerate(cells) if screenshots._magenta(cell)]:
            now["magenta"] = screenshots._named(magenta)
        for problem in [p for p in self.open if p not in now]:
            del self.open[problem]
        for problem, where in now.items():
            if problem in self.open:
                self.open[problem]["to_s"] = seconds
            else:
                new.append(self._add(problem, seconds, where))
                self.open[problem] = new[-1]
        self._note_still(seconds, pixels)
        self.last = [*self.last, (seconds, pixels, cells, set(now))][-3:]
        if len(self.last) == 3 and (flicker := self._flicker()):
            new.append(self._add(flicker[0], self.last[1][0], flicker[1]))
        return self.add(new)

    def add(self, new):
        """Keeps the findings of `new` that fit in MAX_FINDINGS, counts the rest and returns those kept."""
        kept = new[:MAX_FINDINGS - len(self.findings)]
        self.findings += kept
        self.dropped += len(new) - len(kept)
        return kept

    @staticmethod
    def _add(problem, seconds, where):
        return {"problem": problem, "from_s": seconds, "to_s": seconds, **({"cells": where} if where else {})}

    def _flicker(self):
        """Returns (problem, cells) when the middle one of the last three pictures differs from two that agree."""
        (_, a, ga, before), (_, b, gb, there), (_, c, gc, _) = self.last
        # a black, flat or magenta area that comes or goes is a finding already; without this, a good picture between
        # two black ones would be the flicker
        if there != before:
            return None
        different = screenshots.share_different
        if different(a, c) <= screenshots.SAME and min(different(a, b), different(b, c)) > screenshots.CHANGED:
            return "flicker", None
        names = [pathlib.PurePath(str(i)) for i in range(3)]
        local = [f for f in screenshots.grid_findings(names, [ga, gb, gc], True, set())
                 if f["problem"] == "local_flicker"]
        return ("local_flicker", local[0]["cells"]) if local else None

    def _note_still(self, seconds, pixels):
        """Notes a stretch of STILL_S or more in which the picture did not change."""
        if not self.last or screenshots.share_different(self.last[-1][1], pixels) > screenshots.SAME:
            self.since = None
            return
        if self.since is None:
            self.since = self.last[-1][0]
        if seconds - self.since < STILL_S:
            return
        if self.still and self.still[-1][0] == self.since:
            self.still[-1][1] = seconds
        elif len(self.still) < MAX_FINDINGS:
            self.still.append([self.since, seconds])


class Pulse:
    """Tells a program that stopped drawing from a still picture: a menu that stands still keeps giving the GPU work."""

    def __init__(self, pid=None, pids=()):
        self.pid, self.pids, self.own = pid, set(pids), False
        self._forget()

    def _forget(self):
        self.last = self.at = self.steady_from = None  # the last time stamp, when it was read, since when at every reading
        self.paused = True
        self.finding = None

    def read(self):
        """Returns last_gpu_work of the window's own `pid` or, until it has any, of all of `pids`: a helper may draw for
        the program, but a launcher that matches the same text must not hide that the program stopped."""
        own = perf_report_host.last_gpu_work({self.pid})
        if own is not None and not self.own:
            self.own = True
            self._forget()
        return own if self.own else perf_report_host.last_gpu_work(self.pids)

    def feed(self, seconds, stamp):
        """Takes what read() answers (None: unknown); returns the finding when one begins."""
        if stamp is None:
            return None
        if self.last is None:
            self.last = stamp
            return None
        if stamp > self.last:  # it falls when the program lets its newest queue go, which is no work
            if self.paused:
                self.steady_from = seconds
            self.last, self.at, self.finding, self.paused = stamp, seconds, None, False
            return None
        self.paused = True
        if self.finding:
            self.finding["to_s"] = seconds
        elif self.at is not None and seconds - self.at >= STOPPED_S and self.at - self.steady_from >= STEADY_S:
            self.finding = {"problem": "stopped_drawing", "from_s": self.at, "to_s": seconds}
            return self.finding
        return None


def state_of(pids):
    """Returns how the program and its window are now: a key of STATES, `covered`, `onscreen`, or None when unknown."""
    if not any(map(preflight.process_alive, pids)):
        return "not_running"
    if perf_report_host.screen_locked():
        return "screen_locked"
    found = window_state.snapshot(pids)
    return window_state.classify(found, set(pids))[0] if found else None


def window_of(pids):
    """Returns [window id, width, height, pid] of the largest window on screen of `pids` (in points), or None."""
    try:
        raw = subprocess.run(["osascript", "-l", "JavaScript", "-e", JXA, *map(str, pids)], capture_output=True,
                             text=True, timeout=10).stdout
        found = [w for w in json.loads(raw) if min(w[1], w[2]) >= window_state.MIN_SIDE]
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return max(found, key=lambda w: w[1] * w[2], default=None)


def shoot(window, target):
    """Saves a picture of `window` as `target`, also when other windows cover it; returns whether it did."""
    try:
        subprocess.run(["screencapture", "-x", "-o", f"-l{window}", str(target)], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return target.is_file() and target.stat().st_size > 0


def small(path, side=SIDE):
    """Returns the PNG at `path` decoded, shrunk first (with macOS's sips) when it is longer than `side`."""
    data = screenshots.read_file(path)
    if len(data) > 24 and max(int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")) > side:
        shrunk = path.with_name(f"{path.stem}.small.png")
        try:
            subprocess.run(["sips", "-Z", str(side), str(path), "--out", str(shrunk)], capture_output=True, timeout=30)
            data = screenshots.read_file(shrunk)
        except (OSError, subprocess.SubprocessError):
            raise paths.ToolError(f"{path.name} cannot be shrunk with sips") from None
        finally:
            shrunk.unlink(missing_ok=True)
    return screenshots.decode(data, path.name)


def pids_of(program):
    """Returns the pids `program` (a pid, or text of a command line) names, this process and its parent left out."""
    if isinstance(program, int) or str(program).isdigit():
        return [int(program)]
    found = disk_io.matching_pids(program)
    if found is None:
        raise paths.ToolError("the process list (ps) could not be read; try again")
    return [pid for pid in found if pid not in (os.getpid(), os.getppid())]


def check(program, seconds, every_s):
    """Refuses a watch that cannot run, before anything starts."""
    if sys.platform != "darwin":
        raise paths.ToolError("watching a window needs macOS")
    if isinstance(program, bool) or not isinstance(program, (int, str)) or not str(program).strip():
        raise paths.ToolError("name the program: its pid, or text of its command line such as Game.exe")
    for name, value, low, high in (("seconds", seconds, 1, MAX_SECONDS),
                                   ("every_s", every_s, MIN_EVERY_S, MAX_EVERY_S)):
        number = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        if not number or not low <= value <= high:
            raise paths.ToolError(f"{name} is a number from {low} to {high}")


def _ready(folder):
    """Makes `folder`, unless it would be written through a link."""
    if os.path.islink(folder.parent):
        raise paths.ToolError(f"METAL_TRACE_OUT/{folder.parent.name} is a link; remove it to save pictures")
    folder.mkdir(parents=True, exist_ok=True)


def _sample(picture, seconds, folder):
    """Saves `picture` in `folder`, shrunk when it is longer than SAMPLE_SIDE, and returns its name under the runs
    folder, None when sips fails."""
    _ready(folder)
    target = folder / f"{seconds:07.2f}-sample.png"
    head = picture.read_bytes()[16:24]
    if max(int.from_bytes(head[:4], "big"), int.from_bytes(head[4:], "big")) <= SAMPLE_SIDE:  # sips would enlarge it
        shutil.copyfile(picture, target)
        return f"{folder.parent.name}/{folder.name}/{target.name}"
    try:
        subprocess.run(["sips", "-Z", str(SAMPLE_SIDE), str(picture), "--out", str(target)], capture_output=True,
                       timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return f"{folder.parent.name}/{folder.name}/{target.name}" if target.is_file() else None


def _keep(finding, picture, folder, kept):
    """Copies the picture of `finding` into `folder` and names it in the finding, up to MAX_KEPT."""
    if len(kept) >= MAX_KEPT:
        return
    _ready(folder)
    name = f"{finding['from_s']:07.2f}-{finding['problem']}.png"
    shutil.copyfile(picture, folder / name)
    kept.append(name)
    finding["file"] = f"{folder.parent.name}/{folder.name}/{name}"


def watch(program, seconds=SECONDS, every_s=EVERY_S, ignore_rects=None, tell=lambda finding: None,
          started=lambda pid, width, height: None):
    """Watches the largest window of `program` for `seconds`, calling tell(finding) as each finding begins, and returns
    {"pid", "pictures", "ok", "findings", "still", "ended", "samples", "not_judged", "gpu_idle_s"}. It neither starts nor
    stops the program. `ended` is "time", "window_gone" (with `window_state`, why) or "cancelled"; `gpu_idle_s` is how
    long ago the program last gave the GPU work, None when unknown."""
    check(program, seconds, every_s)
    rects = screenshots.check_rects(ignore_rects)
    pids = pids_of(program)
    window = window_of(pids) if pids else None
    if window is None:
        why = STATES.get(state_of(pids), "it may be hidden, minimized or on another Space")
        raise paths.ToolError(f"no window on screen for that program: {why}")
    pid, (width, height) = window[3], window[1:3]
    started(pid, width, height)
    judge, pulse, size, why = Judge(), Pulse(pid, pids), None, NO_PICTURE
    folder = config.OUT / "live" / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    shots, kept, samples, taken, pictures, lost, ended = [], [], [], 0, 0, 0, "time"
    seen_at = sampled_at = None
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="mtm-live-") as temporary:
        while (now := time.monotonic() - start) < seconds:
            if recording.cancelled():
                ended = "cancelled"
                break
            shot = pathlib.Path(temporary) / f"{taken}.png"
            taken += 1
            picture = None
            if shoot(window[0], shot):
                try:
                    picture = small(shot)
                except paths.ToolError as error:  # one bad file must not cost the findings so far
                    why = str(error)
            if picture:
                lost, pictures = 0, pictures + 1
                if size != (size := shot.read_bytes()[16:24]):  # the size of the PNG before it was shrunk
                    window = window_of([pid]) or window
                    judge.leave_out([*rects, (0, 0, 1, min(TITLE_BAR / window[2], 0.5)), *SIDES])
                shots.append(shot)
                seen_at = now
                if len(samples) < SAMPLES - 1 and now >= len(samples) * seconds / (SAMPLES - 1):
                    samples.append(_sample(shot, now, folder))
                    sampled_at = now
                for finding in judge.feed(round(now, 2), picture):
                    late = finding["problem"].endswith("flicker")  # known once the next picture is in
                    _keep(finding, shots[-2] if late else shot, folder, kept)
                    tell(finding)
                while len(shots) > 2:
                    shots.pop(0).unlink(missing_ok=True)
            else:
                shot.unlink(missing_ok=True)
                lost += 1
                window = window_of([pid]) or window  # a program may make its window again
                if lost >= LOST:
                    ended = "window_gone"
                    break
            if (finding := pulse.feed(round(now, 2), pulse.read())) and judge.add([finding]):
                finding["window_state"] = state_of([pid])
                if picture:
                    _keep(finding, shot, folder, kept)
                tell(finding)
            recording.progress(min(now, seconds), seconds, f"{len(judge.findings)} findings")
            time.sleep(max(0.0, start + now + every_s - time.monotonic()))
        if seen_at != sampled_at:  # the last picture, whatever ended the watch
            samples.append(_sample(shots[-1], seen_at, folder))
    if not pictures and ended != "cancelled":  # never "ok" without having looked
        raise paths.ToolError(why)
    result = {"pid": pid, "pictures": pictures, "every_s": round((time.monotonic() - start) / max(pictures, 1), 2),
              "ok": not judge.findings, "findings": judge.findings, "still": judge.still, "ended": ended,
              "samples": [name for name in samples if name], "not_judged": NOT_JUDGED,
              "gpu_idle_s": None if (stamp := pulse.read()) is None
              else round(max(0.0, time.monotonic() - stamp), 1)}
    if ended == "window_gone":
        result["window_state"] = state_of([pid])
    if judge.dropped:
        result["findings_left_out"] = judge.dropped
    if judge.findings:
        stopped = [f["problem"] == "stopped_drawing" for f in judge.findings]
        result["hint"] = ". ".join([HINT] * (not all(stopped)) + [STOPPED_HINT] * any(stopped))
    return result


def tool_screenshots_check(path=None, sequence=False, ignore_rects=None, reference=None, save_diff=False, min_ssim=None,
                           grid_cells=False, process=None, seconds=None):
    """Flags black or flat screenshots and, with `sequence` (frames of one run in name order), frozen and flicker.
    `grid_cells` adds hints with their `cells` [column, row]: magenta (missing texture), local_flicker, black_spread.
    `reference` (PNG or folder, paired by name) adds per pair `ssim_sampled`, `worst_ssim`/`worst_rect` (most changed
    block) and `flip_mean` ([visual] extra). Reads 100 PNGs at most in METAL_TRACE_OUT or METAL_TRACE_READ.
    `process` instead of path watches its window (macOS): also stopped_drawing; saves faulty pictures and 4 samples:
    look, deformed shapes are not detected. The pass at fault: capture_read action=passes; timing:
    perf_diagnose; Wine draws nothing: wine_log_census. Returns {"frames", "ok", "findings"}, + "pairs", "flip", "unmatched"."""
    if process is None:
        if seconds is not None:
            raise paths.ToolError("seconds goes with process")
        if path is None:
            raise paths.ToolError("bad arguments: give path (saved pictures) or process (watch its window)")
        return screenshots.tool_screenshots_check(path, sequence, ignore_rects, reference, save_diff, min_ssim,
                                                  grid_cells)
    if path is not None or reference is not None or min_ssim is not None or sequence or save_diff or grid_cells:
        raise paths.ToolError("process takes only seconds and ignore_rects: it always checks the sequence and the grid")
    return watch(process, SECONDS if seconds is None else seconds, ignore_rects=ignore_rects)
