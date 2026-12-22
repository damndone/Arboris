"""Normalize the declared argument forms and return the errors of the final validation pass."""
from __future__ import annotations

import json
import re
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from ..canonical import load_request_json as _strict_json
from ..contracts.common.field_semantics import declared_types, schema_branches
from ..research_contracts import binding_note as tool_note


MAX_DECODED_TEXT = 4000


class ToolVisibleError(ValueError):
    """An error whose message is written for the model, not for a log.

    A tool failure normally surfaces only its exception class name, which is
    right for internal faults: a model can do nothing with a stack detail and
    should not see one. But a *refusal* — "this patch is illegal, here is the
    code" — is useless unless the model reads it. A live DeepSeek turn proved
    the cost: the pack refused an auto-mode patch with a specific code, the
    model received the bare string "ValueError", and it burned its remaining
    steps guessing before the turn died. Raise this when the message is the
    actionable part.
    """


class ToolPermissionError(ToolVisibleError):
    """Expose the policy decision separately from an invalid argument."""

    def __init__(self, message, *, denied=True):
        super().__init__(message)
        self.code = "permission_denied" if denied else "permission_required"


def _discriminated_branch(schema: dict[str, Any], instance: Any) -> dict[str, Any] | None:
    """Find the `oneOf` branch the caller meant, via its `const` discriminator.

    `best_match` cannot do this: it ranks errors by a heuristic with no notion
    of a discriminator, so for a `data.columns.cast` proposal it happily
    surfaced model.rerun's "'node_hash' is a required property" — advice for the
    wrong operation entirely. Telling a caller to add a field that does not
    belong to what it is doing is worse than saying nothing.
    """

    branches = schema.get("oneOf")
    if not isinstance(branches, list) or not isinstance(instance, dict):
        return None
    constants = [(branch, {key: spec['const'] for key, spec in (branch.get('properties') or {}).items()
                          if isinstance(spec, dict) and 'const' in spec})
                 for branch in branches if isinstance(branch, dict)]

    def matches_const(key, value):
        if isinstance(value, str):
            return instance.get(key) == value
        return key in instance and Draft202012Validator({"const": value}).is_valid(instance[key])

    complete = [branch for branch, values in constants if values and
                all(matches_const(k, v) for k, v in values.items())]
    if complete:
        return complete[0] if len(complete) == 1 else None
    identities = {key for _, values in constants for key in values
                  if len({json.dumps(values[key], sort_keys=True) for _, values in constants if key in values}) > 1}
    matches = [branch for branch, values in constants
               if any(matches_const(key, values[key]) for key in identities & values.keys())
               and all(key not in instance or matches_const(key, values[key]) for key in identities & values.keys())]
    if len(matches) == 1:
        return matches[0]
    if not any(values for _, values in constants):
        scored = [(len(set(instance) & set(branch.get("properties") or {})), branch)
                  for branch in branches if isinstance(branch, dict)]
        best = max((score for score,_ in scored), default=0)
        matches = [branch for score,branch in scored if score == best and score > 0]
        if len(matches) == 1:
            return matches[0]
    return None


def _specific_validation_errors(schema, arguments):
    return _selected_errors(Draft202012Validator(schema).iter_errors(arguments))


def _selected_errors(errors):
    """Select explanations only within failed unions, preserving every enclosing constraint."""

    def relevant(error):
        if error.validator == "oneOf" and error.context:
            selected = _discriminated_branch(error.schema, error.instance)
            if selected is not None:
                index = next(i for i, branch in enumerate(error.validator_value) if branch is selected)
                children = [child for child in error.context if child.schema_path and child.schema_path[0] == index]
                if children:
                    for child in children:
                        yield from relevant(child)
                    return
        yield best_match(error.context) if error.context else error, ()

    for error in errors:
        yield from relevant(error)


_READ_IDENTITY_FIELDS = frozenset({"active_head_run_id", "op_node_id", "owner_run_id"})


def _validate_arguments(schema, arguments):
    """Reuse the complete validation result unless normalization changed the input."""
    validator = Draft202012Validator(schema)
    errors = list(validator.iter_errors(arguments))
    if not errors or not isinstance(arguments, dict):
        return arguments, list(_selected_errors(errors))
    repaired = _wrap_single_strings(arguments, errors)
    if repaired is not arguments:
        errors = validator.iter_errors(repaired)
    return repaired, list(_selected_errors(errors))


def _wrap_single_strings(arguments: dict[str, Any], errors) -> dict[str, Any]:
    """Wrap a plain scalar only at an unambiguous string-list field."""
    from copy import deepcopy

    wrapped, paths = None, []
    for error in errors:
        items = error.schema.get("items") if isinstance(error.schema, dict) else None
        if (error.validator == "type" and error.validator_value == "array" and isinstance(error.instance, str)
                and not error.instance.lstrip().startswith(("{", "["))
                and isinstance(items, dict) and items.get("type") == "string"
                and not any(part in {"oneOf", "anyOf"} for part in error.schema_path)):
            wrapped = wrapped if wrapped is not None else deepcopy(arguments)
            target = wrapped
            path = list(error.absolute_path)
            for key in path[:-1]:
                target = target[key]
            if path:
                target[path[-1]] = [error.instance]
                paths.append(".".join(map(str, path)))
    if wrapped is None:
        return arguments
    tool_note(f"{', '.join(paths)} takes a list; the single value was used as a one-item list.")
    return wrapped


