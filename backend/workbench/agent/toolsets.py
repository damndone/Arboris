"""Publish chain tools from explicit handlers without owning execution state."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from copy import deepcopy
from typing import Any

from ..contracts.common import closed_object
from .tools import ToolCatalog, ToolDefinition, ToolHandler, ToolRegistry
from .completion import AGENT_CONTRACT_SCHEMA, AGENT_EVIDENCE_SCHEMA, INSPECT_SCHEMA
from .operation_request_refs import wire_schema


_PROPOSAL_REF_SCHEMA = closed_object({
    "proposal_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,200}$"},
    "revision": {"type": "integer", "minimum": 1},
    "fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
})


def _run_schema(operation_schema):
    schema = wire_schema(operation_schema)
    prepare = {"type": "boolean", "const": True,
               "description": ("operation.multi_step only: preflight a workflow without a review card. Omit it "
                               "for an Ask review card, even when user confirmation is required, and on every other "
                               "operation, which goes to review directly.")}
    plan_step = {"type": "string", "minLength": 1, "maxLength": 200}
    reasons = {"type": "array", "minItems": 1, "maxItems": 24, "items": {
        "type": "object", "required": ["reason"], "additionalProperties": False,
        "properties": {"step_id": plan_step, "branch_id": plan_step,
                       "reason": {"type": "string", "minLength": 1, "maxLength": 1000}}},
        "description": "Explain a departure from design advice before fitting. For model.rerun supply one item with only reason. For a workflow identify its model step_id and branch_id (for a model.<family> step, branch_id = step_id)."}
    schema["properties"].update(prepare_only=prepare, plan_step_id=plan_step, method_choice_reasons=reasons)
    fit_form = None
    for branch in schema["oneOf"]:
        properties = branch["properties"]
        if properties.get("operation_id", {}).get("const") in {"operation.multi_step", "model.rerun"}:
            properties["method_choice_reasons"] = reasons
        if properties.get("operation_id", {}).get("const") == "operation.multi_step":
            properties["prepare_only"] = prepare
            changes = properties["changes"]
            changes.pop("required", None)
            changes["oneOf"] = [{"required": ["steps"]}, {"required": ["playbook"]}]
            changes["description"] = ("Send steps or playbook. Keep dependent steps together. For a verified prior "
                                      "table use its returned spec.source. depends_on alone never selects input.")
            binary = {
                "type": "object", "required": ["id", "outcome", "predictors"],
                "properties": {"id": {"const": "binary_response"},
                               "outcome": {"type": "string", "minLength": 1},
                               "predictors": {"type": "array", "minItems": 1, "uniqueItems": True,
                                              "items": {"type": "string", "minLength": 1}}},
                "additionalProperties": False,
                "description": "Fit logit and probit, compute average marginal effects, and compose one report."}
            existing = {"type": "object", "required": ["id", "model_ref", "variable", "delta"],
                        "properties": {"id": {"const": "logit_change_report"}, "model_ref": {"type": "string"},
                                       "variable": {"type": "string"}, "delta": {"type": "number"}},
                        "additionalProperties": False,
                        "description": "Use the selected fitted Logit and confirmed signed change in recorded units to report the observed-average probability difference."}
            column = {"type": "string", "minLength": 1}
            level = {"oneOf": [column, {"type": "number"}]}
            two_period = {"type": "object", "additionalProperties": False,
                          "required": ["id", "outcome", "group", "period", "control", "treated", "pre", "post"],
                          "properties": {"id": {"const": "two_group_two_period"},
                                         **dict.fromkeys(("outcome", "group", "period"), column),
                                         **dict.fromkeys(("control", "treated", "pre", "post"), level)},
                          "description": "Unit-level repeated cross-sections. Summarize four cells and fit OLS with "
                                         "treated, post and their interaction. Supply the actual observed levels."}
            fit_form = {"fit_ref": {"type": "string", "pattern": "^[0-9a-f]{64}$"}, "playbook": two_period}
            changes["properties"]["playbook"] = {"oneOf": [binary, existing, two_period]}
    if fit_form:
        from ..research_intents import agent_intent_schema

        identity = {"type": "string", "minLength": 1}
        schema["properties"].update(
            source={"type": "object", "properties": {"run_id": identity, "node_ref": identity},
                    "additionalProperties": False, "required": ["run_id", "node_ref"]},
            intent=agent_intent_schema())
        schema["oneOf"].append({"type": "object", "required": ["source", "intent"], "maxProperties": 2,
                                "properties": {"source": {}, "intent": {}}})
        schema["properties"].update(fit_form)
        schema["oneOf"].append(closed_object(fit_form))
    schema["oneOf"].append(closed_object({"plan_step_id": plan_step}))
    for branch in schema["oneOf"]:
        for key, value in branch["properties"].items():
            if key not in {"operation_id", "plan_step_id"} and value == schema["properties"].get(key):
                branch["properties"][key] = {}
    return schema


def _legacy_run_schema(schema):
    """Accept pinned references alone, named, or beside a checked operation envelope."""
    plan_step = next((branch["properties"]["plan_step_id"] for branch in schema.get("oneOf") or ()
                      if branch.get("required") == ["plan_step_id"]), None)
    properties = schema.get("properties") or {}
    if plan_step is None or "operation_id" not in properties or "operation_version" not in properties:
        return schema
    named = {key: schema["properties"][key] for key in (
        "operation_id", "operation_version", "target", "preconditions", "evidence_refs", "expected_effect", "risks")
        if key in schema["properties"]}
    references = {"proposal_ref": _PROPOSAL_REF_SCHEMA, "plan_step_id": plan_step}
    branches = []
    for branch in schema["oneOf"]:
        properties = branch["properties"]
        if "operation_id" in properties:
            branch = {**branch, "properties": {**properties, **references}, "not": {
                "required": ["proposal_ref", "plan_step_id"]}}
        elif branch.get("required") == ["plan_step_id"]:
            branch = {**branch, "properties": {**properties, **named}}
        branches.append(branch)
    branches.append(closed_object({"proposal_ref": _PROPOSAL_REF_SCHEMA, **named}, required=["proposal_ref"]))
    return {**schema, "properties": {**schema["properties"], **references}, "oneOf": branches}


def _model_run_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Keep the complete branches of callable operations and the public selectors."""
    allowed = schema.get("properties", {}).get("operation_id", {}).get("enum")
    if not isinstance(allowed, list):
        return schema

    def callable_branch(branch):
        operation = branch.get("properties", {}).get("operation_id", {}).get("const")
        return operation is None or operation in allowed

    return {**schema, "oneOf": [branch for branch in schema["oneOf"] if callable_branch(branch)]}


