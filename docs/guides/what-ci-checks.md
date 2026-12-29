---
title: What CI checks and what a Mac must check
description: Which checks GitHub runs on every change, which ones only a real Mac, Windows PC or person can do, and a short list to run by hand before a release.
---

# What CI checks and what a Mac must check

**Reader:** people who send a change or publish a version. Reviewed 2026-12-12.

**In short:** CI runs the tests and the lint on hosted Linux, macOS and Windows machines, where no real recording can be made. It proves the code is consistent but never that a recording works. A recording, a Wine program, PresentMon and an Xcode capture are checked by hand, with the short list at the end.

## What CI runs

Defined in `.github/workflows/test.yml` (on every push and pull request) and `security.yml` (on pull requests). Two more workflows run in other cases: `publish.yml` on a `v*` tag, and `workloads.yml` by hand.

| Job | Where | What it proves | What it cannot prove |
|---|---|---|---|
| `test` | Ubuntu, Python 3.11 (the floor) and the newest stable `3.x` | `python -I tests/run.py`: every test, with recordings and system commands replaced by fakes | that `xctrace` or PresentMon exist or answer as the fakes assume |
| `macos` | `macos-latest`, Python 3.13, only when a file under `src/`, `tests/` (except `tests/conformance/`) or `tools/`, or `test.yml` itself, changed | the same tests with macOS's own `ps`, `pkill` and zsh, which the shell-script tests need | a real recording: the runner has no program to record and no display to pace it |
| `windows` | `windows-latest`, Python 3.13, only when a Windows file changed | `tests/run.py` on `test_windows_pure`, `test_analysis`, `test_cli`, `test_init` and `test_server`, then `pytest` on `test_perf_record_windows.py`: the pure functions of the Windows engine, and the shared analysis, CLI, setup and server tests | a real PresentMon recording, a GPU, administrator rights |
| `wheel` | Ubuntu, Python 3.11 | the built wheel installs in a fresh venv, and `--version` and one `initialize` reply work (`tests/smoke_wheel.sh`) | anything past start-up |
| `conformance` | Ubuntu, Python 3.13 | the official MCP SDK, as a client, talks to the server in both protocol eras | clients that are not that SDK |
| `lint` | Ubuntu | `ruff` at the pinned version, 0.14.0 | style that ruff does not check |
| `gitleaks` | Ubuntu, pull requests | no secret in the pull request's commits | a secret already published |

The `gitleaks` job installs the gitleaks CLI at a fixed version and checks its SHA-256 before it scans. `publish.yml` runs the tests again on a `v*` tag, checks that the tag, the code and `server.json` name the same version, then builds, publishes to PyPI and the MCP Registry, and creates the GitHub release. `workloads.yml` is started by hand and builds the test programs (bgfx `drawstress` for macOS and Windows, and the Godot project).

## What only hardware or a person can check

| Needs | Why CI cannot | Where it is recorded |
|---|---|---|
| A Mac with macOS 27 | a quick recording reads what macOS keeps of a program that really draws | [A quick recording](./recording/quick.md) |
| A Mac with Xcode and a free GPU | Instruments records through the GPU of a Mac, and a locked or busy Mac changes the numbers | [Recording](./recording/index.md) |
| Wine or CrossOver and a Windows program | the prefix, the layer and the program are the user's | [Recording](./recording/index.md) |
| A Windows PC, PresentMon and administrator rights | no hosted runner gives them | `windows/` scripts and their notes |
| A real `.gputrace` | it takes macOS 27 with a screen (`perf_record action=capture`), or Xcode | [Capture tools](./reading-traces/capture-tools.md) |
| The low-power switch and heat | `sudo pmset` and a warm laptop | [Summarizing](./summarizing/index.md) |

## The shortest list to run on a Mac before a release

Ten minutes, on a Mac with Xcode, the screen unlocked and nothing else using the GPU. Each line says what you should see.

| # | Do | You should see |
|---|---|---|
| 1 | `python3 -I tests/run.py` | the line `ok` after a count of tests |
| 2 | `uvx ruff@0.14.0 check src tests tools` | `All checks passed!` |
| 3 | `metal-gpu-trace doctor` | `ok` on `xctrace`, both disks, `screen`, `gpu` and `lock`, and the last line `ok: a recording can start` (a `busy` on `gpu` means close the other program first) |
| 4 | ask the agent: "fetch the drawstress workload and record it for 15 seconds, natively" | a summary with `gpu.frames` of 100 or more and a `fps_estimate` |
| 5 | the same recording with `tier=quick` (macOS 27) | `gpu.source` is `metalperftrace`, and `graphics_api.chain` is `metal` |
| 6 | record the one of step 4 again, then `metal-gpu-trace compare FIRST SECOND` (the two run names from `metal-gpu-trace runs`) | a `metrics` block and `context.same: true`; two equal runs are `same` |
| 7 | `metal-gpu-trace gate FIRST --budgets FILE` with a file whose limits you know the run meets | exit code 0, then a limit it misses gives exit code 1 |
| 8 | `perf_record` with `fingerprint_paths` naming the program | `context.fingerprint` with the program's name, a 16-digit hash and its size, and `context.env_keys` with names only |

## Measuring a pull request on your Mac

`python3 -I tools/measure_pr.py 193` records the `drawstress` program with the recorder of pull request 193 and with the
one of the commit it starts from, in the order base, PR, PR, base, and says whether anything differs. The program is the
same on both sides, so a number that moves comes from the recorder.

| Exit code | Meaning |
|---|---|
| 0 | every metric is the same, and no key of the summary was lost or turned null |
| 1 | a metric's ranges do not touch and it moved 5 % or more, in either direction; or a key was lost; or the pull request cannot record, twice, and its base can; or all of its recordings have under 100 frames |
| 2 | not measured: a locked screen, a hidden window, a fork, the base cannot record |

It needs a Mac ready to record (`metal-gpu-trace doctor`) and the `gh` command. `--rounds 1` halves the recordings but
two runs a side separate by chance far more often; `--api d3d11-x86 --wine DIR --prefix DIR` measures through Wine.

**You start it; GitHub cannot.** This repository is public, and a Mac registered as a GitHub runner could end up running a
stranger's code. The command still runs the pull request's code as you, with your files within reach: read the change first. It
refuses one from a fork without `--fork`, gives the code none of your shell's tokens, and sends nothing to GitHub.

## After a change to Windows or to captures

If you changed Windows code, repeat 4 and 5 on a Windows PC (`windows/` has the scripts). If you changed the `.gputrace`
reader, run `capture_summary` on a capture taken in Xcode and compare its counts with Xcode's own.

A step that cannot run (no Windows PC, no capture) is written in the release's proof file as **not tested**, with the
command that would test it, and the improvement it covers ships marked 🧪 (see [How this project is documented](./how-we-document.md)).
