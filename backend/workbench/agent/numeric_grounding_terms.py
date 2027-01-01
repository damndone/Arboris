"""A table row that names one coefficient term may only carry that term's own statistics.

Low-precision numbers (0.07, 0.10) round to some unrelated value in almost any result, so the
conversation-wide check passes them. A row headed by a term binds its numbers to that term: each
decimal must be a statistic some read model reported for it, or a calculation result. A column headed
by a descriptive statistic, such as Mean, is checked against that statistic of the variable instead.
"""
from __future__ import annotations

import json
import math
import re
from decimal import Decimal
from typing import Any, Iterable, Iterator, Mapping, NamedTuple, Sequence

from ..services.statistic_evidence import role_name
from .result_payloads import payloads

_MARKUP = re.compile(r"[*`]|(?<!\w)_|_(?!\w)")
_BOUND = re.compile(r"[<>≤≥]=?\s*$")


def _term_entries(value: Any, key: str = "term"):
    if isinstance(value, Mapping):
        if isinstance(value.get(key), str) and value[key]:
            yield value[key], value
        for item in value.values():
            yield from _term_entries(item, key)
    elif isinstance(value, list):
        for item in value:
            yield from _term_entries(item, key)


def context_packet(content: Any) -> Any:
    """The facts of a ``workbench_context`` message, which follow its first line."""
    try:
        return json.loads(content.split("\n", 1)[-1]) if isinstance(content, str) else None
    except (ValueError, RecursionError):
        return None


def _selected_result_summaries(messages: Sequence[Mapping[str, Any]]) -> Iterator[Any]:
    """What the Workbench showed the model about the selected result; it names each coefficient by ``variable``."""
    for message in messages:
        if message.get("role") == "system" and message.get("name") == "workbench_context":
            yield context_packet(message.get("content"))


def _numbers(entry: Mapping[str, Any]) -> dict[str, Decimal]:
    return {k: Decimal(str(v)) for k, v in entry.items()
            if type(v) is int or type(v) is float and math.isfinite(v)}


def term_statistics(messages: Sequence[Mapping[str, Any]]) -> dict[str, list[dict[str, Decimal]]]:
    """Keep statistic roles together within each published coefficient row.

    A term is checked once a result reports it; the selected result's summary then counts as evidence for it too.
    """
    found: dict[str, list[dict[str, Decimal]]] = {}
    for packet in payloads(messages):
        for term, entry in _term_entries(packet):
            found.setdefault(term, []).append(_numbers(entry))
    for packet in _selected_result_summaries(messages) if found else ():
        for term, entry in _term_entries(packet, "variable"):
            if term in found and "estimate" in entry:
                found[term].append(_numbers(entry))
    return found


_DESCRIPTIVE = frozenset({
    "mean", "median", "standard deviation", "variance", "minimum", "maximum", "skewness", "kurtosis",
    "first quartile", "third quartile",
})
_DESCRIPTIVE_NAMES = {
    "std": "standard deviation", "average": "mean", "平均值": "mean", "最小值": "minimum", "最大值": "maximum",
    "偏度": "skewness", "峰度": "kurtosis",
}


def _descriptive_role(name: str) -> str | None:
    plain = " ".join(re.sub(r"[.*`]", " ", name).lower().split())
    role = _DESCRIPTIVE_NAMES.get(plain) or role_name(plain)
    return role if role in _DESCRIPTIVE else None


def _described(value: Any, names: frozenset[str], found: dict[tuple[str, str], list[Decimal]]) -> None:
    """Collect the descriptive statistics reported under each named variable, by role."""
    if isinstance(value, list):
        for item in value:
            _described(item, names, found)
    elif isinstance(value, Mapping):
        for name, item in value.items():
            if name in names and isinstance(item, Mapping):
                for key, number in item.items():
                    role = _descriptive_role(str(key))
                    if role and (type(number) is int or type(number) is float and math.isfinite(number)):
                        found.setdefault((name, role), []).append(Decimal(str(number)))
            _described(item, names, found)


def _as_written(term: str) -> str:
    return rf"(?<![A-Za-z0-9_.:]){re.escape(term)}(?![A-Za-z0-9_(²³]|:[A-Za-z_]|\.\w|\^\d|\*\*\d)"


def term_positions(text: str, terms: Iterable[str]) -> list[tuple[int, str]]:
    """Where a text names each of the terms, in order."""
    return sorted((match.start(), term) for term in terms if term in text
                  for match in re.finditer(_as_written(term), text))


def named_terms(text: str, terms: Iterable[str]) -> list[str]:
    """The terms a text names, less any that is part of a longer one it names."""
    plain = _MARKUP.sub("", text)
    named = [term for term in terms if term in plain and re.search(_as_written(term), plain)]
    return [term for term in named if not any(term != other and term in other for other in named)]


