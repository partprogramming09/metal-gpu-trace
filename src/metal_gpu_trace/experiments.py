"""Experiments that record several runs: baseline_record, A/B, cold/warm and sweeps."""
import math
import pathlib
import re
import statistics
import sys

from metal_gpu_trace import analysis, app_metrics, fingerprint, metrics, paths, recording, workloads


def check_quick(record, skip_s=0, hitches=False):
    """Checks skip_s, and refuses before the first recording what tier quick could not answer after the last one."""
    if record.get("tier") == "quick" and (paths.check_skip(skip_s) or hitches):
        raise paths.ToolError(f"tier quick keeps averages and no frame of its own: {'cold_warm' if hitches else 'skip_s'} needs "
                              "tier light or more")
    paths.check_skip(skip_s)


def tool_perf_baseline_record(name, count=3, skip_s=0, cooldown_s=0, **record):
    """Records the same program `count` times with perf_record's arguments and saves the runs as the reference `name` for
    perf_check, returning the range each number spans. Runs are `name`-1, `name`-2, ... Each takes its seconds plus
    about a minute of read-back."""
    if not paths.name_ok(name):
        raise paths.ToolError("a reference name holds only letters, digits, '.', '_' and '-'")
    check_quick(record, skip_s)
    cooldown_s = paths.check_cooldown(cooldown_s)
    count = int(count)
    if not 1 <= count <= 10:
        raise paths.ToolError("count is 1 to 10")
    runs = []
    for i in range(1, count + 1):
        if runs and cooldown_s:
            recording.cooldown(cooldown_s)
        runs.append(recording.record_new_summary(f"{name}-{i}", **record)[0])
    return analysis.tool_perf_baseline(name, runs, skip_s)


# what perf_ab compares: where in a summary, and whether a higher number is better
AB_METRICS = {"fps_estimate": (("gpu", "fps_estimate"), True), "fps_1pct_low": (("gpu", "fps_1pct_low"), True),
              "frame_gpu_ms_mean": (("gpu", "frame_gpu_ms", "mean"), False),
              "stutter_rate_pct": (("gpu", "stutter_rate_pct"), False)}


def ab_verdict(a, b, higher_better):
    """Returns "better", "worse" or "same" for the values `b` against `a`: a change counts only when every b value lies
    outside the range the a values span, on one side, so a run's own spread never passes for an effect."""
    if not a or not b:
        return "unknown"
    if min(b) > max(a):
        return "better" if higher_better else "worse"
    if max(b) < min(a):
        return "worse" if higher_better else "better"
    return "same"


def _finite(values):
    """Returns the numbers of `values` that are finite and not bool."""
    return [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)]


def cv_pct(values):
    """Returns the coefficient of variation of `values` in % (sample standard deviation over the mean), or None for fewer
    than 2 finite values or a mean of 0; NaN and infinity are left out."""
    values = _finite(values)
    if len(values) < 2 or not statistics.fmean(values):
        return None
    return round(100 * statistics.stdev(values) / abs(statistics.fmean(values)), 2)


def effect_size_pct(a, b):
    """Returns the difference of the medians, (median b - median a) over median a, in %, or None when either list is empty
    or the median of a is 0; NaN and infinity are left out. Informational: the verdict does not use it."""
    a, b = _finite(a), _finite(b)
    if not a or not b or not statistics.median(a):
        return None
    return round(100 * (statistics.median(b) - statistics.median(a)) / abs(statistics.median(a)), 2)


def drift_detected(values, higher_better):
    """Returns whether `values`, in the order they were recorded, get worse at every step (3 or more values), a sign that
    the machine warmed up or something else moved during the measurement; None under 3 finite values (it cannot tell)."""
    values = _finite(values)
    if len(values) < 3:
        return None
    steps = [y - x for x, y in zip(values, values[1:])]
    return all(d < 0 for d in steps) if higher_better else all(d > 0 for d in steps)


