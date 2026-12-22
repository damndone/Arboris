"""Typed feedback for the bounded planning correction loop."""

from __future__ import annotations

import json
from typing import Any, Mapping
from ..context_compiler import NotebookPlanningContextV1
from ...notebook.evidence import DataEvidencePackV1, INSPECTIONS
from ...contracts.workflow.recipes import recipe_contract_for_model_type

from .types import NotebookPlanningContractError
from .provider_contract import active_tools
from .normalize import _execution_pins


def _append_contract_correction(
    messages: list[dict[str, Any]],
    *,
    call: Mapping[str, Any],
    error: NotebookPlanningContractError,
    context: NotebookPlanningContextV1,
    evidence: DataEvidencePackV1,
    correction_number: int,
    inspections,
) -> None:
    """Give the provider typed feedback without repairing its payload.

    The rejected call is never executed and never becomes evidence.  When
    it names a declared Notebook tool, echoing the assistant/tool pair
    keeps the next provider request valid on OpenAI-compatible APIs.  An
    undeclared tool name is not echoed because some providers reject a
    transcript containing a function that was not offered.
    """

    tool_id = call.get("tool_id")
    if tool_id in active_tools(inspections):
        messages.append({"role": "assistant", "tool_calls": [dict(call)]})
        messages.append({
            "role": "tool",
            "tool_call_id": str(call.get("tool_call_id") or f"contract-{correction_number}"),
            "content": json.dumps({
                "status": "rejected", "error_code": NotebookPlanningContractError.code,
                "message": str(error), "retryable": True, "do_not_use_as_evidence": True,
            }, ensure_ascii=False),
        })
    instruction = _correction_instruction(error=error, context=context, evidence=evidence,
                                          correction_number=correction_number, inspections=inspections)
    messages.append({"role": "user", "content": instruction})


_OPTION_FEEDBACK = {
    "duplicate inspection request": (
        "Do not request an inspection id already present with status completed "
        "or partial. A partial result is the terminal bounded result; preserve "
        "its omissions as a limitation and proceed using only completed refs "
        "from evidence_citation_policy for citations."
    ),
    "duplicate inspection id has conflicting arguments": (
        "This planning pass already completed that inspection id with a different "
        "target_ref or arguments. Do not relabel its evidence: use the evidence "
        "already returned, or continue with a different registered inspection id."
    ),
    "text-only planning completion is not accepted": (
        "Do not answer in prose. You must call exactly one declared Notebook "
        "tool: request_notebook_inspections when more evidence is required, "
        "submit_notebook_option_batch when the bounded evidence is enough, or "
        "decline_notebook_plan when the request cannot be safely or honestly "
        "become an executable plan."
    ),
    "option tool arguments must contain only options": (
        "Call submit_notebook_option_batch with exactly one top-level field "
        "named options whose value is the option array. Do not include "
        "reasoning, explanation, evidence, metadata, or any other sibling "
        "field; put option-specific rationale inside each option.rationale."
    ),
    "options must be a JSON array": (
        "Call submit_notebook_option_batch with an actual JSON array of option objects. "
        "Start the options value with [ and close it with ]. Send the array directly "
        "in the arguments without enclosing it in a string."
    ),
    "option submission fields are incomplete or unknown": (
        "Each item in options must contain exactly these fields: rank, rationale, "
        "proposal, evidence_refs, comparative_claims, capability_id, and option_id; "
        "assumptions and expected_artifacts are optional. Do not add reasoning, "
        "explanation, evidence, metadata, or other provider fields to an option."
    ),
    "user-visible option text contains internal protocol vocabulary": (
        "Resubmit the same typed proposal, evidence refs, and option identity, but "
        "rewrite rationale, assumptions, and comparative_claims in domain language "
        "for a non-developer. Do not mention operation or capability ids, typed "
        "adapters/workflows/proposals, server-owned pins, or JSON field names."
    ),
    "option batch contains duplicate executable proposals": (
        "Do not submit duplicate executable proposals under different option "
        "ids. Each option must have a distinct canonical typed proposal; if "
        "there is no genuinely distinct supported path, submit fewer options."
    ),
    "option ranks must be unique": "Use each rank only once, from 1 through the number of submitted options.",
    "option batch must contain at most 3 options": (
        "Resubmit at most three options in one submit_notebook_option_batch call. "
        "Keep only genuinely distinct supported paths; do not split one analysis "
        "across multiple calls or silently invent a fourth option."
    ),
}


