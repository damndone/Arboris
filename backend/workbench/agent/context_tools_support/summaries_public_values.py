"""Summaries: bounded read-only context projection. (public values)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from collections.abc import Mapping
from typing import Any

from ..bounds import head


_MAX_GROUPS_PROJECTED = 12
_BINDING_FIELDS = frozenset({"operation_id", "source_columns", "group_sizes"})


def _bounded_test_by_group(block: Mapping[str, Any]) -> dict[str, Any]:
    groups, unlisted = head((group for group in block.get("groups") or [] if isinstance(group, Mapping)),
                            _MAX_GROUPS_PROJECTED)
    return {
        "column": block.get("column"),
        "estimated_groups": block.get("estimated_groups"),
        "groups": [
            {key: group.get(key) for key in ("key", "nobs", "status", "reason") if group.get(key) is not None}
            for group in groups
        ],
        **({"groups_omitted": unlisted} if unlisted else {}),
        "adjustment_across_groups": block.get("adjustment_across_groups"),
        "comparing_groups": block.get("comparing_groups"),
    }


_PUBLIC_RESULT_DENIED_KEYS = frozenset(
    {
        "_omitted_item_count",
        "data",
        "dataset",
        "file",
        "filename",
        "path",
        "raw_rows",
        "rows",
        "records",
        "rendered_path",
        "residuals",
        "source_rows",
        "row_ids",
        "fitted_values",
        "fitted_values_preview",
        "residuals_preview",
        "linear_predictor",
        "linear_predictor_preview",
        "fitted_row_mask",
        "values",
    }
)


@dataclass
class _PublicResultBudget:
    """One aggregate budget for a public artifact projection."""

    remaining_items: int = 96
    remaining_string_characters: int = 2048
    remaining_key_characters: int = 1600
    omitted_items: int = 0
    compact_order: frozenset[str] = frozenset()


def _bounded_public_result_value(
    value: Any,
    *,
    depth: int = 0,
    budget: _PublicResultBudget | None = None,
    max_depth: int = 4,
) -> Any:
    """Keep typed bindings and rows. A repeated order in nested details can use lossless JSON text."""

    budget = budget or _PublicResultBudget()
    if budget.remaining_items <= 0:
        budget.omitted_items += 1
        return "[omitted: result item budget]"
    budget.remaining_items -= 1
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        limit = min(300, budget.remaining_string_characters)
        if limit <= 0:
            budget.omitted_items += 1
            return "[omitted: result string budget]"
        # Charge what is kept, not the cap: charging the cap let seven short
        # labels exhaust the budget and blank out every later test name.
        budget.remaining_string_characters -= min(len(value), limit)
        if len(value) > limit:
            budget.omitted_items += 1
        return value[:limit]
    if depth >= max_depth:
        budget.omitted_items += 1
        return "[omitted: nesting limit]"
    if isinstance(value, list):
        if (budget.compact_order and depth >= 4 and len(value) == len(budget.compact_order)
                and all(isinstance(label, str) for label in value) and set(value) == budget.compact_order):
            ordered = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            if len(ordered) <= min(300, budget.remaining_string_characters):
                budget.remaining_string_characters -= len(ordered)
                return ordered
        bounded_list: list[Any] = []
        for item in value:
            if len(bounded_list) >= 16 or budget.remaining_items <= 0:
                budget.omitted_items += 1
                break
            if isinstance(item, (dict, list, str, int, float, bool)) or item is None:
                bounded_list.append(
                    _bounded_public_result_value(item, depth=depth + 1, budget=budget, max_depth=max_depth)
                )
        return bounded_list
    if not isinstance(value, dict):
        budget.omitted_items += 1
        return "[omitted: unsupported value]"
    kept: dict[str, Any] = {}
    omissions_at_entry = budget.omitted_items
    admitted: list[tuple[str, str]] = []
    keys = sorted(value)
    if not _BINDING_FIELDS.isdisjoint(value):
        keys.sort(key=lambda key: key not in _BINDING_FIELDS)
    for key in keys:
        if not isinstance(key, str):
            continue
        normalized = key.lower()
        if normalized in _PUBLIC_RESULT_DENIED_KEYS or normalized.startswith("raw_"):
            continue
        if (
            len(admitted) >= 24
            or budget.remaining_items <= 0
            or budget.remaining_key_characters <= 0
        ):
            budget.omitted_items += 1
            break
        key_limit = min(64, budget.remaining_key_characters)
        bounded_key = key[:key_limit]
        budget.remaining_key_characters -= len(bounded_key)
        if len(key) > key_limit:
            budget.omitted_items += 1
        if any(bounded_key == earlier for earlier, _ in admitted):
            budget.omitted_items += 1
            continue
        admitted.append((bounded_key, key))

    def priority(pair):
        key = pair[1]
        if key in _BINDING_FIELDS:
            return 0
        if _short(value[key]):
            return 1
        return 2 if key in {"results", "effect"} else 3

    for bounded_key, key in sorted(admitted, key=priority):
        if key == "source_columns" and depth == 0 and _reserve_binding(value[key], budget):
            kept[bounded_key] = list(value[key])
            continue
        kept[bounded_key] = _bounded_public_result_value(
            value[key], depth=depth + 1, budget=budget, max_depth=max_depth
        )
    bounded = {bounded_key: kept[bounded_key] for bounded_key, _ in admitted}
    omitted_here = budget.omitted_items - omissions_at_entry
    if omitted_here:
        bounded["_omitted_item_count"] = omitted_here
        if isinstance(value.get("group_sizes"), list) and bounded.get("group_sizes") != value["group_sizes"]:
            bounded["group_sizes_incomplete"] = True
    return bounded


def _reserve_binding(columns, budget):
    """Preserve complete source identity in the existing total item and text budgets."""
    if not isinstance(columns, list) or not 16 < len(columns) <= budget.remaining_items - 16:
        return False
    if not all(isinstance(name, str) and 0 < len(name) <= 300 for name in columns) or len(set(columns)) != len(columns):
        return False
    size = sum(map(len, columns))
    if size > budget.remaining_string_characters:
        return False
    budget.remaining_items -= len(columns) + 1
    budget.remaining_string_characters -= size
    return True


_SHORT_TEXT = 64


def _short(value: Any) -> bool:
    """A number, a label or a short list of labels: charged before longer text, so prose cannot crowd out a name."""
    if value is None or isinstance(value, (bool, int, float)):
        return True
    if isinstance(value, str):
        return len(value) <= _SHORT_TEXT
    if isinstance(value, list):
        return len(value) <= 4 and all(isinstance(item, (str, int, float, bool)) and len(str(item)) <= _SHORT_TEXT
                                       for item in value)
    return False
