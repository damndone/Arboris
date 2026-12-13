"""Allowlisted tool descriptors and provider-neutral tool execution."""

from __future__ import annotations

import inspect
import asyncio
import contextvars
import hashlib
import json
import logging
import pathlib
import re
import traceback
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from threading import RLock
from typing import Any, Awaitable, Callable, Protocol

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from ..analysis_loop.lifecycle import AnalysisLoopSelectionError
from .bounds import head, listed

# Bounds for the validation feedback handed back to the model. Messages embed
# the offending value, which is the model's own argument — echoing it back is
# not a leak, but an unbounded blob would be.
MAX_VALIDATION_ERRORS = 5
MAX_VALIDATION_MESSAGE_CHARS = 240
MAX_VALIDATION_DETAIL_CHARS = 1200
ARGUMENT_REPAIR_SCOPE = ("Applying exactly this patch to the same call makes it valid; nothing was executed. "
                         "Resend the corrected call; normal source, method preflight and approval still apply.")

# Schema admission is expensive and registries are rebuilt on each user turn.
# Cache only successful checks of immutable content keys, never mutable schema
# objects or their identities. Argument validation still runs on every call.
_SCHEMA_CHECK_CACHE: OrderedDict[tuple, None] = OrderedDict()
_SCHEMA_CHECK_LOCK = RLock()
_UNCACHEABLE_SCHEMA = object()


def _schema_check_key(value):
    kind = type(value)
    if kind in {str, int, float, bool, type(None)}:
        return kind, value
    if kind is dict and all(type(key) is str for key in value):
        items = tuple((key, _schema_check_key(item)) for key, item in sorted(value.items()))
        return _UNCACHEABLE_SCHEMA if any(item is _UNCACHEABLE_SCHEMA for _, item in items) else (dict, items)
    if kind is list:
        items = tuple(_schema_check_key(item) for item in value)
        return _UNCACHEABLE_SCHEMA if any(item is _UNCACHEABLE_SCHEMA for item in items) else (list, items)
    return _UNCACHEABLE_SCHEMA


def _check_tool_schema(schema):
    try:
        key = _schema_check_key(schema)
    except RecursionError:
        key = _UNCACHEABLE_SCHEMA
    if key is not _UNCACHEABLE_SCHEMA:
        with _SCHEMA_CHECK_LOCK:
            if key in _SCHEMA_CHECK_CACHE:
                _SCHEMA_CHECK_CACHE.move_to_end(key)
                return
    # Keep the original validator and exception path; invalid checks never
    # enter the cache. A schema changed during checking is also not cached.
    Draft202012Validator.check_schema(schema)
    if key is not _UNCACHEABLE_SCHEMA and _schema_check_key(schema) == key:
        with _SCHEMA_CHECK_LOCK:
            _SCHEMA_CHECK_CACHE[key] = None
            _SCHEMA_CHECK_CACHE.move_to_end(key)
            if len(_SCHEMA_CHECK_CACHE) > 128:
                _SCHEMA_CHECK_CACHE.popitem(last=False)


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True))


_STRING_MARKER = "… [truncated]"


def _truncation_note(original: Any, projected: Any) -> str:
    if isinstance(original, list) and isinstance(projected, list):
        return f"kept {len(projected)} of {len(original)}"
    return "shortened"


def _is_empty_projection(value: Any) -> bool:
    if isinstance(value, (Mapping, list)):
        return not value
    return isinstance(value, str) and value in {"", _STRING_MARKER}


def _fit_entries(
    entries: list[tuple[str, Any]],
    budget: int,
    *,
    omitted_key: str,
    truncated_key: str,
    fixed: Mapping[str, Any] | None = None,
    already_omitted: list[str] | None = None,
) -> dict[str, Any]:
    """Fit named sections into ``budget``, naming every section that was cut.

    Sections small enough for an equal share are kept whole first, so a large
    early section cannot crowd out a status flag after it. The remaining room
    then goes to the large sections in order, each taking what is left: the
    caller's order is its priority. A section that does not fit whole is
    shortened or omitted, and the result says which, so the reader never takes
    a cut section for an absent one.
    """

    order = [key for key, _ in entries]
    share = budget // max(len(entries), 1)
    kept: dict[str, Any] = {key: item for key, item in entries if _json_size({key: item}) <= share}
    large = [(key, item) for key, item in entries if key not in kept]
    # Every large section starts as omitted, so the room its name needs in the
    # marker is reserved before any section is allowed to use it.
    omitted = [key for key, _ in large]
    truncated: dict[str, str] = {}

    def assemble() -> dict[str, Any]:
        out: dict[str, Any] = dict(fixed or {})
        out.update((key, kept[key]) for key in order if key in kept)
        names = [*(already_omitted or []), *omitted]
        if names or omitted_key in (fixed or {}):
            out[omitted_key] = names
        if truncated:
            out[truncated_key] = dict(truncated)
        return out

    for key, item in large:
        omitted.remove(key)
        whole_room = budget - _json_size(assemble()) - len(json.dumps(key, ensure_ascii=False)) - 2
        if _json_size(item) <= whole_room:
            kept[key] = item
            continue
        # Leave room for this section's own entry in the truncation marker.
        note_room = len(json.dumps({key: "kept 99999 of 99999"}, ensure_ascii=False)) + len(truncated_key) + 6
        room = whole_room - note_room
        projected = _project_value(item, room) if room > 16 else None
        if projected is None or _is_empty_projection(projected):
            omitted.append(key)
            continue
        kept[key] = projected
        truncated[key] = _truncation_note(item, projected)

    result = assemble()
    # The reservations above are estimates; drop sections from the end until
    # the envelope fits, recording each one.
    for key in reversed(order):
        if _json_size(result) <= budget:
            break
        if key in kept:
            del kept[key]
            truncated.pop(key, None)
            omitted.append(key)
            result = assemble()
    return result


