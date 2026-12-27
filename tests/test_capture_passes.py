"""The pass and the draw where a fault appears, read through a stand-in for Apple's gpudebug."""
import json
import pathlib
import re

import support
from metal_gpu_trace import capture_passes, config, paths, protocol, registry
from test_screenshots import png
from test_window_watch import BLACK, MAGENTA, boxed, flat, raises, scene

SIDE = 96
STILL = scene(1)


def render(label, *draws, size="96x96", target="Target", end=None):
    """A render pass: its label and the picture after each draw; it leaves `end`, or the last of them."""
    return {"label": label, "draws": draws, "size": size, "target": target, "end": end or (draws[-1] if draws else None)}


class Gpudebug:
    """Answers as gpudebug does for `captures`, {file name: [passes]}; every pass sits in a debug group of cb0, and its
    draws in a group of the pass."""

    def __init__(self, monkeypatch, tmp_path, captures):
        self.captures, self.sessions, self.closed, self.at = captures, {}, [], {}
        monkeypatch.setattr(config, "READ", [pathlib.Path(tmp_path).resolve()])
        monkeypatch.setattr(capture_passes, "gpudebug", self)
        self.files = {}
        for name in captures:
            (tmp_path / name).mkdir()
            self.files[name] = str(tmp_path / name)

    def __call__(self, *args, timeout=120):
        command = args[args.index("-c") + 1]
        if args[0] == "-t":
            number = str(len(self.sessions) + 1)
            self.sessions[number] = self.captures[pathlib.Path(args[1]).name]
            return 0, f"Session {number} created\n"
        session = args[1]
        if command == "exit --terminate":
            self.closed.append(session)
            return 0, ""
        verb, _, rest = command.partition(" ")
        if verb == "go":
            if rest == "/commands/cb1":  # what gpudebug 1.0 answers for a command buffer without encoders
                return 0, "error: 'cb1' has no info. Available actions: go"
            if self.node(session, rest) is None:
                return 0, f"error: '{rest}' not found"
            self.at[session] = rest
            return 0, json.dumps({"location": rest})
        node = self.node(session, self.at[session])
        if verb == "list":
            return 0, json.dumps({"children": [
                {"name": n, "values": [{"value": v} for v in values]} for n, values in node["children"]]})
        target = pathlib.Path(rest.split("--out ")[1])
        if isinstance(node.get("picture"), str):  # what gpudebug answers when this GPU cannot replay the capture
            return 0, f"error: {node['picture']}\n"
        if node.get("picture"):
            data = node["picture"]
            target.write_bytes(data if isinstance(data, bytes) else png(SIDE, SIDE, data))
        return 0, "{}"

    def node(self, session, where):
        """The node at a path: its children and the picture it leaves."""
        passes = self.sessions[session]
        if where == "/commands":
            return {"children": [("cb0", ["1 encoder"]), ("cb1", ["0 encoders"]), ("info", [])]}
        if where == "/commands/cb0":
            return {"children": [("grp0", ['"Frame"'])]}
        if where == "/commands/cb0/grp0":
            return {"children": [(f"re{i}", [f'"{p["label"]}"']) for i, p in enumerate(passes)]}
        found = re.fullmatch(r"/commands/cb0/grp0/re(\d+)(/grp0(?:/draw(\d+))?)?", where)
        if not found or int(found[1]) >= len(passes):
            return None
        entry = passes[int(found[1])]
        if found[3]:
            return {"children": [], "picture": entry["draws"][int(found[3])]}
        if found[2]:
            return {"children": [(f"draw{i}", [f'"vs / pass{i}"']) for i in range(len(entry["draws"]))]}
        color = [] if entry["size"] is None else [("color0", [f'"{entry["target"]}"', f"{entry['size']} RGBA16Float"])]
        return {"children": [("grp0", ['"Draws"']), *color], "picture": entry["end"]}


STAIN = boxed(STILL, BLACK)
GOOD = [render("Shadow", None, size=None), render("Scene", scene(5), STILL), render("Light", STILL, STILL, STILL),
        render("Tonemap", STILL)]
BAD = [*GOOD[:2], render("Light", STILL, STAIN, STAIN), render("Tonemap", STAIN)]


