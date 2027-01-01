"""Construct bounded, advisory feedback from existing validation failures without submitting a tool."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from jsonschema import Draft202012Validator

from ..canonical import load_request_json as _strict_json
from ..contracts.common.list_form import list_form_hint
from ..services.operation_presentation import STRING_MARKER as _STRING_MARKER, json_size as _json_size
from .argument_repair import (
    _changes_delimiter_hint, _close_open_brackets, _edits_only, _json_text_problem, argument_repair,
)
from .bounds import head
from .tool_arguments import MAX_DECODED_TEXT, _discriminated_branch, _specific_validation_errors


MAX_VALIDATION_ERRORS = 5
MAX_VALIDATION_MESSAGE_CHARS = 240
MAX_VALIDATION_DETAIL_CHARS = 1200
ARGUMENT_REPAIR_SCOPE = ("Applying exactly this patch to the same call makes it valid; nothing was executed. "
                         "Resend the corrected call; normal source, method preflight and approval still apply.")

MAX_ALLOWED_PROPERTIES = 24


def _format_validation_error(error, *, prefix=()) -> dict[str, Any]:
    path = ".".join(str(part) for part in (*prefix, *error.absolute_path)) or "<root>"
    message = error.message
    type_details = {}
    if error.validator == "type":
        expected = error.validator_value
        actual = {"dict": "object", "list": "array", "str": "string", "NoneType": "null",
                  "bool": "boolean", "int": "integer", "float": "number"}.get(
                      type(error.instance).__name__, type(error.instance).__name__)
        type_details = {"expected_type": expected, "actual_type": actual}
        expected_text = " or ".join(expected) if isinstance(expected, list) else str(expected)
        shape = error.schema.get("required") if isinstance(error.schema, dict) and expected == "object" else None
        if isinstance(shape, list) and shape and len(shape) <= MAX_ALLOWED_PROPERTIES:
            type_details["required_fields"] = list(shape)
            expected_text = "an object with " + ", ".join(map(str, shape))
        message = f"{path}: expected {expected_text}, got {actual}. {message}"
        if correction := list_form_hint(error):
            message = f"{path}: {correction}. " + message
        if error.instance is None and path != "<root>":
            message = f"{path}: leave {path} out when it does not apply; null is not a value here. " + message
    if error.validator == "oneOf" and isinstance(error.instance, dict) and " is valid under each of " in message:
        message = _forms_message(path, error)
    if len(message) > MAX_VALIDATION_MESSAGE_CHARS:
        message = message[:MAX_VALIDATION_MESSAGE_CHARS - len(_STRING_MARKER)] + _STRING_MARKER
    formatted: dict[str, Any] = {
        "path": path,
        "message": message,
        "constraint": str(error.validator),
        **type_details,
    }
    if error.validator == "additionalProperties":
        formatted.update(_unexpected_field_help(error, prefix))
    if error.validator == "required" and isinstance(error.instance, dict):
        required = error.validator_value
        if isinstance(required, list) and len(required) <= MAX_ALLOWED_PROPERTIES:
            missing = [key for key in required if key not in error.instance]
            formatted.update(required_fields=required, missing_fields=missing,
                required_paths=[".".join(map(str, ("arguments", *prefix, *error.absolute_path, key)))
                                for key in missing])
            nested = error.instance.get("changes")
            if isinstance(nested, dict) and missing and all(key in nested for key in missing):
                formatted["hint"] = (f"{', '.join(missing)} are inside changes; they belong at the top level "
                                     "of the arguments, beside changes.")
    if (error.validator == "additionalProperties" and path.split(".")[-1] == "changes"
            and isinstance(error.instance, dict)):
        hint = _misplaced_changes_field_hint(error)
        if hint:
            formatted["hint"] = hint
    return formatted


def _forms_message(path: str, error) -> str:
    """Name the forms a value matched, instead of echoing the value (it was cut before the forms were named).

    Exploratory round 6145eae5: playbook: null beside steps was told only a truncated copy of changes.
    """
    forms = [" and ".join(map(str, branch.get("required") or ())) for branch in error.validator_value
             if isinstance(branch, dict) and branch.get("required")]
    given = [key for key in error.instance if any(key in (branch.get("required") or ())
                                                  for branch in error.validator_value if isinstance(branch, dict))]
    named = f" (forms: {'; '.join(forms)})" if forms else ""
    return (f"{path} matches more than one of its forms{named}: it gives {', '.join(given) or 'fields of each'}. "
            "Send the fields of one form and leave the others out; null counts as given.")


def _misplaced_changes_field_hint(error) -> str | None:
    """Say where a field written on ``changes`` belongs.

    QRData 368 and 381 (3f281a47 round) put a step's source, or an earlier
    node, on changes; 349, 352 and 397 (6af0a0da round) put the per-step
    ``expected_artifacts`` there, and 381 listed an earlier proposal's steps
    under ``steps_existing``.
    """

    schema = error.schema if isinstance(error.schema, dict) else {}
    allowed = schema.get("properties") or {}
    steps = allowed.get("steps") if isinstance(allowed.get("steps"), dict) else {}
    items = steps.get("items") if isinstance(steps.get("items"), dict) else {}
    step_fields = set(items.get("properties") or ())
    unexpected = [key for key in error.instance if key not in allowed]
    if not unexpected:
        return None
    if not step_fields:
        return ("Read inspect_operation_contract for this operation on the selected target. "
                "Use its declared change fields and check that the operation answers the request.")
    parts = []
    if "source" in unexpected:
        parts.append("source belongs to one step: changes.steps[i].spec.source = {\"from_step\": ..., "
                     "\"output\": \"produced_dataset\"}.")
    per_step = [key for key in unexpected if key != "source" and key in step_fields]
    if per_step:
        parts.append(f"{', '.join(per_step)} belong{'s' if len(per_step) == 1 else ''} to one step: "
                     f"set changes.steps[i].{per_step[0]} on each step that needs it.")
    unknown = any(key != "source" and key not in step_fields for key in unexpected)
    if unknown:
        parts.append(f"changes holds only {', '.join(sorted(allowed))}; steps of an earlier operation are "
                     "not listed again.")
    if "source" in unexpected or unknown:
        parts.append("To read the dataset of an earlier operation's node, set target.node_ref to that node.")
    return " ".join(parts)


def _unexpected_field_help(error, prefix) -> dict[str, Any]:
    """Name the allowed fields and the likely intended one for each unexpected field.

    In the v1.9.1 smoke the model wrote ``dependencies`` and ``required_steps``
    for ``depends_on`` and had to guess again; the allowed names end the guess.
    """

    import difflib

    allowed = sorted((error.schema.get("properties") or {}) if isinstance(error.schema, dict) else ())
    instance = error.instance if isinstance(error.instance, dict) else {}
    unexpected = [key for key in instance if key not in allowed]
    if not allowed or len(allowed) > MAX_ALLOWED_PROPERTIES:
        return {}
    help_: dict[str, Any] = {"allowed_fields": allowed}
    if not error.schema.get("patternProperties"):
        parent = ("arguments", *map(str, prefix), *map(str, error.absolute_path))
        shown, paths_omitted = head(unexpected, MAX_VALIDATION_ERRORS)
        paths = [".".join((*parent, str(key))) for key in shown]
        if len(json.dumps(paths)) <= MAX_VALIDATION_MESSAGE_CHARS:
            help_["unexpected_paths"] = paths
            if paths_omitted:
                help_["unexpected_paths_omitted"] = paths_omitted
    guesses = {key: match[0] for key in unexpected
               if (match := difflib.get_close_matches(str(key), allowed, n=1, cutoff=0.6))
               and match[0] != "model_type"}
    if guesses:
        help_["did_you_mean"] = guesses
    return help_


def _operation_change_example(schema, arguments):
    """Suggest shape only: preserve source/intent and leave opaque options alone."""
    if not isinstance(arguments, dict) or not isinstance(arguments.get("changes"), (dict, str)):
        return None
    try:
        encoded = json.dumps(arguments, ensure_ascii=False, allow_nan=False)
        if len(encoded) > MAX_DECODED_TEXT:
            return None
        example = json.loads(encoded)
    except (TypeError, ValueError):
        return None
    branch = _discriminated_branch(schema, arguments) or schema
    contract = (branch.get("properties") or {}).get("changes")
    if not isinstance(contract, dict):
        return None
    if isinstance(example["changes"], str):
        try:
            decoded = _strict_json(example["changes"])
        except (ValueError, RecursionError):
            return None
        if not isinstance(decoded, dict):
            return None
        example["changes"] = decoded
    def reshape(value, declared):
        selected = _discriminated_branch(declared, value) if isinstance(value, dict) else None
        declared = selected or declared
        if (declared.get("type") == "string" and isinstance(value,dict)
                and set(value) == {"old","new"} and isinstance(value["new"],str)):
            return value["new"]
        if isinstance(value,dict):
            fields = declared.get("properties") or {}
            return {key:reshape(item,fields[key]) if key in fields else item for key,item in value.items()}
        return value
    example["changes"] = reshape(example["changes"],contract)
    if example == arguments or not Draft202012Validator(schema).is_valid(example):
        return None
    return example


def proposal_form_hint(registry, session_id, schema, args, scope, *, workflow=False):
    """Suggest a separate new proposal only after validating it. Never dispatch a repair."""
    operation = "operation.multi_step"
    if (not isinstance(args, dict) or args.get("operation_id", operation) != operation
            or "allowed_operations" in scope and operation not in (scope["allowed_operations"] or ())):
        return None
    if {"source", "intent"} <= args.keys() and "intent" in schema.get("properties", {}):
        extra = args.keys() - {"source", "intent"}
        if extra - {"operation_id", "plan_step_id"}:
            return None
        field = "intent"
    elif workflow and {"changes", "plan_step_id"} <= args.keys():
        extra = {"plan_step_id"}
        field = "changes"
    else:
        return None
    if operation not in _root_operation_ids(schema):
        return None
    if "plan_step_id" in extra:
        check = scope.get("unbound_step")
        if not callable(check) or not check(args["plan_step_id"]):
            return None
    candidate = {k: v for k, v in args.items() if k not in extra}
    patch = [{"op": "remove", "path": "/" + key} for key in sorted(extra)]
    value = candidate[field]
    if isinstance(value, str):
        if len(value) > MAX_VALIDATION_DETAIL_CHARS:
            return None
        try:
            text = value.rstrip()
            closed = _close_open_brackets(text) or text
            if not closed.startswith(text):
                return None
            candidate[field] = _strict_json(closed)
        except (ValueError, RecursionError):
            return None
        patch.append({"op": "replace", "path": "/" + field, "value": candidate[field]})
    if not patch or not Draft202012Validator(schema).is_valid(candidate):
        return None
    detail = {"path": "<root>", "constraint": "oneOf", "unexpected_fields": sorted(extra),
              "message": "Nothing ran. For new work " + ("omit plan_step_id and " if "plan_step_id" in extra else "")
                         + ("send only source and intent" if field == "intent" else "send the workflow")
                         + (" with " + field + " as an object" if isinstance(args[field], str) else "") + "."}
    from ..contracts.common.errors import OperationValidationError
    from ..research_actions import workflow_allowed
    from ..research_orchestration import GoalBindingError, compose_roles, goal_steps, operation_for

    value = candidate[field]
    location = "changes.steps" if field == "changes" else "intent.goals"
    composed = field == "intent" and value.get("design") == "compose"
    try:
        if composed or (field == "changes" and "steps" in value):
            policies = registry.recovery_policies(session_id, scope, operation)
            if policies is None:
                return {"path": "<root>", "message": "Nothing ran. Check access to the operation contract."}
            operations = ([operation_for(g["capability"]) for g in value["goals"]] if composed
                          else [s["operation_id"] for s in value["steps"]])
            if not workflow_allowed(operations, policies):
                return {"path": "<root>", "message": "Nothing ran. Check project permissions for these steps."}
            detail["validation_only"] = True
        if field == "changes" and "steps" in value:
            from .workflow_contracts import validate_workflow_steps
            validate_workflow_steps(value["steps"])
        elif composed:
            goal_steps(value)
    except OperationValidationError as exc:
        if isinstance(exc, GoalBindingError):
            location += f".{exc.index - 1}"
        from ..refusals import refusal_fix

        detail.update(refusal_fix(exc))
        detail.update(path=location, message=detail["message"] + " Fix " + location + ": "
                      + str(exc)[:MAX_VALIDATION_MESSAGE_CHARS])
        if isinstance(exc, GoalBindingError):
            name = value["goals"][exc.index - 1]["capability"]
            fields = compose_roles([name]).get(name)
            if fields and _json_size({**detail, "binding_fields": fields}) < MAX_VALIDATION_DETAIL_CHARS:
                detail["binding_fields"] = fields
        return detail
    detail.update(example_arguments_patch=patch,
                  example_scope="New proposal only. Recheck dataset and bindings. Preflight and approval still apply.")
    return detail if _json_size(detail) < MAX_VALIDATION_DETAIL_CHARS else None


def _operation_envelope_example(schema, arguments):
    """Suggest moving supplied envelope fields out of changes, never new values.

    Keep this separate from normalization: the original call remains refused.
    A compact JSON Patch can explain the correction even when the whole
    request exceeds the feedback budget. Conflicting copies and unknown
    operation inputs cannot be removed to manufacture a valid request.
    """
    if not isinstance(arguments, dict) or not isinstance(arguments.get("changes"), dict):
        return None
    branch = _discriminated_branch(schema, arguments) or schema
    properties = branch.get("properties") or {}
    contract = properties.get("changes") or {}
    if not isinstance(contract, dict) or contract.get("additionalProperties") is not False:
        return None
    misplaced = sorted(set(arguments["changes"]) - set(contract.get("properties") or {}))
    if not misplaced or any(key not in properties or key == "changes" for key in misplaced):
        return None
    example = {**arguments, "changes": dict(arguments["changes"])}
    patch = []
    try:
        for key in misplaced:
            value = example["changes"].pop(key)
            if key == "evidence_refs" and not value:
                return None
            pointer = key.replace("~", "~0").replace("/", "~1")
            if key in example:
                if json.dumps(example[key], sort_keys=True, allow_nan=False) != json.dumps(value, sort_keys=True, allow_nan=False):
                    return None
                patch.append({"op": "remove", "path": f"/changes/{pointer}"})
            else:
                example[key] = value
                patch.append({"op": "move", "from": f"/changes/{pointer}", "path": f"/{pointer}"})
        json.dumps(example, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return None
    if not Draft202012Validator(schema).is_valid(example):
        return None
    return example, patch


def validation_details(schema: dict[str, Any], arguments: Any, *, workflow_reader_schema=None,
                       address_readers: tuple[str, ...] = (), address_snapshot: Any = None) -> list[dict[str, Any]]:
    return _explain_errors(schema, arguments, _specific_validation_errors(schema, arguments),
                           workflow_reader_schema, address_readers, address_snapshot)


def _one_step_workflow(schema: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any] | None:
    """The call with its workflow step as the one step of operation.multi_step, when the schema accepts that form."""
    named, changes = arguments.get("operation_id"), arguments.get("changes")
    if not isinstance(named, str) or not isinstance(changes, dict) or "steps" in changes:
        return None
    step = {"step_id": re.sub(r"[^a-z0-9_]", "_", named.lower()), "operation_id": named, "spec": changes,
            "depends_on": []}
    wrapped = {**{key: value for key, value in arguments.items() if key != "operation_version"},
               "operation_id": "operation.multi_step", "changes": {"steps": [step]}}
    return None if any(Draft202012Validator(schema).iter_errors(wrapped)) else wrapped


def _step_refusal(schema, arguments, reader, scoped):
    from .contract_help import workflow_step_hint

    operation = arguments.get("operation_id")
    if not isinstance(operation, str):
        return
    allowed = _root_operation_ids(schema)
    if not allowed or operation in allowed or not (hint := workflow_step_hint(operation)):
        return
    detail = {"path": "operation_id", "constraint": "enum",
              "message": f"{operation} is a workflow step. Choose a declared top-level operation. Nothing ran."}
    if "operation.multi_step" not in allowed or (reader is None and scoped):
        return [detail]
    if reader is not None:
        fields = reader.get("properties", {})
        if any(name not in fields or not Draft202012Validator(fields[name]).is_valid(value)
               for name, value in hint["arguments_patch"].items()):
            return [detail]
    detail.update(retry_hint=hint, message=(
        f"{operation} is a workflow step. Read inspect_operation_contract with "
        f"operation_id=operation.multi_step and step_operation_ids={json.dumps([operation])}. Nothing ran."))
    details = [detail]
    if wrapped := _one_step_workflow(schema, arguments):
        _offer(details, corrected_arguments=wrapped, message=detail["message"] +
               " Resend corrected_arguments only if you meant a one-step workflow.")
    return details


def _explain_errors(schema, arguments, failures, workflow_reader_schema, address_readers, address_snapshot, *, scoped=False):
    """Explain why arguments failed a tool's schema, in terms the model can act on.

    Without this a rejection is just `invalid_tool_arguments`, and the model can
    only guess. A live DeepSeek run retried `propose_operation` five times and
    never learned that `casts` had been (wrongly) declared a string.

    A `oneOf` union needs care: it reports one root error that says the instance
    "is not valid under any of the given schemas" and echoes the whole payload —
    useless and large. When the union is discriminated by a `const` (as the
    proposal schema is, by `operation_id`), report against that branch alone;
    otherwise fall back to `best_match` over the per-branch errors. Plain
    schemas are the opposite case: their top-level errors are already specific
    and complete, so keep them all rather than dripping one fix per round trip.
    """

    details: list[dict[str, Any]] = []
    additional_required = []
    required_paths = set()
    seen = set()
    errors = sorted(failures,
                    key=lambda pair:[str(p) for p in (*pair[1],*pair[0].absolute_path)])
    if errors and isinstance(arguments, dict):
        if refusal := _step_refusal(schema, arguments, workflow_reader_schema, scoped):
            return refusal
    for error, prefix in errors:
        formatted = _format_validation_error(error, prefix=prefix)
        key = (formatted["path"], formatted["constraint"], formatted["message"])
        if key in seen:
            continue
        seen.add(key)
        if formatted["constraint"] == "required":
            if formatted["path"] in required_paths:
                if len(additional_required) < MAX_VALIDATION_ERRORS:
                    additional_required.append(formatted)
                continue
            required_paths.add(formatted["path"])
        details.append(formatted)
        if len(details) >= MAX_VALIDATION_ERRORS:
            break
    if details and workflow_reader_schema is not None:
        from .refusal_workflow import explain_workflow_envelope
        explain_workflow_envelope(arguments, details, workflow_reader_schema)
    _point_to_inspected_address([*details, *additional_required], address_readers, address_snapshot)
    _name_other_forms(schema, arguments, details)
    _name_operation_outside_a_workflow(arguments, details)
    details = _distinct_details([*details, *additional_required])
    return details[:MAX_VALIDATION_ERRORS]


def _distinct_details(details: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One detail per object missing fields: each missing field's error already lists all of them."""
    seen, kept = set(), []
    for detail in details:
        key = ((detail.get("path"), tuple(detail["missing_fields"]))
               if detail.get("constraint") == "required" and detail.get("missing_fields")
               else json.dumps(detail, sort_keys=True, default=str))
        if key not in seen:
            seen.add(key)
            kept.append(detail)
    return kept


