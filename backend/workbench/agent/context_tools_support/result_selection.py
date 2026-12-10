"""Read chosen items of a long result list by the value of one of their fields.

A public result view has a fixed item budget, so a list of per-node, per-group or
per-term rows can be cut before the row a question names (v1.9.2 exploratory QR55,
qrdata.403: the closeness of the seventh of sixteen network nodes). Selecting rows
by a field value keeps every other part of the result and reads only those rows.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

MAX_VALUES = 16


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    return isinstance(left, str) and isinstance(right, str) and left.strip().casefold() == right.strip().casefold()


def select_items(value: Any, field: str, wanted: Sequence[Any]) -> tuple[Any, int, int]:
    """Keep, in every list of mappings that carry ``field``, the items whose value matches; (result, kept, of)."""
    if isinstance(value, Mapping):
        kept = of = 0
        selected: dict[Any, Any] = {}
        for key, item in value.items():
            selected[key], item_kept, item_of = select_items(item, field, wanted)
            kept, of = kept + item_kept, of + item_of
        return selected, kept, of
    if isinstance(value, list):
        rows = [item for item in value if isinstance(item, Mapping) and field in item]
        if rows:
            matched = [item for item in rows if any(_same(item[field], target) for target in wanted)]
            return matched, len(matched), len(rows)
        kept = of = 0
        selected_list = []
        for item in value:
            chosen, item_kept, item_of = select_items(item, field, wanted)
            selected_list.append(chosen)
            kept, of = kept + item_kept, of + item_of
        return selected_list, kept, of
    return value, 0, 0


def item_fields(value: Any) -> list[str]:
    """Text fields that name the items of the result's lists, longest list first; every one, for the caller to cut."""
    lists: list[list[Mapping[str, Any]]] = []

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            rows = [item for item in node if isinstance(item, Mapping)]
            if len(rows) > 1:
                lists.append(rows)
            for item in node:
                walk(item)

    walk(value)
    fields: list[str] = []
    for rows in sorted(lists, key=len, reverse=True):
        for key, item in rows[0].items():
            if isinstance(key, str) and isinstance(item, str) and key not in fields:
                fields.append(key)
    return fields


def omitted(value: Any) -> bool:
    if isinstance(value, Mapping):
        return "_omitted_item_count" in value or any(omitted(item) for item in value.values())
    if isinstance(value, list):
        return any(omitted(item) for item in value)
    return False