def _project_value(value: Any, budget: int) -> Any:
    """Recursively keep a useful prefix of an oversized JSON value.

    A mapping that loses keys or shortens values names them under
    ``_omitted_keys`` and ``_truncated_keys``; a shortened list keeps a prefix
    and its parent says how many items were kept.
    """

    if _json_size(value) <= budget:
        return value
    if isinstance(value, Mapping):
        return _fit_entries(
            [(str(key), item) for key, item in value.items()],
            budget,
            omitted_key="_omitted_keys",
            truncated_key="_truncated_keys",
        )
    if isinstance(value, list):
        projected: list[Any] = []
        for item in value:
            room = budget - _json_size(projected) - 2
            if room <= 2:
                break
            candidate = _project_value(item, room)
            if _json_size([*projected, candidate]) > budget:
                break
            # Rows are kept whole; only a list whose first row is already too
            # large shows a shortened one, so the reader sees its shape.
            if projected and candidate is not item:
                break
            projected.append(candidate)
        return projected
    if isinstance(value, str):
        return str(value)[: max(0, budget - len(json.dumps(_STRING_MARKER, ensure_ascii=False))) - 2] + _STRING_MARKER
    return value


def _bounded_tool_output(value: Any, budget: int) -> Any:
    """Return partial evidence instead of discarding an oversized tool result."""

    if _json_size(value) <= budget:
        return value
    if not isinstance(value, Mapping):
        return _project_value(value, budget)

    # Keep identifiers and lifecycle facts first; large tables/previews are
    # omitted or shortened as named sections so the Agent can request a
    # narrower inspection.
    priority = (
        "request_id",
        "tool_id",
        "op_type",
        "model_type",
        "node",
        "canonical",
        "lineage",
        "result_summary",
        "time_series_summary",
    )
    keys = [key for key in priority if key in value]
    keys.extend(key for key in value if key not in keys and key not in {"status", "omitted_sections"})
    # Sections the tool itself left out stay listed after the budget cut.
    declared = value.get("omitted_sections")
    already_omitted = [str(item) for item in declared] if isinstance(declared, list) else []
    projected = _fit_entries(
        [(str(key), value[key]) for key in keys],
        budget,
        omitted_key="omitted_sections",
        truncated_key="truncated_sections",
        fixed={"status": "partial", "omitted_sections": []},
        already_omitted=already_omitted,
    )
    if _json_size(projected) > budget:
        # The normal tool budgets are large enough for this envelope. Keep a
        # deterministic last-resort response for unusually small test budgets.
        projected = {"status": "partial", "omitted_sections": [*already_omitted, *map(str, keys)]}
    return projected


class ToolError(RuntimeError):
    """Base class for tool registry failures."""


class UnknownToolError(ToolError):
    """The model requested a tool that is not allowlisted."""


ToolHandler = Callable[[dict[str, Any], "ToolContext"], Any | Awaitable[Any]]


@dataclass(frozen=True)
class ToolContext:
    session_id: str
    metadata: dict[str, Any] = field(default_factory=dict)


#: An unexpected field's error lists the allowed ones when there are this few.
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
        # jsonschema puts the instance first and the type last. A long value
        # must not truncate away the only information needed to fix its shape.
        shape = error.schema.get("required") if isinstance(error.schema, dict) and expected == "object" else None
        if isinstance(shape, list) and shape and len(shape) <= MAX_ALLOWED_PROPERTIES:
            type_details["required_fields"] = list(shape)
            expected_text = "an object with " + ", ".join(map(str, shape))
        message = f"{path}: expected {expected_text}, got {actual}. {message}"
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
            # QRData 033 (3f281a47 round) wrote the whole proposal inside `changes`.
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
    for branch in branches:
        if not isinstance(branch, dict):
            continue
        consts = {
            key: spec["const"]
            for key, spec in (branch.get("properties") or {}).items()
            if isinstance(spec, dict) and "const" in spec
        }
        if consts and all(instance.get(key) == value for key, value in consts.items()):
            return branch
    # Identity selects the error branch even when another constraint (such as
    # operation_version) is invalid. Requiring every const first sent callers
    # to an unrelated target schema and made them add then remove fields.
    constants = [(branch, {key: spec['const'] for key, spec in (branch.get('properties') or {}).items()
                          if isinstance(spec, dict) and 'const' in spec})
                 for branch in branches if isinstance(branch, dict)]
    identities = {key for _, values in constants for key in values
                  if len({json.dumps(values[key], sort_keys=True) for _, values in constants if key in values}) > 1}
    matches = [branch for branch, values in constants
               if any(key in instance and instance[key] == values[key] for key in identities & values.keys())
               and all(key not in instance or instance[key] == values[key] for key in identities & values.keys())]
    if len(matches) == 1:
        return matches[0]
    # Some compatibility unions have no const discriminator. Prefer the one
    # branch that recognizes the most supplied keys; never infer a different
    # operation when a const discriminator exists but does not match.
    has_consts = any("const" in spec for branch in branches if isinstance(branch, dict)
        for spec in (branch.get("properties") or {}).values() if isinstance(spec, dict))
    if not has_consts:
        scored = [(len(set(instance) & set(branch.get("properties") or {})), branch)
                  for branch in branches if isinstance(branch, dict)]
        best = max((score for score,_ in scored), default=0)
        matches = [branch for score,branch in scored if score == best and score > 0]
        if len(matches) == 1:
            return matches[0]
    return None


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


