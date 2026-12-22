"""A workflow that squares a column by multiplying it by itself, rewritten as a polynomial model term for the Agent to resend.

A derived square is a separate regressor to every later step, so marginal effects and predictions would
ignore that it moves with its base column. The refusal stays; this builds the corrected changes object.
Nothing here runs anything: the Agent sends the correction itself, and preflight and approval still apply.
"""
from __future__ import annotations

import copy
import json
from typing import Any

SELF_PRODUCT_MARK = "A column times itself is a polynomial model term"


def _same_pair(columns: Any) -> str | None:
    if isinstance(columns, list) and len(columns) == 2 and isinstance(columns[0], str) and columns[0] == columns[1]:
        return columns[0]
    return None


def _squares(step: dict[str, Any]) -> tuple[list[tuple[str, str]], dict[str, Any] | None]:
    """The (output, column) squares a step makes, and the step left over without them (None when nothing is left)."""
    spec = step.get("spec")
    if not isinstance(spec, dict):
        return [], step
    column = _same_pair(spec.get("inputs"))
    if column is not None and isinstance(spec.get("output"), str):
        return [(spec["output"], column)], None
    recipes = spec.get("recipes")
    if not isinstance(recipes, list):
        return [], step
    squares, kept = [], []
    for recipe in recipes:
        column = _same_pair(recipe.get("input_columns")) if isinstance(recipe, dict) else None
        if column is not None and recipe.get("operator") == "multiply" and isinstance(recipe.get("output_name"), str):
            squares.append((recipe["output_name"], column))
        else:
            kept.append(recipe)
    if not squares:
        return [], step
    return squares, ({**step, "spec": {**spec, "recipes": kept}} if kept else None)


def _with_polynomials(holder: dict[str, Any], squares: dict[str, str]) -> None:
    predictors = holder.get("predictors")
    if not isinstance(predictors, list):
        return
    used = [name for name in predictors if name in squares]
    if not used:
        return
    holder["predictors"] = [name for name in predictors if name not in squares]
    polynomials = holder.get("polynomials") if isinstance(holder.get("polynomials"), list) else []
    present = {item.get("column") for item in polynomials if isinstance(item, dict)}
    holder["polynomials"] = polynomials + [{"column": squares[name], "degree": 2} for name in used
                                           if squares[name] not in present]


def corrected_self_product_changes(changes: Any) -> dict[str, Any] | None:
    """The changes with each self-product removed and its uses turned into degree-2 polynomials, or None."""
    steps = changes.get("steps") if isinstance(changes, dict) else None
    if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        return None
    squares: dict[str, str] = {}
    removed: dict[str, dict[str, Any]] = {}
    rebuilt = []
    for step in copy.deepcopy(steps):
        made, rest = _squares(step)
        squares.update(made)
        if rest is None:
            removed[str(step.get("step_id"))] = step
        else:
            rebuilt.append(rest)
    if not squares:
        return None
    for step in rebuilt:
        depends = step.get("depends_on")
        if isinstance(depends, list):
            step["depends_on"] = list(dict.fromkeys(
                inherited for name in depends
                for inherited in (removed[name].get("depends_on") or [] if name in removed else [name])))
        spec = step.get("spec")
        if not isinstance(spec, dict):
            continue
        source = spec.get("source")
        if isinstance(source, dict) and source.get("from_step") in removed:
            upstream = (removed[source["from_step"]].get("spec") or {}).get("source")
            if upstream is None:
                spec.pop("source")
            else:
                spec["source"] = upstream
        _with_polynomials(spec, squares)
        for branch in spec.get("branches") or ():
            if isinstance(branch, dict):
                _with_polynomials(branch, squares)
    text = json.dumps(rebuilt)
    if any(json.dumps(name) in text for name in [*squares, *removed]):
        return None
    return {**changes, "steps": rebuilt}


def self_product_detail(message: str, arguments: Any) -> dict[str, Any] | None:
    """The refusal with a corrected changes object the Agent may resend, when one follows from the workflow alone."""
    if SELF_PRODUCT_MARK not in message or not isinstance(arguments, dict):
        return None
    corrected = corrected_self_product_changes(arguments.get("changes"))
    if corrected is None:
        return None
    return {"message": message, "corrected_changes": corrected,
            "retry_hint": "Nothing ran. If this is what you meant, send corrected_changes as the changes object: "
                          "the square is a degree-2 polynomial on the model, so later effects account for it. "
                          "Preflight and approval still apply."}
