"""Match focused-question deliverables to the human-approved work and its actual products."""

from ..analysis_ledger import read
from .completion_targets import computed_result
from .plan_criteria import _source, _statistical_capability, _statistical_output, _validated_record
from .plans import Plan, PlanProposalRef, _remaining_operations


def _gap(step, operations, reason):
    return {"step_id": step.step_id, "title": step.title, "operation_ids": list(operations),
            "expected_outputs": list(step.expected_outputs), "reason": reason}


def _registered_results(record, state, products, source):
    for name in state.get("artifact_ids", []):
        run_id, _, artifact_id = name.rpartition(":")
        ref = {"run_id": run_id or record.target.get("run_id"), "artifact_id": artifact_id}
        if computed_result(products, ref, products.load(ref)) and _source(products, source, ref):
            yield ref


def verify_steps(project_root, plan, products, records, *, answer_steps=None, receipts_only=False, all_proofs_for=()):
    ledger = read(project_root)
    fixed = [row for row in ledger if row.get("event_type") == "criteria_fixed"
             and row.get("actor") == row.get("authorized_by") == "user" and row.get("plan_id") == plan.plan_id
             and row.get("plan_version") == plan.approved_version]
    if len(fixed) != 1 or plan.status == "needs_approval":
        return [{"step_id": "approval", "title": "Approved plan", "operation_ids": [],
                 "expected_outputs": [], "reason": "approved_plan_snapshot_unavailable"}], [], []
    approval, = fixed
    approved = Plan.from_dict(approval["plan_snapshot"])
    required = {s.step_id: s for s in approved.steps if s.status != "skipped" and (s.operation_ids or s.expected_outputs)}
    if not required:
        return [], [], []
    source = plan.completion["source"]
    remaining = {key: _remaining_operations(step, ()) for key, step in required.items()}
    seen_operations = {key: set() for key in required}
    mismatched = set()
    inferred = []
    verified_outputs = []
    definitions = {item["operation"]["step_id"]: item for item in approved.completion.get("requirements", [])}
    scientific_steps = {key: item["operation"] for key, item in definitions.items()}
    adopted = (approved.completion_evidence or {}).get("results", [])
    exact_proposals = {s.proposal_ref for s in required.values() if s.proposal_ref}
    for row in ledger:
        if not any(remaining.values()) and not all_proofs_for:
            break
        if (row.get("session_id") != approval["session_id"] or row.get("source") != "operation.multi_step"
                or row.get("status") != "completed" or not row.get("record_id")
                or row["record_id"] in records):
            continue
        if not adopted and not exact_proposals and row.get("question_id") != plan.plan_id:
            continue
        try:
            records[row["record_id"]] = _validated_record(project_root, row["record_id"])
            record, workflow, _ = records[row["record_id"]]
        except (OSError, ValueError, TypeError, KeyError) as exc:
            records[row["record_id"]] = exc
            continue
        if record.agent_session_id != approval["session_id"]:
            continue
        proposal = PlanProposalRef(record.proposal_id, record.proposal_revision, record.proposal_fingerprint)
        criteria_event = (record.execution.get("research_specification") or {}).get("criteria_event_id")
        for item in record.changes["steps"]:
            op, producer = item["operation_id"], item["step_id"]
            state = workflow["steps"].get(producer, {})
            if state.get("status") != "completed" or state.get("error"):
                continue
            candidates = [step for step in required.values() if (remaining[step.step_id][op] or
                          (step.step_id in all_proofs_for and op in step.operation_ids)) and
                          (step.proposal_ref == proposal if step.proposal_ref else step.step_id == producer)]
            if len(candidates) != 1:
                continue
            step, = candidates
            results = list(_registered_results(record, state, products, source))
            if not (criteria_event == approval["event_id"] or step.proposal_ref == proposal
                    or any(ref in adopted for ref in results)):
                continue
            seen_operations[step.step_id].add(op)
            definition = definitions.get(producer)
            if definition and (definition["operation"]["operation_id"] != op
                               or definition["operation"]["spec"] != item["spec"]):
                mismatched.add(step.step_id)
                continue
            if (op == "report.compose" and definition and criteria_event == approval["event_id"]
                    and (not all_proofs_for or producer in all_proofs_for)
                    and (item["spec"].get("result_refs") or item["spec"].get("required_steps"))):
                from .completion_saved_report import required_report_output, selected_report_output
                try:
                    if refs := item["spec"].get("result_refs"):
                        html = selected_report_output(products, record, state, source, refs)
                    else:
                        html, _ = required_report_output(project_root, approval["session_id"], products, record, item, state, source)
                    results = [{k: html[k] for k in ("run_id", "artifact_id")}]
                    verified_outputs.append({"step_id": producer, "operation_id": op, "artifacts": [html],
                                             "operation_record_id": record.record_id})
                except (AttributeError, KeyError, OSError, TypeError, ValueError):
                    continue
            if results and _statistical_capability(op) and step.proposal_ref and not definition:
                try:
                    verified = _statistical_output(products, item, record, state, results, source,
                                                   {**scientific_steps, producer: item})
                    verified_outputs.append({"step_id": step.step_id, "operation_id": op, "artifacts": verified,
                                             "operation_record_id": record.record_id})
                except (KeyError, TypeError, ValueError):
                    continue
            if results:
                if answer_steps is not None:
                    answer_steps.append((item, state, results))
                if definition:
                    inferred.append({"requirement_id": definition["id"], "operation_record_id": record.record_id,
                                     "workflow_step_id": producer, "artifacts": results})
                needed = remaining[step.step_id]
                if needed[op]:
                    needed[op] -= 1
                    if not needed[op]:
                        del needed[op]
    defined_slots = {(slot["step_id"], slot["output_index"]) for item in plan.completion.get("requirements", [])
                     for slot in item["covers"] if "step_id" in slot}
    missing = []
    for key, step in required.items():
        outstanding = list(remaining[key].elements())
        unbound_outputs = (not step.proposal_ref or len(step.expected_outputs) > 1) and any(
            (key, index) not in defined_slots for index in range(len(step.expected_outputs)))
        if outstanding or (not receipts_only and (not step.operation_ids or unbound_outputs)):
            reason = ("approved_operation_receipt_missing" if any(
                op not in seen_operations[key] for op in outstanding) else "approved_output_unverified")
            if outstanding and key in mismatched:
                reason = "executed_scientific_spec_changed"
            elif unbound_outputs and not outstanding:
                reason = "approved_output_definition_missing"
            missing.append(_gap(step, outstanding or step.operation_ids, reason))
    return missing, inferred, verified_outputs