def _inspection_feedback(message, context, evidence, inspections):
    if message == "provider tool-call arguments were not valid JSON":
        return (
            "The previous typed tool-call arguments were not valid JSON and were "
            "not executed. Submit exactly one Notebook tool call again with one "
            "complete JSON object matching the published schema; do not continue "
            "the truncated fragment or treat it as evidence."
        )
    if inspections and any(record.status == "failed" and record.failure_code == "TARGET_REF_INVALID"
                           for record in evidence.records):
        expected_target = (
            "run:active"
            if context.projection_source
            and context.projection_source.get("kind") == "run"
            else "dataset:active"
        )
        return (
            "The inspection target did not match the server-bound Notebook projection. "
            f"Request the same inspection ids again with target_ref exactly {expected_target!r}; "
            "do not switch between run:active and dataset:active. Do not submit options until "
            "the resulting evidence records have status completed."
        )
    if message.startswith(("unknown inspection id:", "inspection is not available:")):
        return (
            f"Call request_notebook_inspections with a published id: {', '.join(sorted(inspections))}."
            if inspections else "No inspection is available. Use completed evidence or decline the plan."
        )
    if message == "text-only planning completion is not accepted" and not inspections:
        return ("You must call exactly one provided tool. Use submit_notebook_option_batch "
                       "with completed evidence or decline_notebook_plan.")


def _evidence_feedback(message, evidence):
    if message == "option evidence ref is missing, changed, or incomplete":
        completed = evidence.completed_refs()
        partial = [
            {
                "evidence_id": record.evidence_id,
                "status": record.status,
                "omissions": [dict(item) for item in record.omissions],
            }
            for record in evidence.records
            if record.status == "partial"
        ]
        return (
            "Resubmit the option batch using only an exact evidence_id, "
            "result_hash, and source_refs tuple from completed_evidence_refs "
            f"{json.dumps(completed, sort_keys=True)}. Partial evidence "
            f"{json.dumps(partial, sort_keys=True)} must not be cited as completed; "
            "its omissions may be described only as a limitation. Do not request "
            "the same bounded inspection again merely to remove a declared cap."
        )


def _recipe_feedback(message):
    if "RECIPE_INPUT_PREFLIGHT_FAILED" in message:
        return (
            "The selected Recipe is not executable on the verified source. "
            "Do not resubmit that same Recipe as feasible and do not lower or "
            "guess its data requirement. Choose another server-published method "
            "whose input contract the completed evidence supports, or submit a "
            "domain-language option that explicitly says the current data are "
            "insufficient for a reliable analysis. Preserve the exact evidence "
            "refs and source-bound proposal shape."
        )
    if message.startswith("RECIPE_MODEL_OPTIONS_REQUIRED:"):
        recipe_id = message.partition(":")[2].partition(" requires")[0].strip()
        recipe_contract = recipe_contract_for_model_type(recipe_id)
        if recipe_contract is None:
            return (
                "Resubmit the Recipe proposal with the exact server-required "
                "model_params.model_options object. Do not replace it with y/x "
                "or an unregistered alias."
            )
        else:
            recipe_payload = recipe_contract.to_payload()
            required_inputs = recipe_payload["required_inputs"]
            return (
                "Resubmit model.genesis with model_params.model_type exactly "
                f"{recipe_id!r} and model_params.model_options containing these "
                f"exact required fields: {json.dumps(required_inputs)}. The field "
                "values must be exact completed-evidence column names; do not use "
                "regression y/x fields. Use only the remaining option fields and "
                "values published in this Recipe vocabulary: "
                f"{json.dumps(recipe_payload['parameter_vocabulary'], sort_keys=True)}."
            )


