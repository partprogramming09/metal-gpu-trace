"""The one rule to stop the program a recording launched, and nothing else: recording.py uses it when a recording is
cancelled and perf_record.sh, which runs this file by its path, when one ends.

Usage: python3 -I program_group.py <process group> [program name]   (no name: a group the script made itself)
"""
import os
import pathlib
import signal
import subprocess
import sys
import time

UNSURE = "{} may still be running"  # recording.py tells the client a line of the script's that says it
LEFT_RUNNING = f"ps failed three times, so {UNSURE}"


def holds_program(group, name):
    """Returns whether process group `group` is still the one of the program `name`: its leader runs that program, or
    the leader is gone while the group lives on (a pid is not reused while a process group holds its number; a
    leader in state Z ended and still holds it). None when ps fails three times: it is asked for launchd (pid 1) too, which
    always runs, so a failure is not taken for a leader that is gone. With no `name` the group is the caller's own making,
    whose leader may bear any name (a #! script is its shell)."""
    if name is None:
        return True
    for _ in range(3):
        try:
            listed = subprocess.run(["ps", "-o", "pid=,stat=,comm=", "-p", f"1,{group}"], capture_output=True,
                                    text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            listed = ""
        rows = {row[0]: row[1:] for line in listed.splitlines() if len(row := line.split(None, 2)) == 3}
        if "1" in rows:
            state, leader = rows.get(str(group), ("Z", ""))
            return state.startswith("Z") or pathlib.PurePath(leader.strip()).name == name
        time.sleep(0.2)
    return None


def kill_program(group, name):
    """Stops the process group `group`, the program `name` a recording launched and the children it started, never
    another process with its name: SIGTERM first, then SIGKILL when it ignores it (a game that catches SIGTERM kept
    running for 40 minutes after its recording was cancelled). A group that is gone, 0 or the caller's own, 1 and
    below, or whose leader now runs another program, is left alone. shortcut: a child that leaves the group (setsid
    or setpgid) is out of reach; following it means tracking every descendant, worth it only if a program does that.
    Returns "", or LEFT_RUNNING for `name` when ps could not say whose the group is, which leaves it alone too."""
    if group <= 1 or group == os.getpgrp():
        return ""
    try:
        os.killpg(group, 0)  # gone already: nothing to stop, nor to ask ps
        if not (held := holds_program(group, name)):
            return LEFT_RUNNING.format(name) if held is None else ""
        os.killpg(group, signal.SIGTERM)
        for _ in range(6):
            time.sleep(0.5)
            os.killpg(group, 0)
        if held := holds_program(group, name):
            os.killpg(group, signal.SIGKILL)
        elif held is None:
            return LEFT_RUNNING.format(name)
    except (ProcessLookupError, PermissionError):
        pass
    return ""


if __name__ == "__main__":
    for asked in (signal.SIGINT, signal.SIGTERM):  # a second one, as the script ends, must not leave the program running
        signal.signal(asked, signal.SIG_IGN)
    said = kill_program(int(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else None)
    if said:
        print(said, file=sys.stderr)