def _swap_transposed_closers(text: str) -> str | None:
    """Two closing brackets written in swapped order, when swapping them back is the only change that parses.

    ``["a", "b"]]}`` written for ``["a", "b"]}]``: the scan stops at a closer that does not match the
    bracket opened last, and the next character after it (JSON whitespace aside) is the closer that
    bracket needed. The swap is kept only if the whole text then parses as JSON with one meaning
    (see _strict_json), as it stands or with only its final closers added (the text was otherwise
    complete); anything else has no repair and the refusal stands.
    """
    open_brackets, mismatch = _bracket_scan(text)
    if mismatch is None or not open_brackets:
        return None
    expected = "}" if open_brackets[-1] == "{" else "]"
    rest = text[mismatch + 1:]
    partner = mismatch + 1 + len(rest) - len(rest.lstrip(_JSON_WHITESPACE))
    if partner >= len(text) or text[partner] != expected:
        return None
    swapped = text[:mismatch] + expected + text[mismatch + 1:partner] + text[mismatch] + text[partner + 1:]
    for candidate in (swapped, _close_open_brackets(swapped)):
        if candidate is None:
            continue
        try:
            _strict_json(candidate)
        except (ValueError, RecursionError):
            continue
        return candidate
    return None


def _json_text_problem(text: str) -> dict[str, Any]:
    """Where JSON text breaks, so a model can correct it instead of resending it blind."""
    open_brackets, mismatch = _bracket_scan(text)
    position = mismatch
    if position is None:
        try:
            json.loads(text)
            return {}
        except ValueError as exc:
            position = getattr(exc, "pos", 0)
    problem = {"text_breaks_at": position, "text_before_break": text[max(0, position - 40):position + 1]}
    if mismatch is not None and open_brackets:
        problem["text_expected_close"] = "}" if open_brackets[-1] == "{" else "]"
        problem["text_found"] = text[mismatch]
    return problem


def _strict_json(text: str) -> Any:
    """JSON with one meaning: no duplicate keys, no NaN or Infinity, no overflow to infinity."""
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError("non-JSON constant")

    decoded = json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)
    json.dumps(decoded, ensure_ascii=False, allow_nan=False)
    return decoded


def _changes_delimiter_hint(schema, arguments, problem):
    """Suggest only closing characters. Never execute a guessed grouping."""
    text = arguments["changes"]
    closing = problem.get("text_expected_close")
    if not closing or len(text) > 4000:
        return {}
    index = problem["text_breaks_at"]
    before = text[:index].rstrip()
    if not before or before[-1] in "{[,:":
        return {}
    candidate = text[:index] + closing + text[index:]
    edits = [{"char": index, "insert": closing}]
    opened, mismatch = _bracket_scan(candidate)
    if mismatch is not None:
        return {}
    if opened:
        if opened != ["{"] or candidate.rstrip()[-1] in "{[,:":
            return {}
        candidate += "}"
        edits.insert(0, {"char": len(text), "insert": "}"})
    try:
        corrected = _strict_json(candidate)
        if not isinstance(corrected, dict) or not Draft202012Validator(schema).is_valid({**arguments, "changes": corrected}):
            return {}
    except (ValueError, RecursionError):
        return {}
    return {"insert_before_char_in_order": edits,
            "retry_hint": "Apply these zero-based character insertions in order, then send changes as an object. "
                          "This is a schema-only example. Check the intended grouping before resubmitting."}


def _operation_change_example(schema, arguments):
    """Suggest shape only: preserve source/intent and leave opaque options alone."""
    if not isinstance(arguments, dict) or not isinstance(arguments.get("changes"), (dict, str)):
        return None
    try:
        encoded = json.dumps(arguments, ensure_ascii=False, allow_nan=False)
        if len(encoded) > 4000:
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
    required = set(branch.get("required") or ())
    if not misplaced or any(key not in required or key not in properties or key == "changes" for key in misplaced):
        return None
    example = {**arguments, "changes": dict(arguments["changes"])}
    patch = []
    try:
        for key in misplaced:
            value = example["changes"].pop(key)
            # No missing evidence is inferred, including an empty default.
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


def validation_details(schema: dict[str, Any], arguments: Any, *, workflow_reader_schema=None,
                       address_readers: tuple[str, ...] = (), address_snapshot: Any = None) -> list[dict[str, Any]]:
    return _explain_errors(schema, arguments, _specific_validation_errors(schema, arguments),
                           workflow_reader_schema, address_readers, address_snapshot)


