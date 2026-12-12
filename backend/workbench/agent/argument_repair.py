"""The smallest unambiguous change that makes refused tool arguments valid: offered, never applied.

A refused call costs a whole request, and most refusals in the lane rounds were shape faults with one
reading: a field the tool does not take anywhere, a single object sent inside a list, a list member sent
bare, JSON sent as text, a null for an optional field that takes no null, or a reference form's field sent
beside bare scalars of the full form. The patch is returned only when applying all of it makes the call valid
against the tool's own schema; anything with two readings (an enum value, a field misplaced from another
level) gets no patch, so the model still decides what it meant.
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

MAX_REPAIRS = 6
MAX_DECODED_TEXT = 4000


def argument_repair(schema: dict[str, Any], arguments: Any, *, failures=None) -> list[dict[str, Any]] | None:
    """JSON Patch operations that make ``arguments`` valid, or ``None`` when no unambiguous repair exists."""

    from .tools import _specific_validation_errors

    if not isinstance(arguments, dict):
        return None
    errors = list(_specific_validation_errors(schema, arguments)) if failures is None else failures
    if not errors:
        return None
    closed = _closed_form(schema, arguments)
    if closed:
        return closed
    fixed = arguments
    patch = []
    named = None
    for _ in range(MAX_REPAIRS):
        if not errors:
            return patch or None
        if named is None and any(error.validator == "additionalProperties" for error, _ in errors):
            named = _property_names(schema)
        edits = next((found for error, prefix in errors
                      if (found := _repair(error, [*prefix, *error.absolute_path], named))), None)
        if not edits:
            return None
        if fixed is arguments:
            fixed = deepcopy(arguments)
        for edit in edits:
            _apply(fixed, edit)
        patch.extend(edits)
        errors = list(_specific_validation_errors(schema, fixed))
    return None


def _closed_form(schema: dict[str, Any], arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """Removals that land a call in the one reference form whose every field it already sends.

    A form such as {plan_step_id} runs something already prepared; a call that sends its field beside bare
    scalars of the full form (operation_id, operation_version) has only that reading. A call that also sends
    structured content (target, changes) may mean a new proposal, so it gets no removal here.
    """

    from jsonschema import Draft202012Validator

    found = []
    for branch in schema.get("oneOf") or ():
        if not isinstance(branch, dict):
            continue
        properties = set(branch.get("properties") or ())
        required = set(branch.get("required") or ())
        if not required or properties - required or not required <= set(arguments):
            continue
        extra = sorted(set(arguments) - properties)
        if not extra or any(isinstance(arguments[key], (dict, list)) for key in extra):
            continue
        if Draft202012Validator(schema).is_valid({key: arguments[key] for key in required}):
            found.append([{"op": "remove", "path": _pointer([key])} for key in extra])
    return found[0] if len(found) == 1 else []


def _repair(error, path, named):
    if error.validator == 'additionalProperties' and isinstance(error.instance, dict):
        schema = error.schema if isinstance(error.schema, dict) else {}
        if schema.get('patternProperties'):
            return None
        allowed = set(schema.get('properties') or {})
        extras = [key for key in error.instance if key not in allowed]
        if not extras or len(extras) == len(error.instance) or any(key in named for key in extras):
            return None
        return [{'op': 'remove', 'path': _pointer([*path, key])} for key in extras]
    if error.validator == 'type' and path:
        expected = error.validator_value if isinstance(error.validator_value, list) else [error.validator_value]
        value = error.instance
        if value is None and 'null' not in expected and isinstance(path[-1], str):
            return [{'op': 'remove', 'path': _pointer(path)}]
        if 'object' in expected and isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
            return [{'op': 'replace', 'path': _pointer(path), 'value': value[0]}]
        if 'array' in expected and isinstance(value, dict):
            return [{'op': 'replace', 'path': _pointer(path), 'value': [value]}]
        if isinstance(value, str) and ('object' in expected or 'array' in expected):
            if len(value) > MAX_DECODED_TEXT:
                return None
            try:
                decoded = _suggested_container(value)
            except (ValueError, OverflowError, RecursionError):
                return None
            if isinstance(decoded, dict) and 'object' in expected or isinstance(decoded, list) and 'array' in expected:
                return [{'op': 'replace', 'path': _pointer(path), 'value': decoded}]
    return None


def _suggested_container(text: str) -> Any:
    from .tools import _strict_json

    try:
        return _strict_json(text)
    except json.JSONDecodeError as error:
        suffix = text[error.pos:].strip()
        if error.msg != "Extra data" or suffix not in ("]", "}"):
            raise
        return _strict_json(text.rstrip().removesuffix(suffix))


def _property_names(schema: Any, found: set[str] | None = None) -> set[str]:
    """Every field name the schema declares anywhere, so a misplaced field is never offered for removal."""

    found = set() if found is None else found
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key == 'properties' and isinstance(value, dict):
                found.update(value)
            _property_names(value, found)
    elif isinstance(schema, list):
        for value in schema:
            _property_names(value, found)
    return found


def _pointer(path) -> str:
    return '/' + '/'.join(str(part).replace('~', '~0').replace('/', '~1') for part in path)


def _apply(document, edit):
    parts = [part.replace('~1', '/').replace('~0', '~') for part in edit['path'].removeprefix('/').split('/')]
    parent = document
    for part in parts[:-1]:
        parent = parent[int(part)] if isinstance(parent, list) else parent[part]
    last = int(parts[-1]) if isinstance(parent, list) else parts[-1]
    if edit['op'] == 'remove':
        del parent[last]
    else:
        parent[last] = deepcopy(edit['value'])
