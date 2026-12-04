"""Resolve neutral, receipt-backed inputs for the exact report the person approved."""

from pathlib import Path
from stat import S_ISREG

from ..artifacts import read_json
from ..lineage.pipeline_drafts import compute_executable_draft_hash
from ..statistical_exploration_spec import ExplorationSpec, exploration_fingerprint
from .completion import _Products, source_receipt
from .plan_criteria import _approval_basis, _model_output, _record, _upstream
from .plan_preflight import registered_workflow_source
from .plans import Plan, PlanStore
from .question_plan_obligations import verify_steps


def _run_metadata(run, filename):
    path = run / filename
    info = path.lstat()
    if run.resolve() != run or not S_ISREG(info.st_mode) or info.st_size > 4_000_000:
        raise ValueError("executed_model_metadata_unavailable")
    return read_json(path)


def _executed_outcome(products, record, branch, source, operation, model):
    run = products.runs / branch["run_id"]
    executed = _run_metadata(run, "executed_pipeline_draft.json")
    draft = executed["draft"]
    expected_hash = compute_executable_draft_hash(draft)
    context = draft["exploration_context"]
    manifest = _run_metadata(run, "run_manifest.json")
    inputs = _run_metadata(run, "run_inputs.json")
    models = [n["params"] for n in draft["graph"]["nodes"] if n["node_type"] == "model"]
    if (len(models) != 1 or expected_hash != executed["executed_draft_hash"]
            or executed["execution_request"]["validated_draft_hash"] != expected_hash
            or executed["source_draft_id"] != draft["draft_id"]
            or context["workflow_id"] != record.execution["workflow_id"]
            or context["workflow_plan_fingerprint"] != record.execution["workflow_plan_fingerprint"]
            or context["workflow_step_id"] != operation["step_id"] or context["branch_id"] != branch["branch_id"]
            or context["source_run_id"] != source["run_id"] or context["source_artifact_id"] != source["artifact_id"]
            or context["source_sha256"] != source["sha256"] or context["source_node_id"] != source["node_ref"]):
        raise ValueError("executed_model_draft_unverified")
    params, = models
    outcome = params["y"]
    if (not isinstance(outcome, str) or not outcome or manifest["run_id"] != branch["run_id"]
            or not all(item["y"] == outcome and item["model_type"] == params["model_type"]
                       for item in (inputs["form"], inputs["executable_payload"]))
            or manifest["y"] != outcome or context["outcome_column"] != outcome
            or manifest["requested_model_type"] != params["model_type"] or model["model_type"] != params["model_type"]):
        raise ValueError("executed_model_outcome_unverified")
    return outcome


def _verified_artifacts(products, definitions, definition, record, state, refs, source):
    op = definition["operation"]
    if op["operation_id"] == "model.genesis":
        pins = _model_output(products, definition, record, state, refs, source, definitions,
                             executed_outcome=_executed_outcome)
        result = [{**ref, "artifact_type": "model_result"} for ref in pins if
                  products.load(ref).artifact_type == "model_result"]
        if len(result) != len(op["spec"]["branches"]):
            raise ValueError("required_model_artifacts_unverified")
        return result
    if op["operation_id"] == "statistical.explore" and len(refs) == 1:
        _upstream(record, op["step_id"], definitions)
        ref, = refs
        artifact = products.load(ref)
        spec = ExplorationSpec(**op["spec"])
        fingerprint = exploration_fingerprint(source["sha256"], spec)
        if (artifact and artifact.artifact_type == "statistical_exploration" and ref["run_id"] == source["run_id"]
                and artifact.payload["spec"] == spec.to_dict() and artifact.payload["source_sha256"] == source["sha256"]
                and artifact.payload["source_artifact_id"] == source["artifact_id"]
                and artifact.payload["fingerprint"] == state["result_fingerprint"] == fingerprint):
            return [{**ref, "sha256": artifact.sha256, "artifact_type": artifact.artifact_type}]
    raise ValueError("required_report_artifact_unverified")