def _is_finite(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _paired_diffs(a, b):
    """Returns 100 * (b_k - a_k) / a_k for each finite pair with non-zero a_k (A B B A neighbours cancel drift)."""
    return [100 * (bk - ak) / ak for ak, bk in zip(a, b) if _is_finite(ak) and _is_finite(bk) and ak != 0]


def equivalence(a, b, bound_pct=3):
    """Two one-sided tests (TOST at alpha=0.05) on paired percentage differences within ±bound_pct."""
    d = _paired_diffs(a, b)
    n = len(d)
    mean = round(statistics.fmean(d), 2) if n >= 1 else None
    if n < 3:
        return {"bound_pct": bound_pct, "n": n, "mean_diff_pct": mean, "ci90_pct": None,
                "equivalent": None, "reason": "too_few_rounds"}
    sd = statistics.stdev(d)
    se = sd / math.sqrt(n)
    t = metrics.t_crit(metrics.T95, n - 1, 1.645)
    raw_mean = statistics.fmean(d)
    lo, hi = round(raw_mean - t * se, 2), round(raw_mean + t * se, 2)
    return {"bound_pct": bound_pct, "n": n, "mean_diff_pct": mean, "ci90_pct": [lo, hi],
            "equivalent": lo > -bound_pct and hi < bound_pct}


def recommended_rounds(a, b, bound_pct=3):
    """Smallest number of A B B A rounds (2 pairs each) for 80 % TOST power at zero true difference, or None."""
    d = _paired_diffs(a, b)
    if len(d) < 2:
        return None
    sd = statistics.stdev(d)
    if sd == 0:
        return 2
    for m in range(3, 201):
        if m >= ((metrics.t_crit(metrics.T95, m - 1, 1.645) + metrics.t_crit(metrics.T90, m - 1, 1.282)) * sd / bound_pct) ** 2:
            return math.ceil(m / 2)
    return None


def tool_perf_ab(name, env_a, env_b, rounds=1, equivalence_pct=3, skip_s=0, cooldown_s=0, fingerprint_paths=None, **record):
    """Records the same program with two environments in the order A B B A (`rounds` times) and says per metric whether B
    is better, worse or the same as A, with every value behind it. Runs are `name`-a1, `name`-b1, ... Each takes its
    seconds plus about a minute of read-back. `fingerprint_paths` stops it before the next
    recording if one of those files changed."""
    if not paths.name_ok(name):
        raise paths.ToolError("a name holds only letters, digits, '.', '_' and '-'")
    check_quick(record, skip_s)
    cooldown_s = paths.check_cooldown(cooldown_s)
    rounds = int(rounds)
    if not 1 <= rounds <= 5:
        raise paths.ToolError("rounds is 1 to 5")
    if not _is_finite(equivalence_pct) or not 0.5 <= equivalence_pct <= 50:
        raise paths.ToolError("equivalence_pct is a number from 0.5 to 50")
    recording.check_env(env_a), recording.check_env(env_b)
    runs, first = {"a": [], "b": []}, None
    if fingerprint_paths:
        record["fingerprint_paths"] = fingerprint_paths
    for side in "abba" * rounds:
        if fingerprint_paths:
            now = fingerprint.fingerprint_paths(fingerprint_paths)
            changed = fingerprint.compare(first, now) if first else None
            if changed and not changed["same"]:
                raise paths.ToolError(f"{', '.join(changed['changed'])} changed between the recordings of this perf_experiment (action=ab); "
                                      "nothing more was recorded. Build once, then run perf_experiment (action=ab) again")
            first = first or now
        if cooldown_s and (runs["a"] or runs["b"]):
            recording.cooldown(cooldown_s)
        label = f"{name}-{side}{len(runs[side]) + 1}"
        runs[side].append(recording.record_new_summary(label, env=env_a if side == "a" else env_b, **record)[0])
    result = ab_report(name, env_a, env_b, runs, skip_s, equivalence_pct)
    if fingerprint_paths:
        result["fingerprint"] = (fingerprint.compare(first, fingerprint.fingerprint_paths(fingerprint_paths))
                                 or {"same": True})
    return result


def run_flags(summaries):
    """Returns the notes perf_compare gives about the runs of an experiment that do not compare, by run name: the ones
    recorded while another process loaded the GPU (`noisy_environment`) and the ones that stopped presenting
    (`unpresented`). A key is there only when some run has it; no verdict changes."""
    found = {"unpresented": analysis.unpresented(**summaries), "noisy_environment": analysis.noisy(**summaries)}
    return {key: note for key, note in found.items() if note}


def cold_warm_report(name, first, second):
    """Builds perf_cold_warm's answer from the summaries of its two runs, each (run name, summary): per run the frames,
    hitches, their causes and the graphics compiler's busy ms, and `first_seen_hitches`, how many more shader_compile
    hitches the first run had than the second."""
    def part(run, summary):
        hitches = summary.get("hitches", {})
        return {"run": run, "frames": summary.get("gpu", {}).get("frames"), "hitches": hitches.get("count"),
                "per_minute": hitches.get("per_minute"), "causes": hitches.get("causes", {}),
                "compiler_busy_ms": summary.get("graphics_compiler", {}).get("busy_ms")}
    one, two = part(*first), part(*second)
    seen = max(0, one["causes"].get("shader_compile", 0) - two["causes"].get("shader_compile", 0))
    return {"name": name, "first": one, "second": two, "first_seen_hitches": seen,
            "extra_hitches_in_first": max(0, (one["hitches"] or 0) - (two["hitches"] or 0)),
            "hint": "the Metal shader cache is not cleared between the runs: the first run is cold only if the program's "
                    "pipelines were not built before; first_seen_hitches counts the shader_compile hitches the first run has "
                    "and the second does not, extra_hitches_in_first counts those of any cause, and start-up hitches are in both",
            **run_flags(dict((first, second)))}


def tool_perf_cold_warm(name, **record):
    """Records the same program twice in a row (stopping it after each run, as perf_record does) and returns what the
    first run suffers that the second does not: shader-compile hitches (first minus second, never below 0), each run's
    hitch count and compiler time. Runs are saved as `name`-first and `name`-second. macOS only. Use it when stutter may
    be first-seen shader compiles; for two different settings use perf_ab, for steady stutter perf_diagnose."""
    if not paths.name_ok(name):
        raise paths.ToolError("a name holds only letters, digits, '.', '_' and '-'")
    if sys.platform == "win32":
        raise paths.ToolError("perf_experiment (action=cold_warm) reads Metal's shader-compile and hitch tables: it runs on macOS only")
    check_quick(record, hitches=True)
    runs = []
    for part in ("first", "second"):
        label = f"{name}-{part}"
        runs.append(recording.record_new_summary(label, **record))
    return cold_warm_report(name, *runs)


def sweep_values(variable, values):
    """Returns the values of a sweep checked and typed (integers for dim), or raises ToolError."""
    env_name = variable[4:] if variable.startswith("env:") else None
    if env_name is None and variable not in ("dim", "example", "api", "size"):
        raise paths.ToolError("variable is dim, example, api, size or env:NAME")
    if env_name is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env_name):
        raise paths.ToolError("env:NAME takes a variable name of letters, digits and '_'")
    if not isinstance(values, list) or not 2 <= len(values) <= 8:
        raise paths.ToolError("values is 2 to 8 values")
    if variable == "dim":
        try:
            values = [int(v) for v in values]
        except (TypeError, ValueError) as error:
            raise paths.ToolError("dim values are whole numbers") from error
        if min(values) < 1:
            raise paths.ToolError("dim values are 1 or more")
    elif variable == "size":
        for v in values:
            workloads.check_size(v)
    elif any(not re.fullmatch(r"\S+", str(v)) for v in values):
        raise paths.ToolError("a value holds no spaces")
    return values if variable == "dim" else [str(v) for v in values]


