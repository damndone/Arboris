"""Present the registered dynamic aggregations of explicitly selected diagnostics."""

from __future__ import annotations

from math import isfinite


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _interval(pair):
    if pair is None or pair == [None, None]:
        return [None, None]
    if isinstance(pair, list) and len(pair) == 2 and all(_number(x) for x in pair) and pair[0] <= pair[1]:
        return pair
    raise ValueError("Invalid registered event-time interval.")


def selected_event_study_table(diagnostic, candidates, labels, pin):
    matches = [item for item in candidates if all(item.get("diagnostic", {}).get(key) == pin[key]
                                                  for key in ("run_id", "artifact_id", "sha256"))]
    if len(matches) != 1:
        raise ValueError("The diagnostic has no unique approved group-time fit in this plan.")
    candidate, = matches
    origin = {**pin, "step_id": candidate["step_id"], "operation_record_id": candidate["operation_record_id"]}
    return event_study_table(diagnostic, candidate, labels.get(candidate["method"], candidate["method"]), origin)


def event_study_table(diagnostic, candidate, title, pin):
    dynamic = diagnostic["aggregations"]["dynamic"]
    times = dynamic["event_time"]
    keys = ("estimate", "se", "pointwise_ci", "uniform_band")
    if (dynamic["label_kind"] != "event_time" or not isinstance(times, list) or not times
            or not all(_number(t) for t in times) or len(set(times)) != len(times)
            or any(not isinstance(dynamic[k], list) or len(dynamic[k]) != len(times) for k in keys)):
        raise ValueError("The registered event-time arrays do not share one uniquely labelled grid.")
    support = {}
    for cell in diagnostic["att_gt"]:
        if cell["valid"] is True and _number(cell["att"]) and _number(cell["g"]):
            support.setdefault(cell["event_time"], set()).add(cell["g"])
    rows = []
    for t, estimate, se, pointwise, simultaneous in zip(times, *(dynamic[k] for k in keys), strict=True):
        if (estimate is not None and not _number(estimate)) or (se is not None and (not _number(se) or se < 0)):
            raise ValueError("Invalid registered event-time estimate or standard error.")
        rows.append([t, estimate, se, *_interval(pointwise), *_interval(simultaneous),
                     len(support[t]) if t in support else None])
    rows.sort(key=lambda row: row[0])
    pre = [r for r in rows if r[0] < 0 and r[1] is not None and r[5] is not None]
    exclude = [r[0] for r in pre if r[5] > 0 or r[6] < 0]
    notes = [f"Pre-treatment estimates with simultaneous bands excluding zero: {len(exclude)} of {len(pre)}"
             + (" (event times " + ", ".join(f"{t:g}" for t in exclude) + ")." if exclude else "."),
             "These bands cover this estimator's reported event times. The series supplies no joint pre-trends test or between-estimator test. Parallel trends remain an identification assumption."]
    if not pre:
        notes[0] = "No pre-treatment estimate with an available simultaneous band was registered."
    sample = candidate.get("diagnostic", {}).get("sample_spec", {})
    if sample.get("control_group"):
        control = {"never": "never treated (never)", "not_yet": "not yet treated (not_yet)"}
        notes.append(f"Registered control group: {control.get(sample['control_group'], sample['control_group'])}.")
    if sample.get("base_period"):
        base = {"varying": "sequential (varying)", "universal": "fixed (universal)"}
        notes.append(f"Registered base-period convention: {base.get(sample['base_period'], sample['base_period'])}.")
    notes.extend(diagnostic.get("warnings") or [])
    simple = diagnostic["aggregations"]["simple"]
    overall = {"estimate": simple["overall"], "se": simple["overall_se"],
               "pointwise_ci": _interval(simple["overall_pointwise_ci"])}
    meta = diagnostic["metadata"]
    if meta.get("band_type") != "simultaneous" or not _number(meta.get("confidence_level")) or not 0 < meta["confidence_level"] < 1:
        raise ValueError("Event-time confidence level or simultaneous band type is unavailable.")
    return {"kind": "event_study", "title": title, "source": pin, "model_source": candidate["model"],
            "specification": candidate["specification"], "confidence_level": meta["confidence_level"],
            "overall": overall, "pretrend_summary": notes[0], "columns": ["Event time", "Estimate", "SE", "Pointwise lower", "Pointwise upper",
                                           "Simultaneous lower", "Simultaneous upper", "Supporting cohorts"],
            "rows": rows, "notes": notes}