ADDRESS_FIELDS = frozenset({"run_id", "node_ref", "active_head_run_id", "context_version", "context_fingerprint",
                            "owner_resolution", "target", "preconditions"})
READER_ADDRESS_FIELDS = ADDRESS_FIELDS | frozenset({"op_node_id", "owner_run_id", "node_id"})
RECEIPT_ID_FIELDS = frozenset({"operation_record_id", "artifact_id"})
ADDRESS_READERS = ("inspect_node_context", "inspect_data_schema")


def _name_other_forms(schema: dict[str, Any], arguments: Any, details: list[dict[str, Any]]) -> None:
    """A top-level field that belongs only to another form of the call is named with that form."""
    branches = [branch for branch in (schema.get("oneOf") or ()) if isinstance(branch, dict)]
    if not branches or not isinstance(arguments, dict):
        return
    for detail in details:
        if detail.get("constraint") != "additionalProperties" or detail.get("path") != "<root>":
            continue
        allowed = set(detail.get("allowed_fields") or ())
        forms = {}
        for key in sorted(set(arguments) - allowed):
            owners = [branch for branch in branches if key in (branch.get("properties") or {})]
            if owners and all(set(branch.get("properties") or {}) <= {key, *branch.get("required", ())}
                              for branch in owners):
                forms[key] = sorted({field for branch in owners for field in branch.get("required", ())})
        if forms:
            detail["other_forms"] = forms
            bare = all(not isinstance(arguments[key], (dict, list)) for key in arguments if key not in forms)
            detail["message"] = str(detail.get("message", "")) + " " + " ".join(
                (f"{key} belongs to another form of this call: to use it, send only {', '.join(fields)}; "
                 f"otherwise remove {key} and send this form in full." if bare else
                 f"{key} belongs to another form of this call, sent with only {', '.join(fields)}; "
                 f"remove {key} from this one.") for key, fields in forms.items())