def _workflow_feedback(message, context):
    if message == "dataset-source proposal is not pinned to the source upload":
        source_id = (context.projection_source or {}).get("upload_sha256")
        return (
            "Resubmit the dataset proposal without changing the server-owned pin: "
            "operation_id must be model.genesis and target.dataset_source_id must "
            f"equal exactly {source_id!r}. Do not derive or shorten this value."
        )
    if message.startswith("operation.multi_step capability_id must name"):
        eligible = sorted(str(item) for item in context.available_capabilities)
        return (
            "Resubmit the same source-pinned operation.multi_step proposal, but set "
            "capability_id to one primary capability actually declared by its steps: "
            "a model_family from model.genesis or a P7 operation_id from a P7-only "
            "workflow. Do not use operation.multi_step itself. "
            f"Eligible published capabilities include {eligible}."
        )
    if message.startswith("operation.multi_step has no contractible"):
        return (
            "The current Notebook is upload-only and has no server-pinned workflow "
            "source for operation.multi_step. Do not submit operation.multi_step. "
            "Submit exactly one ordinary model.genesis option using a registered "
            "model whose typed input contract the completed evidence supports, "
            "or state that the data are insufficient; never invent a workflow "
            "source or a P7 result artifact."
        )
    if "model.genesis preconditions missing" in message:
        pins = _execution_pins(context)["genesis_preconditions"]
        return (
            "Resubmit model.genesis with the complete server-owned preconditions "
            f"copied exactly: {json.dumps(pins, sort_keys=True)}."
        )
    if "model.genesis changes contain unknown field(s)" in message:
        return (
            "Resubmit model.genesis with changes containing only these exact "
            "object fields: table_params, model_params, or model_options. Put "
            "model_type, y, x, covariance, and other model settings inside "
            "model_params or model_options; never put capability_id, params, "
            "capability, parameters, or raw model fields directly under changes."
        )
    if "workflow step contains unknown field(s)" in message:
        return (
            "Resubmit the workflow with each changes.steps entry using only "
            "step_id, operation_id, spec, and optionally depends_on or "
            "expected_artifacts at its outer level. Move every operation-specific "
            "field, including model, exploration, or adapter parameters, inside "
            "spec; then use only the exact field names published for that step's "
            "operation_id in typed_operation_contracts.operation.multi_step.step_vocabulary."
        )
    if message.startswith(
        "typed proposal failed registry validation: model.genesis iv_2sls: IV_INVALID_PARTITION:"
    ):
        return (
            "In the IV workflow step, use spec.iv_endog for endogenous regressors, "
            "spec.iv_instruments for instruments, and spec.branches[].predictors for "
            "exogenous controls only. Use an empty predictors array when there are no "
            "exogenous controls. Assign each column exactly one role, including the outcome. "
            "Resolve the conflicting roles using the research question and completed evidence."
        )
    if "depends_on must be step ids" in message:
        return (
            "Resubmit every workflow step: omit depends_on when it has no prerequisite, "
            "or as a JSON array of exact earlier step ids, for example \"depends_on\": "
            "[\"source_step\"]. Never use a string, object, branch_id, or artifact id."
        )


def _model_feedback(message, evidence):
    if message.startswith(("model.genesis model_params must", "model.genesis requires completed column evidence",
                           "model.genesis y is not present", "model.genesis x is not present")):
        columns = list(evidence.completed_columns())
        return (
            "Resubmit model.genesis with model_params containing model_type, an exact target y, "
            "and a non-empty x list for non-time-series models. Every name must be present in "
            f"completed evidence columns {columns or ['not available']}; do not infer a target "
            "from convention."
        )
    if "model.rerun changes contain unknown field(s)" in message:
        return (
            "Resubmit model.rerun with changes containing only model_options as "
            "an object; do not put capability, params, or raw model fields "
            "directly under changes."
        )
    if "model.custom" in message:
        return (
            "Resubmit model.custom with only operation, input_handle, parameters, and consumer_slots "
            "under changes. Keep capability_ref and binding_ref out of the Agent payload; the server "
            "resolves them from capability_id. Use only the exact input handle and consumer slots "
            "published by the server, and do not request execution outside the Proposal/Risk gateway."
        )
    if (
        "model_options target contract rejected" in message
        and "MODEL_OPTIONS_UNSUPPORTED" in message
    ):
        return (
            "This exact model type publishes no model_options contract. Resubmit "
            "the same proposal but omit model_options entirely. Do not borrow "
            "covariance or any other option from a related model family."
        )
    if "OLS_MODEL_OPTIONS_UNKNOWN_FIELD" in message:
        return (
            "For a standalone OLS model.genesis proposal, OLS model_options may contain "
            "only the server-published covariance field. Remove branches and every "
            "other nested key; put the exact y and x columns in model_params. If the "
            "user needs multiple OLS branches, submit operation.multi_step with its "
            "published step vocabulary instead of placing branches inside model_options."
        )
    if "model_options target contract rejected" in message:
        return (
            "Resubmit the same typed proposal only after correcting model_options against the "
            "server-published target contract. Preserve the exact nested field names and value types "
            "published in the selected capability or model_options_vocabulary; "
            "send a patch, not a new alias vocabulary. Do not guess a model setting."
        )
    if "does not accept OLS covariance settings" in message:
        return (
            "The selected model family does not accept OLS covariance settings. "
            "omit model_params.covariance and changes.model_options entirely; "
            "submit only the model_type, evidence-backed y/x, and family-required "
            "fields published for the selected capability. Do not borrow covariance "
            "or model_options from OLS or another related family."
        )


