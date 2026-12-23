"""Watching a program's window: the faults it names as they show, and the healthy pictures it must not alarm on."""
import contextlib
import io
import json
import pathlib
import types

import support
from metal_gpu_trace import cli, config, paths, screenshots, window_watch
from test_screenshots import png

SIDE = 96


def scene(seed):
    """A busy grey picture that changes with `seed`: no colour in it can pass for a missing texture."""
    def pixel(x, y):
        value = 40 + (x * 7 + y * 5 + seed * 60) % 200
        return value, value, value
    return pixel


def flat(*color):
    return lambda x, y: color


def boxed(base, color, on=True, end=48):
    """`base` with a box of `color` from column and row 24 up to `end`; a cell of the 16x16 grid is 6 pixels."""
    return lambda x, y: color if on and 24 <= x < end and 24 <= y < end else base(x, y)


def decoded(pixel, width=SIDE, height=SIDE):
    return screenshots.decode(png(width, height, pixel), "x.png")


def judged(pictures, rects=()):
    judge = window_watch.Judge(rects)
    for i, picture in enumerate(pictures):
        judge.feed(i * 0.5, picture)
    return judge


def raises(call):
    try:
        call()
    except paths.ToolError as error:
        return str(error)
    raise AssertionError("no ToolError")


BLACK, MAGENTA, WHITE = (0, 0, 0), (255, 0, 255), (255, 255, 255)
STILL = scene(1)


def test_names_each_fault_with_its_time():
    cases = {
        "black": ([scene(0), scene(1), flat(*BLACK), flat(*BLACK), scene(4)], [("black", 1.0, 1.5)]),
        "uniform": ([scene(0), scene(1), flat(*WHITE), scene(4)], [("uniform", 1.0, 1.0)]),
        "magenta": ([STILL, boxed(STILL, MAGENTA), boxed(STILL, MAGENTA), STILL], [("magenta", 0.5, 1.0)]),
        "flicker": ([STILL, STILL, scene(3), STILL, STILL], [("flicker", 1.0, 1.0)]),
        "local_flicker": ([STILL, STILL, boxed(STILL, (40, 90, 40), end=36), STILL], [("local_flicker", 1.0, 1.0)]),
        "twice": ([flat(*BLACK), STILL, flat(*BLACK), STILL], [("black", 0.0, 0.0), ("black", 1.0, 1.0)]),
        "a magenta area that blinks": ([boxed(STILL, MAGENTA), STILL, boxed(STILL, MAGENTA)],
                                       [("magenta", 0.0, 0.0), ("magenta", 1.0, 1.0)]),
        "flicker beside a lasting magenta": (
            [boxed(p, MAGENTA) for p in (STILL, STILL, scene(3), STILL)], [("magenta", 0.0, 1.5), ("flicker", 1.0, 1.0)]),
    }
    for name, (pictures, expected) in cases.items():
        found = judged([decoded(p) for p in pictures]).findings
        assert [(f["problem"], f["from_s"], f["to_s"]) for f in found] == expected, (name, found)
    cells = judged([decoded(boxed(STILL, MAGENTA))]).findings[0]["cells"]
    assert cells and all(4 <= c < 8 and 4 <= r < 8 for c, r in cells), cells


def test_healthy_pictures_do_not_alarm():
    cases = {
        "a menu that stands still": [decoded(STILL)] * 14,
        "a moving scene": [decoded(scene(i)) for i in range(8)],
        "one cut to another scene": [decoded(p) for p in (STILL, STILL, scene(5), scene(5), scene(5))],
        "a resized window": [decoded(STILL), decoded(STILL), decoded(STILL, 80, 64), decoded(STILL, 80, 64), decoded(STILL)],
        "a white app with some text": [decoded(boxed(flat(*WHITE), (30, 30, 30)))] * 4,
        "a dark scene with a light": [decoded(boxed(flat(*BLACK), (200, 180, 90)))] * 4,
    }
    for name, pictures in cases.items():
        assert judged(pictures).findings == [], name


def test_a_blinking_area_can_be_left_out():
    pictures = [decoded(boxed(STILL, WHITE, on=i % 2)) for i in range(6)]
    assert judged(pictures).findings
    assert judged(pictures, [(0.2, 0.2, 0.55, 0.55)]).findings == []
    assert "nothing" in raises(lambda: judged(pictures, [(0, 0, 1, 1)]))


