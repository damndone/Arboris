"""Bind source-verified Notebook options to ordinary Agent proposal cards."""
from __future__ import annotations

import hashlib
import json

from ..chains import ChainStore
from ...notebook.errors import NotebookOptionError, OptionLifecycleTransitionInvalid, OptionRevisionStale
from ...contracts.common.errors import OperationValidationError, WorkflowExecutionError
from ...repository.proposals import ProposalStaleError
from ...operation_approvals import OperationApprovalError
from ...notebook.proposal import OptionRevisionPins
from ...contracts.agent.notebook_option import NotebookOptionRevisionV12


def publish_option(service, orchestrator, *, session_id, notebook_id, revision):
    notebook = service.get_notebook(notebook_id)
    view = service.store.read_option(notebook_id, revision.option_id)
    OptionRevisionPins.from_revision(revision).require_current(
        view.current_revision, message="The Notebook option changed before Agent proposal publication."
    )
    proposal = view.current_stored_revision.proposal
    source = notebook.projection_source
    uploaded = (source is not None and source.kind == "dataset" and source.workflow_source is not None
                and source.workflow_source.source_kind == "dataset_upload")
    if uploaded or (isinstance(revision, NotebookOptionRevisionV12) and revision.capability_resolution_binding_ref is not None):
        identity = hashlib.sha256(f"{session_id}:{notebook_id}".encode()).hexdigest()[:24]
        chain_id = f"notebook_source_{identity}"
        store = ChainStore(orchestrator.repository.root)
        existing = {item["chain_id"] for item in store.list_records()}
        if chain_id not in existing:
            store.create_root(chain_id=chain_id, run_family_id=notebook.run_family_id,
                active_head_run_id=str(proposal.preconditions.get("active_head_run_id") or proposal.target.get("run_id") or notebook_id), agent_session_id=session_id)
    else:
        chain_id = orchestrator._operation_chain(session_id, proposal.target)
    proposal_id = None
    if isinstance(revision, NotebookOptionRevisionV12) and revision.capability_resolution_binding_ref is not None:
        from ...notebook.operations import capability_proposal_id
        proposal_id = capability_proposal_id(notebook_id, revision.option_id, revision)
    conditions = {**proposal.preconditions,
                  "active_head_run_id": orchestrator.chain_store.resolve_active_head(chain_id)}
    common = orchestrator.admit_operation_request(
        proposal.request_for_revision(revision, preconditions=conditions),
        chain_id=chain_id, session_id=session_id, proposal_id=proposal_id).proposal
    orchestrator.repository.append(session_id, "custom_message", {
        "message_type":"notebook_operation_binding", "audience":"audit",
        "proposal_id":common.proposal_id, "notebook_id":notebook_id, "option_id":revision.option_id,
        "option_revision":revision.option_revision, "typed_proposal_id":revision.typed_proposal_id,
        "typed_proposal_revision":revision.typed_proposal_revision,
    })
    return common


def find_binding(repository, proposal):
    for entry in reversed(repository.get_branch(proposal.session_id, payload_entry_types=frozenset({"custom_message"}))):
        payload = entry.payload
        if (entry.entry_type == "custom_message" and payload.get("message_type") == "notebook_operation_binding"
                and payload.get("proposal_id") == proposal.proposal_id):
            return payload
    return None


def current_binding_context(service, binding, proposal):
    """Recheck the actual option and source at the HTTP confirmation boundary."""
    notebook_id, option_id = binding["notebook_id"], binding["option_id"]
    view = service.store.read_option(notebook_id, option_id)
    revision, typed = view.current_revision, view.current_stored_revision.proposal
    if (revision.option_revision != binding["option_revision"]
            or typed.proposal_id != binding["typed_proposal_id"]
            or typed.proposal_revision != binding["typed_proposal_revision"]
            or not typed.matches_operation(proposal, project_root=service.project_root)):
        raise OptionRevisionStale("The Notebook option changed after the Agent proposal was published.")
    context = service.compile_context(notebook_id)
    service.validate_confirmation_context(view, context)
    return context