def app_column(metric):
    """Returns the column name of a metric "app_metrics.<column>" (None for no metric), or raises ToolError."""
    if metric is None:
        return None
    prefix = "app_metrics."
    if not isinstance(metric, str) or not metric.startswith(prefix) or not app_metrics.NAME.fullmatch(metric[len(prefix):]):
        raise paths.ToolError("metric is app_metrics.<column>, the name of a column the program's telemetry file writes")
    return metric[len(prefix):]


def build_fingerprints(values):
    """Returns {value: fingerprint} for each value that names an existing folder (a build of a DLL folder): the files
    directly in it, at most fingerprint.MAX_FILES, in name order. A value that is not a folder has no entry."""
    found = {}
    for value in values:
        try:
            folder = pathlib.Path(value).expanduser()
            files = sorted(p for p in folder.iterdir() if p.is_file())[:fingerprint.MAX_FILES] if folder.is_dir() else None
        except (OSError, RuntimeError):
            continue
        if files is not None:
            found[value] = fingerprint.fingerprint_paths(files)
    return found


def tool_perf_sweep(name, variable, values, rounds=1, skip_s=0, cooldown_s=0, metric=None, **record):
    """Records the same program once per value of one variable and returns, per value, the median FPS, 1 % low, GPU ms per
    frame and stutter; with 3 or more numeric values also the line GPU ms follows (fixed ms plus ms per unit) with its
    r2. With rounds above 1 the values run in reverse every other round, so drift hits all alike. Runs are `name`-<value
    number>-r<round>; each takes its seconds plus about a minute of read-back. `metric` app_metrics.<column> adds that telemetry column per value, with a fit."""
    if not paths.name_ok(name):
        raise paths.ToolError("a name holds only letters, digits, '.', '_' and '-'")
    check_quick(record, skip_s)
    cooldown_s = paths.check_cooldown(cooldown_s)
    rounds = int(rounds)
    if not 1 <= rounds <= 5:
        raise paths.ToolError("rounds is 1 to 5")
    values = sweep_values(variable, values)
    if record.get("tier") == "quick" and variable == "api" and set(values) != {"metal"}:
        raise paths.ToolError("tier quick records native programs only, and an api other than metal runs under Wine: use tier light")
    column = app_column(metric)
    if column:
        record.setdefault("tier", "light")
    if len(values) * rounds > 24:
        raise paths.ToolError("at most 24 recordings: fewer values or rounds")
    base_env = recording.check_env(record.pop("env", ""))
    runs = [[] for _ in values]
    prints = build_fingerprints(values) if variable.startswith("env:") else {}  # before recording: a bad folder fails early
    for rnd in range(rounds):
        for i in (range(len(values)) if rnd % 2 == 0 else reversed(range(len(values)))):
            kwargs = dict(record)
            if variable.startswith("env:"):
                kwargs["env"] = " ".join(filter(None, [base_env, f"{variable[4:]}={values[i]}"]))
            else:
                kwargs[variable] = values[i]
                if base_env:
                    kwargs["env"] = base_env
            label = f"{name}-{i + 1}-r{rnd + 1}"
            if cooldown_s and any(runs):
                recording.cooldown(cooldown_s)
            runs[i].append(recording.record_new_summary(label, **kwargs)[0])
    rows, frames, per_value, by_run = [], [], {}, {}
    for value, names in zip(values, runs):
        summaries = [analysis.steady_summary(r, skip_s) for r in names]
        by_run.update(zip(names, summaries))
        frames += [(s.get("gpu") or {}).get("frames", 0) for s in summaries]
        measured, spread = {}, {}
        for key, (path, higher) in AB_METRICS.items():
            found = []
            for item in summaries:
                for step in path:
                    item = item.get(step) if isinstance(item, dict) else None
                if isinstance(item, (int, float)):
                    found.append(item)
            measured[key] = statistics.median(found) if found else None
            spread[key] = {"cv_pct": cv_pct(found), "drift_detected": drift_detected(found, higher)}  # in round order
            per_value.setdefault(key, []).append(found)
        if column:
            means = [m for m in (((s.get("app_metrics") or {}).get("columns") or {}).get(column, {}).get("mean")
                                 for s in summaries) if isinstance(m, (int, float)) and not isinstance(m, bool)]
            measured[metric] = statistics.median(means) if means else None
        rows.append({"value": value, "runs": names, "metrics": measured, "spread": spread,
                     **({"fingerprint": prints[value]} if value in prints else {})})
    for key in AB_METRICS:  # the change from the first value, by medians; informational
        for row, found in zip(rows, per_value.get(key, [])):
            row["spread"][key]["effect_size_pct"] = effect_size_pct(per_value[key][0], found)
    result = {"name": name, "variable": variable, "rows": rows, "fit": None, "too_short": min(frames, default=0) < 100,
              **run_flags(by_run)}
    try:
        xs = [v ** 3 if variable == "dim" else float(v) for v in values]
    except ValueError:
        xs = []
    points = [(x, r["metrics"]["frame_gpu_ms_mean"]) for x, r in zip(xs, rows) if r["metrics"]["frame_gpu_ms_mean"] is not None]
    fit = metrics.line_fit(points) if len(points) >= 3 else None
    if fit:
        result["fit"] = {"x": "dim^3" if variable == "dim" else variable, "ms_fixed": round(fit[0], 6),
                         "ms_per_unit": round(fit[1], 6), "r2": round(fit[2], 4)}
    if column:
        result["metric"] = metric
        app_points = [(x, r["metrics"][metric]) for x, r in zip(xs, rows) if r["metrics"][metric] is not None]
        app_fit = metrics.line_fit(app_points) if len(app_points) >= 3 else None
        result["app_fit"] = {"x": "dim^3" if variable == "dim" else variable, "fixed": round(app_fit[0], 6),
                             "per_unit": round(app_fit[1], 6), "r2": round(app_fit[2], 4)} if app_fit else None
    if paths.check_skip(skip_s):
        result["skipped_s"] = paths.check_skip(skip_s)
    return result


