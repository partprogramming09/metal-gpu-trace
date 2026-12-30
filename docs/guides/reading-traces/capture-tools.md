# The capture tools

**Reader:** people who read or compare `.gputrace` captures through the server, or who change `tool_capture_*`. Reviewed 2026-12-23.

> **In short:** four actions of `capture_read` read a Metal capture. `capture_summary` counts what is in one (how many draws, which named groups).
> `capture_diff` compares two ("5 draws now, 3 before"), matching groups by name. `capture_records` shows the raw entries, to
> check the other two. `capture_passes` names the pass and the draw where a drawing fault appears. None tells how long anything took. Read [the format](./gputrace-format.md) first: ids and trust are there.

A capture comes from Xcode or from [`perf_record action=capture`](../recording/frame-capture.md), whose answer names it. Every
action takes that bare name (`demo_20260101-120000.gputrace`, looked up in the runs folder) or a path.

## `capture_summary`

`tool_capture_summary(capture)` (`traces.py::tool_trace_query`) resolves the path with `paths.allowed` and calls `gputrace_read.summarize`
(`gputrace_read.py::summarize`), which reads every record once and returns:

| Key | What it is |
|---|---|
| `capture` | the bundle's name, never its path |
| `records` | how many records the stream has |
| `command_buffers` | records with id -16343 (`commandBuffer`) |
| `render_encoders` | records with id -16353 (`renderCommandEncoder`) |
| `draw_primitives` | records with id -16218; indexed, instanced, indirect and mesh draws have other ids and are **not** counted (`gputrace_read.py::summarize`), so a scene can show `0` and still draw |
| `debug_groups`, `signposts` | the labels of the `pushDebugGroup` / `insertDebugSignpost` records, in order (first printable string; no cut here) |
| `pops` | how many `popDebugGroup` records |
| `calls` | every distinct `(id, signature)` with `count`, `name` and `certainty`, most frequent first |

The tool adds `calls_total` (distinct pairs; **not** `records`) and keeps the first 100 of `calls` (`traces.py::tool_trace_query`).
`command_buffers` and `render_encoders` come from `probable` ids and the answer does not say so (only `calls` entries carry
`certainty`): read them as probable (F3, [limits](./limits.md)).

## `capture_diff`

`tool_capture_diff(a, b)` (`traces.py::tool_trace_query`) calls `gputrace_read.diff` (`gputrace_read.py::diff`), which runs `counts` (`gputrace_read.py::counts`) on
each capture, walking the records with a stack of open debug groups:

| Record | Effect | Line |
|---|---|---|
| `pushDebugGroup` | opens a group named by its label: first printable string, **cut at 200 characters**; no string of 3 or more characters is `(unnamed)`, so all such groups merge | `gputrace_read.py::counts` |
| `popDebugGroup` | closes the innermost group; a pop with nothing open is ignored | `gputrace_read.py::counts` |
| any other record with a **confirmed** name that is not a signpost | adds 1 to the capture's total for that name and to the innermost open group. `probable` ids, unknown ids, signposts and the three markers are **not counted**: a change touching only those shows no difference | `gputrace_read.py::counts` |
| groups with the same label | add up; a group never popped runs to the end of the stream (`tests/test_capture.py::test_groups_with_the_same_label_add_up_and_an_unpopped_group_runs_to_the_end`, not run) | `gputrace_read.py::counts` |

| `diff` field | Rule | Line |
|---|---|---|
| `captures` | `{"a": <name>, "b": <name>}` | |
| `totals` | `{<call>: {"a": n, "b": n, "delta": b - a}}`: one entry per confirmed call that **either** capture makes, delta 0 included | `gputrace_read.py::diff` |
| `groups` | `[{"name": <label>, "a": {<call>: n}, "b": {...}}]`: only groups where **some call differs**, with only the differing calls; a group in one capture only has `{}` on the other side; largest total change first, then by name; the tool keeps 100 and adds `groups_total` | `gputrace_read.py::diff`, `traces.py::tool_trace_query` |
| `aligned_by` | `"debug_group"` or `"whole_capture"` (neither capture has a group: `groups` is empty, only `totals` says anything) | `gputrace_read.py::diff` |

