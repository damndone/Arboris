"""Deterministic manual reports over persisted public evidence, without an LLM.

Reports are immutable artifacts. Prose, selections and a source fingerprint are
client inputs; values, provenance, timestamps and revision numbers are not.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
import stat
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any, Literal

from filelock import FileLock
from pydantic import BaseModel, ConfigDict, Field

from .. import analysis_disclosure
from ..services.family_evidence import bounded_model_family_evidence
from ..contracts.common.errors import WorkflowExecutionError
from ..services.research_history import post_estimation_page
from .calculation_outcome import result_calculation
from .operation_presentation import operation_title
from ..api_errors import WorkbenchAPIError
from ..artifacts import read_json, register_artifact, sha256_file, write_json
from ..contracts.model.presentation import coefficient_scale_label, parameter_roles, tail_fields
from ..graph_store import GraphStore, graph_to_json
from ..narrative.coefficients import presented_result
from ..lineage.headset import forest_node_key
from ..predictive_research.schema import default_v1_prediction_registry
from .manual_report_text import agent_sample_size_error, format_fact_value, model_sample_size_bases, render_values, resolved_ids
from ..report_contract import validate_report_packet, validate_report_response
from ..report_input_recipe import emit_input_recipe
from ..report_research import probability_change_display_facts, research_draft
from ..report_quality import validate_report_response_quality
from ..report_source_editor import (
    annotate_value_markers, compile_report_source, edited_tex_bundle, edited_tex_value_changes,
    initial_report_source, list_source_revisions, save_source_revision,
)
from ..report_export import export_report
from ..egress import export_boundary
from ..report_view_model import build_regression_table
from ..repository.run_repository import _read_artifacts_index
from .lmm_result_adapter import read_lmm_public_results
from .saved_fit_review import review_saved_fits
from .server_run_artifacts import read_saved_run_inputs

REPORT_ID = re.compile(r"^mrpt_[A-Za-z0-9_-]{3,100}$")
SAFE_FIGURE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MAX_FACTS = 5000
MAX_SERIES_ITEMS = 64
COEFFICIENT_FIELDS = frozenset({
    "estimate", "std_error", "p_value", "t_stat", "z_stat", "statistic",
    "ci_lower", "ci_upper", "conf_int", "confidence_interval", "ci",
    "df", "df_resid", "result_id", "inference", "se_type", "covariance_estimator",
    "source_id", "confidence_level", "inference_method", "variance_source", "t_value", "z_value",
})


class ManualReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    id: str = Field(pattern=r"^mrpt_[A-Za-z0-9_-]{3,100}$")
    source_fingerprint: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    title: str = Field(min_length=1, max_length=300)
    text: str = Field(min_length=1, max_length=2_000_000)
    fact_ids: list[str] = Field(max_length=MAX_FACTS)
    figure_ids: list[str] = Field(default_factory=list, max_length=100)
    parent_report_id: str | None = Field(default=None, pattern=r"^mrpt_[A-Za-z0-9_-]{3,100}$")


def _error(code: str, message: str, status: int = 422) -> WorkbenchAPIError:
    return WorkbenchAPIError(status_code=status, code=code, message=message)


def _digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(encoded.encode()).hexdigest()


def _inside(run_root: Path, relative: str) -> Path:
    path = (run_root / relative).resolve()
    if not path.is_relative_to(run_root.resolve()) or not path.is_file():
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Evidence file is missing or outside this run.")
    return path


def _source_bytes(run_root: Path, relative: str) -> bytes:
    """Read one regular file without following links in any relative component."""
    parts = Path(relative).parts
    if not parts or Path(relative).is_absolute() or any(part in {".", ".."} for part in parts):
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Evidence path is not run-relative.")
    descriptors = []
    try:
        current = os.open(run_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(current)
        for part in parts[:-1]:
            current = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            descriptors.append(current)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=current)
        descriptors.append(fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _error("MANUAL_REPORT_SOURCE_INVALID", "Evidence must be a regular file.")
        with os.fdopen(os.dup(fd), "rb") as stream:
            return stream.read()
    except OSError as exc:
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Evidence file is missing or contains a symlink.") from exc
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def _json_object(data: bytes) -> dict:
    try:
        payload = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Evidence is not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Evidence must be a JSON object.")
    return payload


def _source_records(run_root: Path) -> list[dict]:
    if not os.path.lexists(run_root / "artifacts_index.json"):
        return []
    records = _json_object(_source_bytes(run_root, "artifacts_index.json")).get("artifacts", [])
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Evidence registration is invalid.")
    return records


def _registered_snapshot(run_root: Path, records: list[dict], relative: str) -> tuple[dict, bytes, dict] | None:
    matches = [record for record in records if record.get("path") == relative]
    if not matches:
        return None
    record = matches[0]
    identity = record.get("artifact_id")
    if len(matches) != 1 or not isinstance(identity, str) or not identity or sum(
        item.get("artifact_id") == identity for item in records
    ) != 1:
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Evidence registration must have a unique identity and path.")
    data = _source_bytes(run_root, relative)
    if hashlib.sha256(data).hexdigest() != record.get("sha256"):
        raise _error("MANUAL_REPORT_SOURCE_CHANGED", "Registered evidence no longer matches its recorded hash.", 409)
    payload = _json_object(data)
    if "run_id" in payload and payload["run_id"] != run_root.name:
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Evidence belongs to a different run.")
    return record, data, payload


def _registered_models(run_root: Path, records: list[dict]) -> list[dict]:
    models = []
    for record in sorted(records, key=lambda item: str(item.get("path", ""))):
        relative = record.get("path")
        if not isinstance(relative, str) or not relative.startswith("model_results/"):
            continue
        if record.get("artifact_type") != "model_result":
            continue
        snapshot = _registered_snapshot(run_root, records, relative)
        _, _, payload = snapshot
        identity = record["artifact_id"]
        if relative != f"model_results/{identity}.json" or payload.get("model_id") != identity:
            raise _error("MANUAL_REPORT_SOURCE_INVALID", "Model identity does not match its registered artifact.")
        if isinstance(payload.get("coefficients"), dict):
            models.append(payload)
    # Versioned LMM packets retain their existing descriptor-pinned identity,
    # execution binding, payload-contract and hash validation.
    if os.path.lexists(run_root / "artifacts_index.json"):
        models.extend(read_lmm_public_results(run_root))
    return models


def _registered_metrics(run_root: Path, records: list[dict]) -> dict:
    snapshot = _registered_snapshot(run_root, records, "diagnostic_summary.json")
    if snapshot is None:
        return {}
    record, _, summary = snapshot
    if record.get("artifact_id") != "diagnostic_summary" or record.get("artifact_type") != "metadata" or summary.get("run_id") != run_root.name:
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Diagnostic summary identity is invalid.")
    stats = {}
    nobs = (summary.get("model_identity") or {}).get("n_observations")
    if isinstance(nobs, (int, float)) and nobs:
        stats["n_observations"] = nobs
    metrics = (summary.get("model_quality") or {}).get("metrics")
    if isinstance(metrics, dict):
        stats.update({key: value for key, value in metrics.items() if isinstance(value, (int, float))})
    return stats


def _registered_family_evidence(run_root: Path, records: list[dict], models: list[dict]) -> dict | None:
    if not models:
        return None
    from ..contracts.model.result_envelope_registry import declaration_for

    declaration = declaration_for(models[0].get("kernel_family") or models[0].get("model_type"))
    if declaration is None:
        return None
    relatives = set(declaration.sidecars.values())
    if declaration.evidence_document:
        relatives.add(declaration.evidence_document)
    if not relatives:
        return bounded_model_family_evidence(run_root, models)
    # Project the exact verified bytes through the existing family bounds. The
    # legacy projector may reread documents, so give it only pinned snapshots;
    # never allow that second read to admit an unregistered file or race.
    with TemporaryDirectory(prefix="workbench-report-evidence-") as directory:
        pinned = Path(directory) / run_root.name
        pinned.mkdir()
        selected = []
        for relative in sorted(relatives):
            snapshot = _registered_snapshot(run_root, records, relative)
            if snapshot is None:
                continue
            record, data, _ = snapshot
            target = pinned / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            selected.append(record)
        write_json(pinned / "artifacts_index.json", {"artifacts": selected})
        return bounded_model_family_evidence(pinned, models)


def _figures(run_root: Path) -> list[dict]:
    figures = []
    seen = set()
    for record in _read_artifacts_index(run_root).get("artifacts", []):
        if record.get("artifact_type") != "figure":
            continue
        identity = record.get("artifact_id")
        if not isinstance(identity, str) or not SAFE_FIGURE_ID.fullmatch(identity) or identity in seen:
            raise _error("MANUAL_REPORT_SOURCE_INVALID", "Figure identities must be safe and unique.")
        seen.add(identity)
        path = _inside(run_root, str(record.get("path", "")))
        if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}:
            continue
        digest = sha256_file(path)
        if record.get("sha256") != digest:
            raise _error("MANUAL_REPORT_SOURCE_CHANGED", "A registered figure no longer matches its recorded hash.", 409)
        figures.append({"artifact_id": identity, "chart_type": identity, "sha256": digest})
    return sorted(figures, key=lambda item: item["artifact_id"])


def build_manual_report_draft(run_root: Path) -> dict:
    """The deterministic draft; past the fact limit, long series are left to their artifacts and named in limits."""
    try:
        return _build_manual_report_draft(run_root)
    except WorkbenchAPIError as exc:
        if exc.code != "MANUAL_REPORT_EVIDENCE_LIMIT":
            raise
    return _build_manual_report_draft(run_root, long_series=MAX_SERIES_ITEMS)


def _method_notices(run_root, models, columns, inputs):
    """Project reviews outside the report facts, author's text and original evidence fingerprint."""
    if not models:
        return []
    review_saved_fits(run_root, models, inputs)
    fields = ("method_version", "method_notice", "fit_policy_version", "always_treated_excluded")
    notices = []
    for result, column in zip(models, columns, strict=True):
        notice = {key: column[key] for key in fields if key in column}
        if result.get("fit_review"):
            notice["fit_review"] = result["fit_review"]
        if notice and isinstance(column["model_type"], str):
            notices.append(dict(notice, model_id=column["id"], model_type=column["model_type"], model_label=column["label"]))
    return notices


