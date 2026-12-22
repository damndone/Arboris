"""Bind a pre-fit rationale to an exact operation and reconcile only the delivered primary."""
from __future__ import annotations

from ..canonical import sha256_canonical
from ..contracts.common.errors import OperationValidationError
from ..design_advisor import assess_method_choice, departs_from_advice
from ..repository.operation_records import OperationRecordStore, completed_steps
from .proposals import ProposalStore
from .session import JsonlSessionRepository

ENTRY = "method_choice_declaration"
PREFIX = "method_choice:"


def bind_declarations(orchestrator, session, arguments, *, select_plan=None):
    """Only server-issued references enter a proposal fingerprint; no operation is approved here."""
    from .plan_preflight import registered_workflow_source
    from .prefetch_design import delivered_design_advice

    reasons = arguments.get("method_choice_reasons", [])
    refs = arguments.get("evidence_refs", [])
    if any(ref.startswith(PREFIX) for ref in refs):
        raise OperationValidationError("Method choice references are issued by Workbench. Provide method_choice_reasons.")
    steps = arguments["changes"].get("steps", [])
    if arguments["operation_id"] != "model.rerun" and not any(s.get("operation_id") == "model.genesis" for s in steps):
        if reasons:
            return _without_reasons(arguments, "this request fits no model")
        return arguments
    target = arguments["target"]
    plan = select_plan() if select_plan is not None else orchestrator._current_plan(session)
    source = plan.completion["source"] if plan and plan.completion else None
    if source and not _targets_source(orchestrator, arguments, source):
        if reasons:
            return _without_reasons(
                arguments, f"this fit targets {target.get('artifact_id') or target.get('node_ref')} in run "
                f"{target['run_id']}, and the plan's design advice is for {source['artifact_id']} in run "
                f"{source['run_id']}; a reason binds only to a fit on that source")
        return arguments
    if not source:
        node = target["node_ref"] if arguments["operation_id"] == "operation.multi_step" else "stage:cleaned"
        try:
            source = registered_workflow_source(orchestrator.repository.root.parent,
                                                {"run_id": target["run_id"], "node_ref": node}).view()
        except (OSError, KeyError, ValueError) as exc:
            if reasons:
                raise OperationValidationError("The proposed model source is unverified.") from exc
            return arguments
    receipt = delivered_design_advice(orchestrator.repository, session, source=source)
    if not receipt or not receipt["advice"]["candidates"]:
        if reasons:
            return _without_reasons(arguments, "no delivered design candidates were verified for this source")
        return arguments
    if arguments["operation_id"] == "model.rerun" and len(reasons) == 1:
        item = reasons[0]
        if item.get("branch_id") == target.get("node_ref") and target.get("node_ref"):
            reasons = [{"reason": item["reason"]}]
    seen = set()
    kept = [] if arguments["operation_id"] == "operation.multi_step" else reasons
    for item in reasons:
        key = (item.get("step_id"), item.get("branch_id"))
        reason = item["reason"]
        if (key in seen or not reason.strip() or len(reason) > 1000
                or any(not c.isprintable() and c not in "\r\n\t" for c in reason)):
            raise OperationValidationError("Supply one explicit reason for each selected model.")
        seen.add(key)
        if arguments["operation_id"] == "operation.multi_step":
            branches = [b for s in steps if s.get("step_id") == key[0] and s.get("operation_id") == "model.genesis"
                        for b in (s.get("spec") or {}).get("branches", []) if b.get("branch_id") == key[1]]
            if len(branches) != 1:
                raise OperationValidationError(_unmatched_reason(key, steps, receipt["advice"]))
            if branches[0].get("outcome") != receipt["advice"]["outcome"]:
                continue
            kept.append(item)
        elif arguments["operation_id"] != "model.rerun" or key != (None, None):
            raise OperationValidationError("Independent model.rerun targets one model. Send one method_choice_reasons item with only reason; omit step_id and branch_id.")
    reasons = kept
    unexplained = _unexplained_departures(arguments, steps, receipt["advice"], reasons)
    if unexplained:
        raise OperationValidationError(unexplained)
    declaration = {"request_id": receipt["request_id"], "advice_sha256": receipt["advice_sha256"],
                   "operation_id": arguments["operation_id"], "target": target,
                   "changes_sha256": sha256_canonical(arguments["changes"]), "reasons": reasons}
    entry = orchestrator.repository.append_once(session, ENTRY, declaration, key=sha256_canonical(declaration),
                                                 stage="before_proposal")
    return {**arguments, "evidence_refs": [*refs, PREFIX + entry.entry_id]}


