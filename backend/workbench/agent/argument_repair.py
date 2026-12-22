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

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from ..canonical import load_request_json as _strict_json
from ..research_contracts import binding_notes as _TOOL_NOTES
from .tool_arguments import MAX_DECODED_TEXT, ToolVisibleError, _specific_validation_errors

MAX_REPAIRS = 6


def argument_repair(schema: dict[str, Any], arguments: Any, *, failures=None) -> list[dict[str, Any]] | None:
    """JSON Patch operations that make ``arguments`` valid, or ``None`` when no unambiguous repair exists."""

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


def _bracket_scan(text: str) -> tuple[list[str], int | None]:
    """The brackets still open at the end of JSON text, and where a closing bracket first fails to match."""
    closing = {"{": "}", "[": "]"}
    open_brackets: list[str] = []
    in_string = escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in closing:
            open_brackets.append(char)
        elif char in "}]":
            if not open_brackets or closing[open_brackets[-1]] != char:
                return open_brackets, index
            open_brackets.pop()
    return (["unterminated string"] if in_string else open_brackets), None


MAX_INSERTED_CLOSERS = 8


def _insert_single_missing_closers(text: str) -> str:
    """Insert a closing bracket where exactly one is missing before a closer that matches the bracket beneath.

    With one bracket missing, every earlier place would leave its remaining members inside the
    enclosing container of the other kind, which no JSON parses; the break is its only place. With
    two or more missing, members could belong to either level, and right after an opening bracket or
    a separator closing would invent an empty value, so the text is left as it is.
    """
    closing = {"{": "}", "[": "]"}
    for _ in range(MAX_INSERTED_CLOSERS):
        open_brackets, mismatch = _bracket_scan(text)
        if mismatch is None:
            return text
        before = str(text)[:mismatch].rstrip()
        if (len(open_brackets) < 2 or closing[open_brackets[-2]] != text[mismatch]
                or not before or before[-1] in "{[,:"):
            return text
        text = str(text)[:mismatch] + closing[open_brackets[-1]] + text[mismatch:]
    return text


def _close_open_brackets(text: str) -> str | None:
    """Text complete but for closing brackets has one way to close; anything else has no repair.

    Ending on an opening bracket or a separator means the text was cut, and closing it would invent
    an empty plan. It must end on a finished value.
    """
    stripped = _insert_single_missing_closers(text.rstrip())
    open_brackets, mismatch = _bracket_scan(stripped)
    inserted = stripped != text.rstrip()
    if (mismatch is not None or not (open_brackets or inserted) or open_brackets == ["unterminated string"]
            or stripped[-1] in "{[,:"):
        return None
    return stripped + "".join("}" if bracket == "{" else "]" for bracket in reversed(open_brackets))


_JSON_WHITESPACE = " \t\r\n"


def _parses(text: str) -> bool:
    """Whether text is one complete JSON value."""
    try:
        _strict_json(text)
    except (ValueError, RecursionError):
        return False
    return True


def _json_text_problem(text: str) -> dict[str, Any]:
    """Where JSON text breaks, so a model can correct it instead of resending it blind."""
    open_brackets, mismatch = _bracket_scan(text)
    position = mismatch
    if position is None:
        try:
            _strict_json(text)
            return {}
        except (ValueError, RecursionError) as exc:
            position = getattr(exc, "pos", 0)
    problem = {"text_breaks_at": position, "text_before_break": text[max(0, position - 40):position + 1]}
    if mismatch is not None and open_brackets:
        problem["text_expected_close"] = "}" if open_brackets[-1] == "{" else "]"
        problem["text_found"] = text[mismatch]
    elif mismatch is not None and not str(text)[mismatch:].strip("]}" + _JSON_WHITESPACE) \
            and _parses(str(text)[:mismatch]):
        problem["text_surplus_closers"] = str(text)[mismatch:].strip(_JSON_WHITESPACE)
    elif (mismatch is None and open_brackets and "unterminated string" not in open_brackets
          and position >= len(text.rstrip()) and text.rstrip()[-1:] not in tuple("{[,:")):
        problem["text_ends_open"] = "".join("}" if bracket == "{" else "]" for bracket in reversed(open_brackets))
    return problem


