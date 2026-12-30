"""perf_record action=capture: two frames of a launched program, through a stand-in for Apple's gpucapture."""
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import types

import support
from metal_gpu_trace import call_context, config, frame_capture, paths, registry, retention, run_delete, traces

# answers as gpucapture 1.0 does: a foreign process, one macOS lets nobody capture, and the program, whose first window
# (a launcher's) drew many frames and stopped while the second goes on
FAKE = """#!/bin/sh
cd '{folder}'
echo "$*" >> calls
case $1 in
list) echo '    PID  Device                       Name  GPU(ms)                           '
  echo '      1       0               somebody.exe     0.50                           '
  echo "  $(cat pid 2>/dev/null || echo 2)       0      d3d12 capture.exe      nan  [non-debuggable]"
  [ -f pid ] && echo "  $(cat pid)       0                 my program     0.68                           "
  exit 0;;
boundaries) [ -f slow ] && rm slow && exec sleep 5
  echo x >> asked; n=$(wc -l < asked)
  echo '  ID    Type                          Label  GPU(ms)  Count'
  echo '   1  Device                   Apple M1 Pro     0.64   1593'
  echo '   4   Layer                       Launcher     0.10   9000'
  echo "  10   Layer  WineMetalLayer: WineMetalView     2.77    $((n * {speed}))"
  exit 0;;
start) {start};;
esac
"""
LEAVES = 'cp -R template "$TMPDIR/my program_2026-01-01_10-00-00-123_p$3.gputrace"; '  # as Apple's layer does
SAVES = LEAVES + 'for a; do out=$a; done; cp -R template "$out"; echo "capture finished"'
PROGRAM = "#!/bin/sh\necho $$ > '{folder}/pid.new'; env > '{folder}/env'; echo \"$*\" > '{folder}/args'\n" \
          "{first}\nmv '{folder}/pid.new' '{folder}/pid'\n{then}\n"
STAYS = "exec sleep 60"


def raises(call, *args, **named):
    try:
        call(*args, **named)
    except paths.ToolError as error:
        return str(error)
    raise AssertionError("no ToolError")


def stage(patches, tmp_path, start=SAVES, speed=20, first="", then=STAYS):
    """Puts the stand-in first in PATH and returns (runs folder, program) with every wait shortened."""
    folder, out = tmp_path / "stage", tmp_path / "runs"
    folder.mkdir()
    out.mkdir()
    support.write_capture(folder).rename(folder / "template")
    for name, text in (("gpucapture", FAKE.replace("{start}", start).replace("{speed}", str(speed))),
                       ("program", PROGRAM.replace("{first}", first).replace("{then}", then))):
        (folder / name).write_text(text.replace("{folder}", str(folder)))
        (folder / name).chmod(0o755)
    patches.setattr(os, "environ", os.environ | {"PATH": f"{folder}:{os.environ['PATH']}", "PERF_MIN_FREE_GB": "0"})
    (folder / "tmp").mkdir()
    os.environ["TMPDIR"] = str(folder / "tmp")
    for name, value in (("OUT", out), ("READ", [out.resolve()]), ("LOCK", tmp_path / "lock" / "recording.lock")):
        patches.setattr(config, name, value)
    for name, value in (("STEP_S", 0.05), ("SAMPLE_S", 0.05), ("START_S", 40), ("CAPTURE_S", 8)):
        patches.setattr(frame_capture, name, value)
    return out, folder / "program"


def shoot(program, **more):
    return frame_capture.tool_perf_capture(**{"label": "shot", "program": program and str(program), "wine": "native", "seconds": 1} | more)


def alive(folder):
    pid = next(folder.glob("pid*")).read_text().strip()
    return bool(subprocess.run(["ps", "-o", "pid=", "-p", pid], capture_output=True, text=True).stdout.strip())


def nothing_left(out, program):
    assert not list(out.iterdir()) and not list((program.parent / "tmp").iterdir()), "a failed capture leaves no file"
    assert not config.LOCK.exists() and not alive(program.parent)


