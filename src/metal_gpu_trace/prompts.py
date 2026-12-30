"""The prompts a client can offer: their arguments and the function that writes the text of each."""
import json

from metal_gpu_trace import config


PROMPTS = {
    "compare-layer": {
        "description": "Records a test program in native Metal and under a translation layer, then diagnoses and "
                       "compares both runs",
        "arguments": [{"name": "workload", "description": "a workload from perf_setup (action=workloads), default drawstress"},
                      {"name": "api", "description": "the API run under Wine: d3d12 (default), d3d11 or d3d11-x86"}],
    },
    "diagnose-stutter": {
        "description": "Records a program twice to tell first-seen shader stutter from steady stutter, then diagnoses it",
        "arguments": [{"name": "workload", "description": "a workload from perf_setup (action=workloads), default drawstress"},
                      {"name": "api", "description": "the API the workload runs: mtl (default, native Metal), d3d12, d3d11 or d3d11-x86"}],
    },
    "bisect-regression": {
        "description": "Finds the commit that made a workload slower: git bisect, with a recording and a check at each step. "
                       "The recordings use a workload, so a commit must change what the workload runs (its arguments or "
                       "environment)",
        "arguments": [{"name": "good_rev", "required": True,
                       "description": "a commit, tag or branch name that was fast (letters, digits, . _ -)"},
                      {"name": "bad_rev", "required": True,
                       "description": "a commit, tag or branch name that is slow (letters, digits, . _ -)"},
                      {"name": "workload", "description": "the workload to record, default drawstress"},
                      {"name": "api", "description": "the API the workload runs: mtl (default, native Metal), d3d12, d3d11 or d3d11-x86"}],
    },
    "triage-regression": {
        "description": "Decides whether a slower run is a real regression, and where it comes from: checks it against a "
                       "reference or the run before, diagnoses it and follows the number across runs",
        "arguments": [{"name": "run", "description": "the run to triage, default latest (the newest recording)"},
                      {"name": "baseline", "description": "a reference name from perf_baseline; without it the run is "
                                                           "compared with an earlier run"}],
    },
    "audit-bgfx": {
        "description": "Audits a bgfx program on Metal with the drawstress workload (bgfx's own stress test): native "
                       "Metal against a translation layer, scaling with draw count, first-seen shader stutter and memory",
        "arguments": [{"name": "api", "description": "the API run under Wine: d3d12 (default), d3d11 or d3d11-x86"}],
    },
    "setup-ci-gate": {
        "description": "Sets up a CI gate for a workload: a reference of equal runs, a budgets file and the two commands "
                       "a job runs",
        "arguments": [{"name": "workload", "description": "a workload from perf_setup (action=workloads), default drawstress"},
                      {"name": "api", "description": "the API the workload runs: mtl (default, native Metal), d3d12, d3d11 or d3d11-x86"},
                      {"name": "name", "description": "the reference's name, default ci-baseline"}],
    },
}  # each prompt also holds "render", the function that builds its text from the arguments; prompts/list leaves it out


def prompt_compare_layer(workload="drawstress", api="d3d12"):
    """Returns the steps of the compare-layer prompt for `workload` and `api`."""
    entry = config.WORKLOADS.get(workload) or {}
    panel = entry.get("shots_ignore")
    more = " example=<the same one in both runs, from the workload's shots>" if entry.get("examples") else ""
    more += " screenshots=[60]" if entry.get("shots") else ""
    ignore = (f" ignore_rects={json.dumps(panel)} (bgfx's own panels, which name the API and print live figures)"
              if panel else "")
    return (
        f"Compare {workload} in native Metal with {workload} through {api} under the Wine in METAL_TRACE_WINE, with "
        "the metal-trace tools:\n"
        f"1. perf_install action=workload name={workload} (it is skipped when already downloaded).\n"
        f"2. perf_record label={workload}-mtl workload={workload} api=mtl{more} seconds=20.\n"
        f"3. perf_record label={workload}-{api} workload={workload} api={api}{more} seconds=30.\n"
        "4. perf_compare a=<the mtl run> b=<the other run>, and perf_diagnose on the other run for its verdict.\n"
        "5. If both runs saved screenshots, screenshots_check path=<the other run>.shots reference=<the mtl run>.shots"
        f"{ignore}.\n"
        "Report perf_compare's metrics and encoders as one table (a, b, change), then its labels with the largest "
        "change in GPU ms per frame, then the verdict. Say which runs are in too_short, and that one pair of runs is "
        "not enough to call a difference real: repeat both before concluding."
    )


