# ADR-0012: A core profile of tools

**Reader:** people

- **Status:** proposed (draft: nothing in the code depends on it yet)
- **Date:** 2026-11-25 (drafted as ADR-0011; renumbered to 0012 on 2026-12-12, because 0011 is the Python 3.11 floor)
- **Decided by:** the owner (not yet decided)

## Context
Every MCP client reads the whole tool list when it connects, and an agent has to choose among the tools on it. Today the
list has 30 tools (`len(registry.TOOLS)`). When this was drafted (2026-11-25, on a development branch that was never
released) it had 28 tools and 35 787 characters. The measured history is in [v0.28.0 evidence](../evidence/v0.28.0.md):
45 186 characters at 0.27.3, then 26 tools and 33 072 characters at 0.28.0 after the work that shortened it.
`tests/test_server.py` (`test_tools_list_stays_short`) holds a budget, and each new tool costs about 900 to 1 200
characters, so the budget has been raised with every tool added.

Most people who install the server do five things: record a program, list recordings, compare two, judge one against a
baseline, and ask what is wrong. The rest (trace tables, `.gputrace` captures, screenshots, Wine logs, sweeps, workload
downloads, PresentMon) is for someone who is already digging.

## Decision (proposed)
Take option B: keep all tools by default, and let `METAL_TRACE_PROFILE=core` list only the core ones.

## Alternatives considered
| Option | For | Against | Why yes / no |
|---|---|---|---|
| A. One list of every tool, always (today) | nothing to explain; no new setting | the list keeps growing; every client pays for tools it never calls | No, the cost grows with each version |
| B. `full` by default, `core` on request through one environment variable (proposed) | no one loses a tool they use; a client that wants a short list asks for it; one place to read the choice | a tool outside the core is unreachable in `core` (a clear error says how to switch); one more thing to document and test | Yes |
| C. `core` by default, `full` on request | shortest list for newcomers | silently hides tools from people who update; breaks agents that already call them | No, a hidden tool is a break (ADR-0010 names the tool names as public surface) |
| D. Two servers (core and extras) | each stays small | two registrations to explain and two processes | No, too much for one maintainer |

**The core proposed (10 tools):** `perf_record`, `perf_attach`, `perf_runs`, `perf_compare`, `perf_check`,
`perf_baseline`, `perf_baseline_record`, `perf_ab`, `perf_diagnose`, `project_info`. When this was drafted, their
definitions weighed 15 285 of the 35 787 characters (43 %), measured on 2026-11-25. All ten names exist in
`registry.TOOLS` today.

**What `core` does:** `tools/list` answers with those ten; `tools/call` of any other tool is refused with
`tool "X" is not in the core profile; set METAL_TRACE_PROFILE=full (the default) to use it`. Resources and prompts do not
change. An unknown value of the variable is an error at start, never a silent `full`.

## Consequences
- **Positive:** an agent that only needs the five jobs sees ten tools, not thirty; the budget test can hold two
  numbers (core and full).
- **Negative / cost:** a second path through `registry` and its tests; the README's tool table must say which tools are core.
- **Not decided here:** whether `perf_gate` (the verdict against fixed limits) belongs in the core. It is read-only and cheap,
  so the owner may want it.

## Revisit when
The owner decides, or the list passes 40 000 characters, or a client reports that it truncates the list.
