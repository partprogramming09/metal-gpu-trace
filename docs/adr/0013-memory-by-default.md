# ADR-0013: Whether a recording captures Metal memory by default

**Reader:** people

- **Status:** proposed (draft: nothing in the code changes unless the owner picks B or C)
- **Date:** 2026-11-25 (drafted as ADR-0012; renumbered to 0013 on 2026-12-12, because 0011 is the Python 3.11 floor and 0012 is the core profile)
- **Decided by:** the owner (not yet decided)

## Context
`perf_record` takes a `tier`: `light` (no Metal memory table, no counters), `standard` (the default: Metal memory), `deep`
(memory, GPU counters and a kept `.trace`). Metal memory is the table that costs the most to read from a `.trace`: the
README measured 41 % faster summarising with `PERF_MEMORY=0` on a 626 MB trace, and says most of a recording's
2 MB per 10 s is the memory samples. What the table gives: `metal_mib_peak`, `common.memory_pressure` and
`perf_memory_breakdown`.

What was measured since:
- On a native program (`drawstress`, `api=mtl`, 5 s runs, 2026-11-17, [v0.27.0 evidence](../evidence/v0.27.0.md#tier-light-standard-and-deep)):
  standard 36.0 s and 38.0 s, light 34.2 s and 36.1 s, about 2 s of 36. The memory table of that run was 15 757 lines,
  305 304 B plain and 53 561 B gzip.
- Under Wine, where the export takes minutes, the saving was **not measured**.

## Decision (proposed)
Take option A: keep `standard` (memory on) as the default, and advise `tier: light` for Wine runs where speed matters
more than memory numbers, until a Wine measurement says otherwise.

## Alternatives considered
| Option | For | Against | Why yes / no |
|---|---|---|---|
| A. Keep `standard` as the default (proposed) | memory numbers (`metal_mib_peak`, pressure) are in every summary, so a comparison never lacks them; no change for anyone; the native saving is only about 5 % | slower under Wine, by an amount nobody has measured | Yes, for now |
| B. Make `light` the default | faster recordings; smaller summaries | most summaries lose the memory numbers `common.memory_pressure` reports, and a later `perf_compare` against a standard run says the tiers differ | No, it trades a measured 5 % for losing data |
| C. `light` for native, `standard` under Wine, or the reverse | tunes to where the cost is | a default that depends on how the program runs is hard to explain, and the case that would justify it (Wine) is the unmeasured one | No, not without the Wine number |

## Consequences
- **Positive:** nothing changes; the open question has a stated bar.
- **Negative / cost:** Wine runs keep paying for the memory table until measured.
- **To close the gap:** record the same Wine program at `light` and `standard` three times each and put the times in an
  evidence file; if `light` saves a quarter of the time or more, revisit option C.

## Revisit when
The owner decides, or the Wine measurement exists.