PROMPTS["compare-layer"]["render"] = prompt_compare_layer


def prompt_diagnose_stutter(workload="drawstress", api="mtl"):
    """Returns the steps of the diagnose-stutter prompt for `workload` run with `api`."""
    # its second pair would find the pipelines of the first one built
    again = (" from other pipelines, adding env=DRAWSTRESS_CHURN_START=2000 (then 4000, 6000 and 8000) to step 2, because "
             "those already built are not slow again" if workload == "pso-churn" else "")
    return (
        f"Find out whether {workload} stutters because pipelines are built while it runs, with the metal-trace tools:\n"
        f"1. perf_install action=workload name={workload} (it is skipped when already downloaded).\n"
        f"2. perf_experiment action=cold_warm name={workload}-stutter workload={workload} api={api} seconds=30. It records the program twice.\n"
        "3. Read first_seen_hitches (shader_compile hitches only the first run had), extra_hitches_in_first (hitches of "
        "any cause the first run had more) and compiler_busy_ms of both runs.\n"
        "4. perf_diagnose run=<the first run's name> and perf_diagnose run=<the second run's name>: its stutter_analysis "
        "is the steady state.\n"
        "Say which case it is: first_seen_hitches above 0 means the first frames compile shaders (cache them or build "
        "the pipelines at load); hitches in both runs with causes other than shader_compile mean steady stutter, and "
        "the stutter_analysis of perf_diagnose says where to look. Name the cause counts you read. A run with `unpresented` in "
        "perf_diagnose had its window hidden: record it again with the window visible before concluding. A run under 100 frames is "
        "too_short to trust, and one pair of runs is not enough to call a cause real: repeat before concluding"
        f"{again}."
    )


def prompt_bisect_regression(good_rev, bad_rev, workload="drawstress", api="mtl"):
    """Returns the steps of the bisect-regression prompt. A revision that starts with '-' would be read by git as an
    option, so it is refused (the protocol answers with an invalid-params error)."""
    good_rev, bad_rev = str(good_rev), str(bad_rev)  # the protocol passes a number as it came
    if good_rev.startswith("-") or bad_rev.startswith("-"):
        raise TypeError("a revision does not start with '-'")
    return (
        f"Find the commit that made {workload} slower, between {good_rev} (fast) and {bad_rev} (slow). You run git with "
        "your own permissions: this server runs no commands. Work in the program's repository, with a clean tree.\n"
        f"1. perf_install action=workload name={workload} (it is skipped when already downloaded).\n"
        f"2. git checkout {good_rev}, then perf_baseline action=record name=bisect-good workload={workload} api={api} seconds=30.\n"
        f"3. git bisect start {bad_rev} {good_rev}\n"
        f"4. At each step perf_record label=bisect-<short commit> workload={workload} api={api} seconds=30, then "
        "perf_check run=<that run> baseline=bisect-good. It is good when perf_check does not report a regression.\n"
        "5. Repeat step 4 once before you mark the commit: one run is not enough to call it slow. If the two "
        "disagree, record a third and take the majority; a run under 100 frames is too_short, record it again longer.\n"
        "6. git bisect good or git bisect bad, and go on until git names the first bad commit. Then git bisect reset.\n"
        "Report that commit, and the perf_check numbers of the last good and the first bad step."
    )


PROMPTS["diagnose-stutter"]["render"] = prompt_diagnose_stutter
PROMPTS["bisect-regression"]["render"] = prompt_bisect_regression