def test_a_long_still_picture_is_a_note():
    judge = judged([decoded(STILL)] * 13 + [decoded(scene(2))])
    assert judge.still == [[0.0, 6.0]] and judge.findings == []
    assert judged([decoded(STILL)] * 5).still == []


def test_findings_are_capped_and_counted():
    judge = judged([decoded(flat(*BLACK) if i % 2 else STILL) for i in range(2 * window_watch.MAX_FINDINGS + 10)])
    assert len(judge.findings) == window_watch.MAX_FINDINGS and judge.dropped == 5


class Screen:
    """Stands in for the Mac: a clock that sleep() moves, the window list and the pictures it gives, in order."""

    def __init__(self, monkeypatch, tmp_path, pictures, window=(7, 500, 400, 41)):
        self.now, self.pictures, self.window = 0.0, list(pictures), window
        monkeypatch.setattr(config, "OUT", tmp_path)
        monkeypatch.setattr(window_watch, "sys", types.SimpleNamespace(platform="darwin"))
        monkeypatch.setattr(window_watch, "pids_of", lambda program: [41])
        monkeypatch.setattr(window_watch, "window_of", lambda pids: self.window)
        monkeypatch.setattr(window_watch, "shoot", self.shoot)
        monkeypatch.setattr(window_watch, "time", types.SimpleNamespace(
            monotonic=lambda: self.now, sleep=self.sleep, strftime=lambda f: "20260101-000000"))

    def sleep(self, seconds):
        self.now += seconds

    def shoot(self, window, target):
        picture = self.pictures.pop(0) if self.pictures else None
        if picture is None:
            return False
        target.write_bytes(png(SIDE, SIDE, picture))
        return True


@support.patching
def test_watch_tells_at_once_and_keeps_only_the_faulty_pictures(monkeypatch, tmp_path):
    screen = Screen(monkeypatch, tmp_path, [STILL, STILL, scene(3), STILL, flat(*BLACK), STILL])
    told = []
    result = window_watch.watch("game", 3, tell=lambda f: told.append((f["problem"], screen.now)))
    assert told == [("flicker", 1.5), ("black", 2.0)], told  # a flicker is known one picture late
    assert result["ok"] is False and result["ended"] == "time" and result["pictures"] == 6 and result["pid"] == 41
    files = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.png"))
    assert files == sorted(f["file"] for f in result["findings"]) and len(files) == 2
    flicker = next(f for f in result["findings"] if f["problem"] == "flicker")
    assert (tmp_path / flicker["file"]).read_bytes() == png(SIDE, SIDE, scene(3)), "the picture that differed, not the next"
    assert str(tmp_path) not in json.dumps(result)


@support.patching
def test_a_healthy_watch_writes_nothing(monkeypatch, tmp_path):
    Screen(monkeypatch, tmp_path, [scene(i) for i in range(6)])
    result = window_watch.watch("game", 3)
    assert result["ok"] and result["findings"] == [] and "hint" not in result
    assert list(tmp_path.iterdir()) == []


@support.patching
def test_watch_ends_with_the_window_or_the_call(monkeypatch, tmp_path):
    Screen(monkeypatch, tmp_path, [STILL, STILL])
    assert window_watch.watch("game", 60)["ended"] == "window_gone"
    Screen(monkeypatch, tmp_path, [STILL, None, None, STILL, scene(2)])
    assert window_watch.watch("game", 2.5)["ended"] == "time", "a picture lost now and then does not end it"
    Screen(monkeypatch, tmp_path, [STILL] * 9)
    monkeypatch.setattr(window_watch.recording, "cancelled", lambda: True)
    assert window_watch.watch("game", 3)["ended"] == "cancelled"


@support.patching
def test_watch_says_why_it_cannot(monkeypatch, tmp_path):
    screen = Screen(monkeypatch, tmp_path, [])
    assert "Screen Recording" in raises(lambda: window_watch.watch("game", 3))
    screen.window = None
    assert "no window" in raises(lambda: window_watch.watch("game", 3))
    for seconds in (0, 601, True, "5", float("nan")):
        assert "seconds" in raises(lambda seconds=seconds: window_watch.watch("game", seconds)), seconds
    for program in ("", "  ", None, True, 1.5):
        assert "name the program" in raises(lambda program=program: window_watch.watch(program)), program
    monkeypatch.setattr(window_watch, "sys", types.SimpleNamespace(platform="win32"))
    assert "macOS" in raises(lambda: window_watch.watch("game", 3))