def _without_reasons(arguments, why):
    """A reason no advice asks for is left out with a note; refusing it cost a request each (dev18, c47f51679)."""
    from .tools import tool_note

    tool_note(f"method_choice_reasons were not needed and were left out: {why}.")
    return {key: value for key, value in arguments.items() if key != "method_choice_reasons"}


def _targets_source(orchestrator, arguments, source):
    """The fit reads the plan source, or a dataset derived from it, so the source's design advice applies."""
    from .completion import _Products
    from .plan_preflight import registered_workflow_source

    target = arguments["target"]
    if arguments["operation_id"] != "operation.multi_step":
        return target["run_id"] == source["run_id"]
    artifact_id = target.get("artifact_id")
    if not artifact_id:
        try:
            artifact_id = registered_workflow_source(orchestrator.repository.root.parent,
                                                     {"run_id": target["run_id"], "node_ref": target.get("node_ref")}).artifact_id
        except (OSError, KeyError, ValueError):
            return False
    ref = {"run_id": target["run_id"], "artifact_id": artifact_id}
    if ref == {"run_id": source["run_id"], "artifact_id": source["artifact_id"]} and "sha256" not in source:
        return True
    return bool(_Products(orchestrator.repository.root.parent).ancestors(ref, matching_source=source))


def _unmatched_reason(key, steps, advice):
    """Say which fits may carry a reason and when none is needed."""
    fits = [(step.get("step_id"), branch.get("branch_id"), (step.get("spec") or {}).get("model_family"))
            for step in steps if step.get("operation_id") == "model.genesis"
            for branch in (step.get("spec") or {}).get("branches", [])
            if branch.get("branch_id") and branch.get("outcome") == advice["outcome"]]
    named = "no step_id or branch_id" if key == (None, None) else f"step_id {key[0]}, branch_id {key[1]}"
    choices = "; ".join(f"step_id {step}, branch_id {branch} ({family})" for step, branch, family in fits)
    advised = ", ".join(item["family"] for item in advice["candidates"])
    return (f"A method_choice_reasons item names {named}, which is not a model.genesis branch for the advised "
            f"outcome {advice['outcome']}. Fits of that outcome here: {choices or 'none'}. A reason is needed only "
            f"for a fit whose family is outside the advice ({advised}); when every fit uses an advised family, "
            "remove method_choice_reasons.")


def _unexplained_departures(arguments, steps, advice, reasons):
    """Name each fit of the advised outcome whose family departs from the advice and has no pre-fit reason."""
    given = {(item.get("step_id"), item.get("branch_id")) for item in reasons}
    if arguments["operation_id"] == "model.rerun":
        family = arguments["changes"].get("model_type")
        selected = [((None, None), family)] if isinstance(family, str) else []
    else:
        selected = [((step.get("step_id"), branch.get("branch_id")), (step.get("spec") or {}).get("model_family"))
                    for step in steps if step.get("operation_id") == "model.genesis"
                    for branch in (step.get("spec") or {}).get("branches", [])
                    if branch.get("branch_id") and branch.get("outcome") == advice["outcome"]]
    if arguments["operation_id"] != "model.rerun":
        from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
        selected = [(key, family) for key, family in selected if family in MODEL_FAMILY_CONTRACTS]
    missing = [(key, family) for key, family in selected
               if key not in given and isinstance(family, str) and departs_from_advice(advice, family)]
    if not missing:
        return None
    advised = ", ".join(item["family"] for item in advice["candidates"])
    families = ", ".join(sorted({family for _, family in missing}))
    where = ("one item with only reason" if arguments["operation_id"] == "model.rerun" else
             "one item per fit: " + "; ".join(f"step_id {step}, branch_id {branch}" for (step, branch), _ in missing))
    return (f"{families} for outcome {advice['outcome']} departs from the delivered design advice ({advised}). "
            f"A reason given after the fit cannot justify the choice. Add method_choice_reasons with {where}, "
            "each stating the pre-fit reason, or fit an advised family. No operation was proposed.")


