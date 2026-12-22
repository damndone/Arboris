"""ARMA-GARCH evidence strategy for the existing four-layer ComparePacket."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from ..contracts.workflow.arma_garch import completed_series_manifest, public_forecast_metrics
from .canonical import sha256_canonical
from .compare import (
    COMPARE_PACKET_SCHEMA_VERSION,
    ComparePacket,
    compare_logical_key,
)
from .contracts import ComparisonTarget


ARMA_GARCH_COMPARE_STRATEGY_VERSION = "arma-garch-compare@1"
_REQUIRED_COMPARE_ARTIFACTS = (
    "ts.analysis_contract",
    "ts.report",
    "ts.final_model",
    "ts.parameters",
    "ts.final_diagnostics",
    "ts.forecast_metrics",
    "ts.arma_vs_garch_comparison",
    "ts.artifact_manifest",
)


def _object(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _artifact(artifacts: Mapping[str, object], artifact_id: str) -> dict[str, Any]:
    value = _object(artifacts.get(artifact_id))
    payload = value.get("payload")
    return _object(payload) if isinstance(payload, Mapping) else value


def _field(before: object, after: object) -> dict[str, object]:
    return {"before": before, "after": after, "changed": before != after}


def _mapping_diff(
    before: Mapping[str, object], after: Mapping[str, object]
) -> dict[str, object]:
    fields = {
        key: _field(before.get(key), after.get(key))
        for key in sorted(set(before) | set(after))
    }
    return {"changed": any(value["changed"] for value in fields.values()), "fields": fields}


def _stored_fit(artifacts):
    model = _artifact(artifacts, "ts.final_model")
    return _object(model.get("in_sample_fit", model.get("validation_fit")))


def _parameter_snapshot(artifacts: Mapping[str, object]) -> dict[str, object]:
    contract = _artifact(artifacts, "ts.analysis_contract")
    fit = _stored_fit(artifacts)
    return {
        "transform": contract.get("transform"),
        "time_index_semantics": contract.get("time_index_semantics"),
        "selection_mode": contract.get("selection_mode"),
        "arma": contract.get("arma"),
        "variance": contract.get("variance"),
        "estimation_strategy": contract.get("estimation_strategy"),
        "resolved_strategy": fit.get("resolved_strategy"),
        "innovation_distribution": contract.get("innovation_distribution"),
        "validation": contract.get("validation"),
    }


def _data_snapshot(artifacts: Mapping[str, object]) -> dict[str, object]:
    contract = _artifact(artifacts, "ts.analysis_contract")
    report = _artifact(artifacts, "ts.report")
    reproducibility = _object(report.get("reproducibility"))
    split = _artifact(artifacts, "ts.train_validation_split")
    membership_payload = {
        key: split.get(key)
        for key in (
            "analysis_view_hash",
            "split_index",
            "split_timestamp",
            "training_row_ids",
            "validation_row_ids",
            "validation_n",
            "n_train",
            "method",
            "refit_every",
        )
    }
    has_membership = bool(split) and all(
        membership_payload.get(key) is not None
        for key in ("analysis_view_hash", "training_row_ids", "validation_row_ids")
    )
    return {
        "dataset_ref": contract.get("dataset_ref"),
        "time_column": contract.get("time_column"),
        "value_column": contract.get("value_column"),
        "sample": _object(report.get("sample")),
        "analysis_view_hash": reproducibility.get("analysis_view_hash"),
        "split_hash": reproducibility.get("split_hash"),
        "sample_membership_hash": (
            sha256_canonical(membership_payload)
            if has_membership
            else reproducibility.get("split_hash")
        ),
    }


def _acceptance_status(artifacts: Mapping[str, object]) -> str | None:
    report = _artifact(artifacts, "ts.report")
    return _object(report.get("acceptance")).get("overall_status")


def _diagnostic_snapshot(artifacts: Mapping[str, object]) -> dict[str, object]:
    diagnostics = _artifact(artifacts, "ts.final_diagnostics")
    return {
        "normality": _object(diagnostics.get("normality")),
        "arch_lm": _object(diagnostics.get("arch_lm")),
        "warnings": list(diagnostics.get("warnings", []))
        if isinstance(diagnostics.get("warnings"), list)
        else [],
    }


def _trust_conclusion(
    source_artifacts: Mapping[str, object],
    child_artifacts: Mapping[str, object],
    *,
    blocked: bool,
) -> dict[str, object]:
    if blocked:
        return {
            "status": "blocked",
            "classification": None,
            "more_trustworthy": None,
            "reason": "Lineage or required terminal artifacts are incomplete.",
        }
    source_status = _acceptance_status(source_artifacts)
    child_status = _acceptance_status(child_artifacts)
    trusted = {"accepted", "accepted_with_warnings"}
    untrusted = {"rejected", "inconclusive"}
    if child_status in trusted and source_status in untrusted:
        classification = "CHILD_MORE_TRUSTWORTHY"
        more_trustworthy = "child"
        reason = "The child has stronger persisted acceptance evidence on its own frozen validation contract."
    elif source_status in trusted and child_status in untrusted:
        classification = "SOURCE_MORE_TRUSTWORTHY"
        more_trustworthy = "source"
        reason = "The source has stronger persisted acceptance evidence on its own frozen validation contract."
    else:
        classification = "COMPARABLE_WITH_NO_AUTOMATIC_WINNER"
        more_trustworthy = None
        reason = (
            "Both runs remain reviewable; metric changes alone do not establish that one specification is more trustworthy."
        )
    return {
        "status": "complete",
        "classification": classification,
        "more_trustworthy": more_trustworthy,
        "reason": reason,
        "source_acceptance": source_status,
        "child_acceptance": child_status,
    }


def build_arma_garch_compare_presentation(packet: ComparePacket) -> dict[str, object]:
    """Project immutable comparison evidence into a compact reader summary."""

    payload = packet.to_dict()
    data_diff = _object(payload.get("data_diff"))
    parameter_diff = _object(payload.get("parameter_diff"))
    result_diff = _object(payload.get("result_diff"))
    acceptance = _object(result_diff.get("acceptance"))
    metrics = _object(_object(result_diff.get("forecast_metrics")).get("fields"))
    specifications = []
    for key, raw in parameter_diff.items():
        value = _object(raw)
        if key != "changed" and value.get("changed") is True:
            specifications.append(f"{key}: {value.get('before')} → {value.get('after')}")
    forecast_metrics = []
    for key, raw in metrics.items():
        value = _object(raw)
        if value.get("changed") is True:
            forecast_metrics.append(
                {"name": key.upper(), "before": value.get("before"), "after": value.get("after")}
            )
    split_contract_changed = data_diff.get("split_contract_changed") is True
    data_changed = data_diff.get("changed") is True
    if data_changed:
        sample_message = "Data or sample membership changed; metric comparisons are not directly comparable."
    elif split_contract_changed:
        sample_message = "Same sample membership; the split contract changed."
    else:
        sample_message = "Same data and sample membership."
    conclusion = _object(payload.get("conclusion_diff"))
    return {
        "sample_identity": {
            "data_changed": data_changed,
            "split_contract_changed": split_contract_changed,
            "message": sample_message,
        },
        "specification_changes": specifications,
        "forecast_metrics": forecast_metrics,
        "acceptance": {"before": acceptance.get("before"), "after": acceptance.get("after")},
        "conclusion": conclusion.get("reason"),
    }


def build_arma_garch_compare_packet(
    *,
    source_run_id: str,
    child_run_id: str,
    source_artifacts: Mapping[str, object],
    child_artifacts: Mapping[str, object],
    child_source_run_id: str | None,
    relation: Literal["ancestor_descendant", "unrelated"] = "ancestor_descendant",
    summary_only: bool = False,
) -> ComparePacket:
    """Compare two persisted ARMA-GARCH runs without refitting either model."""

    if not source_run_id or not child_run_id:
        raise ValueError("source_run_id and child_run_id are required")
    findings: list[str] = []
    if relation == "ancestor_descendant" and child_source_run_id != source_run_id:
        findings.append("SOURCE_CHILD_LINEAGE_MISMATCH")
    for label, artifacts in (("SOURCE", source_artifacts), ("CHILD", child_artifacts)):
        contract = _artifact(artifacts, "ts.analysis_contract")
        manifest = _artifact(artifacts, "ts.artifact_manifest")
        if contract.get("pack_id") != "time_series.arma_garch":
            findings.append(f"{label}_CONTRACT_MISSING")
        if not completed_series_manifest(manifest):
            findings.append(f"{label}_ARTIFACT_MANIFEST_INCOMPLETE")
        split = _artifact(artifacts, "ts.train_validation_split")
        comparison = _artifact(artifacts, "ts.arma_vs_garch_comparison")
        reference = _object(_artifact(artifacts, "ts.report").get("reproducibility"))
        identity = reference.get("split_hash")
        if split.get("split_hash", identity) != identity or comparison.get("locked_split_hash", identity) != identity:
            findings.append(f"{label}_SPLIT_BINDING_MISMATCH")
        for artifact_id in _REQUIRED_COMPARE_ARTIFACTS:
            if not _artifact(artifacts, artifact_id):
                findings.append(
                    f"{label}_{artifact_id.removeprefix('ts.').upper().replace('.', '_')}_MISSING"
                )

    source_data = _data_snapshot(source_artifacts)
    child_data = _data_snapshot(child_artifacts)
    for label, snapshot in (("SOURCE", source_data), ("CHILD", child_data)):
        for key in (
            "dataset_ref",
            "time_column",
            "value_column",
            "analysis_view_hash",
            "split_hash",
            "sample_membership_hash",
        ):
            if not isinstance(snapshot.get(key), str) or not snapshot[key]:
                findings.append(f"{label}_{key.upper()}_MISSING")
        if not snapshot.get("sample"):
            findings.append(f"{label}_SAMPLE_MISSING")
    data_diff = {
        key: _field(source_data.get(key), child_data.get(key))
        for key in source_data
    }
    data_diff["split_contract_changed"] = data_diff["split_hash"]["changed"]
    data_diff["changed"] = any(
        value["changed"]
        for key, value in data_diff.items()
        if key not in {"changed", "split_hash", "split_contract_changed"}
    )
    for key in (
        "dataset_ref",
        "time_column",
        "value_column",
        "sample",
        "analysis_view_hash",
        "sample_membership_hash",
    ):
        if data_diff[key]["changed"]:
            findings.append(f"{key.upper()}_MISMATCH")

    source_parameters = _parameter_snapshot(source_artifacts)
    child_parameters = _parameter_snapshot(child_artifacts)
    parameter_diff = {
        key: _field(source_parameters.get(key), child_parameters.get(key))
        for key in source_parameters
    }
    parameter_diff["changed"] = any(
        value["changed"]
        for key, value in parameter_diff.items()
        if key != "changed"
    )

    def compare_values(before, after):
        return {"changed": before != after} if summary_only else _mapping_diff(before, after)

    def compare_result(key):
        before = _artifact(source_artifacts, key)
        after = _artifact(child_artifacts, key)
        if key == "ts.arma_vs_garch_comparison":
            for value in (before, after):
                value.pop("runtime_seconds", None)
                value.pop("locked_split_hash", None)
        return compare_values(before, after)

    def acceptance(artifacts):
        if summary_only:
            return _acceptance_status(artifacts)
        return _object(_artifact(artifacts, "ts.report").get("acceptance"))

    result_diff = {
        "model": compare_values(_stored_fit(source_artifacts), _stored_fit(child_artifacts)),
        "parameters": compare_result("ts.parameters"),
        "forecast_metrics": _mapping_diff(
            _artifact(source_artifacts, "ts.forecast_metrics"),
            _artifact(child_artifacts, "ts.forecast_metrics"),
        ),
        "diagnostics": compare_values(_diagnostic_snapshot(source_artifacts), _diagnostic_snapshot(child_artifacts)),
        "arma_vs_garch": compare_result("ts.arma_vs_garch_comparison"),
        "acceptance": _field(acceptance(source_artifacts), acceptance(child_artifacts)),
    }
    target = ComparisonTarget(
        result_id="ts.forecast_metrics",
        role="primary",
        resolution_source="time_series_artifact_contract",
    )
    evidence_hash = sha256_canonical(
        {
            "source": {
                "data": source_data,
                "parameters": source_parameters,
                "metrics": _artifact(source_artifacts, "ts.forecast_metrics"),
            },
            "child": {
                "data": child_data,
                "parameters": child_parameters,
                "metrics": _artifact(child_artifacts, "ts.forecast_metrics"),
            },
        }
    )
    validation_key = f"ts-validation:{evidence_hash}"
    blocked = bool(findings)
    return ComparePacket(
        compare_status="blocked_by_integrity" if blocked else "complete",
        source_run_id=source_run_id,
        child_run_id=child_run_id,
        target=target.to_dict(),
        data_diff=data_diff,
        parameter_diff=parameter_diff,
        result_diff=result_diff,
        conclusion_diff=_trust_conclusion(
            source_artifacts,
            child_artifacts,
            blocked=blocked,
        ),
        validation_status="blocked" if blocked else "complete",
        integrity_findings=tuple(dict.fromkeys(findings)),
        logical_key=compare_logical_key(
            source_run_id=source_run_id,
            child_run_id=child_run_id,
            validation_logical_key=validation_key,
            target_hash=target.target_hash,
            strategy_version=ARMA_GARCH_COMPARE_STRATEGY_VERSION,
            schema_version=COMPARE_PACKET_SCHEMA_VERSION,
        ),
        strategy_version=ARMA_GARCH_COMPARE_STRATEGY_VERSION,
        schema_version=COMPARE_PACKET_SCHEMA_VERSION,
        reason_code=findings[0] if findings else None,
        user_safe_message=(
            "The time-series runs cannot be compared until lineage and terminal artifacts are complete."
            if findings
            else None
        ),
    )


def build_compare_packet(
    *, left: Mapping[str, Any], right: Mapping[str, Any]
) -> dict[str, Any]:
    """Build the restricted packet for an ETS/ARMA-GARCH comparison.

    This adapter consumes already-produced result contracts. It never refits a
    model and never turns a cross-family AIC/BIC difference into a verdict.
    The generic four-layer ``ComparePacket`` remains the source/child lineage
    adapter; this small family adapter is the typed boundary for Notebook
    options that are alternatives rather than ancestor/descendant reruns.
    """

    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        raise TypeError("left and right comparison results must be mappings")
    model_types = {left.get("model_type"), right.get("model_type")}
    if model_types != {"time_series.ets", "time_series.arma_garch"}:
        raise ValueError(
            "cross-family adapter only accepts one ETS result and one ARMA-GARCH result"
        )
    return {
        "contract": "time_series.cross_family_compare",
        "contract_version": "1.0",
        "comparability": "restricted",
        "reason_code": "ETS_ARMA_LIKELIHOOD_NOT_COMPARABLE",
        "criteria": None,
        "left": dict(left),
        "right": dict(right),
        "user_safe_message": (
            "The ETS and ARMA-GARCH result contracts use different likelihood "
            "definitions; information criteria are not ranked across families."
        ),
    }


__all__ = [
    "ARMA_GARCH_COMPARE_STRATEGY_VERSION",
    "build_arma_garch_compare_packet",
    "build_arma_garch_compare_presentation",
    "build_compare_packet",
    "project_time_series_result",
    "read_time_series_artifacts",
    "read_time_series_comparison",
]


def recover_analysis_contract(
    run_inputs: dict[str, Any],
) -> dict[str, Any] | None:
    """Recover the frozen analysis contract from persisted run inputs.

    A run that failed before its artifacts were written still has the options
    it was asked to execute, and those options are the only honest basis for
    judging a patch against that node.
    """

    for section_name in ("executed_payload", "confirmed_payload", "form"):
        section = run_inputs.get(section_name)
        options = section.get("model_options") if isinstance(section, dict) else None
        if not isinstance(options, dict):
            continue
        try:
            from ..contracts.model.arma_garch import ArmaGarchAnalysisContract

            return ArmaGarchAnalysisContract.from_dict(options).to_dict()
        except (KeyError, TypeError, ValueError):
            continue
    return None


def read_time_series_artifacts(
    run_root: Path, *, only: set[str] | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    from ..services.pinned_run_directory import PinnedRunError
    from ..services.server_run_artifacts import read_time_series_envelopes

    try:
        envelopes = read_time_series_envelopes(run_root, only)
    except (PinnedRunError, OSError, ValueError, RecursionError):
        return {}, {}
    identity = {}
    artifacts = {}
    metadata = {}
    for key, envelope in envelopes.items():
        details = envelope.get("metadata", {})
        if (envelope.get("artifact_id") != key or not isinstance(details, dict)
                or details.get("run_id", run_root.name) != run_root.name):
            return {}, {}
        for field in ("source_run_id", "dataset_ref", "dataset_hash", "contract_hash", "analysis_view_hash"):
            if field in details and identity.setdefault(field, details[field]) != details[field]:
                return {}, {}
        payload = envelope.get("payload")
        if isinstance(payload, dict):
            artifacts[key] = payload
        if key == "ts.report":
            metadata = details
    return artifacts, metadata


def _series_source(run_root, inputs, metadata):
    from ..services.pinned_run_directory import valid_project_run_id

    if inputs is None:
        raise ValueError("Invalid run inputs.")
    persisted = inputs.get("rerun_of")
    declared = metadata.get("source_run_id")
    source_id = persisted if persisted is not None else declared
    if source_id is None:
        return None
    if (not valid_project_run_id(source_id) or source_id == run_root.name
            or declared is not None and declared != source_id):
        raise ValueError("Invalid time-series source.")
    return source_id


def read_time_series_comparison(run_root: Path):
    """Load the frozen split and validate both recorded sources before comparing."""
    from ..services.server_run_artifacts import read_saved_run_inputs

    artifacts, metadata = read_time_series_artifacts(
        run_root, only={*_REQUIRED_COMPARE_ARTIFACTS, "ts.train_validation_split"},
    )
    if not completed_series_manifest(_artifact(artifacts, "ts.artifact_manifest")):
        raise ValueError("No verified time-series evidence.")
    return artifacts, _series_source(run_root, read_saved_run_inputs(run_root), metadata)


def _public_comparison(source_id, run_root, source, child):
    packet = build_arma_garch_compare_packet(
        source_run_id=source_id, child_run_id=run_root.name, child_source_run_id=source_id,
        source_artifacts=source, child_artifacts=child, summary_only=True,
    )
    presentation = build_arma_garch_compare_presentation(packet)
    changed = presentation.pop("forecast_metrics")
    changes = []
    if packet.compare_status == "complete":
        changes = [key for key, value in packet.result_diff.items() if value["changed"]]
        presentation["source_forecast_metrics"] = public_forecast_metrics(
            {entry["name"].lower(): entry["before"] for entry in changed}
        )
    else:
        presentation.pop("acceptance", None)
    return {
        "compare_status": packet.compare_status,
        "source_run_id": packet.source_run_id,
        "child_run_id": packet.child_run_id,
        "logical_key": packet.logical_key,
        "integrity_findings": list(packet.integrity_findings),
        "validation_status": packet.validation_status,
        "changed_results": changes,
        "presentation": presentation,
    }


def project_time_series_result(run_root: Path, manifest: Mapping[str, Any], node_id: str | None):
    """Use the selected Workbench recipe for a bounded summary and optional comparison."""
    from ..contracts.workflow.recipes import recipe_contract_for_model_type
    from ..services.server_run_artifacts import read_registered_json, read_saved_run_inputs

    model = _object(manifest.get("model_routing")).get("effective_model_type")

    def receipt(summary):
        return {
            "lineage": {"run_id": run_root.name, "source_run_id": None, "node_id": node_id, "model_type": model},
            "time_series_summary": summary,
            "compare": None,
            "omitted_sections": ["raw_series"],
        }

    inputs = read_saved_run_inputs(run_root)
    if inputs is None:
        return receipt({"available": False, "reason_code": "TIME_SERIES_INPUTS_UNAVAILABLE"})
    identities = {
        name for key in ("executed_payload", "confirmed_payload", "form")
        if isinstance(name := _object(inputs.get(key)).get("model_type"), str) and name
    }
    recipe = recipe_contract_for_model_type(model)
    if len(identities) > 1 or (recipe and identities and model not in identities):
        return receipt({"available": False, "reason_code": "TIME_SERIES_MODEL_IDENTITY_CONFLICT"})
    if recipe is None and identities:
        model = next(iter(identities))
        recipe = recipe_contract_for_model_type(model)
    unsupported = {"available": False, "reason_code": "TIME_SERIES_PUBLIC_RESULT_UNSUPPORTED"}
    if recipe is None or len(recipe.expected_artifacts) != 1:
        return receipt(unsupported)
    artifact_id, = recipe.expected_artifacts
    kind = recipe.artifact_types[artifact_id]
    projection = recipe.public_result_projection()
    if kind == "model_result":
        registered = read_registered_json(run_root, artifact_id)
        if registered is None or registered[0] != kind:
            return receipt(projection.build({}, artifact_id=None, artifact_sha256=None))
        return receipt(projection.build(registered[2], artifact_id=artifact_id, artifact_sha256=registered[1]))
    if kind == "time_series_manifest":
        return _project_series_manifest(run_root, inputs, projection, receipt)
    return receipt(unsupported)


def _project_series_manifest(run_root, inputs, projection, receipt):
    artifacts, metadata = read_time_series_artifacts(run_root)
    if not artifacts:
        return receipt({"available": False, "reason_code": "TIME_SERIES_EVIDENCE_UNAVAILABLE"})
    if "ts.analysis_contract" not in artifacts:
        recovered = recover_analysis_contract(inputs)
        if recovered is not None:
            artifacts["ts.analysis_contract"] = recovered
    compare = None
    try:
        source_id = _series_source(run_root, inputs, metadata)
        if source_id and completed_series_manifest(_artifact(artifacts, "ts.artifact_manifest")):
            source, _ = read_time_series_comparison(run_root.parent / source_id)
            compare = _public_comparison(source_id, run_root, source, artifacts)
    except ValueError:
        return receipt({"available": False, "reason_code": "TIME_SERIES_SOURCE_UNVERIFIED"})
    summary = projection.build({"artifacts": artifacts}, artifact_id=None, artifact_sha256=None)
    omitted = summary.pop("omitted_sections", [])
    return {
        "lineage": {
            "run_id": run_root.name,
            "source_run_id": source_id,
            **{key: metadata.get(key) for key in ("node_id", "dataset_ref", "dataset_hash", "contract_hash")},
        },
        "time_series_summary": summary,
        "compare": compare,
        "omitted_sections": omitted,
    }