def _point_to_inspected_address(details: list[dict[str, Any]], readers: tuple[str, ...],
                                address: Any = None) -> None:
    """A call that misses a node address field is told which offered read already holds the exact values.

    ``address`` is that read's ``inspected_address`` (or a callable returning it): printed, never applied,
    so the model copies the values instead of searching a bounded reader result for them.
    """
    if not readers:
        return
    for detail in details:
        if detail.get("constraint") != "required" or "retry_hint" in detail:
            continue
        top = str(detail.get("path") or "").split(".", 1)[0]
        missing = set(detail.get("missing_fields") or ())
        if not missing and top == "<root>":
            continue
        wanted = missing if top == "<root>" else {top, *missing}
        if not wanted or not wanted <= READER_ADDRESS_FIELDS | RECEIPT_ID_FIELDS:
            continue
        pieces = []
        if wanted & READER_ADDRESS_FIELDS:
            pieces.append("copy inspected_address (its target, preconditions and node identity, unchanged) from your "
                          "latest " + " or ".join(readers) + " result for the node this call changes")
        if wanted & RECEIPT_ID_FIELDS:
            pieces.append("copy " + ", ".join(sorted(wanted & RECEIPT_ID_FIELDS))
                          + " from inspect_completed_operations, which lists this node's completed operations")
        hint = " then ".join(pieces) + ", then resubmit."
        values = _address_values(address, wanted)
        detail["retry_hint"] = hint + (f" In that result they are: {values}." if values else "")
        return