@support.slow
@support.darwin_only
@support.patching
def test_captures_two_frames_of_the_window_that_draws(patches, tmp_path):
    out, program = stage(patches, tmp_path)
    folder = program.parent
    others = folder / "tmp" / "my program_2026-01-01_10-00-00-123_p1.gputrace"
    others.mkdir()
    got = shoot(program, args="--level 'two words'", env="A=1")
    assert list((folder / "tmp").iterdir()) == [others], "the copy Apple leaves goes, another process's stays"
    assert retention.OUR_CAPTURE.fullmatch(got["capture"]) and got["surface"] == "WineMetalLayer: WineMetalView", got
    assert got["layer"] == "native" and got["mib"] >= 0 and str(tmp_path) not in json.dumps(got)
    start = [c for c in (folder / "calls").read_text().splitlines() if c.startswith("start")]
    pid = (folder / "pid").read_text().strip()
    assert start == [f"start --pid {pid} --boundary 10 --count 2 --output {out / got['capture']}"], start
    seen = (folder / "env").read_text().splitlines()
    assert "MTL_CAPTURE_ENABLED=1" in seen and "A=1" in seen
    assert (folder / "args").read_text() == "--level two words\n"
    assert not alive(folder) and not config.LOCK.exists()
    assert traces.tool_capture_summary(got["capture"])["records"] == 3, "capture_read takes the name as answered"


@support.slow
@support.darwin_only
@support.patching
def test_wine_gets_its_prefix_and_is_stopped_whole(patches, tmp_path):
    _, program = stage(patches, tmp_path)
    wine, prefix = tmp_path / "wine", tmp_path / "prefix"
    (wine / "bin").mkdir(parents=True)
    (wine / "bin" / "wine").write_text(f"#!/bin/sh\n[ \"$1\" = --version ] && echo wine-1 && exit\nexec '{program}' \"$@\"\n")
    (wine / "bin" / "wineserver").write_text(f"#!/bin/sh\necho \"$1 $WINEPREFIX\" >> '{tmp_path}/stopped'\n")
    for name in ("wine", "wineserver"):
        (wine / "bin" / name).chmod(0o755)
    game = tmp_path / "game.exe"
    game.write_text("")
    got = shoot(game, wine=str(wine), prefix=str(prefix))
    assert "wine-1" in got["layer"], got
    seen = (program.parent / "env").read_text().splitlines()
    assert f"WINEPREFIX={prefix}" in seen and "WINEDEBUG=-all" in seen and "WINEDLLOVERRIDES=mscoree=;mshtml=" in seen
    assert (program.parent / "args").read_text().strip() == str(game.resolve())
    assert (tmp_path / "stopped").read_text() == f"-k {prefix}\n" and not alive(program.parent)


def wine_that(tmp_path, does):
    """Writes a stand-in for a Wine whose wine runs the shell line `does` and whose wineserver runs while `up` exists."""
    wine, prefix = tmp_path / "wine", tmp_path / "prefix"
    (wine / "bin").mkdir(parents=True)
    prefix.mkdir()
    for name, text in (("wine", f"[ \"$1\" = --version ] && echo wine-1 && exit\n{does}"),
                       ("wineserver", f"[ \"$1\" = -k0 ] && exec test -e '{tmp_path}/up'\necho \"$1 $WINEPREFIX\" >> '{tmp_path}/stopped'\n"
                                      f"[ -f '{tmp_path}/game' ] && kill $(cat '{tmp_path}/game'); rm -f '{tmp_path}/up'")):
        (wine / "bin" / name).write_text(f"#!/bin/sh\n{text}\n")
        (wine / "bin" / name).chmod(0o755)
    (tmp_path / "game.exe").write_text("")
    return {"program": tmp_path / "game.exe", "wine": str(wine), "prefix": str(prefix)}


@support.slow
@support.darwin_only
@support.patching
def test_finds_the_game_a_launcher_opened_on_its_own(patches, tmp_path):
    """The launcher ends and the game has another process group and no mark: only the prefix's files tell it."""
    _, program = stage(patches, tmp_path)
    detach = f"import os; os.fork() and os._exit(0); os.setsid(); os.environ.pop('{frame_capture.MARK}'); os.execv('{program}', ['program'])"
    given = wine_that(tmp_path, f"touch '{tmp_path}/up'; exec '{sys.executable}' -c \"{detach}\"")
    game = program.parent / "pid"  # missing until the game starts, which on a slow computer is after the first question
    patches.setattr(frame_capture, "in_prefix", lambda pid, prefix: prefix == given["prefix"] and game.exists()
                    and str(pid) == game.read_text().strip())
    (tmp_path / "game").symlink_to(program.parent / "pid")
    assert shoot(**given)["capture"].startswith("shot_")
    assert (tmp_path / "stopped").exists() and not alive(program.parent)


