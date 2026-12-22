"""Offer local research actions without recommending an estimator or granting execution."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar


BINDING_FACTS_BUDGET = 512


def next_actions(status: str) -> list[str]:
    from .native_research_runtime import contract

    return list(contract()["next_actions"].get(status, ()))


def can_compose(scope, tools):
    return "run_operation" in tools and (
        "allowed_operations" not in scope or "operation.multi_step" in (scope["allowed_operations"] or ())
    )


def intent_operations(intent):
    from .research_intents import require_design
    from .research_orchestration import operation_for

    if intent.get("design") == "compose":
        return [operation_for(goal["capability"]) for goal in intent["goals"]]
    return require_design(intent.get("design")).required_operations


def intent_allowed(intent, policies):
    return workflow_allowed(intent_operations(intent), policies)


def workflow_decisions(operations, policies):
    from .operation_approvals import Mode, decide
    from .services.operation_catalog import operation_permission

    request = operation_permission("operation.multi_step", {"steps": [{"operation_id": op} for op in operations]})
    return tuple(decide(Mode.ASK, request, policy) for policy in policies)


def workflow_allowed(operations, policies):
    from .operation_approvals import Outcome

    return not any(policy.deny for policy in policies) or all(
        decision.outcome != Outcome.DENY for decision in workflow_decisions(operations, policies)
    )


def _binding_hint(roles):
    text = "For compose submit only source (inspected_address.target) and intent. Fill bindings, keep nested options. "
    if any(r.get("produces_dataset") for r in roles.values()):
        text += ("A step reads one table. Chain successive transforms via from:[producer number] (1-based) beside "
                 "bindings. For direct steps use spec.source={from_step:ID,output:'produced_dataset'}. "
                 "depends_on cannot merge tables. ")
    return text + "Inspect research_capability for exact types."


def _permitted_roles(names, policies):
    from .research_orchestration import compose_roles

    roles = compose_roles(names)
    steps = [role.get("step_operation_id", name) for name, role in roles.items()]
    return roles if steps and workflow_allowed(steps, policies) else {}


def _template(names):
    return {"design": "compose", "goals": [{"capability": name, "bindings": {}} for name in names]}


def _compose_hint(view, policies):
    from .research_orchestration import operation_for

    selected = view.get("research_capability")
    if selected:
        name = selected["id"]
        step = operation_for(name)
        if not workflow_allowed([step], policies):
            return None
        hint = {"design": "compose", "capability": name, "bindings": "research_capability.schema",
                "intent_template": _template([name]),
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
    roles = _permitted_roles([*specs, *unknown], policies)
    if not roles or any("step_operation_id" not in roles[name] for name in unknown):
        return None
    return {"design": "compose", "goal_bindings": roles,
            "use": _binding_hint(roles) + (
                " These capabilities are valid for compose. For direct steps inspect their step_operation_id."
                if unknown else "")}


def plan_actions(plan, context, registry):
    scope = context.metadata
    if (not scope.get("discovery") or plan.status != "draft"
            or "inspect_operation_contract" not in scope.get("offered_tools", ())
            or not can_compose(scope, scope.get("offered_tools", ()))):
        return {}
    operations = plan.next_unprepared_operations()
    if not 1 <= len(operations) <= 12:
        return {}
    policies = registry.recovery_policies(context.session_id, scope, operations[0])
    if policies is None or not (roles := _permitted_roles(operations, policies)):
        return {}
    return {"next_actions": ["run_operation", "inspect_operation_contract"], "compose": {
        "intent_template": _template(operations),
        "goal_bindings": roles, "use": _binding_hint(roles)}}


def inspection_actions(tool, view, metadata):
    """Offer only current reads and designs whose mandatory steps are in scope."""
    from .operation_approvals import permitted_reads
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
    can_propose = can_compose(metadata, offered)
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


def _unmet_on_source(hint, rows, columns):
    from .research_contracts import unmet_input_limits
    from .research_orchestration import input_limits

    names = [hint["capability"]] if "capability" in hint else hint.get("goal_bindings", ())
    unmet = {}
    for name in names:
        limits = input_limits(name)
        checks = unmet_input_limits(limits, rows, columns)
        if checks:
            unmet[name] = checks
    return unmet


def profile_signature(facts):
    """Bind a transient address to exactly the names and types visible on the first request."""
    from .canonical import sha256_canonical

    dataset = facts.get("dataset", {})
    columns = dataset.get("columns")
    if (not isinstance(columns, list) or not columns or dataset.get("columns_omitted") != 0
            or len(columns) != dataset.get("column_count") or not dataset.get("row_count")
            or not all(isinstance(c, dict) and all(isinstance(c.get(k), str) and c[k] for k in ("name", "dtype"))
                       for c in columns) or len({c["name"] for c in columns}) != len(columns)):
        return None
    return sha256_canonical([facts["source"], dataset["row_count"], [(c["name"], c["dtype"]) for c in columns]])


def profile_level_scope(message, address):
    """Use only a complete visible profile bound to this exact source address."""
    from .egress import INITIAL_PLAN_FACTS_PROTOCOL

    try:
        context = json.loads(message["content"])["context"]
        facts = context["observations"]
        dataset = facts["dataset"]
        signature = address["observations"]["profile_signature"]
        if (message.get("role") != "system" or context["protocol_version"] != INITIAL_PLAN_FACTS_PROTOCOL
                or not signature or signature != profile_signature(facts)):
            return None
        counts = [c["unique_count"] for c in dataset["columns"] if not c.get("values_withheld")]
        if (len(counts) != dataset["column_count"] or
                not all(type(n) is int and 0 <= n <= dataset["row_count"] for n in counts)):
            return None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if max(counts) <= 2:
        return ("No profiled column has three observed levels. Skip methods requiring more variation. "
                "This does not determine causal direction or absence.")
    if 2 not in counts:
        return ("No profiled column has exactly two observed levels. Check complete cases before a two-group "
                "comparison. For an explicitly requested pair among more groups, compose a subset first.")


def project_binding_facts(content, payload):
    """Derive only necessary conditions from a complete schema that passed egress."""

    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return content
    view = payload.get("output")
    if not isinstance(view, dict) or view.get("truncated_sections"):
        return content
    from .research_intents import DESIGNS

    schema = view.get("data_schema")
    if not isinstance(schema, dict) or schema.get("available") is not True or schema.get("columns_omitted"):
        return content
    rows, columns = schema.get("row_count"), schema.get("columns")
    if (type(rows) is not int or rows < 0 or not isinstance(columns, list) or not 0 < len(columns) <= 128
            or not all(isinstance(c, dict) and isinstance(c.get("name"), str) for c in columns)):
        return content
    wire = json.loads(content)
    output = wire.get("output")
    if (not isinstance(output, dict) or not output.get("data_schema")
            or not (output.get("design_checks") or output.get("compose"))):
        return content
    facts = {}
    if unmet := _unmet_on_source(output.get("compose", {}), rows, columns):
        facts["unmet_on_source"] = unmet
    for name in output.get("design_checks", {}):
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

    if not fits() and (two or fixed):
        facts.pop("two_observed_levels", None)
        facts.pop("at_most_one_level", None)
        facts["level_counts"] = {"at_most_one": fixed, "two": two, "unspecified": unknown}
    if not fits() and unmet:
        facts = {"unmet_on_source": unmet, "scope": "Whole source only. Recheck actual analysis rows."}
        if not fits():
            facts = {"check_input_limits": list(unmet)}
    if not fits():
        return content
    output["binding_facts"] = facts
    return json.dumps(wire, ensure_ascii=False, separators=(",", ":"))


_visible_columns = ContextVar("visible_columns", default=None)


@contextmanager
def column_scope():
    """Bind only literal, ordered names actually published by this dispatch's egress guard."""
    groups = {}
    token = _visible_columns.set(groups)
    try:
        yield groups
    finally:
        _visible_columns.reset(token)