def _address_values(address: Any, wanted: set[str]) -> str:
    """The named fields' current values as the reader returned them, bounded, or an empty string."""
    if callable(address):
        address = address()
    if not isinstance(address, Mapping):
        return ""
    target = address.get("target") if isinstance(address.get("target"), Mapping) else {}
    preconditions = address.get("preconditions") if isinstance(address.get("preconditions"), Mapping) else {}
    shown: dict[str, Any] = {}
    for field in sorted(wanted):
        if field in {"target", "preconditions"}:
            shown.update({key: value for key, value in
                          (target.items() if field == "target" else preconditions.items()) if isinstance(value, str)})
        elif isinstance(target.get(field), str):
            shown[field] = target[field]
        elif isinstance(preconditions.get(field), str):
            shown[field] = preconditions[field]
    if not shown or sum(len(str(value)) for value in shown.values()) > 400:
        return ""
    return json.dumps(shown, ensure_ascii=False, sort_keys=True)


def _name_operation_outside_a_workflow(arguments: Any, details: list[dict[str, Any]]) -> None:
    """A rerun operation put inside a workflow's steps is named as the call that runs it instead.

    The step enum lists a hundred operations the Agent has already read; naming that value as
    "not one of" them says nothing about the one call that would work (model.rerun at
    changes.steps.5, recorded rounds 2026-12-07).
    """
    from .operation_definitions import is_rerun_operation

    for detail in details:
        if detail.get("constraint") != "enum" or detail.get("retry_hint"):
            continue
        if not re.fullmatch(r"changes\.steps\.\d+\.operation_id", str(detail.get("path") or "")):
            continue
        value: Any = arguments
        for part in str(detail["path"]).split("."):
            if isinstance(value, dict):
                value = value.get(part)
            elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            else:
                value = None
            if value is None:
                break
        if not is_rerun_operation(value):
            continue
        detail["retry_hint"] = (
            f"{value} is not a workflow step: it reruns an existing model node. Propose it on its own, with "
            f"operation_id={value} and no changes.steps.")