def _registered_run_model(project, ref):
    from .context_tools import NodeOperationContextProvider
    from .initial_plan_facts import initial_plan_facts

    facts = initial_plan_facts(NodeOperationContextProvider(project), owner_run_id=ref["run_id"],
                               active_head_run_id=ref["run_id"])
    model = (facts or {}).get("model", {})
    return model if model.get("model_id") == ref["artifact_id"] else {}


def _producing_branch(project, record, ref):
    if record.operation_id == "model.rerun":
        from .operation_outcome import produced_run
        if produced_run(record.to_dict()) != ref["run_id"]:
            return None
        if _registered_run_model(project, ref):
            return (None, None)
    elif record.operation_id == "operation.multi_step":
        steps = completed_steps(record) or {}
        matches = [(step_id, b["branch_id"]) for step_id, step in steps.items() if step.get("status") == "completed"
                   for b in step.get("model_branches") or [] if b.get("run_id") == ref["run_id"]
                   and b.get("model_id") == ref["artifact_id"] and ref["artifact_id"] in b.get("artifact_ids", [])]
        if len(matches) == 1:
            return matches[0]
    return None


def _rerun_source(project, session, products, source, ref, artifact):
    """A model.rerun republishes a cleaned dataset in the child, with an immutable rerun witness."""
    from ..lineage.run_inputs import read_run_inputs
    from .operation_outcome import produced_run

    if source["artifact_id"] not in artifact.inputs:
        return None
    local_data = products.load({"run_id": ref["run_id"], "artifact_id": source["artifact_id"]})
    if not local_data or local_data.sha256 != source["sha256"]:
        return None
    run = products.runs / ref["run_id"]
    path = run / "run_inputs.json"
    if not path.is_file() or path.resolve() != path or path.stat().st_size > 2_000_000:
        return None
    try:
        inputs = read_run_inputs(run)
        witness = inputs["workbench_context"]
        record = OperationRecordStore(project / "workbench", create=False).get(witness["operation_record_id"])
    except (KeyError, ValueError, OSError, TypeError):
        return None
    if (inputs.get("rerun_of") == source["run_id"] == record.target.get("run_id") == witness.get("source_run_id")
            and inputs.get("from_node") == record.target.get("node_ref") == witness.get("op_node_id")
            and record.operation_id == witness.get("operation_id") == "model.rerun" and not record.error
            and record.status == "completed" and record.verification.get("passed") is True
            and session == record.agent_session_id == witness.get("source_session_id")
            and record.proposal_id == witness.get("proposal_id") and record.execution.get("execution_key")
            and record.execution["execution_key"] == witness.get("execution_key")
            and produced_run(record.to_dict()) == ref["run_id"] and _registered_run_model(project, ref)):
        return record.record_id
    return None