def _build_manual_report_draft(run_root: Path, *, long_series: int | None = None) -> dict:
    records = _source_records(run_root)
    models = _registered_models(run_root, records)
    inputs = read_saved_run_inputs(run_root) if models else {}
    models = [presented_result(model, inputs) for model in models]
    metrics = _registered_metrics(run_root, records)
    facts: list[dict] = []
    limits = [
        "Evidence uses persisted public graph, coefficient, declared family and registered test projections; it is not a new statistical analysis.",
        "Family evidence follows the existing bounded primary-model projection; this is not an all-family completeness claim.",
        "Raw dataset rows and arbitrary artifact payloads are excluded. Missing inference fields are not inferred.",
    ]

    omitted_series: list[str] = []

    def emit(value: Any, field: str, *, node: str, ref: str, artifacts: list[str] | None = None, _path: tuple | None = None, source_run_id: str | None = None):
        identity_path = (field,) if _path is None else _path
        if long_series is not None and isinstance(value, (list, tuple)) and len(value) > long_series:
            series = re.sub(r"/\d+(?=/|$)", "/*", field)
            if series not in omitted_series:
                omitted_series.append(series)
            return
        if isinstance(value, dict):
            for key in sorted(value):
                emit(value[key], f"{field}/{key}", node=node, ref=ref, artifacts=artifacts, _path=(*identity_path, key), source_run_id=source_run_id)
            return
        if isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                emit(item, f"{field}/{index}", node=node, ref=ref, artifacts=artifacts, _path=(*identity_path, index), source_run_id=source_run_id)
            return
        if not (value is None or isinstance(value, (str, int, float, bool))):
            return
        if isinstance(value, float) and not math.isfinite(value):
            raise _error("MANUAL_REPORT_SOURCE_INVALID", "Evidence contains a non-finite value.")
        if len(facts) >= MAX_FACTS:
            raise _error("MANUAL_REPORT_EVIDENCE_LIMIT", f"Evidence exceeds the {MAX_FACTS}-fact report limit.")
        source = {"run_id": source_run_id or run_root.name, "node_key": node, "result_ref": ref, "artifact_ids": artifacts or []}
        identity = "f_" + _digest([source, identity_path])[7:]
        facts.append({"id": identity, "field": field, "label": field.replace("/", " · "), "value": value, "source": source})

    graph = graph_to_json(GraphStore(run_root.parent).read(run_root.name))
    index_path = run_root / "node_index.json"
    index = read_json(index_path) if index_path.is_file() else {}
    if not graph["nodes"]:
        limits.append("No persisted lineage graph is available for this run.")
    def public_params(value):
        # Parameter forms contain scalar controls and column-name lists. Do
        # not promote embedded tables/row objects into report facts.
        if isinstance(value, dict):
            projected = {key: item for key, item in value.items()
                         if item is None or isinstance(item, (str, int, float, bool))
                         or (isinstance(item, (list, tuple)) and all(
                             v is None or isinstance(v, (str, int, float, bool)) for v in item))}
            if len(projected) != len(value):
                note = "Nested graph parameter objects are omitted; only scalar controls and scalar lists are report facts."
                if note not in limits:
                    limits.append(note)
            return projected
        return value if value is None or isinstance(value, (str, int, float, bool)) else None

    if metrics:
        limits.append("Diagnostic-summary metrics are recorded at run level. Model fit statistics come from each fitted model artifact.")
        emit(metrics, "metric", node="run", ref="diagnostic_summary.json")
    for node_id, node in sorted(graph["nodes"].items()):
        key = forest_node_key(node_id, index)
        for decision in node.get("decision_points", []):
            emit(public_params(decision.get("selected")), f"decision/{decision['decision_id']}/selected", node=key, ref="graph.json")
            params = (decision.get("reason") or {}).get("chosen_params", {})
            emit(public_params(params), f"decision/{decision['decision_id']}/params", node=key, ref="graph.json")
    for edge_id, edge in sorted(graph["edges"].items()):
        emit(public_params(edge.get("params", {})), f"param/{edge_id}",
             node=forest_node_key(edge["target_id"], index), ref="graph.json")

    table = build_regression_table([(str(model.get("model_id") or i), model) for i, model in enumerate(models)])
    for i, model in enumerate(models):
        identity = str(model.get("model_id") or i)
        # Statistical definitions are part of the snapshot too, so changing
        # the SE estimator or sample basis invalidates an outstanding draft.
        qualifiers = {key: model[key] for key in (
            "inference", "inference_kernel", "covariance_estimator", "se_type",
            "estimation_method", "inference_method", "confidence_level", "nobs_basis",
            "df_resid", "df_model", "warnings", "formula", "fixed_effects_formula",
        ) if key in model}
        emit(qualifiers, "inference", node=f"model:{identity}", ref=f"model_results:{identity}")
    for result, model in zip(models, table["models"], strict=True):
        if roles := parameter_roles(result):
            model["parameter_roles"] = roles
            if scale := coefficient_scale_label(result.get("coefficient_scale"), result.get("exposure_col")):
                model["coefficient_scale_label"] = scale
            if "aggregate" in roles.values() and isinstance(result.get("aggregate_label"), str):
                model["aggregate_label"] = result["aggregate_label"]
        emit(model, "model", node=f"model:{model['id']}", ref=f"model_results:{model['id']}")
    for row in table["rows"]:
        for model_id, cell in row["models"].items():
            if cell is not None:
                fields = {k: v for k, v in cell.items() if k in COEFFICIENT_FIELDS}
                fields.update(tail_fields(cell))
                emit(fields,
                     f"coefficient/{row['term']}", node=f"model:{model_id}", ref=f"model_results:{model_id}")
    family = _registered_family_evidence(run_root, records, models)
    if family:
        emit(family, "family", node="run", ref="family_evidence")
    else:
        limits.append("No declared family-specific evidence projection is available for this run.")

    # Reuse the admitted workflow projection, which resolves result ownership
    # and registered artifact hashes instead of accepting arbitrary JSON files.
    post, total = post_estimation_page(run_root.parent.parent, run_root.name)
    if total > len(post):
        limits.append(f"Post-estimation projection includes the latest {len(post)} of {total} results.")
    for entry in post:
        calculation = result_calculation(entry["result"])
        if calculation["state"] != "computed":
            gave = "gave a result for part of its inputs" if calculation["state"] == "partial" else "gave no result"
            limits.append(f"{operation_title(entry['operation_id']) or entry['operation_id']} {gave}: {calculation['reason']}")
        emit(entry["result"], "post_estimation", node=f"workflow:{entry['workflow_step_id']}",
             ref=f"workflow:{entry['workflow_id']}", artifacts=[entry["artifact_id"]], source_run_id=entry["run_id"])

    # Normal-run statistical evidence has its own registered, versioned public
    # payload contract (distinct from workflow post-estimation artifacts).
    for record in _read_artifacts_index(run_root).get("artifacts", []):
        if record.get("path") != "statistical_tests/evidence.json":
            continue
        path = _inside(run_root, record["path"])
        if sha256_file(path) != record.get("sha256"):
            raise _error("MANUAL_REPORT_SOURCE_CHANGED", "Statistical evidence hash changed.", 409)
        raw_packet = read_json(path)
        if raw_packet.get("payload_schema") != "workbench.statistics.evidence-packet":
            raise _error("MANUAL_REPORT_SOURCE_INVALID", "Registered statistical evidence has the wrong payload contract.")
        packet = default_v1_prediction_registry().validate(raw_packet)
        emit(packet, "statistical_evidence", node="run", ref="statistical_tests/evidence.json",
             artifacts=[record["artifact_id"]])

    emit_input_recipe(run_root, records, models, emit, _source_records, _registered_snapshot)
    if omitted_series:
        named = ", ".join(omitted_series[:8]) + (f" and {len(omitted_series) - 8} more" if len(omitted_series) > 8 else "")
        limits.append(f"The full evidence exceeds the {MAX_FACTS}-fact report limit, so series longer than {long_series} "
                      f"items are left to their registered artifacts and not listed as facts: {named}.")
    snapshot = {"run_id": run_root.name, "facts": facts, "figures": _figures(run_root), "limitations": limits}
    fingerprint = _digest({"project": str(run_root.parent.parent.resolve()), **snapshot})
    facts.extend(probability_change_display_facts(facts, capacity=MAX_FACTS - len(facts)))
    # Reads like a results section; every number is a value marker bound to
    # its fact, so the prose can be rewritten without touching a number.
    text = research_draft(facts, limits, snapshot["figures"])
    return {"schema_version": "workbench-manual-report-draft/v1", **snapshot,
            "method_notices": _method_notices(run_root, models, table["models"], inputs),
            "source_fingerprint": fingerprint, "draft_origin": "deterministic", "title": "Analysis report", "text": text}