def _root_operation_ids(schema: dict[str, Any]) -> set[str]:
    if not isinstance(schema, dict):
        return set()
    declaration = (schema.get("properties") or {}).get("operation_id") or {}
    if not isinstance(declaration, dict):
        declaration = {}
    values = {value for value in declaration.get("enum", ()) if isinstance(value, str)}
    if isinstance(declaration.get("const"), str):
        values.add(declaration["const"])
    for branch in [*schema.get("oneOf", []), *schema.get("anyOf", [])]:
        values.update(_root_operation_ids(branch))
    return values


def _plan_retry(details, failures):
    groups = {}
    for error, prefix in failures:
        if error.validator == "required":
            parsed = _format_validation_error(error, prefix=prefix)
            if fields := tuple(parsed.get("missing_fields", ())):
                groups.setdefault(fields, set()).add(parsed["path"])
    if groups:
        missing = {", ".join(fields): sorted(paths) for fields, paths in groups.items()}
        hint = "Resend the whole plan with all steps and corrections together. A new plan needs question and steps."
        _offer(details, guidance=hint, missing_by_field=missing)
        if "guidance" not in details[0]:
            summary = {"path": "<root>", "message": hint, "missing_by_field": missing}
            if len(json.dumps(summary)) < MAX_VALIDATION_DETAIL_CHARS:
                details[-1] = summary
            else:
                _offer(details, guidance=hint)
    for detail in details:
        if (detail.get("constraint") == "additionalProperties"
                and re.fullmatch(r"steps\.\d+", detail.get("path", ""))
                and (allowed := detail.get("allowed_fields"))):
            hint = {
                "tool_id": "update_plan", "allowed_step_fields": allowed,
                "message": "Returned Plan steps include server-owned audit metadata. Explicitly resubmit "
                           "only allowed_step_fields; this change was not saved. Keep statistical labels "
                           "and execution receipts server-owned.",
            }
            if len(json.dumps({**detail, "retry_hint": hint}, allow_nan=False)) < MAX_VALIDATION_DETAIL_CHARS:
                detail["retry_hint"] = hint