@support.darwin_only
def test_a_process_is_told_by_the_server_folder_of_its_prefix(tmp_path):
    prefix, other = tmp_path / "prefix", tmp_path / "other"
    prefix.mkdir()
    other.mkdir()
    seen = os.stat(prefix)
    server = tmp_path / f"server-{seen.st_dev:x}-{seen.st_ino:x}"
    server.mkdir()
    (server / "tmpmap-1").write_bytes(bytes(4096))
    holds = "import mmap,sys,time; f = open(sys.argv[1], 'rb'); m = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ); f.close(); print(m[0], flush=True); time.sleep(30)"
    program = subprocess.Popen([sys.executable, "-c", holds, str(server / "tmpmap-1")], stdout=subprocess.PIPE)
    try:
        assert program.stdout.readline().strip() == b"0"
        assert frame_capture.in_prefix(program.pid, prefix) and not frame_capture.in_prefix(program.pid, other)
        assert not frame_capture.in_prefix(program.pid, tmp_path / "missing")
    finally:
        program.kill()
        program.wait()
        program.stdout.close()


@support.slow
@support.darwin_only
@support.patching
def test_the_prefix_named_in_env_is_the_one_stopped(patches, tmp_path):
    _, program = stage(patches, tmp_path)
    given = wine_that(tmp_path, f"exec '{program}'")
    shoot(**given, env=f"WINEPREFIX={tmp_path}/other")
    assert (tmp_path / "stopped").read_text() == f"-k {tmp_path}/other\n"


@support.slow
@support.darwin_only
@support.patching
def test_an_unanswered_question_is_not_taken_for_an_answer(patches, tmp_path):
    out, program = stage(patches, tmp_path)
    (program.parent / "slow").touch()  # the first question about the windows is not answered in time
    asked = frame_capture.ask
    patches.setattr(frame_capture, "ask", lambda *args, timeout=1: asked(*args, timeout=timeout))
    assert shoot(program)["surface"] == "WineMetalLayer: WineMetalView"
    windows = iter([{(5, 1): ("game", 1)}, {(5, 1): ("game", 10)}, {(5, 1): ("game", 20), (5, 2): ("launcher", 9000)}])
    patches.setattr(frame_capture, "surfaces", lambda *_: next(windows))
    assert frame_capture.drawing(types.SimpleNamespace(pid=1), "", 0, "native", {}) == (5, 1, "game"), "a window seen once is not judged"


@support.slow
@support.darwin_only
@support.patching
def test_stops_the_program_when_ps_does_not_answer(patches, tmp_path):
    program = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        (tmp_path / "ps").write_text("#!/bin/sh\nexit 1\n")
        (tmp_path / "ps").chmod(0o755)
        patches.setattr(os, "environ", os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}"})
        assert frame_capture.started_by(program.pid, "x") is None
        frame_capture.stop(program, "x", "native", {})
        assert program.poll() == -15
    finally:
        program.kill()
        program.wait()


@support.slow
@support.darwin_only
def test_a_failure_says_why_and_leaves_nothing(tmp_path):
    refuses = LEAVES + 'for a; do out=$a; done; mkdir "$out"; printf "1 / 9 MiB\\rerror: cannot write %s\\n" "$out" >&2; exit 1'
    for number, (options, expected) in enumerate((
            ({"first": "exit 3"}, "the program ended (exit 3) before it drew a frame"),
            ({"speed": 0}, "ended or stopped drawing within 1 s"),
            ({"start": refuses}, "gpucapture saved no frame: error: cannot write shot_"),
            ({"start": "exit 0"}, "gpucapture saved no frame: it said nothing"),
            ({"start": "exec sleep 60"}, "not captured in 0.3 s"))):
        patches, folder = support.Patches(), tmp_path / str(number)
        folder.mkdir()
        try:
            out, program = stage(patches, folder, **options)
            patches.setattr(frame_capture, "CAPTURE_S", 0.3)
            began = time.monotonic()
            said = raises(shoot, program)
            assert expected in said and str(folder) not in said, (number, round(time.monotonic() - began, 1), said)
            nothing_left(out, program)
        finally:
            patches.undo()


