---
layout: home
hero:
  name: metal-gpu-trace
  text: See what the GPU did, with numbers
  tagline: Record Wine, macOS or Windows programs, with or without Xcode, and read the recordings back
  actions:
    - theme: brand
      text: What this is about
      link: /guides/
features:
  - title: Guides
    details: What the project is, how it works and how to run it, explained without jargon.
  - title: Diagrams
    details: How a request flows through the server, drawn and exported as PNG.
  - title: Proof
    details: Every release lists the command that was run for each improvement and its real output, under docs/evidence.
---

## Where the project stands

Taken from the [changelog](https://github.com/partprogramming09/metal-gpu-trace/blob/main/CHANGELOG.md) and the proof
files of each release. Status as of 2026-12-30.

| | State | Source |
|---|---|---|
| Version | 0.43.15, 2026-12-30 | [changelog](https://github.com/partprogramming09/metal-gpu-trace/blob/main/CHANGELOG.md) |
| Works, run on a real recording (macOS), 0.31.0 | `gate` against a versioned limits file (exits 0, 1 and 2); `import-bench` of one real VegaFlow result | [0.31.0](evidence/v0.31.0.md) |
| Works, run on a real recording (macOS), 0.32.0 | The honest A/B (file hashes, variable names, `time_apart`) with a real A B B A; the `busy` GPU check at 67.7 % | [0.32.0](evidence/v0.32.0.md) |
| Works, run on real inputs (macOS), 0.33.0 | `screenshots_check` on three real captures and on a frozen one; `wine_log_census` on a real 7899-line Wine log | [0.33.0](evidence/v0.33.0.md) |
| Works, run on a real recording (macOS), 0.34.0 | Reads that answer while `drawstress` records, `perf_doctor`, `latest`/`prev`, run links, the `detected` block, `perf_matrix` over three real runs; Python 3.9 refused with the way out | [0.34.0](evidence/v0.34.0.md) |
| Works, run on a real recording (macOS), 0.35.0 | Two real `drawstress` runs record the commit of an extra source repo and `perf_compare` names it as changed; the Windows `presentmon` block is tested on a PresentMon 2.6.0 fixture, a real Windows run still pending | [0.35.0](evidence/v0.35.0.md) |
| Works, run on a real recording (macOS), 0.36.0 | A real 24.5 s hung recording of a D3D12 game: 24.16 s of GPU work with no process counted and named `GPU_STUCK_NO_PRESENT`, no false flag on 59 saved recordings; `perf_matrix` `status` and `env_diff` on three real runs | [0.36.0](evidence/v0.36.0.md) |
| Works, run against the server (macOS), 0.37.1 | `tools/list` with 15 tools, each naming a neighbour, every `action` and its return (39 696 characters); `wine_log_census` and `perf_setup action=gpu_family` answer as their descriptions say | [0.37.1](evidence/v0.37.1.md) |
| Works, run against the server (macOS), 0.38.0 | `screenshots_check` with `reference` on real bgfx screenshots (SSIM 1.0 between two runs, 0.3752 flagged for another frame); a real `perf_record` with `screenshots` on an unpatched build names the missing frames; Windows prune proven in CI | [0.38.0](evidence/v0.38.0.md) |
| Works, run on real recordings of a test program (macOS), 0.43.15 | A Metal program that takes 2 s to save as it closes keeps its file in three quick recordings of three, where 0.43.14 lost it in all three. With Instruments it is still lost: Apple's `xctrace` kills the program | [0.43.15](evidence/v0.43.15.md) |
| Works, run with the official MCP SDK as the client (macOS), 0.43.14 | The skill found, read and checked against its digest in both protocol versions; an internal error answered at once, where 0.43.13 left the client waiting. The skill inside Claude Code still pending | [0.43.14](evidence/v0.43.14.md) |
| Works, run on eight open programs and a real recording (macOS), 0.43.13 | The memory of a program as macOS counts it: the same as Apple's `footprint` in all eight; steady in a recording whose resident memory fell by half. A real game still pending | [0.43.13](evidence/v0.43.13.md) |
| Works, run on a real game and test programs (macOS), 0.43.12 | A real game (Direct3D 11) recorded without Instruments: 40 s in 48 s and 11 KB; the layers DXMT, Mullion, D3DMetal, mtld3d, DXVK, vkd3d-proton and ANGLE told by what the program loaded. A quick recording with the screen unlocked, and how much each tier slows a game, still pending | [0.43.12](evidence/v0.43.12.md) |
| Works, run on real recordings (macOS), 0.43.10 | One game under Wine: the same costliest passes in the same order in three recordings of a scene; its stalls every 5 s named in those three and in none of 24 others; 71 % of the GPU time of its menu with no owner, and no such warning on 26 others. Whose that work is, and what causes the stalls, not shown | [0.43.10](evidence/v0.43.10.md) |
| Works, run on bgfx test programs (macOS), 0.43.9 | A 32-bit Direct3D 11 program started and recorded under a Wine built for Apple silicon, where 0.43.8 found no GPU work; a 64-bit one as a control. A real 32-bit game still pending | [0.43.9](evidence/v0.43.9.md) |
| Works, run on bgfx test programs (macOS), 0.43.8 | A first and a second run of `pso-churn`, natively (36 `shader_compile` hitches, then 2) and as a 32-bit Direct3D 11 program under Wine by attaching; the 32-bit Direct3D files named for a 32-bit program. Its Vulkan, x86_64 and 64-bit Direct3D builds and native Windows still pending | [0.43.8](evidence/v0.43.8.md) |
| Works, run on bgfx test programs (macOS), 0.43.7 | Two frames captured natively and through Direct3D 12 under Wine; the native one, which 0.43.6 could not read, read pass by pass; Direct3D 12 screenshots that differ from native Metal in 0.001 % of the pixels instead of 18 %. A real game's capture and native Windows still pending | [0.43.7](evidence/v0.43.7.md) |
| Works, run on a real recording (macOS), 0.43.5 | A small Metal program made to wait and to spin, for 2 s and until the end: each pause named, with its CPU use; no pause on 22 saved recordings; a two-run experiment that names its noisy run. A real game's hang still pending | [0.43.5](evidence/v0.43.5.md) |
| Works, run on small Metal programs (macOS), 0.43.4 | A window watched live: its magenta box, black picture and flicker named and saved; a program that stopped drawing told from a still one; the faulty pass and draw named in a real `.gputrace`. A real hang and a real game's capture still pending | [0.43.4](evidence/v0.43.4.md) |
| Works, run on a real recording (macOS), 0.43.3 | With a process list that fails once, a recording still stops its program and the child it left; with one that never answers it stops nothing and says so | [0.43.3](evidence/v0.43.3.md) |
| Works, run on a real recording (macOS), 0.43.2 | A native and a Wine recording whose sixth memory reading failed: each misses that one sample and keeps every GPU activity and memory pressure row. A second recording whose process list fails is refused and the first one ends whole | [0.43.2](evidence/v0.43.2.md) |
| Works, run on a real recording (macOS), 0.43.1 | A program named `Blackhawk.exe` in a folder `ps games`, launched and attached to by name: its 1 GiB read named `disk_read` on the hitch it caused, its two pauses `idle_wait`, and no false burst when the process list failed for 2 s | [0.43.1](evidence/v0.43.1.md) |
| Works, run on a real recording (macOS), 0.43.0 | A watched `drawstress` run allowed 120 s and stopped by a `watchdog` row at 36.1 s, with 4.2 s of frames kept; a program's own row placed 10 ms into the hitch it caused; a native program's `SIGSEGV` and a Direct3D 11 program's `page fault` under Wine named in their summaries; a deleted reference freed its two runs | [0.43.0](evidence/v0.43.0.md) |
| Works, run on a real recording (macOS), 0.40.0 | A real `drawstress` run with `memory_faults` (27 958 faults counted, no compressor wait) flagged as a `machine.macos` `mismatch` against a November run under macOS 27.0.1; `memory_free_pct` 25 refused with the reason after 53 s | [0.40.0](evidence/v0.40.0.md) |
| Works, run on a real recording (macOS), 0.39.0 | Real `perf_record` runs on the published programs: a Metal and a MoltenVK run of `drawstress` flagged as a setup `mismatch`, an eight-run A/B shown equivalent within 3 % in FPS, program events listed on hitches, recordings under CPU, memory and disk load, and two builds told apart by their fingerprint | [0.39.0](evidence/v0.39.0.md) |
| Works, run on a real recording (macOS), 0.38.1 | The published `workloads-9` programs: two real `perf_record` runs of `21-deferred` with `screenshots` save byte-identical PNGs (SSIM 1.0), one unpaced at about 3015 FPS and one at about 118 FPS | [0.38.1](evidence/v0.38.1.md) |
| Works, run on a real recording (macOS, Apple M1 Pro) | How long the GPU takes to start, how many other processes load the GPU, what is still allocated at the end; since 0.27.0 also the refusal of a recording that cannot work, compressed tables with a size limit, a cheaper read of big tables, `tier`, next actions and cooldown | [0.27.2](evidence/v0.27.2.md), [0.27.0](evidence/v0.27.0.md) |
| Works, run on a real recording (macOS), 0.27.3 | The `common` block of `schema_version` 3, `perf_memory_breakdown`, the `perf_check` note for a one-run reference; links in the runs folder are no longer followed | [0.27.3](evidence/v0.27.3.md) |
| Works, run end to end on Windows | A published 0.27.2 installed and recorded a real run on one Windows PC | [0.27.2, Windows](evidence/v0.27.2.md) |
| Experimental | Shader register spills: no real recording had a spill event, so only tests with synthetic rows cover it | [0.27.2](evidence/v0.27.2.md) |
| Experimental | `perf_sweep` over a column of the program's telemetry (`metric="app_metrics.<column>"`): no real program was swept in 0.32.0, only tests cover it | [0.32.0](evidence/v0.32.0.md) |
| Pending | A trace that really leaks; a Windows recording longer than 8 s; the three improvements of 0.27.2 that read Metal tables do not exist on Windows | [0.27.2](evidence/v0.27.2.md) |

New here? Start with [What this is about](guides/index.md). To know what a recording leaves on disk, where and for how long,
read [Data and its lifecycle](guides/data-and-lifecycle/index.md).