def _explain_text_values(details, definition, arguments, submitted, tool_id):
    for detail in details:
        if not (detail.get("expected_type") in ("object", "array")
                and detail.get("actual_type") == "string"):
            continue
        path = str(detail.get("path") or "")
        value = arguments.get(path) if isinstance(arguments, dict) and path and path != "<root>" else None
        if not isinstance(value, str):
            continue
        problem = _json_text_problem(value)
        if not problem:
            continue
        detail.update(problem)
        where = f"{path}: broken JSON at char {problem['text_breaks_at']}"
        if "text_expected_close" in problem:
            unclosed = "object" if problem["text_expected_close"] == "}" else "array"
            where += (f": {problem['text_found']!r} comes before the {unclosed} opened last "
                      f"is closed; write {problem['text_expected_close']!r} first")
        elif "text_ends_open" in problem:
            where += f": the text ends before it closes; it still needs {problem['text_ends_open']!r} at the end"
        elif "text_surplus_closers" in problem:
            where += (f": the text is complete before char {problem['text_breaks_at']}; delete the surplus "
                      f"{problem['text_surplus_closers']!r} from there")
        kind = detail["expected_type"]
        attributed = (path == "changes" and tool_id == "run_operation"
                      and isinstance(submitted, dict) and isinstance(submitted.get(path), str))
        rest = (("The caller supplied the string; the operation was not executed; the server did not "
                 "convert an object to string. Use an object at arguments.changes; see "
                 "inspect_operation_contract.") if attributed else
                (f"The call was not executed: send {path} as a JSON {kind}, not as text. The text you sent "
                 "ends before its own JSON does."))
        short_rest = (f"Use an object at arguments.changes; the operation was not executed." if attributed
                      else f"Send {path} as a JSON {kind}; the call was not executed.")
        candidates = (f"{where} near {problem['text_before_break'][-12:]!r}. {rest}",
                      f"{where}. {rest}", f"{where}. {short_rest}")
        detail["message"] = next((text for text in candidates
                                  if len(text) <= MAX_VALIDATION_MESSAGE_CHARS), candidates[-1])
        hint = (_changes_delimiter_hint(definition.input_schema, arguments, problem, definition.normalize)
                if path == "changes" else None)
        if hint:
            detail.pop("text_before_break", None)
            if "text_object_open_at" in hint:
                for key in ("text_expected_close", "text_found", "text_ends_open"):
                    detail.pop(key, None)
                detail["text_breaks_at"] = hint["text_object_open_at"]
                where = (f"{path}: broken JSON at char {hint['text_object_open_at']}: an object is still open "
                         "where the next value starts; close it before that comma")
            detail["message"] = f"{where}. {short_rest}"
            offered = next((choice for choice in (hint, _edits_only(hint)) if choice and len(json.dumps(
                {**detail, **choice}, allow_nan=False)) < MAX_VALIDATION_DETAIL_CHARS), None)
            if offered is not None:
                detail.update(offered)
                return [detail]
    broken = {detail.get("path") for detail in details if "text_breaks_at" in detail}
    details = [detail for detail in details if "text_breaks_at" in detail or detail.get("path") not in broken
               or detail.get("constraint") not in ("oneOf", "anyOf")] or details
    return details