def _reports_dir(run_root: Path) -> Path:
    path = run_root / "reports"
    if path.is_symlink():
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Report storage must not be a symlink.")
    return path


def _read_report(run_root: Path, report_id: str, *, export_entries: list[dict] | None = None) -> dict:
    if not REPORT_ID.fullmatch(report_id):
        raise _error("MANUAL_REPORT_NOT_FOUND", "Report revision was not found in this run.", 404)
    path = _reports_dir(run_root) / f"manual_report_{report_id}.json"
    if not path.is_file() or path.is_symlink():
        raise _error("MANUAL_REPORT_NOT_FOUND", "Report revision was not found in this run.", 404)
    relative = f"reports/{path.name}"
    data = _source_bytes(run_root, relative)
    payload = _json_object(data)
    if (payload.get("schema_version") != "workbench-manual-report/v1" or payload["record"]["run_id"] != run_root.name
            or payload["record"]["id"] != report_id):
        raise _error("MANUAL_REPORT_SOURCE_INVALID", "Stored report identity is invalid.")
    if export_entries is not None and payload["record"]["author"] == "agent":
        matches = [entry for entry in export_entries if entry.get("artifact_id") == f"manual_report_{report_id}"]
        if (len(matches) != 1 or matches[0].get("path") != relative or matches[0].get("artifact_type") != "manual_report"
                or matches[0].get("sha256") != hashlib.sha256(data).hexdigest()):
            raise _error("MANUAL_REPORT_SOURCE_CHANGED", "Agent report bytes do not match the registered revision.", 409)
    return payload


