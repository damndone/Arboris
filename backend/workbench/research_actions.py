"""Offer local research actions without recommending an estimator or granting execution."""

from __future__ import annotations


BINDING_FACTS_BUDGET = 512


def next_actions(status: str) -> list[str]:
    if status == "awaiting_confirmation":
        return ["review_in_workbench"]
    if status == "completed":
        return ["inspect_evidence_in_workbench"]
    if status in {"failed", "refused", "cancelled"}:
        return ["inspect_failure_in_workbench"]
    return []


def workflow_allowed(operations, policies):
    from .agent.permissions import Mode, Outcome, decide, request_for_operation

    if not any(policy.deny for policy in policies):
        return True
    steps = [{"operation_id": op} for op in operations]
    request = request_for_operation("operation.multi_step", {"steps": steps})
    return all(decide(Mode.ASK, request, policy).outcome != Outcome.DENY for policy in policies)


def _compose_hint(view, policies):
    from .research_orchestration import compose_roles, operation_for

    selected = view.get("research_capability")
    if selected:
        name = selected["id"]
        step = operation_for(name)
        if not workflow_allowed([step], policies):
            return None
        hint = {"design": "compose", "capability": name, "bindings": "research_capability.schema",
                "intent_template": {"design": "compose", "goals": [{"capability": name, "bindings": {}}]},
                "use": "Fill goals[0].bindings from research_capability.schema. Submit only source and intent."}
        if step != name:
            hint["step_operation_id"] = step
            hint["use"] += " Only the step ID goes in step_operation_ids."
        return hint
    vocab = view.get("contract", {}).get("step_vocabulary", {})
    specs = vocab.get("step_operations", {})
    unknown = vocab.get("unknown_step_operation_ids", [])
    if not 1 <= len(specs) + len(unknown) <= 12 or any("fields" not in spec for spec in specs.values()):
        return None
    roles = compose_roles([*specs, *unknown])
    if not roles or any("step_operation_id" not in roles[name] for name in unknown):
        return None
    if workflow_allowed([role.get("step_operation_id", name) for name, role in roles.items()], policies):
        return {"design": "compose", "goal_bindings": roles,
                "use": "Each goal uses capability and bindings. Use these binding keys directly, retain nested options. "
                       "For a derived input put from:[producer number] beside bindings (1-based). "
                       "Inspect research_capability for missing types." + (
                           " These capabilities are valid for compose. For direct steps inspect their step_operation_id."
                           if unknown else "")}


def plan_actions(plan, context, registry):
    from .agent.plans import next_unprepared_operations
    from .research_orchestration import compose_roles

    scope = context.metadata
    if (not scope.get("discovery") or plan.status != "draft"
            or not {"inspect_operation_contract", "run_operation"} <= set(scope.get("offered_tools", ()))
            or "allowed_operations" in scope and "operation.multi_step" not in (scope["allowed_operations"] or ())):
        return {}
    operations = next_unprepared_operations(plan)
    if not 1 <= len(operations) <= 12:
        return {}
    policies = registry.recovery_policies(context.session_id, scope, operations[0])
    if policies is None or not (roles := compose_roles(operations)):
        return {}
    if not workflow_allowed([role.get("step_operation_id", op) for op, role in roles.items()], policies):
        return {}
    return {"next_actions": ["run_operation", "inspect_operation_contract"], "compose": {
        "intent_template": {"design": "compose", "goals": [{"capability": op, "bindings": {}} for op in operations]},
        "goal_bindings": roles,
        "use": "Fill bindings and dependencies. Submit only source (inspected_address.target) and intent (object). "
               "Inspect research_capability for exact types."}}


