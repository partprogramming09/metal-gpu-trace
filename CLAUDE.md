# metal-gpu-trace

lanzamientos: continuo

Tipo: abierto

MCP server (stdio and Streamable HTTP, JSON-RPC, standard library only) and scripts that record Wine, macOS or native
Windows programs and read the recordings back. macOS uses Instruments' Metal System Trace on Apple silicon; Windows
uses PresentMon. Published as `metal-gpu-trace` on PyPI.

**Modo de los docs:** terceros (the package is published on PyPI; docs name no personal tools).

Antes de tocar documentación, lee `.claude/ROUTING.md`. Mapa de piezas y flujo: `.claude/ARQUITECTURA.md`.

## Where things live

- Server and tools: `metal_trace_mcp.py` (`INSTRUCTIONS`, the text clients read), `registry.py` (tools, resources),
  `tool_schemas.py`, `prompts.py`, `protocol.py`, `stdio.py`, `http_transport.py`, `worker.py` (JSON-RPC),
  `call_context.py` (cancel and progress of the running call).
- Recording: `recording.py`, `perf_record.sh` (macOS), `perf_record_windows.py` (Windows engine),
  `program_group.py` (stops the launched program, for the script and the server),
  `run_identity.py` (the layer and commit of a run, also read by the analysis).
- Summaries: `perf_report.py` (macOS `.trace`; `perf_report_tables.py` reads each table), `gputrace_read.py` (`.gputrace`), `metrics.py` (the numbers both
  engines share, and `SCHEMA_VERSION`).
- Analysis: `experiments.py`, `analysis.py`, `diagnosis.py` (verdict and advice). Project and paths: `project.py`, `paths.py`. Facts: `data/`.
- Tests: `tests/test_*.py` per area, `tests/run.py` without pytest, `tests/conformance/` (official MCP SDK as a
  client), `tests/golden/` (contract with clients). Windows machine scripts: `windows/` (repo root, not in `tests/`).

## Rules

- Usage rules belong in `INSTRUCTIONS`, so they travel with the server: one recording at a time, 30 s or more under
  Wine, compare recordings of 100 frames or more, repeat a run before calling a change real.
- Prefer dependencies that already exist when they save work, and say what each costs (install size, supply chain, a
  higher Python floor); Python 3.11 or newer stays ([ADR-0011](docs/adr/0011-python-3-11-floor.md)); run scripts with `python3 -I` ([ADR-0008](docs/adr/0008-lift-the-standard-library-only-rule.md)).
- Summaries are shared: no machine name, UUID or absolute path in them or in the repo.
- Every change gets a test in the matching `tests/test_*.py` and a line in `CHANGELOG.md` under the version it ships in.
- While working, `python3 -I tests/run.py --fast` (or the touched modules by name); before a commit, the whole
  `python3 -I tests/run.py`, which must print `ok`. Mark a test over 2 s with `@slow` from `tests/support.py`. Lint as CI does: `uvx ruff@0.14.0 check src tests tools`. `python -m pytest tests` also runs the Windows tests on
  Windows.
- `tools/list` has a budget (`test_tools_list_stays_short`): a new argument or action frees its characters elsewhere;
  raising the limit needs the owner's decision.
- Commits are fine without asking; never tag, push, merge or release without the owner's explicit go-ahead.
- `main` is protected: every change, docs included, reaches it through a pull request whose checks pass (the macOS and
  Windows jobs skip themselves on text-only changes). Push and open the PR only once the owner says so.
- Before committing a feature that adds or renames summary keys or samples a clock: record one short real run and read
  the new keys in its summary, check each name against `docs/guides/data-and-lifecycle/json-keys.md` (no clash with a
  neighbour key or value), and run `/code-review` on the diff. Fixes found after the commit cost a second commit.
- When a PR merges, update `Estado` and `Siguiente paso` of its plan in `docs/plans/` in the same session.

## Summary contract (from `schema_version` 3)

- A summary has a `common` block both engines write (frame pacing, memory pressure, graphics API) and, beside it, the
  keys each backend already had. A metric that cannot be measured the same way on both platforms is
  `{"comparable": false, "reason": ...}`, never an invented number. Each metric block says its `source`.
- A new field goes in `common` only when macOS and Windows mean the same thing by it; otherwise it stays in the
  backend's own keys. Adding a key to `common` needs its definition in `docs/guides/` and the key-list test updated.
- Existing keys do not move or change meaning (unless an owner-approved plan says so); readers (`perf_compare`, `perf_history`, `perf_runs`) keep reading
  generations 1, 2 and 3.
- Both engines write the shape through shared code in `metrics.py`, not by hand twice.