def list_manual_reports(run_root: Path) -> list[dict]:
    records = []
    for path in _reports_dir(run_root).glob("manual_report_mrpt_*.json"):
        payload = _read_report(run_root, path.stem.removeprefix("manual_report_"))
        record = payload["record"]
        if record["author"] == "agent" and "model_sample_size_scope" not in payload:
            record = {**record, "limitations": [*record["limitations"],
                      "Sample-size claims in this older Agent revision are checked at export."]}
        records.append(record)
    return sorted(records, key=lambda item: (item["created_at"], item["id"]), reverse=True)


def _request_identity(record: dict) -> dict:
    return {"id": record["id"], "source_fingerprint": record["source_fingerprint"],
            "title": record["title"], "text": record["text"],
            "fact_ids": [f["id"] for f in record["facts"]],
            "figure_ids": [f["artifact_id"] for f in record["figures"]],
            "parent_report_id": record["parent_report_id"]}


def _validate_agent_sample_sizes(run_root: Path, payload: dict, facts: dict) -> None:
    record = payload["record"]
    scope = payload.get("model_sample_size_scope")
    inputs = record["title"], record["text"], facts, run_root.name
    if scope is not None:
        issue = agent_sample_size_error(*inputs, scope["bases"], require_model_id=scope["require_model_id"])
    else:
        bases = model_sample_size_bases(facts.values(), run_root.name, default_basis="unknown")
        issue = agent_sample_size_error(*inputs, bases, require_model_id=True)
    if issue and scope is None:
        # Older versions can recover their complete scope only when the original
        # verified snapshot is still available. The stored report stays immutable.
        try:
            snapshot = build_manual_report_draft(run_root)
        except (OSError, ValueError, WorkbenchAPIError, WorkflowExecutionError):
            snapshot = None
        if snapshot is not None and snapshot["source_fingerprint"] == record["source_fingerprint"]:
            bases = model_sample_size_bases(snapshot["facts"], run_root.name)
            issue = agent_sample_size_error(*inputs, bases, require_model_id=len(bases) > 1)
    if issue:
        raise _error("REPORT_SAMPLE_SIZE_UNBOUND", issue)