@support.patching
def test_an_unreadable_picture_does_not_end_the_watch(monkeypatch, tmp_path):
    screen = Screen(monkeypatch, tmp_path, [flat(*BLACK), STILL, STILL, STILL])
    whole = window_watch.small

    def small(path):
        if path.name == "1.png":
            raise paths.ToolError("cut short")
        return whole(path)
    monkeypatch.setattr(window_watch, "small", small)
    result = window_watch.watch("game", 2)
    assert result["pictures"] == 3 and [f["problem"] for f in result["findings"]] == ["black"], result
    screen.pictures = [STILL] * 9
    monkeypatch.setattr(window_watch, "small", lambda path: whole(path.with_name("missing.png")))
    assert raises(lambda: window_watch.watch("game", 1)), "never ok without having looked"


@support.patching
def test_the_title_bar_follows_a_resize(monkeypatch, tmp_path):
    screen = Screen(monkeypatch, tmp_path, [])

    def titled(height, points):
        """A black window with a white bar 32 points high, in a picture of `height` pixels."""
        return png(96, height, lambda x, y: WHITE if y < 32 * height / points else BLACK)

    def shoot(window, target):
        big = screen.now < 1
        screen.window = (7, 500, 1600 if big else 320, 41)
        target.write_bytes(titled(160, 1600) if big else titled(96, 320))
        return True
    screen.window = (7, 500, 1600, 41)
    monkeypatch.setattr(window_watch, "shoot", shoot)
    findings = window_watch.watch("game", 2)["findings"]
    assert [(f["problem"], f["from_s"], f["to_s"]) for f in findings] == [("black", 0.0, 1.5)], findings


@support.patching
def test_a_linked_folder_is_not_written_through(monkeypatch, tmp_path):
    out, elsewhere = tmp_path / "out", tmp_path / "elsewhere"
    out.mkdir()
    elsewhere.mkdir()
    try:
        (out / "live").symlink_to(elsewhere)
    except OSError:  # Windows without the right to make links
        return
    Screen(monkeypatch, out, [flat(*BLACK)])
    assert "is a link" in raises(lambda: window_watch.watch("game", 1))
    assert list(elsewhere.iterdir()) == []


@support.patching
def test_the_tool_takes_pictures_or_a_program(monkeypatch, tmp_path):
    Screen(monkeypatch, tmp_path, [scene(i) for i in range(60)])
    assert window_watch.tool_screenshots_check(process="game", seconds=2)["pictures"] == 4
    monkeypatch.setattr(config, "READ", [pathlib.Path(tmp_path).resolve()])
    (tmp_path / "a.png").write_bytes(png(SIDE, SIDE, STILL))
    assert window_watch.tool_screenshots_check(str(tmp_path / "a.png"))["frames"] == 1
    assert "path" in raises(window_watch.tool_screenshots_check)
    assert "seconds goes with process" in raises(lambda: window_watch.tool_screenshots_check(str(tmp_path), seconds=3))
    for extra in ({"path": "a.png"}, {"sequence": True}, {"reference": "a.png"}, {"min_ssim": 0}, {"grid_cells": True}):
        assert "only seconds" in raises(lambda extra=extra: window_watch.tool_screenshots_check(process="game", **extra)), extra


@support.patching
def test_the_command_exits_by_what_it_saw(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.project, "apply", lambda: None)
    monkeypatch.setattr(cli.project, "check", lambda: None)
    for pictures, code in (([scene(i) for i in range(4)], 0), ([STILL, flat(*BLACK), STILL], 1), ([], 2)):
        Screen(monkeypatch, tmp_path, pictures)
        printed, told = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(told):
            assert cli.main(["watch-window", "game", "--seconds", "1.5"], "0") == code
        out, err = printed.getvalue(), told.getvalue()
        assert "watching pid 41" in err and ('"black"' in err) == (code == 1)
        assert (json.loads(out)["ok"] is (code == 0)) if code < 2 else out == ""
    for bad in ([], ["game", "--seconds"], ["game", "--seconds", "x"], ["a", "b"], ["--x"]):
        with contextlib.redirect_stderr(io.StringIO()):
            assert cli.main(["watch-window", *bad], "0") == 2, bad