def _external_report_steps(approved, definitions, report_id, required, local_steps):
    """Accept only exact predecessors; report presentation order is independent of execution order."""
    if not isinstance(local_steps, (tuple, list)) or len(local_steps) > len(required):
        raise ValueError("invalid_local_report_steps")
    planned = {s.step_id: s for s in approved.steps}
    local_ids = [op["step_id"] for op in local_steps]
    if len(set(local_ids)) != len(local_ids) or not set(local_ids) <= set(required):
        raise ValueError("undeclared_or_duplicate_local_report_step")
    for index, operation in enumerate(local_steps):
        name = operation["step_id"]
        original = definitions[name]["operation"]
        if (any(original[key] != operation[key] for key in ("step_id", "operation_id", "spec"))
                or original["operation_id"] not in planned.get(name, planned[report_id]).operation_ids):
            raise ValueError("changed_local_report_step")
        pending = list(planned[name].depends_on) if name in planned else []
        seen = set()
        while pending:
            ancestor = pending.pop()
            if ancestor == report_id or ancestor in local_ids[index:]:
                raise ValueError("local_report_dependency_out_of_order")
            if ancestor not in seen:
                seen.add(ancestor)
                pending.extend(planned[ancestor].depends_on)
    return [name for name in required if name not in local_ids]


def resolve_approved_report_sources(project_root, *, session_id, target, report_step, local_steps=(), _products=None):
    """Return all externally required receipts in approved order, or an empty list when any binding fails."""
    root = Path(project_root)
    try:
        plan = PlanStore(root / "workbench").current(session_id)
        if not plan or plan.status not in {"approved", "completed"} or report_step["operation_id"] != "report.compose":
            return []
        approval, _ = _approval_basis(root, plan)
        if (not approval or approval.get("session_id") != session_id
                or approval.get("actor") != "user" or approval.get("authorized_by") != "user"):
            return []
        approved = Plan.from_dict(approval["plan_snapshot"])
        definitions = {d["operation"]["step_id"]: d for d in approved.completion["requirements"]}
        report_id = report_step["step_id"]
        original = definitions[report_id]["operation"]
        if (any(original[k] != report_step[k] for k in ("step_id", "operation_id", "spec"))
                or not any(s.step_id == report_id and s.status not in {"skipped", "failed"}
                           and "report.compose" in s.operation_ids for s in plan.steps)):
            return []
        source = approved.completion["source"]
        products, records = _products or _Products(root), {}
        if (any(target[k] != source[k] for k in ("run_id", "artifact_id"))
                or any(target[k] != source["sha256"] for k in ("sha256", "source_artifact_fingerprint") if k in target)
                or source_receipt(root, target, products=products) != source
                or ("node_ref" in target and registered_workflow_source(root, target).view() != {**source, "node_ref": target["node_ref"]})):
            return []
        required = original["spec"].get("required_steps", [])
        if not required or report_id in required or len(set(required)) != len(required):
            return []
        required = _external_report_steps(approved, definitions, report_id, required, local_steps)
        if not required:
            return []
        _, proofs, _ = verify_steps(root, plan, products, records, receipts_only=True, all_proofs_for=set(required))
        operations = {key: d["operation"] for key, d in definitions.items()}
        resolved = []
        for step_id in required:
            matches = [p for p in proofs if p["workflow_step_id"] == step_id]
            if len(matches) != 1:
                return []
            proof, = matches
            record, _, state, _ = _record(root, proof, records)
            artifacts = _verified_artifacts(products, operations, definitions[step_id], record, state, proof["artifacts"], source)
            resolved.append({"step_id": step_id, "operation_id": operations[step_id]["operation_id"],
                             "operation_record_id": record.record_id, "artifacts": artifacts})
        return resolved
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return []