def ab_report(name, env_a, env_b, runs, skip_s=0, equivalence_pct=3):
    """Builds perf_ab's answer from the summaries of its runs, named in `runs` as {"a": [...], "b": [...]}, each
    without its first `skip_s` seconds."""
    summaries = {side: [analysis.steady_summary(r, skip_s) for r in names] for side, names in runs.items()}
    measured = {}
    for key, (path, higher) in AB_METRICS.items():
        values = {}
        for side, items in summaries.items():
            values[side] = []
            for item in items:
                for step in path:
                    item = item.get(step) if isinstance(item, dict) else None
                if isinstance(item, (int, float)):
                    values[side].append(item)
        measured[key] = {"a": values["a"], "b": values["b"], "verdict": ab_verdict(values["a"], values["b"], higher),
                        "cv_pct": {side: cv_pct(v) for side, v in values.items()},
                        "effect_size_pct": effect_size_pct(values["a"], values["b"]),
                        "drift_detected": {side: drift_detected(v, higher) for side, v in values.items()},
                        "equivalence": equivalence(values["a"], values["b"], equivalence_pct),
                        "recommended_rounds": recommended_rounds(values["a"], values["b"], equivalence_pct)}
    frames = [(s.get("gpu") or {}).get("frames", 0) for items in summaries.values() for s in items]
    result = {"name": name, "env_a": env_a, "env_b": env_b, "runs": runs, "metrics": measured,
              "too_short": min(frames, default=0) < 100,
              **run_flags({run: s for side, names in runs.items() for run, s in zip(names, summaries[side])})}
    if paths.check_skip(skip_s):
        result["skipped_s"] = paths.check_skip(skip_s)
    return result