def _closer_run_hint(text, index, accepted, still_refused):
    """The final run of closers holds as many brackets as are open, in the wrong order; the open stack fixes the order."""
    run = text[index:]
    head = text.removesuffix(run)
    if not run.strip() or any(char not in "]} \t\r\n" for char in run):
        return {}
    opened, mismatch = _bracket_scan(head)
    closers = "".join({"{": "}", "[": "]"}[bracket] for bracket in reversed(opened))
    if mismatch is not None or len("".join(run.split())) != len(closers):
        return {}
    try:
        corrected = _strict_json(head + closers)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(corrected, dict):
        return {}
    if not accepted(corrected):
        return still_refused()
    return {"replace_closers_from_char": index, "closers": closers, "corrected_changes": corrected,
            "retry_hint": "Nothing ran. Send corrected_changes as the changes object, not as text, if its grouping "
                          "is what you meant; preflight and approval still apply."}


def _swapped_closers_hint(text, index, closing, accepted, still_refused):
    """The found closer and the expected one right after it, written in the other order."""
    after = index + 1 + len(text[index + 1:]) - len(text[index + 1:].lstrip())
    if after >= len(text) or text[after] != closing:
        return {}
    candidate = text[:index] + closing + text[index + 1:after] + text[index] + text[after + 1:]
    if _bracket_scan(candidate) != ([], None):
        return {}
    try:
        corrected = _strict_json(candidate)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(corrected, dict):
        return {}
    if not accepted(corrected):
        return still_refused()
    return {"swap_chars": [index, after], "corrected_changes": corrected,
            "retry_hint": "Nothing ran. Send corrected_changes as the changes object, not as text, if its grouping "
                          "is what you meant; preflight and approval still apply."}


def _surplus_closers_hint(text, index, accepted, still_refused):
    """Only closers follow a complete object, so the object is the text before them; they carry no member.

    Seventeen recorded changes texts, among them live qrdata.380 on dbf58da2d, closed their object and wrote one or
    two more closers; the refusal named only the break.
    """
    try:
        corrected = _strict_json(str(text)[:index])
    except (ValueError, RecursionError):
        return {}
    if not isinstance(corrected, dict):
        return {}
    if not accepted(corrected):
        return {"delete_from_char": index, **still_refused()}
    return {"delete_from_char": index, "corrected_changes": corrected,
            "retry_hint": "Nothing ran. Send corrected_changes as the changes object, not as text, if its grouping "
                          "is what you meant; preflight and approval still apply."}


def _objects_closed_before_next_value(text: str) -> tuple[str, list[dict[str, Any]]] | None:
    """Close the objects still open at a comma that is followed by an object or array.

    An object member must start with a string key, so a value after a comma inside an object means that
    object closed before the comma. Every object between the comma and the nearest open array closes there,
    so the closers and their place are fixed. Live qrdata.380 on 07d2913fa left a step open before
    `, {"depends_on"` ten times; the closer-at-the-break hint nested the next step inside it and offered nothing.
    """
    edits: list[dict[str, Any]] = []
    for _ in range(MAX_INSERTED_CLOSERS):
        try:
            _strict_json(text)
            return (text, edits[::-1]) if edits else None
        except json.JSONDecodeError as exc:
            position = exc.pos
        except (ValueError, RecursionError):
            return None
        if position >= len(text) or text[position] not in "{[":
            return None
        comma = len(text[:position].rstrip()) - 1
        opened, mismatch = _bracket_scan(text[:comma])
        if comma < 0 or text[comma] != "," or mismatch is not None or not opened or opened[-1] != "{":
            return None
        edits.append({"char": comma - len(edits), "insert": "}"})
        text = text[:comma] + "}" + text[comma:]
    return None


_TEXT_EDIT_FIELDS = ("insert_before_char_in_order", "replace_closers_from_char", "closers", "swap_chars",
                     "text_object_open_at", "delete_from_char")