_MARKER = re.compile(r"</?(?:tool_sep|arg_key|arg_value)(?::[^>]*)?>")
_LEAKED_VALUE = re.compile(r"<arg_value(?::[^>]*)?>(.*?)</arg_value(?::[^>]*)?>", re.S)


def _split_leaked_markers(arguments: dict[str, Any]) -> dict[str, Any]:
    """Split complete tool markup only when every value has one unoccupied field name."""
    repaired, split = dict(arguments), []
    for key, last in arguments.items():
        if not isinstance(key, str) or not _MARKER.search(key):
            continue
        values = _LEAKED_VALUE.findall(key)
        names = [part.strip() for part in _MARKER.split(_LEAKED_VALUE.sub("", key)) if part.strip()]
        if (len(names) != len(values) + 1 or not all(name.isidentifier() for name in names)
                or len(set(names)) != len(names) or any(name in repaired for name in names)):
            continue
        del repaired[key]
        repaired.update((name, value.strip() if isinstance(value, str) and len(value) <= MAX_DECODED_TEXT else value)
                        for name, value in zip(names, [*values, last]))
        split.extend(names)
    if split:
        tool_note("arguments " + ", ".join(split) + " arrived inside tool-call markup in one field name; split into "
                  "separate fields. Send each argument as its own JSON field.")
    return repaired


