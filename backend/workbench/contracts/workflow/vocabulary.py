"""Read a step field written under another name of a declared concept as the field the step declares.

One rule for every operation, applied where the GUI, the CLI and the Agent validate a workflow step
(``validate_workflow_steps``) and where the Agent's ``run_operation`` normalizes its steps, so all three
read the same spelling the same way. The vocabularies are in ``contracts.common.field_semantics``.

A written name is renamed only when it has exactly one reading: the step does not declare that name, the
holder (the spec itself, or one of its closed nested objects such as ``column_bindings`` and ``options``)
declares exactly one field of the same concept, that field is not already given, no other written name in
the step maps to it, and the value fits that field's declared shape. A name written at the top of a spec may
land in a nested holder; a nested name stays in its holder. Anything else is left for validation to refuse.

A level written under the other kind's name is converted exactly in decimal (alpha=0.05 is
confidence_level=0.95, the float a caller would have typed), and only into a field whose declared marker is a
significance or confidence level and accepts that name.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...contracts.common.errors import OperationValidationError
from ...contracts.common.field_semantics import (
    CONCEPTS, accepted_level_names, complement, is_level_number, level_kind, level_problem,
    written_concept, written_level_kind,
)
from .contracts import StepSpecContract
from .registry import WORKFLOW_STEP_SPEC_CONTRACTS

_COMPOSITION_FIELDS = frozenset({"source", "source_artifact_fingerprint"})
_TYPE_CHECKS = {
    "string": lambda value: isinstance(value, str),
    "nullable_string": lambda value: value is None or isinstance(value, str),
    "list": lambda value: isinstance(value, list),
    "object": lambda value: isinstance(value, Mapping),
    "number": is_level_number,
    "integer": lambda value: type(value) is int,
    "boolean": lambda value: type(value) is bool,
}


def _closed_holders(contract: StepSpecContract) -> dict[str, Mapping[str, Any]]:
    return {name: schema["properties"] for name, schema in contract.field_schemas.items()
            if isinstance(schema, Mapping) and isinstance(schema.get("properties"), Mapping)
            and schema.get("additionalProperties") is False}


def _fits(value: Any, schema: Any, declared_type: str | None) -> bool:
    from .validation import _schema_value_matches

    if isinstance(schema, Mapping) and schema:
        return _schema_value_matches(value, schema)
    check = _TYPE_CHECKS.get(str(declared_type))
    return check is None or check(value)


def _path(holder: str | None, name: str) -> str:
    return name if holder is None else f"{holder}.{name}"


def _target(operation_id: str, written_at: str | None, key: str, value: Any,
            candidates: list[tuple[str | None, Mapping[str, Any]]],
            contract: StepSpecContract) -> tuple[str | None, str, Any] | None:
    """(holder, declared name, value to store) for one written name, or None when it has no single reading."""

    if any(key in declared for _, declared in candidates):
        return None
    written_kind = written_level_kind(key)
    if written_kind is not None:
        levels = [(holder, name, schema) for holder, declared in candidates for name, schema in declared.items()
                  if level_kind(schema) is not None and key in accepted_level_names(schema)]
        if len(levels) != 1 or not is_level_number(value):
            return None
        holder, name, schema = levels[0]
        if level_kind(schema) == written_kind:
            return holder, name, value
        problem = level_problem(_path(written_at, key), written_kind, value)
        if problem is not None:
            raise OperationValidationError(
                f"{operation_id} field {problem}. This step declares {_path(holder, name)}, "
                f"{'a confidence' if level_kind(schema) == 'confidence' else 'a significance'} level")
        return holder, name, complement(value)
    concept = written_concept(key)
    if concept is None:
        return None
    fields = [(holder, name) for holder, declared in candidates for name in declared
              if name in CONCEPTS[concept].declared]
    if len(fields) != 1:
        return None
    holder, name = fields[0]
    schema = (contract.field_schemas.get(name) if holder is None
              else dict(candidates)[holder].get(name))
    declared_type = contract.field_types.get(name) if holder is None else None
    return (holder, name, value) if _fits(value, schema, declared_type) else None


def canonical_step_spec(operation_id: str, spec: Mapping[str, Any], label: Any = None) -> dict[str, Any]:
    """The spec with each concept or level synonym renamed to the field the step declares, noted per rename.

    Raises OperationValidationError when a level is written under the other kind's name with a value that
    belongs to neither reading (alpha=0.95 for a step that declares confidence_level).
    """

    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation_id)
    if contract is None:
        return dict(spec)
    holders = _closed_holders(contract)
    result = {key: dict(value) if key in holders and isinstance(value, Mapping) else value
              for key, value in spec.items()}
    top: list[tuple[str | None, Mapping[str, Any]]] = [
        (None, {name: contract.field_schemas.get(name, {}) for name in contract.fields})]
    nested = [(holder, declared) for holder, declared in holders.items()
              if result.get(holder) is None or isinstance(result.get(holder), dict)]
    moves: list[tuple[str | None, str, str | None, str, Any]] = []
    for key in [key for key in result if key not in contract.allowed and key not in _COMPOSITION_FIELDS]:
        target = _target(operation_id, None, key, result[key], top + nested, contract)
        if target is not None:
            moves.append((None, key, *target))
    for holder, declared in nested:
        values = result.get(holder)
        for key in [key for key in values or () if key not in declared]:
            target = _target(operation_id, holder, key, values[key], [(holder, declared)], contract)
            if target is not None:
                moves.append((holder, key, *target))
    destinations = [(to_holder, name) for _, _, to_holder, name, _ in moves]
    notes = []
    for from_holder, key, to_holder, name, value in moves:
        present = result if to_holder is None else result.get(to_holder) or {}
        if destinations.count((to_holder, name)) > 1 or name in present:
            continue
        if to_holder is not None and result.get(to_holder) is None:
            result[to_holder] = {}
        destination = result if to_holder is None else result[to_holder]
        written = (result if from_holder is None else result[from_holder]).pop(key)
        destination[name] = value
        shown = "" if written is value else f"={written}"
        converted = "" if written is value else f"={value} (1 - {written})"
        notes.append(f"{_path(from_holder, key)}{shown} is {_path(to_holder, name)}{converted}")
    if notes:
        from ...research_contracts import binding_note as tool_note

        tool_note(f"step {label or operation_id}: in {operation_id}, " + "; ".join(notes) + "; used as that.")
    return result


__all__ = ["canonical_step_spec"]
