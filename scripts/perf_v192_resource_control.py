"""Decision rules shared by the registered default and optional-IV measurement windows."""
from __future__ import annotations

import hashlib
import json
import math
import random
import statistics
from collections import Counter


METRICS = ("seconds", "rss_bytes", "run_bytes")
LIMIT = 1.05
NOISE_LIMIT = .05
BOOTSTRAPS = 10_000
SEED = 19201


def digest_value(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def positive(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def combined(statuses):
    statuses = set(statuses)
    if "regression" in statuses:
        return "regression"
    return "pass" if statuses == {"pass"} else "undecided"


def paired_interval(ratios):
    """Percentile bootstrap for the median of within-pair B/A ratios, excluding calibration."""
    result = {"pairs": len(ratios), "median_paired_ratio": None, "ci95": None,
              "status": "undecided", "reason": "fewer_than_five_complete_pairs"}
    if len(ratios) < 5:
        return result
    if not all(positive(ratio) for ratio in ratios):
        return {**result, "reason": "invalid_or_missing_metric"}
    if min(ratios) == max(ratios):
        lower = upper = ratios[0]
    else:
        rng = random.Random(SEED)
        medians = sorted(statistics.median(rng.choices(ratios, k=len(ratios))) for _ in range(BOOTSTRAPS))
        quantiles = statistics.quantiles(medians, n=40, method="inclusive")
        lower, upper = quantiles[0], quantiles[-1]
    status = "pass" if upper <= LIMIT else "regression" if lower > LIMIT else "undecided"
    reason = {"pass": "ci_upper_at_or_below_limit", "regression": "ci_lower_above_limit",
              "undecided": "ci_crosses_limit"}[status]
    return {**result, "median_paired_ratio": statistics.median(ratios), "ci95": [lower, upper],
            "status": status, "reason": reason}


def noise_values(rows, metrics):
    if len(rows) < 5:
        return {}
    values = {}
    for metric in metrics:
        samples = [row.get(metric) for row in rows]
        values[metric] = (statistics.stdev(samples) / statistics.median(samples)
                          if all(positive(value) for value in samples) else None)
    return values


def noise_errors(group, values):
    errors = []
    for metric, value in values.items():
        if value is None:
            errors.append(f"{group}.{metric}.invalid_or_missing")
        elif value >= NOISE_LIMIT:
            errors.append(f"{group}.{metric}.noise_at_or_above_0.05")
    return errors


def noise_stop(rows, *, traced=False):
    metrics = METRICS[1:] if traced else METRICS
    return noise_errors("calibration", noise_values(rows, metrics))


def diagnose(reasons):
    stages = []
    if any("seconds" in reason or "rss_bytes" in reason or "allocation" in reason for reason in reasons):
        stages.extend(["fit", "diagnostics"])
    if any("run_bytes" in reason or "written_bytes" in reason for reason in reasons):
        stages.append("report")
    messages = {"fit": "Compare the same model-fit entry point on the registered input.",
                "diagnostics": "Isolate the same tests and saved diagnostics on that fit.",
                "report": "Inspect retained artifact paths, sizes and hashes and the figure/report writer."}
    return {"stages": stages, "suggested_checks": [messages[stage] for stage in stages],
            "scope": "hypotheses for separate diagnostics; stage costs were not measured here"}


def observation_ratio(pairs, key, *, blocked=None):
    if blocked:
        return {"status": "undecided", "reason": blocked, "pairs": len(pairs), "ci95": None,
                "median_paired_ratio": None}
    ratios = [b[key] / a[key] if positive(a.get(key)) and positive(b.get(key)) else None
              for a, b in pairs]
    return paired_interval(ratios)


def deterministic(pairs, key, blocked=None):
    values = [(a.get(key), b.get(key)) for a, b in pairs]
    result = {"status": "undecided", "reason": blocked or "comparable_counter_unavailable",
              "baseline_median": None, "candidate_median": None, "limit": LIMIT}
    if blocked or len(values) < 5 or any(type(v) is not int or v < 0 for pair in values for v in pair):
        return result
    a = statistics.median(a for a, _ in values)
    b = statistics.median(b for _, b in values)
    # Compare in bytes. A real observed zero baseline allows only a real zero candidate.
    status = "pass" if b <= LIMIT * a else "regression"
    return {**result, "status": status, "reason": "median_at_or_below_limit" if status == "pass"
            else "median_above_limit", "baseline_median": a, "candidate_median": b}


def classify(calibration, pairs, *, traced=False, evidence_errors=()):
    """Rows have already been matched to the ordered, retained journal. Never fill missing counters."""
    reasons = list(evidence_errors)
    eligible = METRICS[1:] if traced else METRICS
    baseline = [a for a, _ in pairs]
    candidate = [b for _, b in pairs]
    groups = {"calibration": calibration, "baseline_pairs": baseline,
              "all_baseline": calibration + baseline, "candidate": candidate}
    noise = {k: noise_values(v, eligible) for k, v in groups.items()}
    noise_failures = [reason for group, values in noise.items() for reason in noise_errors(group, values)]
    full = len(calibration) >= 5 and len(pairs) >= 5 and not evidence_errors
    blocked = "invalid_measurement_evidence" if evidence_errors else None
    if len(calibration) < 5:
        blocked = blocked or "fewer_than_five_calibrations"
    release = {metric: observation_ratio(pairs, metric, blocked=blocked or (
        "traced_elapsed_ineligible" if traced and metric == "seconds" else None)) for metric in METRICS}
    ratios = {}
    if full:
        for metric in eligible:
            if all(positive(x.get(metric)) for x in baseline + candidate):
                ratios[metric] = statistics.median(b[metric] for b in candidate) / statistics.median(a[metric] for a in baseline)
    dev_reasons = [*reasons, *noise_failures]
    if not full:
        dev_reasons.append("insufficient_valid_calibration_or_pairs")
    if traced:
        dev_reasons.append("traced_elapsed_ineligible")
    growth = [f"{metric}.median_above_1.05" for metric, ratio in ratios.items() if ratio > LIMIT]
    dev = "undecided" if dev_reasons else "regression" if growth else "pass"
    dev_reasons.extend(growth)
    if not dev_reasons:
        dev_reasons.append("all_medians_within_limit_and_noise_below_0.05")
    hard = {metric: deterministic(pairs, metric, blocked) for metric in ("allocation_peak_bytes", "written_bytes")}
    issues = dev_reasons + [f"{metric}.{d['reason']}" for metric, d in release.items() if d["status"] != "pass"]
    status = combined([dev, *(result["status"] for result in release.values())])
    if traced:
        status = combined([result["status"] for result in hard.values()]) if not noise_failures else "undecided"
        issues.extend(f"{metric}.{d['reason']}" for metric, d in hard.items() if d["status"] != "pass")
    return {"status": status, "reasons": list(dict.fromkeys(issues)), "full": full,
            "calibrations": len(calibration), "complete_pairs": len(pairs),
            "stop_window": status == "regression" or bool(evidence_errors or noise_failures),
            "development": {"status": dev, "reasons": dev_reasons, "noise": noise, "ratios_of_medians": ratios},
            "release": release, "footprint_monitor": observation_ratio(pairs, "footprint_bytes", blocked=blocked),
            "deterministic": hard, "worker_write_monitor": {
                m: deterministic(pairs, m, blocked) for m in ("worker_logical_write_bytes", "worker_diskio_bytes")},
            "diagnosis": diagnose([r for r in issues if any(
                signal in r for signal in ("noise_at_or_above", "median_above", "ci_crosses", "ci_lower_above"))])}


def summarize(window):
    if window.get("invalid_evidence"):
        return {"status": "undecided", "full": False}
    cases = window["cases"]
    complete = set(cases) == set(window["planned_cases"]) and bool(cases) and all(row["full"] for row in cases.values())
    if complete and window.get("planned_counts"):
        wanted = window["planned_counts"]
        complete = all(row["calibrations"] == wanted["calibrations"] and row["complete_pairs"] == wanted["pairs"]
                       for row in cases.values())
    statuses = [row["status"] for row in cases.values()]
    if not complete or window.get("stop_reason"):
        statuses.append("undecided")
    return {"status": combined(statuses), "full": complete}


def history(windows):
    """Windows in observation order. Independent registrations have independent denominators."""
    series, seen = {}, {}
    for window in windows:
        key, receipt = window["series_sha256"], window["evidence_sha256"]
        summary = summarize(window)
        if receipt in seen:
            if seen[receipt] != (key, summary, window["cases"]):
                raise ValueError("conflicting reports for the same raw evidence")
            continue
        seen[receipt] = (key, summary, window["cases"])
        count = series.setdefault(key, Counter(dict.fromkeys(
            ("rounds", "undecided_rounds", "complete_rounds", "full_retests", "undecided_full_retests"), 0)))
        count["rounds"] += 1
        count["undecided_rounds"] += summary["status"] == "undecided"
        if summary["full"]:
            if count["complete_rounds"]:
                count["full_retests"] += 1
                count["undecided_full_retests"] += summary["status"] == "undecided"
            count["complete_rounds"] += 1
    for count in series.values():
        count["undecided_rate"] = count["undecided_rounds"] / count["rounds"]
        count["full_retest_undecided_rate"] = (count["undecided_full_retests"] / count["full_retests"]
                                              if count["full_retests"] else None)
    return {"series": series}