def _artifact_feedback(message):
    if message.startswith("typed proposal fields are incomplete or unknown:"):
        return (
            "Resubmit the proposal with exactly these fields and no others: "
            "proposal_id, proposal_revision, operation_id, operation_version, "
            "target, preconditions, changes. proposal_revision must be an "
            "integer >= 1; do not omit it or add model fields at proposal level."
        )
    if "expected artifact failed published artifact vocabulary validation" in message:
        return (
            "Keep every required expected_artifact aligned with the selected capability: "
            "logit uses logit_1, probit uses probit_1, and OLS uses ols_1. Do not mix a "
            "result id from another model family. Use the exact artifact_type published "
            "for that capability, and do not invent a new artifact id."
        )
    if "published artifact vocabulary validation" in message:
        return (
            "Remove the unsupported required artifact and resubmit. A required "
            "artifact_id must appear exactly in context.artifact_vocabulary with "
            "its declared artifact_type; do not invent artifact ids or types. If "
            "no published artifact is certain, do not submit this capability; "
            "the server will not accept an unauditable option."
        )
    if message.startswith("capability required artifact(s) missing:"):
        return (
            "Resubmit the option with every server-published primary result "
            "artifact named in the error as a required expected_artifact, using "
            "the exact artifact_type from context.artifact_vocabulary."
        )


def _source_feedback(message, context):
    if "operation is not registered:" in message:
        if context.projection_source and context.projection_source.get("kind") == "dataset":
            return (
                "For this dataset projection, operation_id must be exactly "
                "model.genesis and operation_version exactly v1. Never append "
                "another operation id, adapter name, or @version suffix. Use "
                "the exact dataset_source_id and genesis execution pins already "
                "provided in context."
            )
        else:
            return (
                "operation_id must be exactly model.genesis or model.rerun and "
                "operation_version exactly v1. Never append another operation "
                "id, adapter name, or @version suffix."
            )
    if "does not copy the server execution pins" in message:
        pins = _execution_pins(context)
        return (
            "Resubmit the proposal with the matching server-owned preconditions "
            f"copied exactly from execution_pins: {json.dumps(pins, sort_keys=True)}."
        )
    if message == "run-source proposal is not a rerun-child of the active head":
        pins = _execution_pins(context)
        rerun_pins = pins.get("rerun_preconditions_by_target", [])
        if rerun_pins:
            return (
                "A run-source proposal must target a model node on the active head. "
                "Resubmit with operation_id model.rerun (or model.custom) and one "
                "exact target and precondition pair copied from the server-owned "
                "execution_pins.rerun_preconditions_by_target; do not rewrite "
                f"run_id, node_ref, node_hash, forest_node_key, or context_fingerprint: "
                f"{json.dumps(rerun_pins, sort_keys=True)}."
            )
        else:
            return (
                "The active head exposes no eligible model node, so no rerun target "
                "exists. Do not retry a run-source proposal. Submit a dataset-source "
                "model.genesis proposal instead, copying the server-owned genesis "
                f"execution pins exactly: {json.dumps(pins.get('genesis'), sort_keys=True)}."
            )
    if message == "run-source proposal target is not a server-pinned model node":
        pins = _execution_pins(context).get(
            "rerun_preconditions_by_target", []
        )
        return (
            "Choose one exact target and precondition pair from the server-owned "
            "execution_pins.rerun_preconditions_by_target list; do not rewrite "
            f"node_ref, node_hash, forest_node_key, or context_fingerprint: {json.dumps(pins, sort_keys=True)}."
        )
    return (
        "Resubmit exactly one typed Notebook tool call after correcting the "
        "reported contract error. Do not invent evidence, capabilities, or "
        "execution pins."
    )


def _correction_instruction(
    *,
    error: NotebookPlanningContractError,
    context: NotebookPlanningContextV1,
    evidence: DataEvidencePackV1,
    correction_number: int,
    inspections=INSPECTIONS,
) -> str:
    message = str(error)
    remediation = (
        _inspection_feedback(message, context, evidence, inspections)
        or _OPTION_FEEDBACK.get(message)
        or _evidence_feedback(message, evidence)
        or _recipe_feedback(message)
        or _workflow_feedback(message, context)
        or _model_feedback(message, evidence)
        or _artifact_feedback(message)
        or _source_feedback(message, context)
    )
    return (
        "Workbench rejected the previous Notebook tool call; it was not executed "
        "and is not evidence. This is bounded contract correction attempt "
        f"#{correction_number}. {message}. {remediation}"
    )
