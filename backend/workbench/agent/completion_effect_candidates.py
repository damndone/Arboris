"""Review approved group-time estimates independently of the primary and sensitivity decision."""
from pathlib import Path

from ..artifacts import registered_artifacts_at
from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
from ..contracts.model.result_envelope_registry import declaration_for
from .approved_report_sources import _verified_artifacts
from .completion import _number
from .plan_criteria import _approval_basis, _published, _record, _source
from .plans import PlanStore
from .question_plan_obligations import verify_steps


def _group_time_contract(family):
    declaration = declaration_for(family)
    contract = MODEL_FAMILY_CONTRACTS.get(family)
    if not declaration or not contract or not declaration.evidence_document:
        return None
    if (declaration.result_shape == "effect_estimate_bundle"
            and {"entity_col", "time_col", "cohort_col"} <= set(contract.required_spec_fields)
            and {"by_cohort", "by_period", "overall", "event_study"} <= {f.key for f in declaration.fields}):
        return declaration
    return None


def _diagnostic(products, source, ref, model, declaration, record, state, branch):
    run = products.runs / ref["run_id"]
    entries = registered_artifacts_at(run, declaration.evidence_document)
    if len(entries) != 1:
        return None
    diagnostic_ref = {"run_id": ref["run_id"], "artifact_id": entries[0]["artifact_id"]}
    if diagnostic_ref["artifact_id"] not in branch["artifact_ids"] or not _published(record, state, diagnostic_ref):
        return None
    artifact = products.load(diagnostic_ref)
    if not artifact or artifact.artifact_type != "model_diagnostic" or not _source(products, source, diagnostic_ref):
        return None
    value = artifact.payload or {}
    simple = (value.get("aggregations") or {}).get("simple") or {}
    att = model["coefficients"].get("ATT") or {}
    if (value.get("available") is not True or not _number(simple.get("overall")) or not _number(simple.get("overall_se"))
            or simple["overall_se"] < 0 or (simple["overall"], simple["overall_se"]) != (att.get("estimate"), att.get("std_error"))
            or (value.get("metadata") or {}).get("n_units") != model.get("nobs")):
        return None
    info = value.get("diagnostics") or {}
    features = {}
    overlap = info.get("overlap") or {}
    if (_number(overlap.get("ps_min")) and _number(overlap.get("ps_max"))
            and 0 <= overlap["ps_min"] <= overlap["ps_max"] <= 1):
        features["overlap"] = {k: overlap[k] for k in ("ps_min", "ps_max")}
    for name in ("omitted_cells", "dropped_cells", "collinear_cells", "support_zero_cells"):
        if isinstance(info.get(name), list) and all(isinstance(cell, dict) for cell in info[name]):
            features[name] = len(info[name])
    if type(info.get("balanced")) is bool:
        features["balanced"] = info["balanced"]
    if not features:
        return None
    sample = info.get("sample_spec") or {}
    return {**diagnostic_ref, "sha256": artifact.sha256, "observed": features,
            "sample_spec": {key: sample[key] for key in ("estimator", "control_group", "est_method", "base_period",
                                                        "anticipation", "has_never", "ref_cohort")
                            if key in sample and isinstance(sample[key], (str, int, float, bool))
                            and len(str(sample[key])) <= 64}}


