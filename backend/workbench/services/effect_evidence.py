"""What a group-time effect estimator records beside its packet: its grouping, support and pre-period effects.

These estimators keep inference in their own registered document. The facts are derived when a result is read,
so saved results keep their bytes and earlier runs gain the same disclosure.
"""
from __future__ import annotations

from collections.abc import Mapping
import math
from pathlib import Path, PurePosixPath
from typing import Any

from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
from ..contracts.model.result_envelope_registry import group_time_declaration, withheld_effect_notice
from ..contracts.model.result_versions import VERSIONS_KEY
from ..domain import RERUN_PARENT_STATUSES
from ..lineage.run_inputs import read_run_inputs
from ..run_request import optional_bool
from .pinned_run_directory import PinnedRunError
from .server_run_artifacts import RegisteredRunArtifacts, read_registered_json

_WARNING_LIMIT = 16
_WARNING_CHARS = 240


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def effect_document_id(model_type: Any) -> str | None:
    declaration = group_time_declaration(model_type)
    return PurePosixPath(declaration.evidence_document).stem if declaration else None


def effect_owner(artifact_id: Any) -> str | None:
    """The model a registered effect document belongs to."""
    if not isinstance(artifact_id, str) or effect_document_id(artifact_id) != artifact_id:
        return None
    return MODEL_FAMILY_CONTRACTS[artifact_id].expected_artifacts[0]


def _describes(document: Any, result: Mapping[str, Any]) -> bool:
    """The document's overall effect is exactly the estimate the packet reports."""
    if not isinstance(document, Mapping) or document.get("available") is not True:
        return False
    overall = (document.get("aggregations") or {}).get("simple") or {}
    att = (result.get("coefficients") or {}).get("ATT") or {}
    withheld = withheld_effect_notice(document, result) is not None
    return (_number(overall.get("overall")) and (_number(overall.get("overall_se")) or withheld)
            and (overall["overall"], overall["overall_se"]) == (att.get("estimate"), att.get("std_error"))
            and (document.get("metadata") or {}).get("n_units") == result.get("nobs"))


class SensitivityEvidenceError(ValueError):
    """The submitted switch and the recorded calculation cannot be reconciled."""


def saved_event_support(run_root: Path, family: str):
    """On an unchanged replay recover only the verified event axis and its earlier admission decision."""
    from ..engine.honest_did_adapter import RecordedEventSupport, event_time_problem
    from ..repository.run_repository import require_run_root

    inputs = read_run_inputs(run_root)
    source = inputs.get("rerun_of")
    if not source or inputs.get("override_hash"):
        return None
    parent = require_run_root(str(run_root.parent.parent), source)
    registered = read_registered_json(parent, effect_document_id(family))
    if not registered or registered[0] != "model_diagnostic":
        raise SensitivityEvidenceError(
            "Cannot verify the saved event times. Restore the original diagnostic or start a new analysis.")
    document = registered[2]
    tracks = document.get("honest_did") or {}
    rm, sd = tracks.get("rm", {}), tracks.get("sd", {})
    if not rm or not sd or "event_time_format" in rm or "event_time_format" in sd:
        return None
    labels = document["aggregations"]["dynamic"]["event_time"]
    problem = event_time_problem(labels)
    if not problem:
        return None
    reason = rm.get("reason") or ""
    if (rm == sd and rm.get("status") == "not_available" and reason.startswith("HONEST_EVENT_TIME_GAP: ")):
        return RecordedEventSupport(tuple(labels), reason)
    if (problem.startswith("HONEST_EVENT_TIME_INVALID:")
            and all(track.get("status") in {"ok", "not_available"} for track in (rm, sd))
            and all(_number(t) for t in labels) and len(labels) == len(set(labels))
            and not event_time_problem([t for t in labels if float(t).is_integer()])):
        return RecordedEventSupport(tuple(labels), None)
    return None


def recorded_sensitivity(run_root: Path, inputs: Mapping[str, Any]) -> dict[str, Any] | None:
    """Recover the calculation and placement of its settings from verified historical results."""
    form = inputs["form"]
    raw = form.get("honest_did")
    if not isinstance(raw, str) or not raw:
        return None
    family = form.get("model_type")
    artifact = effect_document_id(family)
    owner = effect_owner(artifact)
    if not owner or "honest_did" not in MODEL_FAMILY_CONTRACTS[family].run_fields:
        return None
    if raw.lower() == "true":
        versions = inputs.get(VERSIONS_KEY)
        saved = versions.get(owner) if isinstance(versions, Mapping) else None
        if not (MODEL_FAMILY_CONTRACTS[family].method_toggle and isinstance(saved, Mapping)
                and saved.get("method_version")):
            return None
    try:
        index = RegisteredRunArtifacts(run_root)
        if not any(index.json_registrations({artifact, owner})):
            from .run_lifecycle import existing_terminal

            if existing_terminal(run_root) in RERUN_PARENT_STATUSES - {"completed"}:
                return None
        document = index.verified(artifact, json_limit=16_000_000)
        model = index.verified(owner, json_limit=16_000_000)
        if (not document or document.artifact_type != "model_diagnostic" or not model
                or model.artifact_type != "model_result" or model.payload.get("model_id") != owner
                or model.payload.get("model_type") != family or not _describes(document.payload, model.payload)
                or not index.current()):
            raise ValueError("Mismatched effect evidence.")
    except (PinnedRunError, OSError, AttributeError, TypeError, ValueError, RecursionError) as exc:
        raise SensitivityEvidenceError(
            "Cannot verify the saved honest_did setting. Restore the original model and sensitivity files "
            "or start a new analysis with the option explicitly on or off.") from exc
    enabled = isinstance(document.payload.get("honest_did"), Mapping)
    combined = "sensitivity_base_period" in document.payload["metadata"]
    if not combined and enabled == bool(optional_bool(raw)):
        return None
    receipt = {"enabled": enabled, "model_sha256": model.sha256, "document_sha256": document.sha256}
    if combined:
        receipt["combined_metadata"] = True
    return receipt