def save_manual_report(run_root: Path, request: ManualReportRequest, *, author: Literal["user", "agent"] = "user") -> dict:
    directory = _reports_dir(run_root)
    directory.mkdir(exist_ok=True)
    # All manual writers, including distinct server workers, serialize the
    # existence check, revision-parent check and atomic durable publication.
    with FileLock(str(directory / ".manual-reports.lock"), timeout=10):
        path = directory / f"manual_report_{request.id}.json"
        if path.exists():
            existing = _read_report(run_root, request.id)
            if _request_identity(existing["record"]) != request.model_dump():
                raise _error("MANUAL_REPORT_CONFLICT", "Report id already exists with different content.", 409)
            if author == "agent":
                _validate_agent_sample_sizes(run_root, existing, {fact["id"]: fact for fact in existing["record"]["facts"]})
            _register_report(run_root, path, request.id)
            return {"schema_version": existing["schema_version"], "record": existing["record"]}
        snapshot = build_manual_report_draft(run_root)
        if snapshot["source_fingerprint"] != request.source_fingerprint:
            raise _error("MANUAL_REPORT_SOURCE_CHANGED", "Evidence changed after this draft was read.", 409)
        selected = {}
        for field, ids, identity in (("facts", request.fact_ids, "id"), ("figures", request.figure_ids, "artifact_id")):
            available = {item[identity]: item for item in snapshot[field]}
            if len(ids) != len(set(ids)) or any(item not in available for item in ids):
                raise _error("MANUAL_REPORT_SELECTION_INVALID", f"Selected {field} must be unique identities in this run's snapshot.")
            selected[field] = [available[item] for item in ids]
        parent = None
        if request.parent_report_id:
            parent = _read_report(run_root, request.parent_report_id)["record"]
            if any(item["parent_report_id"] == parent["id"] for item in list_manual_reports(run_root)):
                raise _error("MANUAL_REPORT_CONFLICT", "The parent revision already has a successor.", 409)
            if any(parent[field] != value for field, value in {**selected, "source_fingerprint": request.source_fingerprint}.items()):
                raise _error("MANUAL_REPORT_CONFLICT", "A prose revision must preserve its parent's evidence snapshot.", 409)
        contract = validate_report_packet({"fact_table": selected["facts"], "figures": selected["figures"]})
        # Figure markers are generated during export; user prose may cite only
        # selected fact IDs and may not inject arbitrary image identities.
        validate_report_response(request.text, contract, require_figure_markers=False)
        by_id = {fact["id"]: fact for fact in selected["facts"]}
        _shown, unknown = resolved_ids(request.text, by_id)
        if unknown:
            raise _error("MANUAL_REPORT_SELECTION_INVALID",
                         "The text shows values of facts that are not in the selected evidence, or a marker that "
                         f"names more than one fact: {', '.join(sorted(set(unknown))[:5])}.")
        record = {"id": request.id, "run_id": run_root.name, "author": author, "draft_origin": "deterministic",
                  "created_at": datetime.now(timezone.utc).isoformat(), "document_id": parent["document_id"] if parent else request.id,
                  "revision_number": parent["revision_number"] + 1 if parent else 1, "parent_report_id": request.parent_report_id,
                  "title": request.title, "text": request.text, "source_fingerprint": request.source_fingerprint,
                  **selected, "limitations": snapshot["limitations"]}
        payload = {"schema_version": "workbench-manual-report/v1", "record": record}
        stored = payload
        if author == "agent":
            # Pin ownership and count basis from all verified facts, including
            # whether other fitted models exist. Persist only selected owners.
            bases = model_sample_size_bases(snapshot["facts"], run_root.name)
            selected_owners = model_sample_size_bases(selected["facts"], run_root.name)
            scope = {"bases": {owner: bases[owner] for owner in selected_owners}, "require_model_id": len(bases) > 1}
            stored = {**payload, "model_sample_size_scope": scope}
            _validate_agent_sample_sizes(run_root, stored, by_id)
        # Detect source writes during projection/validation too. Source writers
        # do not share the report lock, so this is optimistic snapshot control.
        if build_manual_report_draft(run_root)["source_fingerprint"] != request.source_fingerprint:
            raise _error("MANUAL_REPORT_SOURCE_CHANGED", "Evidence changed while saving the report.", 409)
        write_json(path, stored)
        _register_report(run_root, path, request.id)
        return payload