def inspection_actions(tool, view, metadata):
    """Offer only current reads and designs whose mandatory steps are in scope."""
    from .agent.permission_config import permitted_reads
    from .research_intents import DESIGNS

    offered = metadata["request_tool_names"]
    policies = metadata.get("read_policies", ())
    schema = view.get("data_schema")
    contract = tool == "inspect_operation_contract"
    vocabulary = view.get("contract", {}).get("step_vocabulary", {})
    reads = []
    options = {}
    if schema is not None and schema.get("available") is not True:
        reads.append("list_project_datasets")
    elif (not contract or view.get("research_capability")
          or vocabulary.get("step_index") and vocabulary.get("how_to_get_specs")):
        reads.append("inspect_operation_contract")
    reads.append("inspect_request_details")
    allowed = permitted_reads(policies, set(offered).intersection(reads))
    choices = [name for name in reads if name in allowed]
    can_propose = "run_operation" in offered and ("allowed_operations" not in metadata
                    or "operation.multi_step" in (metadata["allowed_operations"] or ()))
    if can_propose and contract and (schema is None or schema.get("available") is True):
        name = view.get("research_capability", {}).get("id")
        if name in DESIGNS:
            design = DESIGNS[name]
            if workflow_allowed(design.required_operations, policies):
                options["design_checks"] = {name: design.checks}
        elif hint := _compose_hint(view, policies):
            options["compose"] = hint
    if schema and schema.get("available") is True:
        if "update_plan" in offered:
            choices.insert(0, "update_plan")
        if can_propose and not view.get("research_capability"):
            checks = {}
            for name, design in DESIGNS.items():
                if workflow_allowed(design.required_operations, policies):
                    checks[name] = design.checks
            if checks:
                options["design_checks"] = checks
    if options:
        choices.insert(0, "run_operation")
    if choices:
        options["next_actions"] = choices
    return options


def project_binding_facts(content, payload):
    """Derive only necessary conditions from a complete schema that passed egress."""
    import json

    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return content
    view = payload.get("output")
    if not isinstance(view, dict) or not isinstance(view.get("design_checks"), dict) or view.get("truncated_sections"):
        return content
    from .research_intents import DESIGNS

    schema = view.get("data_schema")
    if not isinstance(schema, dict) or schema.get("available") is not True or schema.get("columns_omitted"):
        return content
    rows, columns = schema.get("row_count"), schema.get("columns")
    if (type(rows) is not int or rows < 0 or not isinstance(columns, list) or not 0 < len(columns) <= 128
            or not all(isinstance(c, dict) and isinstance(c.get("name"), str) for c in columns)):
        return content
    facts = {}
    for name in view["design_checks"]:
        design = DESIGNS.get(name)
        if design is None:
            continue
        required = sum(f.get("minItems", 1) for key, f in design.fields.items()
                       if f.get("x-column") and key not in design.optional)
        if rows < design.minimum_rows or len(columns) < required:
            facts.setdefault("insufficient_rows_or_columns", []).append(name)
        elif rows < design.descriptive_below:
            facts.setdefault("descriptive_only", []).append(name)
    for key, levels in (("two_observed_levels", (2,)), ("at_most_one_level", (0, 1))):
        names = [c["name"] for c in columns if type(c.get("distinct_non_null")) is int
                 and c["distinct_non_null"] in levels]
        if names:
            facts[key] = names
    if not facts:
        return content
    two = len(facts.get("two_observed_levels", ()))
    fixed = len(facts.get("at_most_one_level", ()))
    unknown = len(columns) - two - fixed
    facts["scope"] = ("Use distinct role columns. Recheck complete cases. Two levels need not be 0/1. "
                      + ("For a specified pair among more groups compose an explicit subset first. "
                         "Unspecified counts do not establish continuity." if unknown else
                         "No column has three distinct observed values. Skip methods requiring at least "
                         "three. This does not establish causal direction or absence."))

    def fits():
        return len(json.dumps({"binding_facts": facts}, ensure_ascii=False).encode()) <= BINDING_FACTS_BUDGET

    if not fits():
        if not (two or fixed):
            return content
        facts.pop("two_observed_levels", None)
        facts.pop("at_most_one_level", None)
        facts["level_counts"] = {"at_most_one": fixed, "two": two, "unspecified": unknown}
        if not fits():
            return content
    wire = json.loads(content)
    if not isinstance(wire.get("output"), dict) or not wire["output"].get("design_checks"):
        return content
    wire["output"]["binding_facts"] = facts
    return json.dumps(wire, ensure_ascii=False, separators=(",", ":"))