def grouping_evidence(document: Mapping[str, Any], entity: Any) -> dict[str, Any] | None:
    """Translate the estimator's own receipt of the influence-function grouping it used."""
    metadata = document.get("metadata") or {}
    if metadata.get("inference_status") == "unavailable":
        return None
    level, count, requested = (metadata.get(key) for key in ("cluster_level", "n_clusters", "cluster_var"))
    if type(count) is not int or count < 2 or not isinstance(entity, str) or not entity:
        return None
    if requested and requested != entity and level == requested:
        column, by_entity = requested, False
    elif level == "entity" and requested in (None, "", entity):
        column, by_entity = entity, True
    else:
        return None
    confidence = metadata.get("confidence_level")
    return {"covariance": "clustered", "covariance_method": "influence_function", "covariance_estimator": f"Clustered influence function ({column})",
            "cluster_variable": column, "cluster_count": count, "cluster_entity": by_entity,
            **({"confidence_level": confidence} if _number(confidence) else {})}


def recorded_design(run_root: Path, result: Mapping[str, Any]) -> dict[str, Any]:
    """Fields a reader needs that the packet leaves to the effect document and the recorded inputs."""
    model_type = result.get("model_type")
    artifact_id = effect_document_id(model_type)
    if artifact_id is None or result.get("covariance_evidence"):
        return {}
    registered = read_registered_json(run_root, artifact_id)
    if registered is None or registered[0] != "model_diagnostic" or not _describes(registered[2], result):
        return {}
    try:
        inputs = read_run_inputs(run_root)
    except (OSError, ValueError):
        return {}
    form = inputs.get("form") if isinstance(inputs, dict) else None
    if not isinstance(form, dict) or form.get("model_type") != model_type:
        return {}
    named = {field: form[source] for field, source in (("y_column", "y"), ("entity_col", "entity_col"),
                                                       ("time_col", "time_col"))
             if not result.get(field) and isinstance(form.get(source), str) and form[source]}
    sensitivity = registered[2].get("honest_did")
    if isinstance(sensitivity, Mapping):
        prior = result.get("method_notice")
        rm, sd = sensitivity.get("rm"), sensitivity.get("sd")
        if (isinstance(rm, Mapping) and rm.get("event_time_format") == 2 and rm.get("status") == "not_available"
                and isinstance(rm.get("notice"), str) and rm["notice"] and rm == sd):
            if prior and not prior.endswith("."):
                prior += "."
            named["method_notice"] = " ".join(filter(None, (prior, rm["notice"])))
        if optional_bool(form.get("honest_did")) is False:
            note = ("Sensitivity was recorded as off but ran in this saved analysis. "
                    "Reruns preserve it. Start a new analysis to turn it off.")
            named["method_notice"] = " ".join(filter(None, (named.get("method_notice", prior), note)))
    evidence = grouping_evidence(registered[2], form.get("entity_col"))
    return {**named, **({"covariance_estimator": evidence["covariance_estimator"], "covariance_evidence": evidence}
                        if evidence else {})}


def effect_diagnostics(document: Any, result: Mapping[str, Any]) -> dict[str, Any] | None:
    """The estimator's own design evidence for one verified model, without a scientific verdict.

    A pre-period effect counts as rejected when the simultaneous band the run saved for it excludes zero.
    """
    if not _describes(document, result):
        return None
    metadata = document.get("metadata") or {}
    diagnostics = document.get("diagnostics") or {}
    dynamic = document["aggregations"].get("dynamic") or {}
    anticipation = metadata.get("anticipation") or 0
    rows = zip(dynamic.get("event_time") or (), dynamic.get("se") or (), dynamic.get("uniform_band") or (), strict=False)
    leads = [band for time, error, band in rows
             if _number(time) and time < -anticipation and _number(error) and error > 0
             and isinstance(band, list) and len(band) == 2 and all(map(_number, band))]
    omitted = [cell["t"] - cell["g"] for cell in diagnostics.get("omitted_cells") or ()
               if _number(cell.get("g")) and _number(cell.get("t"))]
    omitted += [cell["e"] for cell in diagnostics.get("collinear_cells") or () if _number(cell.get("e"))]
    clusters = metadata.get("n_clusters")
    return {
        "model_id": result["model_id"], "model_type": result["model_type"], "nobs": result["nobs"],
        "diagnostics": {"group_time": {
            "status": "computed", "cluster_count": clusters if type(clusters) is int else 0,
            "pre_periods": len(leads), "pre_periods_rejected": sum(low > 0 or high < 0 for low, high in leads),
            "omitted_pre_cells": len([time for time in omitted if time < -anticipation]),
        }},
    }


def recorded_warnings(result: Mapping[str, Any]) -> dict[str, Any]:
    """Every warning the fit saved, bounded, so a reader never sees the estimate without its limits."""
    kept = []
    for item in result.get("warnings") or ():
        if isinstance(item, str) and item:
            kept.append(item[:_WARNING_CHARS])
        elif isinstance(item, Mapping) and isinstance(item.get("message") or item.get("code"), str):
            kept.append({key: item[key][:_WARNING_CHARS] for key in ("code", "message") if isinstance(item.get(key), str)})
    if not kept:
        return {}
    return {"warnings": kept[:_WARNING_LIMIT],
            **({"warnings_omitted": len(kept) - _WARNING_LIMIT} if len(kept) > _WARNING_LIMIT else {})}