_FIT = re.compile(r"R²|R\^2|\bR2\b|R-squared|\b(?:AIC|BIC)\b", re.I)
_FORMULA = re.compile(r"~|\+|\bonly\b|仅|控制|调整|不含|不加|剔除|去掉|排除|\bwith(?:out)?\b|\b(?:excluding|omitting|dropping)\b|\badjust|^\W*(?:m|model|模型)\s*\d|\w\s*[×*]\s*\w|=\s*\d+(?![\d.])")


def _named_term(cell: str, terms: Sequence[str]) -> str | None:
    """The one term a heading names; a formula, an added regressor or a group such as x=1 heads other numbers."""
    if _FORMULA.search(_MARKUP.sub("", cell)) and _MARKUP.sub("", cell).strip() not in terms:
        return None
    from .numeric_grounding_prose import heads_a_model

    named = named_terms(cell, terms)
    return named[0] if len(named) == 1 and not heads_a_model(_MARKUP.sub("", cell), named[0]) else None


_FIELDS = {
    "estimate": "estimate", "coefficient": "estimate", "coef": "estimate", "系数": "estimate", "估计值": "estimate",
    "se": "std_error", "stderror": "std_error", "stderr": "std_error", "standarderror": "std_error", "标准误": "std_error",
    "p": "p_value", "p值": "p_value", "pvalue": "p_value", "ciupper": "ci_upper", "cilower": "ci_lower",
}


class TableRow(NamedTuple):
    cells: list[str]
    columns: list[str | None]
    starts: list[int]
    table: int
    headers: list[str]


def _table_rows(reply: str) -> Iterator[TableRow]:
    """The rows of each Markdown table; ``starts`` are the positions of the cells in the reply."""
    columns: list[str | None] = []
    previous: list[str] = []
    headers: list[str] = []
    offset = table = 0
    for line in reply.splitlines(keepends=True):
        begin = offset + len(line) - len(line.lstrip())
        offset += len(line)
        body = line.strip()
        begin += len(body) - len(body.lstrip("|"))
        cells, starts = [], []
        for part in body.strip("|").split("|"):
            starts.append(begin + len(part) - len(part.lstrip()))
            cells.append(part.strip())
            begin += len(part) + 1
        if not body.startswith("|") or len(cells) < 2:
            columns, previous, headers = [], [], []
            table += 1
            continue
        if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            columns = [_FIELDS.get(re.sub(r"[\s._*`-]", "", c.lower())) for c in previous]
            headers = previous
            continue
        previous = cells
        yield TableRow(cells, columns if len(columns) == len(cells) else [None] * len(cells), starts, table,
                       headers if len(headers) == len(cells) else [""] * len(cells))


def term_row_findings(reply: str, messages: Sequence[Mapping[str, Any]], results=(), *, resolved=frozenset(), rows_of=None):
    """Findings for decimals in term-headed table rows that the term's statistics do not support."""
    from .numeric_grounding import Evidence, Finding, _REPLY_NUMBER, _reply_value
    from .numeric_grounding_prose import states_a_decrease

    if "|" not in reply:
        return ()
    statistics = term_statistics(messages)
    if not statistics:
        return ()
    calculated = Evidence(results)
    terms = sorted(statistics, key=len, reverse=True)
    described: dict[tuple[str, str], list[Decimal]] = {}
    for packet in payloads(messages):
        _described(packet, frozenset(statistics), described)
    findings, seen = [], set()
    for cells, columns, starts, _, headers in _table_rows(reply):
        term = _named_term(cells[0], terms)
        if term is None:
            continue
        rows = statistics[term]
        own = Evidence(v for row in rows for v in row.values())
        candidates = rows
        for cell, field, start, header in zip(cells[1:], columns[1:], starts[1:], headers[1:]):
            if _FIT.search(header):
                continue
            own_description = described.get((term, _descriptive_role(header) or ""))
            for match in _REPLY_NUMBER.finditer(cell):
                text = match.group("number")
                value = _reply_value(match)
                if (value is None or "." not in text or _BOUND.search(cell, 0, match.start())
                        or start + match.start() in resolved
                        or rows_of is not None and rows_of.of(start + match.start(), term)):
                    continue
                expected = own
                if own_description:
                    expected = Evidence(own_description)
                    if expected.supports(value) or calculated.supports(value):
                        continue
                elif field and columns.count(field) == 1 and any(field in row for row in rows):
                    matching = [r for r in candidates if field in r and Evidence([r[field]]).supports(value)]
                    if matching:
                        candidates = matching
                        continue
                    expected = Evidence(r[field] for r in candidates if field in r)
                elif own.supports(value) or calculated.supports(value) or (
                        text[0].isdigit() and own.supports(-value)
                        and states_a_decrease(reply, start + match.start(), start + match.end())):
                    continue
                if (term, text) not in seen:
                    seen.add((term, text))
                    findings.append(Finding(f"{term}: {text}", expected.closest(value)))
    return tuple(findings)
