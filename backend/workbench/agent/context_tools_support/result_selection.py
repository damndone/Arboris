"""Select public result items by scalar field values before applying display limits."""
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


def select_items(value: Any, field: str, wanted: Sequence[Any]) -> tuple[Any, int, int, int]:
    """Return the filtered tree, matches, items carrying the field and incomparable items."""
    kept = of = incomparable = 0
    if isinstance(value, Mapping):
        selected: dict[Any, Any] = {}
        for key, item in value.items():
            selected[key], count, total, skipped = select_items(item, field, wanted)
            kept += count
            of += total
            incomparable += skipped
        return selected, kept, of, incomparable
    if isinstance(value, list):
        matched = []
        for item in value:
            if not isinstance(item, Mapping) or field not in item:
                continue
            of += 1
            cell = item[field]
            if not isinstance(cell, (str, int, float)):
                incomparable += 1
            elif any(_same(cell, target) for target in wanted):
                matched.append(item)
        if of:
            return matched, len(matched), of, incomparable
        for item in value:
            chosen, count, total, skipped = select_items(item, field, wanted)
            matched.append(chosen)
            kept += count
            of += total
            incomparable += skipped
        return matched, kept, of, incomparable
    return value, 0, 0, 0


def item_fields(value: Any) -> list[str]:
    """Prefer text identifiers on the longest visible list, then numeric fields if needed."""
    lists: list[tuple[int, Mapping[str, Any]]] = []

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            first = next((item for item in node if isinstance(item, Mapping)), None)
            if first:
                lists.append((len(node), first))
            for item in node:
                walk(item)

    walk(value)
    labels: dict[str, None] = {}
    numbers: dict[str, None] = {}
    for _, row in sorted(lists, key=lambda pair: -pair[0]):
        for key, item in row.items():
            if not isinstance(key, str) or key == "_omitted_item_count":
                continue
            if isinstance(item, str) and not item.startswith("[omitted:"):
                labels[key] = None
            elif type(item) in (int, float):
                numbers[key] = None
    return list(labels or numbers)


def omitted(value: Any) -> bool:
    if isinstance(value, Mapping):
        return "_omitted_item_count" in value or any(omitted(item) for item in value.values())
    if isinstance(value, list):
        return any(omitted(item) for item in value)
    return False