def refused_stale_card(service, repository, proposal, binding, error):
    """Tell the person what changed and the Agent how to recover when a stale card is refused at confirmation."""
    from ..context_compiler import FRESHNESS_DEPENDENCY_LABELS

    changed = None
    if (error.details or {}).get("reason") == "freshness_dependency_changed":
        changed = service.stale_dependencies(binding["notebook_id"], binding["option_id"],
                                             context=service.compile_context(binding["notebook_id"]))
    named = ", ".join(FRESHNESS_DEPENDENCY_LABELS["en"].get(field, field) for field in changed or ())
    message = (f"This plan is out of date ({named} changed). Recheck it before running." if named
               else str(error) if changed is None else "This plan is out of date. Recheck it before running.")
    repository.append(proposal.session_id, "custom_message", {
        "message_type": "operation_proposal_refused", "audience": "model", "proposal_id": proposal.proposal_id,
        "content": json.dumps({"event": "confirmation_refused", "proposal_id": proposal.proposal_id,
                               "code": error.code, "message": message, "changed_dependencies": list(changed or ()),
                               "next_call": {"tool_id": "revalidate_notebook_option",
                                             "arguments": {"proposal_id": proposal.proposal_id}}}),
    })
    return message


def execute_binding(service, operations, binding, record):
    """Keep pre-dispatch failures on the same approved record as successful runs."""
    failure = {"type": "NotebookWorkflowPreparation", "phase": "prepare", "code": "WORKFLOW_EXECUTION_FAILED"}
    try:
        result = _execute_option(service, binding, record)
    except OptionLifecycleTransitionInvalid as exc:
        raise ProposalStaleError("The notebook option is no longer executable.") from exc
    except OptionRevisionStale as error:
        if error.details.get("reason") == "workflow_source_changed":
            return operations.reject_preparation(record, error={**failure, "cause": error.code})
        stale = ProposalStaleError("Recheck the changed notebook before execution.")
        operations.reject_preparation(record, error=stale)
        raise stale from error
    except (PermissionError, OperationApprovalError, ProposalStaleError) as error:
        operations.reject_preparation(record, error=error)
        raise
    except (NotebookOptionError, OperationValidationError, WorkflowExecutionError, OSError) as exc:
        failure["cause"] = getattr(exc, "code", type(exc).__name__)
    else:
        if not isinstance(result, dict) or result["outcome"]["execution_status"] != "failed":
            return operations.operation_store.get(record.record_id)
    return operations.reject_preparation(record, error=failure)


def _execute_option(service, binding, record):
    view = service.store.read_option(binding["notebook_id"], binding["option_id"])
    if isinstance(view.current_revision, NotebookOptionRevisionV12) and view.current_revision.capability_resolution_binding_ref is not None:
        return service.confirm_and_execute(binding["notebook_id"], binding["option_id"],
            context=service.compile_context(binding["notebook_id"]), operation_record=record,
            pins=OptionRevisionPins(binding["option_revision"], binding["typed_proposal_id"],
                                    binding["typed_proposal_revision"]))
    return service.confirm_and_execute_workflow(binding["notebook_id"], binding["option_id"],
        option_revision=binding["option_revision"], proposal_id=binding["typed_proposal_id"],
        proposal_revision=binding["typed_proposal_revision"],
        context=service.compile_context(binding["notebook_id"]), operation_record=record)



def _pending_cards(orchestrator, session_id, *, option=None):
    """Pending Notebook option cards of this conversation, newest first, optionally for one option revision."""
    cards = []
    for entry in reversed(orchestrator.repository.get_branch(session_id, payload_entry_types=frozenset({"custom_message"}))):
        payload = entry.payload
        if entry.entry_type != "custom_message" or payload.get("message_type") != "notebook_operation_binding":
            continue
        if option is not None and (payload["notebook_id"], payload["option_id"], payload["option_revision"]) != option:
            continue
        if payload["proposal_id"] not in cards and orchestrator.proposal_store.latest_status(payload["proposal_id"]) == "pending":
            cards.append(payload["proposal_id"])
    return cards