def proposal_branches(schema):
    """Index callable operations and selectors in declaration order. Ambiguous forms stay unavailable."""
    allowed = schema.get("properties", {}).get("operation_id", {}).get("enum")
    branches = {}
    for branch in schema.get("oneOf", ()):
        name = branch.get("properties", {}).get("operation_id", {}).get("const")
        key = name if isinstance(name, str) and name else frozenset(branch.get("required", ()))
        excluded = name is not None and isinstance(allowed, list) and name not in allowed
        branches[key] = None if key in branches or excluded else branch
    return branches


def workflow_step_preview(tool, branches=None):
    """Expose the selected step shape to clients that read only top-level properties."""
    schema = tool.get("input_schema") or {}
    properties = schema.get("properties", {})
    if properties.get("changes") != {"type": "object"}:
        return tool
    if branches is None:
        branches = proposal_branches(schema)
    workflow = branches.get("operation.multi_step")
    if not workflow:
        return tool
    steps = workflow["properties"].get("changes", {}).get("properties", {}).get("steps")
    item = steps.get("items") if isinstance(steps, dict) else None
    if not isinstance(item, dict) or not item.get("properties"):
        return tool
    shape = {key: {"type": field["type"]} for key, field in item["properties"].items() if "type" in field}
    preview = {**steps, "items": {**item, "properties": shape}}
    changes = {**properties["changes"], "properties": {"steps": preview},
               "description": "For workflows supply an object with one steps array. Put dependencies on each step."}
    return {**tool, "input_schema": {**schema, "properties": {**properties, "changes": changes}}}