def _decode_encoded_fields(definition: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    """Decode bounded, unambiguous containers only where every declaration excludes strings."""
    schema = definition.input_schema
    declared: dict[str, list[dict[str, Any]]] = {}
    for branch in schema_branches(schema):
        for name, field_schema in (branch.get("properties") or {}).items():
            declared.setdefault(name, []).append(field_schema)
    decoded = dict(arguments)
    for name, value in arguments.items():
        schemas = declared.get(name)
        if (not schemas or not isinstance(value, str) or len(value) > MAX_DECODED_TEXT
                or not value.lstrip().startswith(("{", "["))):
            continue
        declarations = [declared_types(item) for item in schemas]
        kinds = set().union(*declarations)
        if not all(declarations) or "string" in kinds or not kinds & {"object", "array"}:
            continue
        try:
            parsed = _strict_json(value)
        except (ValueError, RecursionError):
            continue
        if (isinstance(parsed, dict) and "object" in kinds) or (isinstance(parsed, list) and "array" in kinds):
            decoded[name] = parsed
            tool_note(f"{name} arrived as JSON text; read as the {type(parsed).__name__} it encodes. "
                      "Send it as a JSON value, not a string.")
    return decoded


COORDINATE_SYNONYMS: tuple[tuple[str, ...], ...] = (("owner_run_id", "run_id"), ("op_node_id", "node_id", "node_ref"))


def _rename_coordinate_synonyms(definition: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    """A coordinate sent under another name of the same coordinate is renamed to the one the tool declares.

    Only when the tool declares exactly one name of the group and the call does not already give it.
    """
    properties = set(definition.input_schema.get("properties") or {})
    renamed = dict(arguments)
    for names in COORDINATE_SYNONYMS:
        declared = [name for name in names if name in properties]
        if len(declared) != 1 or declared[0] in renamed:
            continue
        given = [name for name in names if name in renamed and isinstance(renamed[name], str) and renamed[name]]
        if len(given) != 1:
            continue
        renamed[declared[0]] = renamed.pop(given[0])
        tool_note(f"{definition.tool_id} names this coordinate {declared[0]}; used {given[0]} as {declared[0]}.")
    return renamed


def _liftable_names(forms, key):
    """At least one closed inner object must share an outer form, and no inner form may claim the name."""
    outer, inner = set(), set()
    for form in forms:
        fields = form["properties"]
        if key not in fields:
            continue
        branches = [branch for branch in schema_branches(fields[key])
                    if isinstance(branch.get("properties"), dict) and branch["properties"]]
        for branch in branches:
            inner.update(branch["properties"])
        if branches and all(branch.get("additionalProperties") is False for branch in branches):
            outer.update(fields)
    return outer - inner


def _lift_misplaced_fields(definition: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    """A field of the call written inside one of its object arguments, whose schema is closed and declares no field
    of that name, is moved beside it with a note.

    W0 dev18-ask on 90fcbe68 (2026-12-13): method_choice_reasons and target written inside changes were refused
    as unexpected properties. Only when the call does not already give the field and exactly one argument holds it.
    """
    top = [branch for branch in schema_branches(definition.input_schema) if isinstance(branch.get("properties"), dict)]
    declared = {name for branch in top for name in branch["properties"]}
    lifted, moved = dict(arguments), []
    containers = {}
    for name in sorted(declared - set(arguments)):
        holders = []
        for key, value in arguments.items():
            if not isinstance(value, dict) or name not in value or value[name] in (None, "", [], {}):
                continue
            if key not in containers:
                containers[key] = _liftable_names(top, key)
            if name in containers[key]:
                holders.append(key)
        if len(holders) == 1:
            holder = holders[0]
            if lifted[holder] is arguments[holder]:
                lifted[holder] = dict(arguments[holder])
            lifted[name] = lifted[holder].pop(name)
            moved.append(f"{holder}.{name}")
    if moved:
        tool_note(f"{', '.join(moved)} {'is a field' if len(moved) == 1 else 'are fields'} of the call, not of the "
                  "object it was written in; moved beside it.")
    return lifted


def _admits_null(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return True
    branches = [schema.get(keyword) for keyword in ("oneOf", "anyOf") if schema.get(keyword)]
    if branches:
        return any(_admits_null(branch) for group in branches for branch in group)
    if "const" in schema:
        return schema["const"] is None
    if "enum" in schema:
        return None in schema["enum"]
    kind = schema.get("type")
    return kind is None or kind == "null" or (isinstance(kind, list) and "null" in kind)


def _without_nulls(schemas: list[Any], value: Any, path: str, dropped: list[str]) -> Any:
    """Null for a field no schema lets be null means the field was not given."""
    if isinstance(value, list):
        items = [branch.get("items") for schema in schemas for branch in schema_branches(schema)
                 if isinstance(branch.get("items"), dict)]
        return [_without_nulls(items, item, f"{path}[{index}]", dropped) for index, item in enumerate(value)] \
            if items else value
    if not isinstance(value, dict) or not any(item is None or isinstance(item, (dict, list)) for item in value.values()):
        return value
    fields = {}
    for schema in schemas:
        for branch in schema_branches(schema):
            properties = branch.get("properties")
            if isinstance(properties, dict):
                for key in properties.keys() & value.keys():
                    fields.setdefault(key, []).append(properties[key])
    kept: dict[str, Any] = {}
    for key, item in value.items():
        declared = fields.get(key)
        name = f"{path}.{key}" if path else str(key)
        if item is None and declared and not any(_admits_null(field) for field in declared):
            dropped.append(name)
            continue
        kept[key] = _without_nulls(declared, item, name, dropped) if declared else item
    return kept


def _drop_undeclared_nulls(definition: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    """A field sent as null where its schema never takes null is read as not given.

    playbook: null beside steps was refused as sending both (4 of 44 refusals in the replay of 22ee4cf2,
    10 in the live audit), although the description says neither takes null. A required field dropped
    this way is then refused as missing, which names the field.
    """
    dropped: list[str] = []
    cleaned = _without_nulls([definition.input_schema], arguments, "", dropped)
    if not dropped:
        return arguments
    tool_note(f"{', '.join(dropped)} {'was' if len(dropped) == 1 else 'were'} null, which this field never takes; "
              "read as not given. Leave out a field you do not set.")
    return cleaned


def _clamp_read_counts(definition: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    """A read asking for more items than the tool returns at once gets as many as it returns.

    show_dataset_rows was refused 35 times in the live audit for a limit above 50. Only tools without side
    effects, and only integer fields with a declared maximum; the note says what was returned.
    """
    if definition.side_effect != "none":
        return arguments
    properties = definition.input_schema.get("properties") or {}
    clamped = dict(arguments)
    for name, value in arguments.items():
        field = properties.get(name)
        if (isinstance(field, dict) and field.get("type") == "integer" and isinstance(field.get("maximum"), int)
                and isinstance(value, int) and not isinstance(value, bool) and value > field["maximum"]):
            clamped[name] = field["maximum"]
            tool_note(f"{name} {value} is above this tool's maximum {field['maximum']}; read {field['maximum']}. "
                      "Read the rest with a further call.")
    return clamped


def _drop_unused_read_identity(definition: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    schema = definition.input_schema
    if definition.side_effect != "none" or schema.get("additionalProperties") is not False:
        return arguments
    properties = set(schema.get("properties") or {})
    unused = sorted(set(arguments) & _READ_IDENTITY_FIELDS - properties)
    if not unused:
        return arguments
    tool_note(f"{definition.tool_id} takes no {', '.join(unused)}; ignored.")
    return {key: value for key, value in arguments.items() if key not in unused}


def prepare_arguments(definition, arguments):
    if not isinstance(arguments, dict):
        return arguments, arguments
    submitted = _decode_encoded_fields(definition, _split_leaked_markers(arguments))
    prepared = _rename_coordinate_synonyms(definition, submitted)
    prepared = _lift_misplaced_fields(definition, prepared)
    prepared = _drop_unused_read_identity(definition, prepared)
    prepared = _clamp_read_counts(definition, _drop_undeclared_nulls(definition, prepared))
    return submitted, prepared