def _register_report(run_root: Path, path: Path, report_id: str) -> None:
    artifact_id = f"manual_report_{report_id}"
    entries = [entry for entry in _read_artifacts_index(run_root).get("artifacts", [])
               if entry.get("artifact_id") == artifact_id]
    if not entries:
        register_artifact(run_root, artifact_id, path, "manual_report", "reporting", [])
    elif len(entries) != 1 or entries[0].get("sha256") != sha256_file(path):
        raise _error("MANUAL_REPORT_CONFLICT", "Stored report registration differs from the immutable revision.", 409)


def _evidence_description(fact: dict) -> str:
    field = fact["field"]
    parts = field.split("/")
    labels = {"estimate": "Estimate", "std_error": "Standard error", "ci_lower": "CI lower bound",
              "ci_upper": "CI upper bound", "p_value": "p-value", "nobs": "Sample size",
              "r_squared": "R²", "adjusted_r_squared": "Adjusted R²",
              "pseudo_r2": "Pseudo R²", "p_value_corrected": "Adjusted p-value", "model_type": "Estimator"}
    label = labels.get(parts[-1], parts[-1].replace("_", " ").capitalize())
    if parts[0] == "coefficient" and len(parts) >= 3:
        label = f"{'/'.join(parts[1:-1])} · {label}"
    ref = fact["source"]["result_ref"]
    if ref.startswith("model_results:"):
        source = "Fitted model " + ref.removeprefix("model_results:")
    else:
        source = {"graph.json": "Analysis graph", "diagnostic_summary.json": "Run diagnostics",
                  "family_evidence": "Model-family evidence",
                  "statistical_tests/evidence.json": "Registered statistical test"}.get(ref, "Registered workflow result")
    value = format_fact_value(fact)
    if parts[-1] in {"p_value", "p_value_corrected"} and type(fact["value"]) is float and 0 < fact["value"] < .001:
        value = f"{fact['value']:.4g}"
    desc = f"{label}: {value} ({source})"
    return re.sub(r"(?i)(?:sha256:|f_)?[a-f0-9]{64}", "registered identifier", " ".join(desc.split()))


