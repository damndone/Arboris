"""Bounded inference evidence for persisted CS/SA results."""
import math
import re

from ...econometrics.did_inference import did_covariance_fields
from ...lineage.run_inputs import read_run_inputs
from ..context_compiler import read_completion_artifact

_THIN_SUPPORT = re.compile(r"Event time (-?\d+(?:\.\d+)?) is supported by a single cohort\.")


def with_saved_did_covariance(run_root, result):
    """Recover the grouping of a legacy ATT only from its registered fit result."""
    family = result["model_type"]
    if result.get("covariance_evidence") or result.get("model_id") != f"{family}_1":
        return result
    artifact = read_completion_artifact(run_root, family)
    if not artifact or artifact.artifact_type != "model_diagnostic" or not isinstance(artifact.payload, dict):
        return result
    payload = artifact.payload
    aggregations = payload.get("aggregations")
    if payload.get("available") is not True or not isinstance(aggregations, dict):
        return result
    aggregate = aggregations.get("simple")
    att = (result.get("coefficients") or {}).get("ATT")
    if (not isinstance(aggregate, dict) or not isinstance(att, dict)
            or att.get("estimate") is None or att.get("std_error") is None
            or att["estimate"] != aggregate.get("overall") or att["std_error"] != aggregate.get("overall_se")):
        return result
    try:
        if (run_root / "run_inputs.json").is_symlink():
            return result
        inputs = read_run_inputs(run_root)
        form = inputs.get("form") if isinstance(inputs, dict) else None
    except (OSError, ValueError):
        return result
    if not isinstance(form, dict) or form.get("model_type") != family:
        return result
    return {**result, **did_covariance_fields(payload.get("metadata"), form.get("entity_col"))}


def did_inference_view(inference, warnings):
    """Keep thin support with the estimates even in the compact coefficient view."""
    view = {} if inference else {"covariance_status": "unavailable"}
    times = []
    count = 0
    for warning in warnings if isinstance(warnings, list) else ():
        match = _THIN_SUPPORT.fullmatch(warning) if isinstance(warning, str) else None
        if match:
            time = float(match[1])
            if math.isfinite(time):
                count += 1
                if len(times) < 32:
                    times.append(time)
    if count:
        view["warnings"] = [{"code": "DID_DYNAMIC_THIN_SUPPORT", "event_times": times,
                             "cohorts_per_event_time": 1, "event_times_omitted": count - len(times)}]
    return view