def prompt_triage_regression(run="latest", baseline=None):
    """Returns the steps of the triage-regression prompt for `run`, checked against the reference `baseline` when given."""
    judge = (f"1. perf_check run={run} baseline={baseline}: its verdict, regressed reasons and range say whether the run "
             "is outside the reference's noise." if baseline else
             "1. perf_runs limit=10 and pick the run just before the one you triage (same tier and layer); perf_compare "
             f"a=<that run> b={run}.")
    return (
        f"Decide whether the run {run} is a real regression, and where it comes from, with the metal-trace tools:\n"
        f"{judge}\n"
        "2. Before you believe a number, read its flags: too_short (under 100 frames), noisy_environment, unpresented, "
        "layer, tier and measure differences. A flagged run is recorded again before it counts.\n"
        f"3. perf_diagnose run={run}: the bottleneck, the stutter_analysis and the suggested_actions; run the first "
        "suggested action that fits.\n"
        "4. perf_runs action=history prefix=<the start of the run's name> shows the trend: a change smaller than the spread_pct of "
        "the reference is noise.\n"
        f"5. If Metal memory moved, perf_diagnose action=memory run={run} says which resource types grew.\n"
        "Report: real regression, noise or unknown, with the numbers that decide it and the one thing to try next. One "
        "pair of runs is not enough: repeat before calling it real."
    )


def prompt_audit_bgfx(api="d3d12"):
    """Returns the steps of the audit-bgfx prompt: drawstress, bgfx's stress test, in native Metal and through `api`."""
    return (
        f"Audit a bgfx program's Metal path with drawstress, through {api} under the Wine in METAL_TRACE_WINE, with the "
        "metal-trace tools:\n"
        "1. perf_setup action=doctor: fix what it says is missing before you record. perf_install action=workload name=drawstress (it is skipped "
        "when already downloaded).\n"
        f"2. perf_record label=audit-mtl workload=drawstress api=mtl seconds=20, then perf_record label=audit-{api} "
        f"workload=drawstress api={api} seconds=30.\n"
        "3. Right after step 2: perf_compare a=prev b=latest (a run's name is its label with the date and time added, so "
        "take the names from perf_runs if you recorded anything since), then perf_diagnose run=prev and run=latest: "
        "encoders and command buffers per frame, the share of short encoders, the bottleneck.\n"
        f"4. perf_experiment action=sweep name=audit-dim variable=dim values=[10, 20, 30] workload=drawstress api={api} seconds=30: does GPU "
        "ms per frame grow with the draw count as a straight line, or does a step show a limit?\n"
        f"5. perf_experiment action=cold_warm name=audit-cold workload=drawstress api={api} seconds=30: first_seen_hitches above 0 means "
        "pipelines are built while it runs.\n"
        "6. perf_diagnose action=memory run=<the layer run of step 2, named in perf_runs>: resource types allocated and dropped.\n"
        "Report one table per step and the three changes most likely to help, ordered by the evidence. Runs under 100 "
        "frames are too_short, and one pair of runs is not enough to call a difference real: repeat before concluding."
    )


def prompt_setup_ci_gate(workload="drawstress", api="mtl", name="ci-baseline"):
    """Returns the steps of the setup-ci-gate prompt for `workload` run with `api`, the reference being `name`."""
    return (
        f"Set up a CI gate for {workload} with the metal-trace tools; the job needs a self-hosted macOS runner, because "
        "recording needs Instruments:\n"
        "1. perf_setup action=doctor: fix what it says is missing on the runner's Mac.\n"
        f"2. perf_install action=workload name={workload} (it is skipped when already downloaded), then perf_baseline action=record "
        f"name={name} workload={workload} api={api} seconds=30 count=3 cooldown_s=60.\n"
        f"3. perf_baseline name={name}: read spread_pct; a reference whose spread is wide cannot catch a small change, "
        "so record it again on a quieter Mac.\n"
        "4. Write metal-gpu-trace.budgets.json in the repository (version 1) with limits a little outside the range "
        "of the reference, for example fps min and gpu_ms_p95 max; perf_check action=budgets run=<one of the reference's runs> with "
        "the same numbers tells you they hold.\n"
        "5. The job records the program, then runs `metal-gpu-trace check <run> "
        f"{name}` (exit 1 means regressed) and `metal-gpu-trace gate <run>` (exit 1 means a budget failed); exit 2 "
        "means it could not be judged, such as under 100 frames.\n"
        "Report the reference's range, the budgets you chose and why, and the two commands for the job."
    )


PROMPTS["triage-regression"]["render"] = prompt_triage_regression
PROMPTS["audit-bgfx"]["render"] = prompt_audit_bgfx
PROMPTS["setup-ci-gate"]["render"] = prompt_setup_ci_gate
