"""A table row that names one coefficient term may only carry that term's own statistics.

Low-precision numbers (0.07, 0.10) round to some unrelated value in almost any result, so the
conversation-wide check passes them. A row headed by a term binds its numbers to that term: each
decimal must be a statistic some read model reported for it, or a calculation result.
"""
from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import Any, Mapping, Sequence

from .result_payloads import payloads

_MARKUP = re.compile(r"[*`]|(?<!\w)_|_(?!\w)")
_BOUND = re.compile(r"[<>≤≥]=?\s*$")


def _term_entries(value: Any):
    if isinstance(value, Mapping):
        if isinstance(value.get("term"), str) and value["term"]:
            yield value
        for item in value.values():
            yield from _term_entries(item)
    elif isinstance(value, list):
        for item in value:
            yield from _term_entries(item)


def term_statistics(messages: Sequence[Mapping[str, Any]]) -> dict[str, list[dict[str, Decimal]]]:
    """Keep statistic roles together within each published coefficient row."""
    found: dict[str, list[dict[str, Decimal]]] = {}
    for packet in payloads(messages):
        for entry in _term_entries(packet):
            numbers = {k: Decimal(str(v)) for k, v in entry.items()
                       if type(v) is int or type(v) is float and math.isfinite(v)}
            found.setdefault(entry["term"], []).append(numbers)
    return found


def _named_term(cell: str, terms: Sequence[str]) -> str | None:
    plain = _MARKUP.sub("", cell)
    named = [term for term in terms
             if re.search(rf"(?<![A-Za-z0-9_.:]){re.escape(term)}(?![A-Za-z0-9_.:(])", plain)]
    named = [term for term in named if not any(term != other and term in other for other in named)]
    return named[0] if len(named) == 1 else None


_FIELDS = {
    "estimate": "estimate", "coefficient": "estimate", "coef": "estimate", "系数": "estimate", "估计值": "estimate",
    "se": "std_error", "stderror": "std_error", "stderr": "std_error", "standarderror": "std_error", "标准误": "std_error",
    "p": "p_value", "p值": "p_value", "pvalue": "p_value", "ciupper": "ci_upper", "cilower": "ci_lower",
}


def _table_rows(reply):
    columns = []
    previous = []
    for line in reply.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.lstrip().startswith("|") or len(cells) < 2:
            columns = previous = []
            continue
        if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            columns = [_FIELDS.get(re.sub(r"[\s._*`-]", "", c.lower())) for c in previous]
            continue
        previous = cells
        yield cells, columns if len(columns) == len(cells) else [None] * len(cells)


def term_row_findings(reply: str, messages: Sequence[Mapping[str, Any]], results=()):
    """Findings for decimals in term-headed table rows that the term's statistics do not support."""
    from .numeric_grounding import Evidence, Finding, _REPLY_NUMBER, _reply_value

    if "|" not in reply:
        return ()
    statistics = term_statistics(messages)
    if not statistics:
        return ()
    calculated = Evidence(results)
    terms = sorted(statistics, key=len, reverse=True)
    findings, seen = [], set()
    for cells, columns in _table_rows(reply):
        term = _named_term(cells[0], terms)
        if term is None:
            continue
        rows = statistics[term]
        own = Evidence(v for row in rows for v in row.values())
        candidates = rows
        for cell, field in zip(cells[1:], columns[1:]):
            for match in _REPLY_NUMBER.finditer(cell):
                text = match.group("number")
                value = _reply_value(match)
                if value is None or "." not in text or _BOUND.search(cell, 0, match.start()):
                    continue
                expected = own
                if field and columns.count(field) == 1 and any(field in row for row in rows):
                    matching = [r for r in candidates if field in r and Evidence([r[field]]).supports(value)]
                    if matching:
                        candidates = matching
                        continue
                    expected = Evidence(r[field] for r in candidates if field in r)
                elif own.supports(value) or calculated.supports(value):
                    continue
                if (term, text) not in seen:
                    seen.add((term, text))
                    findings.append(Finding(f"{term}: {text}", expected.closest(value)))
    return tuple(findings)