@support.slow
@support.darwin_only
@support.patching
def test_a_capture_that_fills_the_disk_is_stopped(patches, tmp_path):
    out, program = stage(patches, tmp_path, start=LEAVES + "exec sleep 60")
    free = iter([9])  # enough at the start, none once it writes
    patches.setattr(frame_capture.preflight, "free_gb", lambda _: next(free, 0))
    assert "less than 3 GB of disk free; nothing was saved" in raises(shoot, program)
    nothing_left(out, program)


@support.slow
@support.darwin_only
@support.patching
def test_a_cancelled_capture_stops_the_program(patches, tmp_path):
    out, program = stage(patches, tmp_path)
    event = threading.Event()
    call_context.RUN.cancel = event

    def cancel_once_it_runs():
        while not (program.parent / "pid").exists():
            time.sleep(0.05)
        event.set()

    try:
        threading.Thread(target=cancel_once_it_runs, daemon=True).start()
        assert "cancelled" in raises(shoot, program, seconds=60)
    finally:
        call_context.RUN.cancel = None
    nothing_left(out, program)


@support.darwin_only
@support.patching
def test_refuses_before_starting(patches, tmp_path):
    out, program = stage(patches, tmp_path)
    for arguments, expected in (({"seconds": 0}, "1 to 600"), ({"seconds": 1.5}, "1 to 600"), ({"label": "../x"}, "label holds"),
                                ({"wine": str(tmp_path)}, "no Wine at bin/wine"), ({"program": None}, "pass program"),
                                ({"env": "NOPE"}, "NAME=VALUE"),
                                ({"workdir": str(tmp_path / "gone")}, "workdir is not a folder: gone")):
        assert expected in raises(shoot, **{"program": program} | arguments), arguments
    os.environ["PERF_ENV"] = "DEBUG"
    assert "PERF_ENV" in raises(shoot, program)
    os.environ["PERF_ENV"] = ""
    os.environ["PERF_MIN_FREE_GB"] = "99999999"
    assert "not enough free disk" in raises(shoot, program)
    os.environ["PERF_MIN_FREE_GB"] = "0"
    config.LOCK.mkdir(parents=True)
    for owner in (None, str(os.getpid())):  # one being taken, one held by a live process
        if owner:
            (config.LOCK / "pid").write_text(owner)
        assert "a recording is running" in raises(shoot, program)
        assert config.LOCK.is_dir(), "another recording's lock stays"
    os.environ["PATH"] = "/nowhere"
    assert "macOS 27" in raises(shoot, program)
    assert not (program.parent / "pid").exists() and not list(out.iterdir())


@support.darwin_only
@support.patching
def test_the_lock_of_a_killed_recording_is_cleared(patches, tmp_path):
    stage(patches, tmp_path)
    gone = subprocess.Popen(["true"])
    gone.wait()
    config.LOCK.mkdir(parents=True)
    (config.LOCK / "pid").write_text(str(gone.pid))
    frame_capture.clear_dead_lock()
    assert not list(config.LOCK.parent.iterdir()), "neither the lock nor the takeover stays"


@support.slow
@support.darwin_only
@support.patching
def test_the_guard_is_not_taken_for_the_program(patches, _):
    """With SIP off, as on GitHub's Macs, ps shows the environment of /bin/sh: here Python, whose own it always shows,
    stands in for it."""
    popen, env = subprocess.Popen, os.environ | {frame_capture.MARK: "guard-test"}
    program = popen(["/usr/bin/true"], env=env, start_new_session=True)
    patches.setattr(subprocess, "Popen", lambda command, **options: popen(
        [sys.executable, "-c", "import time; time.sleep(30)"] if command[0] == "/bin/sh" else command, **options))
    watcher = frame_capture.guard(program.pid, "native", env)
    try:
        program.wait(10)
        time.sleep(0.5)  # the stand-in has started: until then ps shows no environment of its own
        assert frame_capture.started_by(program.pid, "guard-test") == set()
        assert frame_capture.ended(program, "guard-test", "native", env)
    finally:
        watcher.kill()
        watcher.wait()