def _column_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def column_offers(preview):
    groups = _visible_columns.get()
    source = tuple(preview.get(k) for k in ("owner_run_id", "op_node_id", "context_fingerprint"))
    if groups is None or not all(isinstance(v, str) and v for v in source):
        return {}
    lists = preview.get("column_names_by_distinct_non_null") or {"all": preview.get("column_names")}
    offered = {}
    for group, names in lists.items():
        if not names or len(names) < 8 or len(set(names)) != len(names) or len(_column_text(names)) < 256:
            continue
        key = hashlib.sha256(_column_text([source, names]).encode()).hexdigest()[:24]
        groups[key] = source, tuple(names)
        offered[group] = {"inspected_columns": key}
    if not offered:
        return {}
    return {"column_sets": offered, "use": "For exactly one listed set use its object as spec.column_bindings.columns. "
            "Keys match distinct counts or all. For a subset send the names."}


def bind_visible_columns(calls, groups):
    """Expand a request-local abbreviation before the normal schema, policy and review path."""
    from .canonical import load_request_json

    for call in calls:
        args = call["arguments"]
        if call["tool_id"] != "run_operation" or args.get("operation_id") != "operation.multi_step":
            continue
        target, conditions = args.get("target"), args.get("preconditions")
        if not isinstance(target, dict) or not isinstance(conditions, dict):
            continue
        source = target.get("run_id"), target.get("node_ref"), conditions.get("context_fingerprint")
        changes = args.get("changes")
        if isinstance(changes, str) and "inspected_columns" in changes:
            try:
                changes = load_request_json(changes)
            except (ValueError, RecursionError):
                continue
        if not isinstance(changes, dict) or not isinstance(changes.get("steps"), list):
            continue
        for step in changes["steps"]:
            spec = step.get("spec") if isinstance(step, dict) else None
            if not isinstance(spec, dict) or "source" in spec:
                continue
            roles = spec.get("column_bindings")
            ref = roles.get("columns") if isinstance(roles, dict) else None
            if not isinstance(ref, dict) or set(ref) != {"inspected_columns"}:
                continue
            key = ref["inspected_columns"]
            if isinstance(key, str) and key in groups and groups[key][0] == source:
                roles["columns"] = list(groups[key][1])
                args["changes"] = changes