def _own_effect_candidates(project_root, session_id, plan, products):
    contract = plan.completion or {}
    definitions = {d["operation"]["step_id"]: d for d in contract.get("requirements", [])}
    declared = {k: c for k, d in definitions.items() if d["operation"]["operation_id"] == "model.genesis"
                and (c := _group_time_contract(d["operation"]["spec"].get("model_family")))}
    if "did" not in contract.get("playbooks", []) or not declared:
        return []
    root = Path(project_root)
    approval, _ = _approval_basis(root, plan)
    if (not approval or approval.get("session_id") != session_id
            or approval.get("actor") != "user" or approval.get("authorized_by") != "user"):
        return []
    records = {}
    _, proofs, _ = verify_steps(root, plan, products, records, receipts_only=True, all_proofs_for=set(declared))
    operations = {k: d["operation"] for k, d in definitions.items()}
    result = []
    for step_id, declaration in declared.items():
        try:
            proof, = [p for p in proofs if p["workflow_step_id"] == step_id]
            record, _, state, _ = _record(root, proof, records)
            refs = _verified_artifacts(products, operations, definitions[step_id], record, state,
                                       proof["artifacts"], contract["source"])
            for ref in refs:
                model = products.model(ref, products.load(ref))
                branch, = [b for b in state["model_branches"] if (b["run_id"], b["model_id"]) ==
                           (ref["run_id"], ref["artifact_id"])]
                kernel = products.load({**ref, "artifact_id": "inference_kernel_" + ref["artifact_id"]}).payload
                att = model["coefficients"].get("ATT") or {}
                if (model["model_type"] != declaration.family or kernel.get("param_names") != ["ATT"]
                        or kernel.get("model_type") != declaration.family or kernel.get("nobs") != model.get("nobs")
                        or not _number(att.get("estimate")) or kernel.get("params") != [att["estimate"]]
                        or not _number(att.get("std_error")) or att["std_error"] < 0
                        or kernel.get("vcov") != [[att["std_error"] * att["std_error"]]]):
                    continue
                option = {"method": declaration.family, "step_id": step_id, "model": ref,
                          "operation_record_id": record.record_id, "aggregation": "simple",
                          "specification": {k: branch["branch_spec"][k] for k in
                                            ("outcome", "entity_col", "time_col", "cohort_col")}}
                try:
                    diagnostic = _diagnostic(products, contract["source"], ref, model, declaration, record, state, branch)
                except (AttributeError, KeyError, OSError, TypeError, ValueError):
                    diagnostic = None
                if diagnostic:
                    option["diagnostic"] = diagnostic
                result.append(option)
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            continue
    return result


def _requested_diagnostics(contract):
    return {(ref["run_id"], ref["artifact_id"]) for d in (contract or {}).get("requirements", [])
            if d["operation"]["operation_id"] == "report.compose"
            for ref in d["operation"]["spec"].get("result_refs", []) if ref.get("role") == "diagnostic"}


def selected_parent_fits(root, session_id, parent, contract, products):
    requested = _requested_diagnostics(contract)
    if not requested or parent.status != "completed" or parent.completion["source"] != contract["source"]:
        return []
    return [item for item in _own_effect_candidates(root, session_id, parent, products)
            if (d := item.get("diagnostic")) and (d["run_id"], d["artifact_id"]) in requested]


def effect_fit_candidates(project_root, session_id, plan, products):
    root = Path(project_root)
    store = PlanStore(root / "workbench")
    current = store.current(session_id)
    if not current or (current.plan_id, current.version) != (plan.plan_id, plan.version):
        return []
    options = _own_effect_candidates(root, session_id, plan, products)
    if not _requested_diagnostics(plan.completion):
        return options
    approval, _ = _approval_basis(root, plan)
    if (not approval or approval.get("session_id") != session_id
            or approval.get("actor") != "user" or approval.get("authorized_by") != "user"):
        return options
    frozen = approval["plan_snapshot"]
    adopted = {(r["run_id"], r["artifact_id"]) for r in (frozen.get("completion_evidence") or {}).get("results", [])}
    if not adopted:
        return options
    origin = (frozen.get("task_requirements") or {}).get("follow_up_to") or {}
    if origin.get("session_id") != session_id or origin.get("plan_id") == current.plan_id:
        return options
    parent = next((p for p in reversed(store.history(session_id))
                   if (p.plan_id, p.version) == (origin.get("plan_id"), origin.get("version"))
                   and p.status == "completed"), None)
    if parent and parent.version < current.version:
        for item in selected_parent_fits(root, session_id, parent, frozen["completion"], products):
            if (item["model"]["run_id"], item["model"]["artifact_id"]) in adopted and item not in options:
                options.append(item)
    return options