Published example (synthetic streams, [proof of 0.26.0](../../evidence/v0.26.0.md#capture_diff-compares-two-captures)):

```text
aligned_by: debug_group
totals: drawPrimitives {a: 3, b: 5, delta: 2}, setRenderPipelineState {a: 1, b: 1, delta: 0}
groups: [{name: main, a: {drawPrimitives: 2}, b: {drawPrimitives: 4}}]
```

`shadow` is absent because it did not change, whatever its order in each capture. The test building this pair is
`tests/test_capture.py::test_diff_of_the_example_in_the_evidence` (not run).

## `capture_records`

`tool_capture_records(capture, offset=0, limit=100)` (`traces.py::tool_trace_query`) returns one page of raw records, each
`{"offset", "size", "id", "signature", "name", "strings"}` with at most 3 strings; `name` is `None` when the id is not in `CALLS`.
It is for checking what the reader sees when a summary looks wrong. The page is cut from **all** the records (`traces.py::tool_capture_records`), so
each page reads the whole stream again. The default limit is 100 against 50 for `trace_query`; the schema says "default 50"
(`tool_schemas.py::PAGE`), wrong for this tool (limit 8). The same reader is a script: `python3 -I src/metal_gpu_trace/gputrace_read.py
<capture.gputrace> [--records]` prints the summary as JSON, or one line per record (the module docstring of `gputrace_read.py`, `gputrace_read.py::main`); **not run**.

## `capture_passes`

`capture_read action=passes` (`capture_passes.py::tool_capture_passes`) asks Apple's `gpudebug`, part of macOS 27, for the picture each
render pass leaves (its first colour attachment), looking into debug groups at any depth. It opens a session of its own,
ends it, and writes nothing beside the capture. The capture must open on this Mac, as in Xcode: one made through D3DMetal may
ask for a depth format Apple silicon lacks, and the error then gives `gpudebug`'s reason.

| Arguments | Answer |
|---|---|
| `capture` | `ok`, and `suspects`: for each black or magenta area of the last picture, `first_pass` (the first pass that has it), `last_clean_pass` and `first_draw` (its path, shaders and place in the pass). `also_in`, when present, lists earlier passes whose texture has the area too: look there when the clean pass drew something unrelated, such as a mask |
| `a` (good) and `b` (faulty) | `same`, or `first_difference`: `kind` `structure` (another pass, size or format) or `picture` (with `cells`, `changed_share` and `first_draw`) |

When no draw can be blamed, `first_draw` holds `why`: the area was so before the first draw, or the two passes do not make the
same draws. Limits:

- An invalid number (NaN) in a texture comes out of `gpudebug` as black: the answer says where the black starts, not why.
- One capture alone cannot tell a fault from a place that is black on purpose; a good capture beside it can.
- A pass whose picture cannot be decoded is skipped and says why in `unread`.
- Only the first colour attachment is read, so a fault in depth, or in a second attachment, shows in the pass that uses it.
- At most 200 passes are read: the last ones or, with `a` and `b`, those that reach the place where their lists part; `first_passes_left_out` and `last_passes_left_out` count the rest. Of one pass, its draws (the last 64 with one capture). 240 s at most: when they run out while looking for the draw, the pass is still named and `first_draw` holds `why`.

## What the reader cannot tell you

These limits are those of `capture_summary`, `capture_diff` and `capture_records`, which read the file without `gpudebug`.

All of this follows from what the code returns (**confirmed**), not from a real capture:

| Cannot | Why |
|---|---|
| **Time** | The output is names, ids, counts and labels: what was drawn, not how long it took. GPU time comes from a `.trace` and its summary |
| **Resources and shaders** | Arguments are not decoded: buffers, textures and shader code are not in the output, only a record's printable strings |
| **Memory is the file's size** | `records` reads the whole `capture` file into memory (`read_bytes`, `gputrace_read.py::records`) and `diff` reads two. The size of a real `capture` file was never seen; **not measured** |

Back to the [index](./index.md).