_DISCOVERY_FORMS = (
    "For a matching design send only fit_ref and playbook if supplied, else only source and intent. "
    "For other steps inspect operation.multi_step with research_capability, then use design=compose. "
    "Each goal binds one capability. Optional from lists earlier goal numbers starting at 1. "
    "Bind inspected columns. source = {run_id: owner_run_id, node_ref: dataset_node_id or dataset op_node_id}. "
    "Clarify ambiguous roles. "
)
_WORKFLOW_FORM = (
    'Send a workflow as operation_id operation.multi_step with changes.steps. '
    'Construct a native object. Follow proposal_fields.argument_types with actual values. '
    'For the unique current source only operation_id and changes are required. Omit empty optional fields. '
    'Inspect with run_id, node_id, operation_id="operation.multi_step" and step_operation_ids. '
    "For one model use its family step with flat spec (outcome, predictors, family fields). "
    "Bind inspected columns. Clarify ambiguous roles. "
)
_HIDDEN_FORMS = frozenset({"source", "intent", "fit_ref", "playbook"})


def with_family_steps(steps: Any) -> Any:
    """The steps declaration with each model family (model.ols) as a step operation, compiled to model.genesis."""
    from ..research_orchestration import family_steps

    try:
        registered = steps["items"]["properties"]["operation_id"]["enum"]
    except (KeyError, TypeError):
        return steps
    if not isinstance(registered, list):
        return steps
    item = steps["items"]
    properties = item["properties"]
    operation = {**properties["operation_id"], "enum": sorted({*registered, *family_steps()})}
    return {**steps, "items": {**item, "properties": {**properties, "operation_id": operation}}}