def _explain_errors(schema, arguments, failures, workflow_reader_schema, address_readers, address_snapshot):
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
        from .contract_help import workflow_step_hint

        operation_id = arguments.get("operation_id")
        hint = workflow_step_hint(operation_id)
        if hint is not None and (allowed := _root_operation_ids(schema)) and operation_id not in allowed:
            return [{"path": "operation_id", "constraint": "enum",
                "message": f"{operation_id} is a workflow step. Read inspect_operation_contract with "
                           f"operation_id=operation.multi_step and step_operation_ids={json.dumps([operation_id])}.",
                "retry_hint": hint}]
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
    return details + additional_required[:MAX_VALIDATION_ERRORS - len(details)]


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


def _is_agent_input_fault(exc: BaseException) -> bool:
    """Whether the model must read this message to make progress.

    Deliberately narrow: only refusals of agent-supplied input qualify.
    Internal faults keep surfacing a bare class name so no server detail
    reaches the provider.
    """

    # PlanValidationError rejects the Agent's own Analysis Loop intent with a code
    # and a message; shown as its class name only, the Agent retried blind twice
    # (free-route round, panel_fe.specific).
    return isinstance(exc, _agent_input_fault_types())


def _agent_input_fault_types() -> tuple[type[BaseException], ...]:
    from .chains import ChainHeadConflict
    from .context_tools import OperationContractUnavailableError
    from ..contracts.common.errors import OperationValidationError
    from ..analysis_loop.plan import PlanValidationError
    from ..analysis_loop.resolver import AnalysisLoopSourceResolutionError
    from .operation_definitions import UnknownOperationError

    return (OperationValidationError, OperationContractUnavailableError, AnalysisLoopSourceResolutionError,
            PlanValidationError, UnknownOperationError, ChainHeadConflict)


def agent_input_fault_names() -> frozenset[str]:
    """Error names of refusals raised while the Agent's own request was validated, before anything ran."""
    return frozenset(kind.__name__ for kind in _agent_input_fault_types())


def _error_site(exc: BaseException) -> str:
    """The innermost frame of an internal failure, as module:line; the id in the payload finds it in the log."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return "unknown"
    last = frames[-1]
    return f"{pathlib.Path(last.filename).name}:{last.lineno}"


def _with_help(message: str) -> str:
    from .contract_help import help_for

    help_ = help_for(message)
    if not help_:
        return message
    # A long offending value must not consume the actionable contract guidance.
    return str(message)[:MAX_VALIDATION_MESSAGE_CHARS] + str(help_)[:MAX_VALIDATION_DETAIL_CHARS - MAX_VALIDATION_MESSAGE_CHARS]


def _input_fault_detail(message: str, *, operation_arguments=None, workflow_reader_available=False) -> dict[str, Any]:
    from .contract_help import retry_hint_for, workflow_input_detail, workflow_step_hint

    if operation_arguments is not None and (detail := workflow_input_detail(message, operation_arguments)):
        return detail

    detail: dict[str, Any] = {"message": _with_help(message)}
    if (hint := retry_hint_for(message)) is not None:
        detail["retry_hint"] = hint
    elif workflow_reader_available and (step := re.match(
            r"^(\S+) spec (?:contains unsupported|is missing required) field\(s\): ", message)):
        if workflow_step_hint(step.group(1)) is not None:
            detail["rejected_step_operation_id"] = step.group(1)
    return detail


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


@dataclass(frozen=True)
class ToolResult:
    tool_call_id: str
    tool_id: str
    ok: bool
    output: Any = None
    error: str | None = None
    error_details: list[dict[str, Any]] | None = None
    error_id: str | None = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": self.ok,
            "output": self.output,
            "error": self.error,
        }
        # Only present on failures that have something actionable to say, so
        # successful calls keep their existing shape.
        if self.error_details:
            payload["error_details"] = self.error_details
        if self.error_id is not None:
            payload["error_id"] = self.error_id
            payload["guidance"] = (
                f"Internal Workbench failure, id {str(self.error_id)[:16]}: this call changed nothing, and the same "
                "arguments will fail the same way. Do not resend them: continue another way, or answer and quote "
                "this id so a person can find the trace.")
        return payload


class ToolRuntime(Protocol):
    async def execute(
        self,
        tool_call: dict[str, Any],
        *,
        session_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Execute one already-normalized tool call."""


#: Corrections the Workbench made to one tool call (e.g. an ignored identity
#: field), handed back with the result so the model learns the right call.
_TOOL_NOTES: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("workbench_tool_notes", default=None)
#: Node identity arguments a read tool that does not take them can ignore.
_READ_IDENTITY_FIELDS = frozenset({"active_head_run_id", "op_node_id", "owner_run_id"})