def group_of(leader):
    """Returns the processes still in the group `leader` made."""
    return subprocess.run(["pgrep", "-g", str(leader)], capture_output=True, text=True).stdout.split()


@support.darwin_only
def test_the_guard_stops_the_program_of_a_killed_server(tmp_path):
    program = subprocess.Popen(["sleep", "60"], start_new_session=True)
    server = subprocess.Popen(["sleep", "0.2"])
    watcher = subprocess.Popen(["/bin/sh", "-c", frame_capture.GUARD, "guard", str(server.pid), str(program.pid), ""],
                               start_new_session=True)
    try:
        assert program.poll() is None
        server.wait()
        assert program.wait(timeout=5) == -15
        assert watcher.wait(timeout=2) == 0, "the guard leaves with the program"
        assert not group_of(watcher.pid), "and leaves nothing of its own"
    finally:
        program.kill()
        watcher.kill()
        watcher.wait()


@support.slow
@support.darwin_only
def test_the_guard_kills_a_program_that_ignores_the_first_signal(tmp_path):
    ready = tmp_path / "ready"
    program = subprocess.Popen([sys.executable, "-c", "import pathlib, signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                                "pathlib.Path(sys.argv[1]).touch(); time.sleep(60)", str(ready)], start_new_session=True)
    gone = subprocess.Popen(["true"])
    gone.wait()
    end = time.monotonic() + 10
    while not ready.exists() and time.monotonic() < end:
        time.sleep(0.05)
    watcher = subprocess.Popen(["/bin/sh", "-c", frame_capture.GUARD, "guard", str(gone.pid), str(program.pid), ""],
                               start_new_session=True)
    try:
        assert program.wait(timeout=15) == -9
        watcher.wait(timeout=5)
    finally:
        program.kill()
        watcher.kill()
        watcher.wait()


@support.patching
def test_quota_and_deletion_cover_only_our_captures(patches, tmp_path):
    ours, newest, xcode = "a_20260101-000000", "b_20260102-000000", "frame-from-xcode"
    for number, name in enumerate((ours, newest, xcode)):
        (tmp_path / f"{name}.gputrace").mkdir()
        (tmp_path / f"{name}.gputrace" / "capture").write_bytes(bytes(2**20))
        os.utime(tmp_path / f"{name}.gputrace", (number + 1, number + 1))
    patches.setattr(config, "OUT", tmp_path)
    patches.setattr(config, "LOCK", tmp_path / "locks" / "recording.lock")
    patches.setattr(config, "BASELINES", tmp_path / "baselines.json")
    assert "no run" in raises(lambda: run_delete.tool_perf_runs_delete([xcode]))
    got = run_delete.tool_perf_runs_delete([newest])
    assert got["files"] == [f"{newest}.gputrace"] and got["bytes"] >= 2**20 and (tmp_path / got["files"][0]).exists()
    retention.prune_to_quota(tmp_path, 1, newest)
    assert not (tmp_path / f"{ours}.gputrace").exists()
    assert (tmp_path / f"{newest}.gputrace").exists() and (tmp_path / f"{xcode}.gputrace").exists()
    longest = "x" * 100 + "_20260103-000000.gputrace"
    (tmp_path / longest).mkdir()
    patches.setattr(config, "READ", [tmp_path.resolve()])
    assert paths.run_file(longest) == (tmp_path / longest).resolve(), "the longest label is still read by name"
    run_delete.tool_perf_runs_delete([longest, f"{newest}.gputrace"], dry_run=False)
    assert not (tmp_path / longest).exists()
    assert not (tmp_path / f"{newest}.gputrace").exists()


def test_the_action_is_reachable_only_through_perf_record():
    assert registry.route("perf_record", {"action": "capture", "label": "x"}) == ("perf_capture", {"label": "x"})
    assert "unknown tool" in raises(lambda: registry.route("perf_capture", {"label": "x"}))
    if sys.platform == "win32":
        assert "macOS 27" in raises(lambda: shoot(pathlib.Path(sys.executable)))