@support.patching
def test_names_the_pass_and_the_draw(monkeypatch, tmp_path):
    for problem, color in (("black", BLACK), ("magenta", MAGENTA)):
        folder = tmp_path / problem
        folder.mkdir()
        stain = boxed(STILL, color)
        fake = Gpudebug(monkeypatch, folder, {"bad.gputrace": [
            *GOOD[:2], render("Light", STILL, stain, stain), render("Tonemap", stain)]})
        got = capture_passes.tool_capture_passes(fake.files["bad.gputrace"])
        assert not got["ok"] and len(got["suspects"]) == 1, got
        suspect = got["suspects"][0]
        assert suspect["problem"] == problem and suspect["first_pass"]["label"] == "Light"
        assert suspect["last_clean_pass"]["label"] == "Scene"
        assert suspect["first_draw"] == {"draw": "cb0/grp0/re2/grp0/draw1", "shaders": "vs / pass1", "number": 2, "of": 3}
        assert [p["label"] for p in got["passes"]] == ["Scene", "Light", "Tonemap"], "a depth-only pass is left out"
        assert fake.closed == ["1"] and str(folder) not in json.dumps(got) and "area" not in suspect


@support.patching
def test_a_capture_this_gpu_cannot_replay_says_why(monkeypatch, tmp_path):
    reason = "incompatible \u2014 pixel format Depth24Unorm_Stencil8 (texture usage)"
    fake = Gpudebug(monkeypatch, tmp_path, {"d3dmetal.gputrace": [render("Scene", reason)],
                                            "shadow.gputrace": [render("Shadow", None, size=None)]})
    said = raises(lambda: capture_passes.tool_capture_passes(fake.files["d3dmetal.gputrace"]))
    assert "gpudebug could not replay it here" in said and reason in said, said
    said = raises(lambda: capture_passes.tool_capture_passes(fake.files["shadow.gputrace"]))
    assert "no render pass that keeps a colour picture" in said and "replay" not in said, said


@support.patching
def test_healthy_captures_have_no_suspect(monkeypatch, tmp_path):
    dark_early = [render("Clear", flat(*BLACK)), render("Scene", STILL)]
    fake = Gpudebug(monkeypatch, tmp_path, {"good.gputrace": GOOD, "dark.gputrace": dark_early})
    for name in fake.files:  # a black step on the way to a good picture is not a fault
        got = capture_passes.tool_capture_passes(fake.files[name])
        assert got["ok"] and got["suspects"] == [] and "hint" not in got, (name, got)


@support.patching
def test_an_area_black_from_the_start_blames_no_draw(monkeypatch, tmp_path):
    fake = Gpudebug(monkeypatch, tmp_path, {"x.gputrace": [render("Scene", STAIN, STAIN)]})
    suspect = capture_passes.tool_capture_passes(fake.files["x.gputrace"])["suspects"][0]
    assert "from the first draw" in suspect["first_draw"]["why"] and "draw" not in suspect["first_draw"]


@support.patching
def test_two_captures_part_at_a_pass_and_a_draw(monkeypatch, tmp_path):
    longer = [*GOOD, render("Extra", STILL)]
    resized = [*GOOD[:3], render("Tonemap", STILL, size="48x48")]
    other_draws = [*GOOD[:2], render("Light", STAIN), GOOD[3]]
    fake = Gpudebug(monkeypatch, tmp_path, {
        "good.gputrace": GOOD, "same.gputrace": GOOD, "bad.gputrace": BAD, "longer.gputrace": longer,
        "resized.gputrace": resized, "other.gputrace": other_draws})

    def against(name):
        return capture_passes.tool_capture_passes(a=fake.files["good.gputrace"], b=fake.files[name])
    assert against("same.gputrace")["same"] is True
    found = against("bad.gputrace")["first_difference"]
    assert found["kind"] == "picture" and found["b"]["label"] == "Light" and found["cells"]
    assert found["first_draw"]["number"] == 2 and found["first_draw"]["of"] == 3
    found = against("longer.gputrace")["first_difference"]
    assert found["kind"] == "structure" and found["a"] is None and found["b"]["label"] == "Extra"
    assert against("resized.gputrace")["first_difference"]["b"]["size"] == [48, 48]
    assert "same draws" in against("other.gputrace")["first_difference"]["first_draw"]["why"]
    assert sorted(fake.closed) == sorted(fake.sessions), "every session it opens is closed"