_EXAMPLE_SCOPE = ("Schema-only format suggestion; not executed. Correct the arguments and resubmit. "
                  "Normal source, method preflight and approval still apply.")


def _offer(details, **extra):
    illustrated = {**details[0], **extra}
    if len(json.dumps(illustrated, allow_nan=False)) < MAX_VALIDATION_DETAIL_CHARS:
        details[0] = illustrated


def _offer_examples(details, schema, arguments, failures, tool_id):
    envelope = _operation_envelope_example(schema, arguments)
    if envelope is not None:
        example, patch = envelope
        _offer(details, example_arguments_patch=patch, example_scope=_EXAMPLE_SCOPE)
    else:
        example = _operation_change_example(schema, arguments)
    if example is not None:
        _offer(details, example_arguments=example, example_scope=_EXAMPLE_SCOPE)
    if any("example_arguments_patch" in detail for detail in details):
        return details
    repair = argument_repair(schema, arguments, failures=failures)
    if not repair:
        return details
    if tool_id == "run_operation":
        declared = schema.get("properties", {})
        removed = sorted(e["path"][1:] for e in repair if e["op"] == "remove" and e["path"][1:] in declared)
        if removed:
            kept = sorted(key for key in arguments if key not in removed)
            return [{"path": "<root>", "constraint": "oneOf",
                     "message": f"Nothing ran. Conflicting proposal forms: {', '.join(removed)} cannot be "
                                f"sent with {', '.join(kept)}. Send one form whole: leave out "
                                f"{', '.join(removed)}, or resend the other form with all its fields. "
                                "Preserve requested preflight, operation and bound references."}]
    _offer(details, example_arguments_patch=repair, example_scope=ARGUMENT_REPAIR_SCOPE)
    return details


def explain_rejection(registry, definition, tool_call, submitted, arguments, failures, *,
                      reader_schema, session_id, metadata):
    tool_id = definition.tool_id
    schema = definition.input_schema
    scope = metadata or {}
    if tool_id == "run_operation":
        if hint := proposal_form_hint(registry, session_id, schema, tool_call.get("arguments"), scope):
            return [hint]
        if isinstance(arguments, dict) and "intent" in arguments:
            if hint := registry._design_error(schema, arguments, session_id, metadata, reader_schema):
                return [hint]
    offered = scope.get("request_tool_names")
    readers = tuple(name for name in ADDRESS_READERS
                    if registry.is_read_only(name) and (offered is None or name in offered))
    details = _explain_errors(schema, arguments, failures, reader_schema, readers, scope.get("address_snapshot"),
                              scoped="request_tool_names" in scope or "allowed_operations" in scope)
    if not details:
        return [{"path": "<root>", "message": "Correct the submitted arguments against the current schema."}]
    if tool_id == "update_plan":
        _plan_retry(details, failures)
    details = _explain_text_values(details, definition, arguments, submitted, tool_id)
    return _offer_examples(details, schema, arguments, failures, tool_id)
