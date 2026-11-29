# ADR-0011: Python 3.11 is the floor

**Reader:** people

- **Status:** accepted (supersedes [ADR-0003](0003-python-3-9-floor.md))
- **Date:** 2026-11-29
- **Decided by:** the maintainer

## Context
ADR-0003 kept Python 3.9 so the tool ran with the `python3` that the macOS Command Line Tools bring. Python 3.9 reached
end of life in 2025-10 and 3.10 in 2026-10: neither gets security fixes any more. Since [ADR-0008](0008-lift-the-standard-library-only-rule.md)
the package runs with `uvx`, which brings its own Python, so the system `python3` is no longer the way in.

## Decision
Support Python 3.11 or newer (`requires-python = ">=3.11"`, ruff `target-version = "py311"`). CI tests 3.11 and the
newest stable Python, both on `ubuntu-latest`. `tomllib` and the 3.10 and 3.11 syntax are available, though the code
does not need to use them all at once.

On a Mac, `perf_record.sh` summarises a recording with the Python that runs the server (`METAL_TRACE_PYTHON`, set by
`recording.py`), not the system `python3` (3.9). If that Python is older than 3.11 the script stops with the command to
run (`uvx metal-gpu-trace`), and `doctor` and `preflight` say the same. `init` and `doctor` still start on an older
Python so they can print that message.

## Alternatives considered
| Option | For | Against | Why yes / no |
|---|---|---|---|
| 3.11 floor (chosen) | Supported until 2027-10; `uvx` installs it on its own | The Mac's own `python3` (3.9) can no longer run the server | Yes |
| 3.9 floor (before) | Runs with the Python macOS ships | No security fixes since 2025-10; a CI job pinned to an old runner image | No |
| 3.14 or the newest only | Longest support | Excludes Linux and Windows machines on an older, still supported Python | No |

## Consequences
- **Positive:** one Python for the tests and for the recording script; no pinned runner image in CI.
- **Negative / cost:** `python3 -I src/metal_gpu_trace/metal_trace_mcp.py` on a fresh Mac needs `uv run --python 3.11 python -I ...` or a newer Python installed; users on 3.9 or 3.10 must switch to `uvx`.
- **Harder:** the recording script has to be told which Python to use, and cannot assume `python3`.

## Revisit when
3.11 reaches end of life (2027-10), or a feature of a newer Python saves real work.