@support.patching
def test_a_mask_between_the_fault_and_the_end_does_not_hide_it(monkeypatch, tmp_path):
    frame = [render("Light", STAIN, target="Scene"), render("Mask", flat(200, 200, 200), target="Mask"),
             render("Tonemap", STAIN, target="Final")]
    redrawn = [render("Early", STAIN, target="Scene"), render("Scene", STILL, target="Scene"),
               render("Tonemap", STAIN, target="Final")]
    fake = Gpudebug(monkeypatch, tmp_path, {"mask.gputrace": frame, "redrawn.gputrace": redrawn})
    suspect = capture_passes.tool_capture_passes(fake.files["mask.gputrace"])["suspects"][0]
    assert suspect["first_pass"]["label"] == "Tonemap" and [p["label"] for p in suspect["also_in"]] == ["Light"]
    suspect = capture_passes.tool_capture_passes(fake.files["redrawn.gputrace"])["suspects"][0]
    assert "also_in" not in suspect, "a texture drawn over since is no source"


@support.patching
def test_long_captures_stay_in_step(monkeypatch, tmp_path):
    monkeypatch.setattr(capture_passes, "MAX_PASSES", 3)
    fake = Gpudebug(monkeypatch, tmp_path, {
        "a.gputrace": [render(f"P{i}", STILL) for i in range(5)], "b.gputrace": [render(f"P{i}", STILL) for i in range(6)]})
    steps = []
    monkeypatch.setattr(capture_passes.recording, "progress", lambda done, total, message: steps.append((done, total)))
    got = capture_passes.tool_capture_passes(a=fake.files["a.gputrace"], b=fake.files["b.gputrace"])
    assert got["first_difference"]["a"] is None and got["first_difference"]["b"]["label"] == "P5", got
    assert got["first_passes_left_out"] == 3 and steps == [(i, 5) for i in range(1, 6)], steps


@support.patching
def test_a_capture_cut_short_parts_at_its_first_missing_pass(monkeypatch, tmp_path):
    monkeypatch.setattr(capture_passes, "MAX_PASSES", 4)
    fake = Gpudebug(monkeypatch, tmp_path, {
        "long.gputrace": [render(f"P{i}", STILL) for i in range(9)], "short.gputrace": [render(f"P{i}", STILL) for i in range(2)],
        "other.gputrace": [render("P0", STILL), *(render(f"Q{i}", STILL) for i in range(9))]})

    def against(name):
        got = capture_passes.tool_capture_passes(a=fake.files["long.gputrace"], b=fake.files[name])
        return got, got["first_difference"]
    got, found = against("short.gputrace")
    assert found["b"] is None and found["a"]["label"] == "P2" and "first_passes_left_out" not in got, got
    got, found = against("other.gputrace")
    assert (found["a"]["label"], found["b"]["label"]) == ("P1", "Q0") and got["last_passes_left_out"] == 6, got
    got, found = against("long.gputrace")
    assert got["same"] and got["first_passes_left_out"] == 5 and "last_passes_left_out" not in got, got


@support.patching
def test_the_pass_is_kept_when_its_draw_cannot_be_found(monkeypatch, tmp_path):
    fake = Gpudebug(monkeypatch, tmp_path, {"good.gputrace": GOOD, "bad.gputrace": BAD})
    whole, cancelled = capture_passes.Session.picture, []

    def picture(session, where, folder):
        if "draw" in where:
            raise paths.ToolError("reading the passes took over 240 s")
        return whole(session, where, folder)
    monkeypatch.setattr(capture_passes.Session, "picture", picture)
    alone = capture_passes.tool_capture_passes(fake.files["bad.gputrace"])["suspects"][0]
    pair = capture_passes.tool_capture_passes(a=fake.files["good.gputrace"], b=fake.files["bad.gputrace"])["first_difference"]
    assert alone["first_pass"]["label"] == pair["b"]["label"] == "Light"
    assert "240 s" in alone["first_draw"]["why"] and "240 s" in pair["first_draw"]["why"]
    monkeypatch.setattr(capture_passes, "faulty", lambda p, real=capture_passes.faulty: cancelled.append(1) or real(p))
    monkeypatch.setattr(capture_passes.recording, "cancelled", lambda: bool(cancelled))
    assert "cancelled" in raises(lambda: capture_passes.tool_capture_passes(fake.files["bad.gputrace"]))