def _prior_declaration(repository, session, ref, rerun_id):
    declarations = {PREFIX + e.entry_id: e.payload for e in repository.get_branch(session, payload_entry_types=frozenset({ENTRY}))
                    if e.session_id == session and e.entry_type == ENTRY}
    if not declarations:
        return None, {}
    from ..analysis_ledger import read

    record_ids = dict.fromkeys(row["record_id"] for row in read(repository.root.parent)
                               if row.get("session_id") == session and row.get("status") == "completed"
                               and row.get("source") in {"operation.multi_step", "model.rerun"} and row.get("record_id"))
    if rerun_id:
        record_ids[rerun_id] = None
    records = OperationRecordStore(repository.root, create=False)
    proposals = ProposalStore(repository.root, create=False)
    verified = []
    for record_id in record_ids:
        try:
            record = records.get(record_id)
        except (KeyError, FileNotFoundError):
            continue
        if (record.agent_session_id != session or record.status != "completed" or record.workflow_step_id
                or record.error or record.verification.get("passed") is not True):
            continue
        branch = _producing_branch(repository.root.parent, record, ref)
        if branch is None:
            continue
        for p in proposals.revisions(record.proposal_id):
            if (p.session_id != session or p.revision != record.proposal_revision or not p.has_valid_fingerprint()
                    or p.fingerprint != record.proposal_fingerprint or p.changes != record.changes
                    or p.target != record.target or p.preconditions != record.preconditions
                    or p.operation_id != record.operation_id or p.operation_version != record.operation_version
                    or p.chain_id != record.chain_id):
                continue
            for token in p.evidence_refs:
                d = declarations.get(token)
                if (not d or d["target"] != p.target or d["operation_id"] != p.operation_id
                        or d["changes_sha256"] != sha256_canonical(p.changes)):
                    continue
                reason = next((item["reason"] for item in d["reasons"]
                               if (item.get("step_id"), item.get("branch_id")) == branch), None)
                verified.append((reason, {"proposal_id": p.proposal_id, "revision": p.revision,
                                 "fingerprint": p.fingerprint, "operation_record_id": record.record_id,
                                 "declaration_request_id": d["request_id"], "declaration_advice_sha256": d["advice_sha256"],
                                 "step_id": branch[0], "branch_id": branch[1]}))
    return verified[0] if len(verified) == 1 else (None, {})


def primary_choices(project, session, contract, primaries, products, receipt):
    advice = receipt["advice"]
    source = products.load(contract["source"])
    if source is None or not advice["candidates"]:
        return []
    choices = []
    for ref in primaries:
        artifact = products.load(ref)
        model = products.model(ref, artifact)
        if not model:
            continue
        rerun_id = None
        if ref["run_id"] == contract["source"]["run_id"]:
            if contract["source"]["artifact_id"] not in artifact.inputs:
                continue
        else:
            lineage = products.lineage_cache.get(ref["run_id"])
            if (not lineage or lineage["source"] != contract["source"]
                    or not any(ancestor is source for ancestor in products.ancestors(ref))):
                rerun_id = _rerun_source(project, session, products, contract["source"], ref, artifact)
                if not rerun_id:
                    continue
        outcome = model.get("y_column")
        if not outcome and model.get("model_type") == "iv_2sls":
            actual = (model.get("point_definition") or {}).get("outcome")
            if isinstance(actual, list) and len(actual) == 1:
                outcome = actual[0]
        if not outcome:
            outcome = _registered_run_model(project, ref).get("outcome")
        if not outcome or outcome != advice["outcome"]:
            continue
        family = model["model_type"]
        if family == "glm" and model.get("glm_family"):
            family = "glm:" + model["glm_family"]
        primary = {**ref, "sha256": artifact.sha256}
        repository = JsonlSessionRepository(project / "workbench", create=False)
        reason, proof = _prior_declaration(repository, session, ref, rerun_id)
        if proof and proof["declaration_advice_sha256"] != receipt["advice_sha256"]:
            continue
        try:
            choice = assess_method_choice(advice, family, reason=reason)
        except ValueError:
            choice = {"status": "reason_required", "reason": None, "family": family,
                      "source": advice["source"], "outcome": outcome, "advice_schema": advice["schema"],
                      "advice_sha256": receipt["advice_sha256"], "candidate_families": [c["family"] for c in advice["candidates"]]}
        choices.append({**choice, "request_id": receipt["request_id"], "primary": primary, **proof})
    return choices