def tool_note(text: str) -> None:
    """Record a correction the Workbench made to the current tool call."""
    notes = _TOOL_NOTES.get()
    if notes is not None and text not in notes:
        notes.append(text)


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
    """A string given where the schema wants a list of strings means that one-item list.

    A weaker model sent playbooks 'iv' for ['iv'] and lost a turn to the refusal (free-route
    no-thinking round, iv_weak). Only top-level and nested object fields are wrapped, never
    inside a oneOf/anyOf branch, and only when the list's items are strings.
    """
    from copy import deepcopy

    wrapped, paths = None, []
    for error in errors:
        items = error.schema.get("items") if isinstance(error.schema, dict) else None
        if (error.validator == "type" and error.validator_value == "array" and isinstance(error.instance, str)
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
    """Arguments a model wrote in its own tool-call markup, split back into fields.

    Hy3 (free-route Auto iv_weak, 2026-10-23) sent update_plan one key
    ``completion<tool_sep:ID><arg_value:ID>{...}</arg_value:ID><arg_key:ID>completion_evidence``
    holding the completion_evidence value, and lost the step to the refusal. A key
    is split only when it parses completely into as many names as values and no
    name is already present; anything else is left for validation to refuse.
    """

    def decoded(text: Any) -> Any:
        if not isinstance(text, str):
            return text
        try:
            value = json.loads(text)
        except ValueError:
            return text.strip()
        return value if isinstance(value, (dict, list)) else text.strip()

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
        repaired.update({name: decoded(value) for name, value in zip(names, [*values, last])})
        split.extend(names)
    if split:
        tool_note("arguments " + ", ".join(split) + " arrived inside tool-call markup in one field name; split into "
                  "separate fields. Send each argument as its own JSON field.")
    return repaired


def _decode_encoded_fields(definition: "ToolDefinition", arguments: dict[str, Any]) -> dict[str, Any]:
    """A whole object or list sent as its JSON text means that object or list.

    29 of 206 refusals in the NVIDIA rounds (2026-10-28..31) were `changes` or `completion`
    sent this way, and the correction cost a full model call. Only a field the schema declares
    as object or array, never as string, and only text with one meaning (see _strict_json); the
    decoded value then passes the same validation and permissions as any other.
    """
    schema = definition.input_schema
    declared: dict[str, list[dict[str, Any]]] = {}
    for branch in [schema, *(schema.get("oneOf") or ()), *(schema.get("anyOf") or ())]:
        for name, field_schema in (branch.get("properties") or {}).items():
            declared.setdefault(name, []).append(field_schema)
    decoded = dict(arguments)
    for name, value in arguments.items():
        schemas = declared.get(name)
        if not schemas or not isinstance(value, str) or value[:1] not in {"{", "["}:
            continue
        kinds = {item.get("type") for item in schemas if isinstance(item, dict)}
        if "string" in kinds or not kinds & {"object", "array"}:
            continue
        swapped = None
        try:
            parsed = _strict_json(value)
        except (ValueError, RecursionError):
            # 19 of 46 such refusals in the fb0a6b53 round were complete but for closing brackets.
            closed = _close_open_brackets(value)
            try:
                parsed = _strict_json(closed) if closed else None
            except (ValueError, RecursionError):
                parsed = None
            if parsed is None:
                swapped = _swap_transposed_closers(value)
                parsed = _strict_json(swapped) if swapped is not None else None
            if parsed is None:
                continue
        if (isinstance(parsed, dict) and "object" in kinds) or (isinstance(parsed, list) and "array" in kinds):
            decoded[name] = parsed
            if swapped is not None:
                repaired = (" Two closing brackets were in swapped order; swapping them was the only change and the"
                            " text then parsed. Check the grouping in the result.")
            else:
                repaired = "" if _bracket_scan(value.rstrip())[1] is None else (
                    " A closing bracket missing before a closer was added where it had its only possible place;"
                    " check the grouping in the result.")
            tool_note(f"{name} arrived as JSON text; read as the {type(parsed).__name__} it encodes.{repaired} "
                      "Send it as a JSON value, not a string.")
    return decoded


#: Names that mean one coordinate. Tools grew two vocabularies (owner_run_id and op_node_id in 13 node tools,
#: run_id and node_id in the dataset and report tools), and live rounds sent one where the other was declared.
COORDINATE_SYNONYMS: tuple[tuple[str, ...], ...] = (("owner_run_id", "run_id"), ("op_node_id", "node_id", "node_ref"))


def _rename_coordinate_synonyms(definition: "ToolDefinition", arguments: dict[str, Any]) -> dict[str, Any]:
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


def _branches(schema: Any) -> list[dict[str, Any]]:
    if not isinstance(schema, dict):
        return []
    found = [schema]
    for keyword in ("oneOf", "anyOf", "allOf"):
        for branch in schema.get(keyword) or ():
            found.extend(_branches(branch))
    return found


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
        items = [branch.get("items") for schema in schemas for branch in _branches(schema)
                 if isinstance(branch.get("items"), dict)]
        return [_without_nulls(items, item, f"{path}[{index}]", dropped) for index, item in enumerate(value)] \
            if items else value
    if not isinstance(value, dict):
        return value
    kept: dict[str, Any] = {}
    for key, item in value.items():
        declared = [branch["properties"][key] for schema in schemas for branch in _branches(schema)
                    if isinstance(branch.get("properties"), dict) and key in branch["properties"]]
        name = f"{path}.{key}" if path else str(key)
        if item is None and declared and not any(_admits_null(field) for field in declared):
            dropped.append(name)
            continue
        kept[key] = _without_nulls(declared, item, name, dropped) if declared else item
    return kept


def _drop_undeclared_nulls(definition: "ToolDefinition", arguments: dict[str, Any]) -> dict[str, Any]:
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


def _clamp_read_counts(definition: "ToolDefinition", arguments: dict[str, Any]) -> dict[str, Any]:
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


def _drop_unused_read_identity(definition: "ToolDefinition", arguments: dict[str, Any]) -> dict[str, Any]:
    schema = definition.input_schema
    if definition.side_effect != "none" or schema.get("additionalProperties") is not False:
        return arguments
    properties = set(schema.get("properties") or {})
    unused = sorted(set(arguments) & _READ_IDENTITY_FIELDS - properties)
    if not unused:
        return arguments
    tool_note(f"{definition.tool_id} takes no {', '.join(unused)}; ignored.")
    return {key: value for key, value in arguments.items() if key not in unused}


@dataclass(frozen=True)
class ToolDefinition:
    tool_id: str
    version: str
    input_schema: dict[str, Any]
    side_effect: str
    handler: ToolHandler
    scope_requirements: tuple[str, ...] = ()
    max_output_budget: int | None = None
    description: str = ""
    #: Optional deterministic correction of the arguments before validation;
    #: it reports what it changed through tool_note.
    normalize: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    #: The declaration sent to the model when it is shorter than the validated one. Arguments are
    #: always validated against ``input_schema``; this only decides what rides in every request.
    model_schema: dict[str, Any] | None = None

    def descriptor(self) -> dict[str, Any]:
        descriptor: dict[str, Any] = {
            "tool_id": self.tool_id,
            "version": self.version,
            "input_schema": self.model_schema if self.model_schema is not None else self.input_schema,
            "side_effect": self.side_effect,
            "scope_requirements": list(self.scope_requirements),
            "max_output_budget": self.max_output_budget,
        }
        if self.description:
            # The model selects tools from this descriptor alone, so evidence a
            # tool carries has to be stated here or it is unreachable in practice.
            descriptor["description"] = self.description
        return descriptor


class ToolRegistry:
    """Explicit allowlist; AgentCore never discovers arbitrary functions."""

    def __init__(self, *, read_guard=None) -> None:
        self._definitions: dict[str, ToolDefinition] = {}
        self._read_guard = read_guard

    def register(self, definition: ToolDefinition) -> None:
        if definition.tool_id in self._definitions:
            raise ValueError(f"tool already registered: {definition.tool_id}")
        _check_tool_schema(definition.input_schema)
        if definition.model_schema is not None:
            _check_tool_schema(definition.model_schema)
        self._definitions[definition.tool_id] = definition

    def descriptors(self) -> list[dict[str, Any]]:
        return [
            self._definitions[tool_id].descriptor()
            for tool_id in sorted(self._definitions)
        ]

    def is_read_only(self, tool_id: str) -> bool:
        definition = self._definitions.get(tool_id)
        return definition is not None and definition.side_effect == "none"

    def read_batches(self, calls):
        """Group adjacent read-only calls once. Unknown tools and effects always run alone."""
        # The same read tool twice (two datasets' schemas, two contracts) overlaps too: each
        # call has its own id, intent and receipt, published in request order.
        groups = []
        previous_read = False
        for call in calls:
            read = self.is_read_only(str(call.get("tool_id", "")))
            if previous_read and read:
                groups[-1].append(call)
            else:
                groups.append([call])
            previous_read = read
        return groups

    async def execute(
        self,
        tool_call: dict[str, Any],
        *,
        session_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> ToolResult:
        tool_id = str(tool_call.get("tool_id", ""))
        call_id = str(tool_call.get("tool_call_id", ""))
        definition = self._definitions.get(tool_id)
        if definition is None:
            # A misspelled model-emitted tool is a rejected request, not an
            # internal runtime fault. Preserve the allowlist boundary, but give
            # the model bounded feedback so it can correct itself next round.
            # Treating this as an exception causes AgentCore to terminate the
            # whole turn as `tool_runtime_error`, even though no tool ran.
            available = sorted(self._definitions)
            visible = listed(available, 24) or "(none)"
            requested = str(tool_id)[:200]
            return ToolResult(
                tool_call_id=call_id,
                tool_id=tool_id,
                ok=False,
                error="unknown_tool",
                error_details=[
                    {
                        "message": (
                            f"tool is not registered: {requested}. "
                            f"Use one of the registered tools: {visible}"
                        )
                    }
                ],
            )
        notes: list[str] = []
        notes_token = _TOOL_NOTES.set(notes)
        try:
            return self._with_notes(await self._execute_defined(definition, tool_call, session_id=session_id,
                                                                  metadata=metadata), notes)
        finally:
            _TOOL_NOTES.reset(notes_token)

    @staticmethod
    def _with_notes(result: "ToolResult", notes: list[str]) -> "ToolResult":
        if not notes or not result.ok or not isinstance(result.output, dict):
            return result
        return ToolResult(tool_call_id=result.tool_call_id, tool_id=result.tool_id, ok=True,
                          output={**result.output, "workbench_notes": list(notes)})

    def recovery_policies(self, session_id, metadata, capability):
        """Check recovery against the same current policy snapshot as capability discovery."""
        from ..api_errors import WorkbenchAPIError

        if self._read_guard is None:
            return ()
        context = ToolContext(session_id=session_id, metadata=dict(metadata))
        try:
            self._read_guard("inspect_operation_contract", {"research_capability": capability}, context)
        except (ToolVisibleError, WorkbenchAPIError):
            return None
        return context.metadata.get("read_policies")

    def _design_error(self, schema, arguments, session_id, metadata, reader_schema):
        from ..research_orchestration import capability_patch

        intent = arguments.get("intent")
        design = intent.get("design") if isinstance(intent, dict) else None
        fields = schema.get("properties", {})
        forms = fields.get("intent", {}).get("oneOf", ())
        declared = [form.get("properties", {}).get("design", {}).get("const") for form in forms if isinstance(form, dict)]
        if ("compose" not in declared or "source" not in fields or not isinstance(design, str) or not design
                or arguments.keys() != {"source", "intent"} or design in declared
                or not Draft202012Validator(fields["source"]).is_valid(arguments["source"])):
            return None
        detail = {"path": "intent.design", "constraint": "enum",
                  "message": "Choose a declared design. A workflow capability belongs in intent.goals with "
                             "design=compose and its declared bindings. Keep the original source and method."}
        offered = (metadata or {}).get("request_tool_names", ())
        if (not reader_schema or self._read_guard is None
                or not {"inspect_operation_contract", "run_operation"} <= set(offered)):
            return detail
        policies = self.recovery_policies(session_id, metadata, design)
        patch = capability_patch(intent, policies) if policies else None
        if patch:
            example = {**detail, "example_arguments_patch": patch,
                       "example_scope": "Schema correction only. Resubmit for data checks, permissions and approval."}
            if _json_size(example) < MAX_VALIDATION_DETAIL_CHARS:
                return example
        return detail

    async def _execute_defined(self, definition, tool_call, *, session_id, metadata):
        tool_id = str(tool_call.get("tool_id", ""))
        call_id = str(tool_call.get("tool_call_id", ""))
        arguments = tool_call.get("arguments") or {}
        if isinstance(arguments, dict):
            arguments = _decode_encoded_fields(definition, _split_leaked_markers(arguments))
        submitted = arguments
        if isinstance(arguments, dict):
            arguments = _rename_coordinate_synonyms(definition, arguments)
        arguments = _drop_unused_read_identity(definition, arguments)
        if isinstance(arguments, dict):
            arguments = _clamp_read_counts(definition, _drop_undeclared_nulls(definition, arguments))
        if definition.normalize is not None and isinstance(arguments, dict):
            arguments = definition.normalize(arguments)
        reader_schema = None
        if tool_id == "run_operation":
            reader = self._definitions.get("inspect_operation_contract")
            scope = metadata or {}
            if (reader is not None and reader.side_effect == "none"
                    and ("request_tool_names" not in scope or reader.tool_id in scope["request_tool_names"])
                    and ("allowed_operations" not in scope or "operation.multi_step" in scope["allowed_operations"])):
                reader_schema = reader.input_schema
        offered = (metadata or {}).get("request_tool_names")
        address_readers = tuple(name for name in ADDRESS_READERS
                                if name in self._definitions and (offered is None or name in offered))
        arguments, failures = _validate_arguments(definition.input_schema, arguments)
        if failures and tool_id == "run_operation":
            if hint := proposal_form_hint(self, session_id, definition.input_schema, tool_call.get("arguments"), metadata or {}):
                return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False,
                                  error="invalid_tool_arguments", error_details=[hint])
        details = _explain_errors(definition.input_schema, arguments, failures, reader_schema, address_readers,
                                  (metadata or {}).get("address_snapshot")) if failures else []
        if details:
            if tool_id == "run_operation" and isinstance(arguments, dict) and "intent" in arguments:
                design_error = self._design_error(definition.input_schema, arguments, session_id, metadata, reader_schema)
                if design_error:
                    return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False,
                                      error="invalid_tool_arguments", error_details=[design_error])
            if tool_id == "update_plan":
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
            for detail in details:
                if not (detail.get("expected_type") in {"object", "array"}
                        and detail.get("actual_type") == "string"):
                    continue
                path = str(detail.get("path") or "")
                value = arguments.get(path) if path and path != "<root>" else None
                if not isinstance(value, str):
                    continue
                problem = _json_text_problem(value)
                if not problem:
                    continue
                # Parsed text is decoded before validation, so a string here is broken JSON: say where, for any field.
                # `changes` lost 7 calls this way in the 2026-11-02 rounds; `completion` lost cs_hetero.open.1 ten of its sixty.
                detail.update(problem)
                where = f"{path}: broken JSON at char {problem['text_breaks_at']}"
                if "text_expected_close" in problem:
                    unclosed = "object" if problem["text_expected_close"] == "}" else "array"
                    where += (f": {problem['text_found']!r} comes before the {unclosed} opened last "
                              f"is closed; write {problem['text_expected_close']!r} first")
                kind = detail["expected_type"]
                attributed = (path == "changes" and tool_id == "run_operation"
                              and isinstance((submitted or {}).get(path), str))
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
                hint = _changes_delimiter_hint(definition.input_schema, arguments, problem) if path == "changes" else None
                if hint:
                    detail.pop("text_before_break", None)
                    detail["message"] = f"{where}. {short_rest}"
                    if len(json.dumps({**detail, **hint}, allow_nan=False)) < MAX_VALIDATION_DETAIL_CHARS:
                        detail.update(hint)
                        details = [detail]
                        break
            envelope = _operation_envelope_example(definition.input_schema, arguments)
            if envelope is not None:
                example, patch = envelope
                illustrated = {**details[0], "example_arguments_patch": patch,
                    "example_scope": "Schema-only format suggestion; not executed. Correct the arguments and resubmit. Normal source, method preflight and approval still apply."}
                if len(json.dumps(illustrated, allow_nan=False)) < MAX_VALIDATION_DETAIL_CHARS:
                    details[0] = illustrated
            else:
                example = _operation_change_example(definition.input_schema, arguments)
            if example is not None:
                illustrated = {**details[0], "example_arguments": example,
                    "example_scope": "Schema-only format suggestion; not executed. Correct the arguments and resubmit. Normal source, method preflight and approval still apply."}
                if len(json.dumps(illustrated, allow_nan=False)) < MAX_VALIDATION_DETAIL_CHARS:
                    details[0] = illustrated
            if not any("example_arguments_patch" in detail for detail in details):
                from .argument_repair import argument_repair

                repair = argument_repair(definition.input_schema, arguments, failures=failures)
                if tool_id == "run_operation" and repair:
                    declared = definition.input_schema.get("properties", {})
                    if any(e["op"] == "remove" and e["path"][1:] in declared for e in repair):
                        repair = None
                        details = [{"path": "<root>", "constraint": "oneOf",
                                    "message": "Nothing ran. Conflicting proposal forms. Preserve requested preflight, "
                                               "operation and bound references. Clarify the intended form before retrying."}]
                offered = {**details[0], "example_arguments_patch": repair, "example_scope": ARGUMENT_REPAIR_SCOPE}
                if repair and len(json.dumps(offered, allow_nan=False)) < MAX_VALIDATION_DETAIL_CHARS:
                    details[0] = offered
            return ToolResult(
                tool_call_id=call_id,
                tool_id=tool_id,
                ok=False,
                error="invalid_tool_arguments",
                error_details=details,
            )
        try:
            context = ToolContext(session_id=session_id, metadata=dict(metadata or {}))
            if definition.side_effect == "none":
                def checked_read():
                    if self._read_guard is not None:
                        self._read_guard(tool_id, arguments, context)
                    return definition.handler(arguments, context)

                output = await asyncio.to_thread(checked_read)
            else:
                output = definition.handler(arguments, context)
            if inspect.isawaitable(output):
                output = await output
            if definition.max_output_budget is not None:
                serialized = json.dumps(output, ensure_ascii=False, sort_keys=True)
                if len(serialized) > definition.max_output_budget:
                    output = _bounded_tool_output(output, definition.max_output_budget)
                    serialized = json.dumps(output, ensure_ascii=False, sort_keys=True)
                    if len(serialized) > definition.max_output_budget:
                        return ToolResult(
                            tool_call_id=call_id,
                            tool_id=tool_id,
                            ok=False,
                            error="tool_output_budget_exceeded",
                            error_details=[
                                {
                                    "message": "tool output could not be projected within the declared budget"
                                }
                            ],
                        )
            return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=True, output=output)
        except AnalysisLoopSelectionError as exc:
            # Recovery contains source identities and a read-only next call, never
            # an authorized substitute. It has the same bound as other tool data.
            budget = 8000 if definition.max_output_budget is None else min(8000, definition.max_output_budget)
            output = _bounded_tool_output({"status": "needs_target_decision", "executed": False,
                "code": exc.code, "recovery": exc.details["recovery"]}, budget)
            return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False, output=output,
                error=exc.code, error_details=[{"message": str(exc)[:MAX_VALIDATION_MESSAGE_CHARS]}])
        except ToolVisibleError as exc:
            return ToolResult(
                tool_call_id=call_id,
                tool_id=tool_id,
                ok=False,
                error=exc.code if isinstance(exc, ToolPermissionError) else type(exc).__name__,
                error_details=[_input_fault_detail(str(exc))],
            )
        except Exception as exc:
            # A refusal of the AGENT'S OWN submission is useless without its
            # reason: surfacing only the class name leaves the model nothing to
            # correct, so it re-submits the same broken payload until the step
            # budget is gone. That exact loop was observed on a live turn.
            input_fault = _is_agent_input_fault(exc)
            error_id = None
            details = None
            if input_fault:
                detail = _input_fault_detail(str(exc), operation_arguments=submitted if tool_id == "run_operation" else None,
                                             workflow_reader_available=reader_schema is not None)
                details = [detail]
                if ("rejected_step_operation_id" in detail and isinstance(submitted, dict)
                        and submitted.get("operation_id") == "operation.multi_step"):
                    from .refusal_workflow import explain_workflow_envelope

                    explain_workflow_envelope(arguments, details, reader_schema)
            else:
                # Replaying a recorded call must reproduce its model-visible
                # payload. Correlate identity only, never raw inputs/errors.
                error_id = hashlib.sha256(json.dumps([
                    "workbench.agent.tool-error.v1", session_id, call_id, tool_id,
                ], separators=(",", ":")).encode()).hexdigest()
                call_sha256 = hashlib.sha256(json.dumps([
                    "workbench.agent.tool-call.v1", tool_id, submitted,
                ], separators=(",", ":"), default=str).encode()).hexdigest()
                logging.getLogger(__name__).exception(
                    "Unexpected tool failure; error_id=%s site=%s call_sha256=%s",
                    error_id, _error_site(exc), call_sha256,
                    extra={"error_id": error_id, "tool_id": tool_id, "call_sha256": call_sha256,
                           "error_site": _error_site(exc), "error_class": type(exc).__name__,
                           "tool_call_id": call_id, "session_id": session_id},
                )
            return ToolResult(
                tool_call_id=call_id,
                tool_id=tool_id,
                ok=False,
                error=type(exc).__name__,
                error_details=details,
                error_id=error_id,
            )