@support.patching
def test_a_draw_is_blamed_only_when_it_differs(monkeypatch, tmp_path):
    ends_apart = [render("Light", STILL, STILL, end=STAIN)]
    fake = Gpudebug(monkeypatch, tmp_path, {
        "good.gputrace": [render("Light", STILL, STILL)], "end.gputrace": ends_apart,
        "clear.gputrace": [render("Light", STAIN, STAIN)]})

    def against(name):
        got = capture_passes.tool_capture_passes(a=fake.files["good.gputrace"], b=fake.files[name])
        return got["first_difference"]["first_draw"]
    assert "not after any draw" in against("end.gputrace")["why"]
    assert against("clear.gputrace")["number"] == 1 and "cleared" in against("clear.gputrace")["note"]


@support.patching
def test_an_unreadable_pass_is_said_and_skipped(monkeypatch, tmp_path):
    fake = Gpudebug(monkeypatch, tmp_path, {"x.gputrace": [render("Odd", b"no png"), *BAD]})
    got = capture_passes.tool_capture_passes(fake.files["x.gputrace"])
    assert "PNG" in got["passes"][0]["unread"] and got["suspects"][0]["first_pass"]["label"] == "Light"
    pair = capture_passes.tool_capture_passes(a=fake.files["x.gputrace"], b=fake.files["x.gputrace"])
    assert pair["same"] and pair["unread"] == ["cb0/grp0/re0"] * 2


@support.patching
def test_a_warning_after_the_answer_is_not_a_failure(monkeypatch, tmp_path):
    fake = Gpudebug(monkeypatch, tmp_path, {"x.gputrace": BAD})
    monkeypatch.setattr(capture_passes, "gpudebug", lambda *args, **kw: (0, fake(*args, **kw)[1] + "\nwarning: {slow}"))
    assert capture_passes.tool_capture_passes(fake.files["x.gputrace"])["suspects"]


@support.patching
def test_a_failure_still_closes_the_session(monkeypatch, tmp_path):
    fake = Gpudebug(monkeypatch, tmp_path, {"empty.gputrace": [render("Shadow", None, size=None)], "x.gputrace": BAD})
    assert "no render pass" in raises(lambda: capture_passes.tool_capture_passes(fake.files["empty.gputrace"]))
    monkeypatch.setattr(capture_passes.recording, "cancelled", lambda: True)
    assert "cancelled" in raises(lambda: capture_passes.tool_capture_passes(fake.files["x.gputrace"]))
    monkeypatch.setattr(capture_passes.recording, "cancelled", lambda: False)
    monkeypatch.setattr(capture_passes, "BUDGET_S", -1)
    assert "took over" in raises(lambda: capture_passes.tool_capture_passes(fake.files["x.gputrace"]))
    assert len(fake.closed) == 3


@support.patching
def test_arguments_and_a_missing_gpudebug(monkeypatch, tmp_path):
    fake = Gpudebug(monkeypatch, tmp_path, {"x.gputrace": BAD})
    x = fake.files["x.gputrace"]
    for bad in ({}, {"a": x}, {"b": x}, {"capture": x, "a": x, "b": x}):
        assert raises(lambda bad=bad: capture_passes.tool_capture_passes(**bad)), bad
    assert raises(lambda: capture_passes.tool_capture_passes(str(tmp_path.parent / "out.gputrace")))
    assert fake.sessions == {}
    monkeypatch.undo()

    def missing(*args, **kwargs):
        raise FileNotFoundError
    monkeypatch.setattr(capture_passes.subprocess, "run", missing)
    assert "macOS 27" in raises(lambda: capture_passes.gpudebug("-l"))


@support.patching
def test_passes_is_an_action_only(monkeypatch, tmp_path):
    assert registry.route("capture_read", {"action": "passes", "capture": "x"}) == ("capture_passes", {"capture": "x"})
    try:
        registry.route("capture_passes", {})
    except paths.ToolError:
        pass
    else:
        raise AssertionError("capture_passes is no tool of its own")
    fake = Gpudebug(monkeypatch, tmp_path, {"x.gputrace": BAD})
    answer = protocol.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "capture_read", "arguments": {"action": "passes", "capture": fake.files["x.gputrace"]}}})
    assert answer["result"]["structuredContent"]["suspects"][0]["first_draw"]["number"] == 2, answer