@export_boundary("report.export", run_root=True)
def export_manual_report(run_root: Path, report_id: str, format: str, *, editor_citations: bool = False) -> tuple[bytes, str, str]:
    entries = _read_artifacts_index(run_root).get("artifacts", [])
    payload = _read_report(run_root, report_id, export_entries=entries)
    record = payload["record"]
    by_id = {fact["id"]: fact for fact in record["facts"]}
    if record["author"] == "agent":
        _validate_agent_sample_sizes(run_root, payload, by_id)
    # The text's own heading is the title when it starts with one.
    render = annotate_value_markers if format == "tex" or (editor_citations and format == "html") else render_values
    body = render(record["text"], by_id)
    markdown = body if body.lstrip().startswith("# ") else f"# {record['title']}\n\n{body}"
    # The appendix lists the facts the text shows, with their exact stored
    # values and sources; the rest of the selected evidence is counted.
    shown_ids, _unknown = resolved_ids(record["text"], by_id)
    citation_ids = re.findall(r"\[\[c:([^\]]+)\]\]", record["text"])
    cited = list(dict.fromkeys([*citation_ids, *shown_ids]))
    shown = [by_id[fact_id] for fact_id in cited if fact_id in by_id]
    evidence_index = {"schema_version": "workbench.report.evidence-index/v1",
                      "report_id": record["id"], "run_id": record["run_id"],
                      "source_fingerprint": record["source_fingerprint"],
                      "facts": {str(i): fact for i, fact in enumerate(shown, start=1)},
                      "source_keys": [f"{f['source']['result_ref']}; {f['id']}" for f in shown]}
    remaining = [f for f in record["figures"] if f"[[fig:{f['artifact_id']}]]" not in body]
    primary = remaining if len(remaining) <= 2 else [f for f in remaining if f["artifact_id"] == "coef_plot"]
    if primary:
        markdown += "\n\n## Figures\n\n" + "\n\n".join(f"[[fig:{f['artifact_id']}]]" for f in primary)
    appendix = "## Evidence behind the numbers\n\n"
    appendix += "\n".join(
        f"- [{number}] {_evidence_description(fact)}" for number, fact in evidence_index["facts"].items()
    ) or "- The text shows no computed values."
    if len(record["facts"]) > len(shown):
        appendix += f"\n\n{len(record['facts']) - len(shown)} further computed facts were selected as evidence and are kept with this revision."
    extra = [f for f in remaining if f not in primary]
    if extra:
        appendix += "\n\n## Supplementary figures\n\n" + "\n\n".join(f"[[fig:{f['artifact_id']}]]" for f in extra)
    appendix += "\n\n## Evidence limits\n\n" + "\n".join(f"- {item}" for item in record["limitations"])
    settings = analysis_disclosure.read_settings(run_root.parent.parent)
    if settings["include_in_exports"]:
        appendix += "\n\n" + analysis_disclosure.markdown(
            analysis_disclosure.disclosure(run_root.parent.parent, run_root.name), detail=settings["detail"])
    # Pin actual bytes before invoking the existing renderer. A concurrent
    # file replacement cannot change a figure between hash check and export.
    with TemporaryDirectory(prefix="workbench-manual-report-") as temp:
        export_root = Path(temp)
        pinned = []
        for figure in record["figures"]:
            matches = [item for item in entries if item.get("artifact_id") == figure["artifact_id"] and item.get("artifact_type") == "figure"]
            if len(matches) != 1:
                raise _error("MANUAL_REPORT_SOURCE_CHANGED", "Report figure is no longer uniquely registered.", 409)
            source = _inside(run_root, str(matches[0]["path"]))
            data = source.read_bytes()
            if hashlib.sha256(data).hexdigest() != figure["sha256"]:
                raise _error("MANUAL_REPORT_SOURCE_CHANGED", "Report figure bytes changed since this revision was saved.", 409)
            target = export_root / f"{figure['artifact_id']}{source.suffix}"
            target.write_bytes(data)
            pinned.append({"artifact_id": figure["artifact_id"], "artifact_type": "figure", "path": target.name})
        write_json(export_root / "artifacts_index.json", {"artifacts": pinned})
        figures = [dict(figure, source_run_id=record["run_id"]) for figure in record["figures"]]
        return export_report(export_root, markdown=markdown, figures=figures, format=format, appendix=appendix,
                             evidence_index=evidence_index)


class SourceEditionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    source: str = Field(min_length=1, max_length=2_000_000)
    format: Literal["markdown", "tex", "html"]
    fingerprint: str = Field(min_length=1, max_length=128)
    request_id: str = Field(min_length=1, max_length=128)
    parent_revision_id: str | None = Field(default=None, max_length=128)


class TexPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    source: str = Field(min_length=1, max_length=2_000_000)
    fingerprint: str = Field(min_length=1, max_length=128)


def _source_document_record(run_root: Path, kind: str, report_id: str) -> dict:
    if kind == "manual":
        entries = _read_artifacts_index(run_root).get("artifacts", [])
        return _read_report(run_root, report_id, export_entries=entries)["record"]
    if kind != "ai" or not re.fullmatch(r"rpt_[A-Za-z0-9_-]{3,100}", report_id):
        raise _error("REPORT_SOURCE_NOT_FOUND", "Unknown saved report.", 404)
    relative = f"reports/ai_report_{report_id}.json"
    if not (_reports_dir(run_root) / f"ai_report_{report_id}.json").is_file():
        raise _error("REPORT_SOURCE_NOT_FOUND", "This report has no saved revision in the selected run.", 404)
    payload = _json_object(_source_bytes(run_root, relative))
    record = payload["record"]
    if (payload.get("schema_version") != "workbench-ai-report/v1" or record.get("id") != report_id
            or record.get("scope", {}).get("run_id") != run_root.name):
        raise _error("REPORT_SOURCE_INVALID", "The saved report and selected run do not match.")
    return record


def _included_editor_facts(record: dict) -> tuple[list[dict], list[dict]]:
    excluded_facts = set(record.get("excluded_fact_ids", []))
    excluded_figures = set(record.get("excluded_figure_ids", []))
    def visible(fact: dict) -> bool:
        owners = set(fact.get("artifact_ids") or [])
        for key in ("field", "node_key"):
            value = fact.get(key, "")
            if isinstance(value, str) and value.startswith("figure:"):
                owners.add(value.split(":", 2)[1])
        return fact["id"] not in excluded_facts and not owners.intersection(excluded_figures)
    return ([fact for fact in record["facts"] if visible(fact)],
            [figure for figure in record.get("figures", []) if figure["artifact_id"] not in excluded_figures])