def _edits_only(hint: dict[str, Any]) -> dict[str, Any]:
    """Keep only delimiter edits when the corrected value does not fit."""
    edits = {key: hint[key] for key in _TEXT_EDIT_FIELDS if key in hint}
    if not edits:
        return {}
    retry = ("Nothing ran. Apply these edits to your text and send the result as the changes object, not as text, "
             "if its grouping is what you meant; preflight and approval still apply.")
    kept = {"closed_changes_refused": hint["closed_changes_refused"]} if "closed_changes_refused" in hint else {}
    return {**edits, **kept, "retry_hint": retry}


def _changes_delimiter_hint(schema, arguments, problem, normalize=None):
    """Validate suggested delimiter edits through tool normalization without executing them."""
    text = arguments["changes"]
    if len(text) > MAX_DECODED_TEXT:
        return {}

    refusal = []

    def accepted(corrected):
        candidate = {**arguments, "changes": corrected}
        if normalize is not None:
            notes = _TOOL_NOTES.get()
            kept = list(notes) if notes is not None else None
            try:
                candidate = normalize(candidate)
            except ToolVisibleError as exc:
                refusal.append(str(exc))
                return False
            except Exception:
                return False
            finally:
                if notes is not None:
                    notes[:] = kept
        error = best_match(Draft202012Validator(schema).iter_errors(candidate))
        if error is not None and error.validator not in ("oneOf", "anyOf"):
            refusal.append(f"{error.json_path}: {error.message}" if error.path else error.message)
        return error is None

    def still_refused():
        return {"closed_changes_refused": str(refusal[0])[:300]} if refusal else {}
    closing = problem.get("text_expected_close")
    closed = _objects_closed_before_next_value(text)
    if closed is not None:
        corrected = _strict_json(closed[0])
        if not isinstance(corrected, dict):
            return {}
        opened_at = {"text_object_open_at": closed[1][-1]["char"]}
        if not accepted(corrected):
            return {"insert_before_char_in_order": closed[1], **opened_at, **still_refused()}
        return {"insert_before_char_in_order": closed[1], **opened_at, "corrected_changes": corrected,
                "retry_hint": "Nothing ran. Send corrected_changes as the changes object, not as text, if its "
                              "grouping is what you meant; preflight and approval still apply."}
    if problem.get("text_ends_open"):
        try:
            corrected = _strict_json(text.rstrip() + problem["text_ends_open"])
        except (ValueError, RecursionError):
            return {}
        if not isinstance(corrected, dict):
            return {}
        if not accepted(corrected):
            return still_refused()
        return {"insert_before_char_in_order": [{"char": len(text.rstrip()), "insert": problem["text_ends_open"]}],
                "corrected_changes": corrected,
                "retry_hint": "Nothing ran. Send corrected_changes as the changes object, not as text, if its "
                              "grouping is what you meant; preflight and approval still apply."}
    if problem.get("text_surplus_closers"):
        return _surplus_closers_hint(text, problem["text_breaks_at"], accepted, still_refused)
    if not closing:
        return {}
    index = problem["text_breaks_at"]
    before = text[:index].rstrip()
    if not before or before[-1] in "{[,:":
        return {}
    candidate = text[:index] + closing + text[index:]
    edits = [{"char": index, "insert": closing}]
    opened, mismatch = _bracket_scan(candidate)
    if mismatch is not None:
        return (_closer_run_hint(text, index, accepted, still_refused)
                or _swapped_closers_hint(text, index, closing, accepted, still_refused))
    if opened:
        if opened != ["{"] or candidate.rstrip()[-1] in "{[,:":
            return {}
        candidate += "}"
        edits.insert(0, {"char": len(text), "insert": "}"})
    try:
        corrected = _strict_json(candidate)
        if not isinstance(corrected, dict):
            return {}
        if not accepted(corrected):
            return still_refused()
    except (ValueError, RecursionError):
        return {}
    return {"insert_before_char_in_order": edits, "corrected_changes": corrected,
            "retry_hint": "Nothing ran. Send corrected_changes as the changes object, not as text, if its grouping "
                          "is what you meant; preflight and approval still apply."}