def single_workflow_form(tools: ToolCatalog | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Show one explicit workflow form without changing accepted proposal or discovery forms."""
    catalog = tools if isinstance(tools, ToolCatalog) else ToolCatalog.explicit(tools)
    return catalog.select(projections={"run_operation": _workflow_form_tool})


def _workflow_form_tool(tool: dict[str, Any]) -> dict[str, Any]:
    description = tool.get("description", "")
    if not description.startswith(_DISCOVERY_FORMS):
        return tool
    schema = dict(tool["input_schema"])
    schema["properties"] = {key: value for key, value in schema["properties"].items() if key not in _HIDDEN_FORMS}
    schema["oneOf"] = [branch for branch in schema["oneOf"] if not set(branch.get("required") or ()) & _HIDDEN_FORMS]
    for index, branch in enumerate(schema["oneOf"]):
        properties = branch.get("properties", {})
        changes = properties.get("changes")
        if properties.get("operation_id", {}).get("const") != "operation.multi_step" or not isinstance(changes, dict):
            continue
        changes = {**changes, "properties": dict(changes.get("properties", {}))}
        schema["oneOf"][index] = {**branch, "properties": {**properties, "changes": changes}}
        if "steps" in changes["properties"]:
            changes["properties"]["steps"] = with_family_steps(changes["properties"]["steps"])
        if "playbook" in changes.get("properties", {}):
            changes["properties"] = {key: value for key, value in changes["properties"].items() if key != "playbook"}
            changes.pop("oneOf", None)
            changes["required"] = ["steps"]
            changes["description"] = ("Keep dependent steps together. For a verified prior table use its returned "
                                      "spec.source. depends_on alone never selects input.")
    return workflow_step_preview({**tool, "input_schema": schema,
                                  "description": _WORKFLOW_FORM + description[len(_DISCOVERY_FORMS):]})


_UPDATE_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    # A first plan needs its question and steps (the server refuses one without them);
    # later updates may leave question, criteria and steps out to keep them.
    "properties": {
        "question": {"type": "string"},
        "completion": AGENT_CONTRACT_SCHEMA,
        "completion_evidence": AGENT_EVIDENCE_SCHEMA,
        "criteria": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
        "steps": {
            "type": "array",
            "minItems": 1,
            "maxItems": 40,
            "items": closed_object({
                "step_id": {"type": "string"},
                "title": {"type": "string"},
                "operation_ids": {"type": "array", "items": {"type": "string"},
                    "description": "List the operation IDs inside changes.steps, such as model.ols; operation.multi_step "
                                   "only wraps them. Call calculate separately on returned values."},
                "depends_on": {"type": "array", "items": {"type": "string"}},
                "expected_outputs": {"type": "array", "items": {"type": "string"}},
                "status": {"type": "string", "enum": ["pending", "running", "awaiting", "done", "skipped", "failed"]},
            }, required=["step_id", "title", "operation_ids"]),
        },
        "budget": {"type": "object", "properties": {"steps": {"type": "integer"}, "wall_s": {"type": "integer"},
                                                     "inferential": {"type": "integer"}}, "additionalProperties": False},
        "allowed_classes": {"type": "array", "items": {"type": "string", "enum": ["analyze", "derive", "modify"]},
                            "description": "Omit while drafting an Auto plan. Workbench derives the approval classes "
                                           "from the concrete operations. Omit on progress updates to keep them."},
    },
    "additionalProperties": False,
}


_LEGACY_UPDATE_PLAN_SCHEMA = deepcopy(_UPDATE_PLAN_SCHEMA)
_LEGACY_UPDATE_PLAN_SCHEMA["properties"]["steps"]["items"]["properties"]["proposal_ref"] = {
    "oneOf": [_PROPOSAL_REF_SCHEMA, {"type": "null"}]}


def plan_tool_view(plan: dict[str, Any]) -> dict[str, Any]:
    """Keep editable steps copyable without losing their server-owned audit evidence.

    The NVIDIA open.r3 recording copied returned steps into update_plan and was
    refused for added_after_results/permission_class. Input validation remains
    strict; this output view separates those fields from the writable steps.
    """
    writable = _UPDATE_PLAN_SCHEMA["properties"]["steps"]["items"]["properties"]
    return {**plan,
            "steps": [{key: value for key, value in step.items() if key in writable}
                      for step in plan["steps"]],
            "step_state": {step["step_id"]: {key: value for key, value in step.items() if key not in writable}
                           for step in plan["steps"]}}


def _question_scope_has_no_playbooks(arguments: dict[str, Any]) -> dict[str, Any]:
    """A question-scope plan may only have an empty playbook list, so leaving it out says the same (24 refusals)."""
    from .tools import tool_note

    completion = arguments.get("completion")
    if not isinstance(completion, dict) or completion.get("scope") != "question" or "playbooks" in completion:
        return arguments
    tool_note("completion.playbooks is empty for a question-scope plan; filled in.")
    return {**arguments, "completion": {**completion, "playbooks": []}}


def build_chain_tool_registry(
    *,
    context_tools: Iterable[ToolDefinition],
    proposal_tool_schema: Callable[[], dict[str, Any]],
    update_plan: ToolHandler,
    run_operation: ToolHandler,
    plan_analysis: ToolHandler,
    inspect_analysis_completion: ToolHandler,
    normalize_target: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    read_guard: Callable | None = None,
    revalidate_option: ToolHandler | None = None,
) -> ToolRegistry:
    """Keep context reads first, followed by scoped planning and operation tools.

    Handlers retain their caller-owned session and authority checks. Publishing
    the allowlist neither calls those handlers nor creates an operation.
    The schema factory supplies a fresh document owned by this registry.
    """

    registry = ToolRegistry(read_guard=read_guard)
    for definition in context_tools:
        registry.register(definition)

    def normalize_operation(arguments: dict[str, Any]) -> dict[str, Any]:
        prepare = arguments.get("prepare_only")
        if (arguments.get("operation_id") == "operation.multi_step"
                and isinstance(prepare, str) and prepare.lower() == "true"):
            # Treat the observed wire spelling as preparation only. A false
            # or ambiguous value must never turn preparation into execution.
            arguments = {**arguments, "prepare_only": True}
        return normalize_target(arguments) if normalize_target is not None else arguments

    registry.register(
        ToolDefinition(
            tool_id="update_plan",
            version="v1",
            input_schema=_LEGACY_UPDATE_PLAN_SCHEMA, model_schema=_UPDATE_PLAN_SCHEMA,
            side_effect="proposal",
            scope_requirements=("chain",),
            handler=update_plan,
            normalize=_question_scope_has_no_playbooks,
            description=(
                "Write or revise the analysis plan: the research question, the judgement criteria fixed "
                "before any result is seen, and typed steps (workflow operation ids, dependencies, expected "
                "outputs, statuses). Define success by the deliverable, scale, units and comparison the person requested. "
                "In Auto mode the person approves it once and planned steps then run "
                "without a card. For full analysis, bind textual promises in completion.requirements to exact "
                "registered step specifications; attach original producer records and artifact refs in "
                "completion_evidence.requirements. List a confidence interval or robustness check the person "
                "asked for in that requirement's delivers. For preflight of an open plan step call "
                "run_operation with prepare_only. The Workbench binds it to the unique matching open step. "
                "Future inputs and unsupported checks stay deferred."
            ),
        )
    )

    run_schema = _run_schema(proposal_tool_schema)
    registry.register(ToolDefinition(
        tool_id="run_operation", version="v1", input_schema=_legacy_run_schema(run_schema),
        model_schema=_model_run_schema(run_schema), max_output_budget=24_000,
        side_effect="proposal", scope_requirements=("chain",), handler=run_operation, normalize=normalize_operation,
        description=(
            _DISCOVERY_FORMS + "In Ask submit one proposal directly for compatible steps. Split at dependent decisions. "
            "For review omit prepare_only. Full call top-level fields include operation_id, target, preconditions, "
            "changes, evidence_refs, expected_effect, risks. Use inspected references and bound addresses. "
            "changes must be a JSON object, never a JSON-encoded string. Step fields (including "
            "expected_artifacts) go on that step in changes.steps, never on changes itself. "
            "Use a prepared step reference alone when available, or send only "
            "request_ref from inspect_analysis_completion.operation_requests. Normal permissions apply. "
            "Request the planned report after fitting. When delivery_check.status is requirements_met, "
            "answer from registered evidence and the report."
        )
    ))
    registry.register(ToolDefinition(
        tool_id="plan_analysis", version="v1", side_effect="proposal", scope_requirements=("chain",),
        max_output_budget=24_000,
        input_schema=closed_object({
            "notebook_id": {"type": "string", "minLength": 1, "maxLength": 200},
            "question": {"type": "string", "minLength": 1, "maxLength": 4000},
        }),
        handler=plan_analysis,
        description="Plan a source-bound Notebook analysis on this same Agent turn and budget; return ordinary proposal cards."
    ))
    if revalidate_option is not None:
        registry.register(ToolDefinition(
            tool_id="revalidate_notebook_option", version="v1", side_effect="proposal", scope_requirements=("chain",),
            max_output_budget=24_000,
            input_schema=closed_object({"proposal_id": {"type": "string", "minLength": 1, "maxLength": 200}}),
            handler=revalidate_option,
            description="When a plan_analysis card is refused as stale and its reasoning still holds, keep the option "
                        "as planned, recheck it on current data and return a new card. Report changed_dependencies."
        ))
    registry.register(ToolDefinition(
        tool_id="inspect_analysis_completion", version="v1", side_effect="none", scope_requirements=("chain",),
        max_output_budget=12_000,
        input_schema=INSPECT_SCHEMA,
        handler=inspect_analysis_completion,
        description="Recheck the plan's delivery scope and target: a focused question needs its source-bound computed "
                    "answer; a full analysis still needs fitted models, computed diagnostics, "
                    "distinct sensitivity fits and a source-bound report. Missing evidence means partial; "
                    "requirements met does not certify scientific validity. Optionally pass a source artifact reference "
                    "to discover its verified dataset sha256 before declaring the plan. Read-only; no model call."
                    " When operation_requests contains a server-bound request_ref, choose the recommendation "
                    "that answers the question and pass only that request_ref to run_operation."
    ))
    return registry