def _replan(service, notebook_id, revision):
    goal = str(service.get_notebook(notebook_id).user_focus.get("goal") or revision.rationale)[:4000]
    return {"tool_id":"plan_analysis", "arguments":{"notebook_id":notebook_id, "question":goal}}


def revalidate_published_option(service, orchestrator, *, session_id, proposal_id, model_id):
    """Revalidate the option behind an Agent card as stored, then publish its new revision as a card.

    A card whose option is still fresh is returned as it is; a card the person declined is never revalidated.
    """
    from dataclasses import replace

    from ...refusals import refuse
    from ..tools import ToolVisibleError
    from ..trace import TraceWriter, record_compiled_context
    from ...notebook.errors import NotebookOptionError

    try:
        proposal = orchestrator.proposal_store.latest_revision(proposal_id)
    except (KeyError, ValueError):
        proposal = None
    binding = None if proposal is None or proposal.session_id != session_id else find_binding(orchestrator.repository, proposal)
    if binding is None:
        cards = _pending_cards(orchestrator, session_id)
        notebooks = [item.notebook_id for item in service.list_notebooks()]
        raise refuse(ToolVisibleError, f"No Notebook option card {proposal_id} in this conversation. "
                     + ("Choose a pending card." if cards else "Plan one with plan_analysis for a Notebook."),
                     field="proposal_id" if cards else "notebook_id" if notebooks else None,
                     choices=cards or notebooks or None,
                     next_call=None if cards or notebooks else {"tool_id":"list_project_datasets", "arguments":{}})
    notebook_id, option_id = binding["notebook_id"], binding["option_id"]
    view = service.store.read_option(notebook_id, option_id)
    current = view.current_revision
    if current.option_revision != binding["option_revision"]:
        newer = _pending_cards(orchestrator, session_id, option=(notebook_id, option_id, current.option_revision))
        raise refuse(ToolVisibleError, f"Card {proposal.proposal_id} shows revision {binding['option_revision']}; the "
                     f"option is at revision {current.option_revision}.", field="proposal_id" if newer else None,
                     choices=newer or None, next_call=None if newer else _replan(service, notebook_id, current))
    if orchestrator.proposal_store.latest_status(proposal.proposal_id) != "pending":
        raise refuse(ToolVisibleError, f"Card {proposal.proposal_id} is no longer pending; plan again rather than "
                     "revalidate a decided card.", next_call=_replan(service, notebook_id, current))
    notebook = service.get_notebook(notebook_id)
    trace = TraceWriter(service.project_root, scope={"project_id":service.project_root.name,
        "notebook_id":notebook_id, "run_family_id":notebook.run_family_id}, versions={
        "app_commit":"local-workbench", "model_id":model_id, "prompt_version":"notebook-plan/1",
        "vocabulary_version":"notebook/1", "context_profile":"notebook-plan/v1"},
        trace_id=service.store.ensure_trace_id(notebook_id))
    context = replace(service.compile_context(notebook_id), trace_id=trace.trace_id)
    changed = service.stale_dependencies(notebook_id, option_id, context=context)
    if changed == ():
        return {"requires_confirmation":True, "proposal":proposal.to_dict(), "proposal_ids":[proposal.proposal_id],
                "notebook_id":notebook_id, "changed_dependencies":[]}
    record_compiled_context(trace, context)
    try:
        revision = service.revalidate_stored_option(notebook_id, option_id, context=context,
            option_revision=current.option_revision, actor="agent", trace=trace)
    except NotebookOptionError as exc:
        raise refuse(ToolVisibleError, f"{exc.code}: {exc}", next_call=_replan(service, notebook_id, current)) from exc
    card = publish_option(service, orchestrator, session_id=session_id, notebook_id=notebook_id, revision=revision)
    orchestrator.decline_proposal(proposal.proposal_id, actor_type="agent",
                                  reason=f"Replaced by {card.proposal_id} after a recheck on current data.")
    return {"requires_confirmation":True, "proposal":card.to_dict(), "proposal_ids":[card.proposal_id],
            "notebook_id":notebook_id, "replaces_proposal_id":proposal.proposal_id,
            "changed_dependencies":None if changed is None else list(changed)}