def _edition_assets(run_root: Path, kind: str, record: dict, format: str) -> bytes:
    if kind == "manual":
        return export_manual_report(run_root, record["id"], format, editor_citations=True)[0]
    facts, figures = _included_editor_facts(record)
    contract = validate_report_packet({
        "fact_table": facts, "figures": figures, "excluded_fact_ids": record.get("excluded_fact_ids", []),
        "report_standard": record.get("report_standard"), "required_capabilities": record.get("required_capabilities", []),
        "capability_manifest": record.get("capability_manifest", []),
    })
    if not validate_report_response_quality(record["text"], contract).is_exportable:
        raise _error("REPORT_EXPORT_NOT_ALLOWED", "Resolve the saved report's evidence issues before rendering a document.")
    evidence = {"report_id": record["id"], "run_id": run_root.name,
                "facts": {str(index): fact for index, fact in enumerate(facts, 1)}}
    markdown = record["text"]
    settings = analysis_disclosure.read_settings(run_root.parent.parent)
    if settings["include_in_exports"]:
        markdown += "\n\n" + analysis_disclosure.markdown(
            analysis_disclosure.disclosure(run_root.parent.parent, run_root.name), detail=settings["detail"])
    return export_report(run_root, markdown=markdown, figures=figures, format=format, evidence_index=evidence)[0]


def _edition_fingerprint(record: dict) -> str:
    return record.get("source_fingerprint") or record["fact_snapshot_hash"]


def _match_edition(run_root: Path, kind: str, report_id: str, fingerprint: str) -> dict:
    record = _source_document_record(run_root, kind, report_id)
    if _edition_fingerprint(record) != fingerprint:
        raise _error("REPORT_SOURCE_CONFLICT", "The saved evidence changed. Open this report again.", 409)
    return record


def _editor_evidence(run_root: Path, facts: list[dict]) -> list[dict]:
    models = {entry["artifact_id"]: entry for entry in _read_artifacts_index(run_root).get("artifacts", [])
              if entry.get("artifact_type") == "model_result"
              and entry.get("path") == f"model_results/{entry.get('artifact_id')}.json"}
    result = []
    for fact in facts:
        metadata = {key: val for key, val in fact.items() if key != "value"}
        origin = fact.get("source") or {}
        ref = origin.get("result_ref", "")
        if origin.get("run_id") == run_root.name and isinstance(ref, str) and ref.startswith("model_results:"):
            model = models.get(ref.removeprefix("model_results:"))
            if model:
                metadata["registered_model"] = {key: model[key] for key in ("artifact_id", "sha256", "path")}
        result.append({"id": fact["id"], "field": fact.get("field", ""), "label": fact.get("label") or fact["id"],
                       "value": fact.get("value"), "metadata": metadata})
    return result


def open_source_document(run_root: Path, kind: str, report_id: str, format: str) -> dict:
    record = _source_document_record(run_root, kind, report_id)
    revision = next((r for r in list_source_revisions(run_root, kind, report_id) if r["format"] == format), None)
    fingerprint = _edition_fingerprint(record)
    if revision and revision["source_fingerprint"] != fingerprint:
        raise _error("REPORT_SOURCE_CONFLICT", "This source edition refers to a different evidence snapshot.", 409)
    if revision:
        source = revision["source"]
    elif format == "tex":
        source = initial_report_source(_edition_assets(run_root, kind, record, "tex"))
    elif format == "html":
        source = _edition_assets(run_root, kind, record, "html").decode("utf-8")
    else:
        source = record["text"]
    facts, _ = _included_editor_facts(record)
    return {"source": source, "fingerprint": fingerprint, "revision": _edition_info(revision) if revision else None,
            "facts": _editor_evidence(run_root, facts)}


def _edition_info(revision: dict) -> dict:
    return {key: revision[key] for key in ("revision_id", "revision_number", "created_at")}


def save_source_document(run_root: Path, kind: str, report_id: str, request: SourceEditionRequest) -> dict:
    _match_edition(run_root, kind, report_id, request.fingerprint)
    return _edition_info(save_source_revision(run_root, kind, report_id, request.format, request.source,
                                              request.parent_revision_id, request.request_id, request.fingerprint))


def preview_source_pdf(run_root: Path, kind: str, report_id: str, request: TexPreviewRequest) -> bytes:
    record = _match_edition(run_root, kind, report_id, request.fingerprint)
    return compile_report_source(request.source, _edition_assets(run_root, kind, record, "tex"))

def export_source_tex(run_root: Path, kind: str, report_id: str, request: TexPreviewRequest) -> bytes:
    record = _match_edition(run_root, kind, report_id, request.fingerprint)
    return edited_tex_bundle(request.source, _edition_assets(run_root, kind, record, "tex"))


def review_source_citations(run_root: Path, kind: str, report_id: str, request: TexPreviewRequest) -> dict:
    record = _match_edition(run_root, kind, report_id, request.fingerprint)
    return {"changes": edited_tex_value_changes(request.source, _edition_assets(run_root, kind, record, "tex"))}
