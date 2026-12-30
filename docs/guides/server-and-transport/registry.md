# The tool registry

**Reader:** people who add, rename or describe a tool. Reviewed 2026-12-27.

[Index](./index.md)

**In short:** the registry is the menu of what an agent can ask for: 15 tools, a few read-only data files and six ready-made prompts. It is plain data, one row per tool; the same row feeds the list the agent sees, the check of its arguments and the function that runs. Tests keep the menu and the README in agreement.

`registry.py` imports the domain modules (`analysis`, `experiments`, `recording`, `traces`, `workloads`, `project`) and puts their functions in tables. It runs nothing. The shapes and words of the arguments are in `tool_schemas.py`, the prompts in `prompts.py`.

## Tools

`TOOLS` (`registry.py::TOOLS`): a name maps to `(function, schema, hints)`.

| Part | What it is |
|---|---|
| `function` | The domain function, such as `recording.tool_perf_record`: keyword arguments in, dictionary out |
| `schema` | JSON Schema from `schema(properties, required)` (`tool_schemas.py::schema`); the client sees it as `inputSchema`, `worker.check_arguments` checks a call against it |
| `hints` | From `hints(title, destructive, idempotent, open_world)` (`tool_schemas.py::hints`), they become MCP annotations. Default read-only; `destructive=True` or `False` says the tool writes and whether its writes stop programs |

8 of the 15 tools are read-only and 7 write ([E4](./evidence.md#e4-how-many-tools-how-many-write-which-ask-the-person)). Four carry `destructiveHint: true`: `perf_record`, `perf_baseline` and `perf_experiment`, because they stop programs, and `perf_runs_delete`, because it deletes recordings.

What `tools/list` builds from a row (`protocol.py::handle`):

| Field | Rule |
|---|---|
| Description | The function's docstring (`inspect.cleandoc`) |
| No properties | `additionalProperties: false` |
| Paged output | `perf_runs`, `trace_query` and, through `capture_read`, `capture_records` (`PAGED_TOOLS` `registry.py::PAGED_TOOLS`) get the paged schema (`PAGED` `tool_schemas.py::PAGED`) |
| `META` | Adds `anthropic/requiresUserInteraction` to the tool that downloads and installs (`perf_install`, `registry.py::META`), so a client that honours it asks the person each time (E4) |

## Resources and prompts

- **Resources** (`registry.py::RESOURCES`): one for all GPU families and one per family in `data/apple-gpu-families.json`, read-only JSON, and three that change as recordings are made (`metal-trace://runs/latest`, `metal-trace://project`, `metal-trace://workloads`, never cached); eight in the recorded `resources/list` ([E9](./evidence.md#e9-what-the-server-answers-as-the-tests-recorded-it)). Recordings are served differently: `metal-trace://runs/<run>` is a template (`resources/templates/list`) that `protocol.handle` serves by reading the summary (`protocol.py::handle`).
- **Prompts** (`PROMPTS`, `prompts.py::PROMPTS`): `compare-layer`, `diagnose-stutter`, `bisect-regression`, `triage-regression`, `audit-bgfx`, `setup-ci-gate`. Each `render` builds text for the agent; the server runs nothing, and `prompts/list` leaves `render` out (`protocol.py::handle`). `prompts/get` drops every argument that is empty or fails `paths.name_ok` before `render` (`protocol.py::handle`).

Beside the registry, `skills.py` serves the agent skill of `skills/metal-gpu-trace` through the [Skills extension of MCP](https://modelcontextprotocol.io/extensions/skills/overview): `skills/list` and `skills/get` answer its front matter with the size and SHA-256 of its file, and `resources/read` of `skill://metal-gpu-trace/SKILL.md` its text, in both eras. The extension is declared only when the file is there. The wheel carries a copy in `data/skills/`; `pyproject.toml` puts it there.

## What pins the registry

- `test_tool_schemas_match_signatures` (`tests/test_server.py::test_tool_schemas_match_signatures`): every argument a function takes is in its schema, every one without a default is required, and an extra schema name is allowed only when the function forwards `**kwargs` (`tools/call` refuses names the schema lacks).
- `test_readme_lists_every_tool` (`tests/test_server.py::test_readme_lists_every_tool`): both READMEs hold a row per tool.
- The count 26 is in four places (`tests/test_server.py::test_perf_panel_is_gone`, `tests/test_server.py::test_server`, `tests/test_server.py::test_http`, `tests/test_server.py::test_tool_shape`) and `tests/golden/protocol.json` holds the full `tools/list`: adding a tool changes all on purpose ([Touching it](./touching.md)).
