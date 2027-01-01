"""A change between two fitted models is evidence only as an operation on two identified model statistics.

A reply may subtract, compare in percent or take a ratio of one statistic of two models without calling
``calculate``. Such a value is checked against the unrounded values both models published: the statistic is the
one the row or the sentence names, each operand is a displayed value that identifies its model, and the
operation, unit and direction are those written. Numbers are never paired because their difference fits. When
the models, the statistic or the direction are not unique, nothing is claimed and the general check decides.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import groupby, islice, product
from typing import Any, NamedTuple

from .bounds import head
from .numeric_grounding import _REPLY_NUMBER, Evidence, _reply_value, _rounds_to
from .numeric_grounding_prose import sentence_at, stated_direction
from .numeric_grounding_terms import _FIELDS, _named_term, _table_rows

Statistic = tuple[str, str]
Grid = list[list[tuple[int, str]]]
MAX_MODELS = 32
MAX_CELLS = 2000


@dataclass
class ModelStatistics:
    run_id: str
    model_id: str
    digest: str
    outcome: Any
    values: dict[Statistic, Decimal | None] = field(default_factory=dict)

    def source(self, statistic: Statistic) -> str:
        return "/".join(filter(None, (self.run_id, self.model_id, self.digest, *statistic)))


class Derived(NamedTuple):
    start: int
    end: int
    written: str
    statistic: Statistic
    operation: str
    before: ModelStatistics
    after: ModelStatistics
    raw: Decimal | None
    holds: bool


_MODEL_LABELS = {
    "r2": "r_squared", "rsquared": "r_squared", "r平方": "r_squared",
    **dict.fromkeys(("adjustedr2", "adjr2", "r2adj", "adjustedrsquared", "adjrsquared", "rsquaredadj", "调整r2", "调整后r2",
                     "调整后的r2", "调整r平方", "调整后r平方"), "r_squared_adj"),
    "n": "nobs", "observations": "nobs", "样本量": "nobs", "观测数": "nobs", "样本数": "nobs",
}
_PROSE_LABEL = re.compile(
    r"(?P<adjusted>(?:调整后?的?|\badj(?:usted|\.)?)[ -]*)?(?P<other>(?:pseudo|within|between|overall|伪|组内|组间)[ -]*)?"
    r"(?<![A-Za-z0-9_])R(?:(?:²|2|\^2)(?![A-Za-z0-9_^])|[- ]squared\b|\s*平方)", re.I)
_POINTS = re.compile(r"\s*(?:个?百分点|percentage[ -]points?\b|pp\b)", re.I)
_PERCENT = re.compile(r"\s*(?:[%％]|percent\b)", re.I)
_TIMES = re.compile(r"\s*(?:倍|times\b|-?fold\b|[x×](?!\w))", re.I)
_HEADERS = (
    ("points", re.compile(r"百分点|percentage[ -]points?|\bpp\b", re.I)),
    ("percent", re.compile(r"变化率|变化百分比|百分比变化|相对变化|[%％]\s*(?:change|difference|变化)|(?:变化|差异|change|difference)\s*[(（]?\s*[%％]"
                           r"|(?:percent(?:age)?|relative)\s+(?:change|difference)", re.I)),
    ("ratio", re.compile(r"^(?:比值|比率|倍数|ratio|fold(?:\s+change)?)$", re.I)),
    ("difference", re.compile(r"变化|差值|差异|之差|增减|[Δ∆]|\bchange\b|\bdelta\b|\bdiff(?:erence)?\b(?!-in)", re.I)),
)
_LEAD = r"(?:了|为|约为|约|大约|是|达|仅|只|by|of|is|was|about|approximately|roughly|only|a|an|the|[\s*~≈:：=(（,，])*"
_RISE = re.compile(rf"(?:上升|提升|提高|增加|升高|增长|增大|变大|\b(?:increas|rais|improv)(?:e|es|ed|ing)|\b(?:rises?|rose|gains?|gained|grew|grows?)\b"
                   rf"|\b(?:increase|rise|gain|improvement)\b|\b(?:higher|up)\s+by\b|[↑▲]){_LEAD}$", re.I)
_FALL = re.compile(rf"(?:下降|降低|减少|减小|变小|回落|\b(?:decreas|declin|reduc|lower)(?:e|es|ed|ing)?|\b(?:falls?|fell|drops?|dropped)\b"
                   rf"|\b(?:decrease|decline|reduction)\b|\bdown\s+by\b|[↓▼]){_LEAD}$", re.I)
_SIGNED = re.compile(rf"^{_LEAD}$", re.I)
_SENTENCE = re.compile(r"(?:[^。！？!?；;.\n]|\.(?=\d)|(?<=[Aa]dj)\.)+")


def _plain(label: str) -> str:
    return re.sub(r"[\s._*`-]", "", unicodedata.normalize("NFKC", label).lower())


def _outside_parentheses(label: str) -> str:
    return re.sub(r"[(（][^()（）]*[)）]", "", label).strip()


def _number(value: Any) -> Decimal | None:
    return Decimal(str(value)) if type(value) is int or type(value) is float and math.isfinite(value) else None


def _records(value: Any) -> Iterator[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        if isinstance(value.get("evidence_ref"), Mapping) and isinstance(value.get("coefficients"), list):
            yield value
            return
        for item in value.values():
            yield from _records(item)
    elif isinstance(value, list):
        for item in value:
            yield from _records(item)


def model_statistics(sources: Sequence[tuple[Any, Any]]) -> list[ModelStatistics]:
    """The unrounded statistics of each model the conversation read, in reading order.

    Only a result that names its run and model counts. Two readings that disagree leave that statistic unknown.
    """
    models: dict[tuple[str, str], ModelStatistics] = {}
    for _, packet in sources:
        for record in _records(packet):
            ref = record["evidence_ref"]
            run_id, model_id = ref.get("run_id"), ref.get("model_id")
            if not isinstance(run_id, str) or not isinstance(model_id, str) or record.get("by_group"):
                continue
            found = models.setdefault((run_id, model_id), ModelStatistics(
                run_id, model_id, str(ref.get("registered_sha256") or ""), record.get("outcome")))
            read: dict[Statistic, Decimal | None] = {("", name): number for name, value in record.items()
                                                    if (number := _number(value)) is not None}
            rows = [row for row in record["coefficients"] if isinstance(row, Mapping) and isinstance(row.get("term"), str)]
            for row in rows:
                for name, value in row.items():
                    if (number := _number(value)) is not None:
                        key = (row["term"], name)
                        read[key] = None if key in read else number
            for key, number in read.items():
                found.values[key] = number if found.values.get(key, number) == number else None
    return list(models.values())


def _apply(operation: str, before: Decimal, after: Decimal) -> Decimal | None:
    """The value of the operation; None when it has no agreed meaning for these operands."""
    if operation == "difference":
        return after - before
    if operation == "points":
        return (after - before) * 100
    if operation == "percent":
        return (after - before) / before * 100 if before > 0 else None
    return after / before if before and (after < 0) == (before < 0) else None


def _shown(match: re.Match[str], text: str) -> tuple[Decimal | None, bool]:
    return _reply_value(match), bool(_PERCENT.match(text, match.end()))


def _has(model: ModelStatistics, statistic: Statistic, value: Decimal, percentage: bool) -> bool:
    raw = model.values.get(statistic)
    return raw is not None and Evidence((raw,)).supports(value, percentage=percentage)


def _one_outcome(a: ModelStatistics, b: ModelStatistics) -> bool:
    return a.outcome is None or b.outcome is None or a.outcome == b.outcome


def _results(befores, afters, statistic, operation):
    """The operation on every pair of models the operands allow; undefined operations keep None."""
    return [(a, b, _apply(operation, a.values[statistic], b.values[statistic]))
            for a, b in product(befores, afters) if a is not b and _one_outcome(a, b)
            and a.values.get(statistic) is not None and b.values.get(statistic) is not None]


def _unit(match: re.Match[str], text: str, declared: str) -> str:
    for operation, unit in (("points", _POINTS), ("percent", _PERCENT), ("ratio", _TIMES)):
        if unit.match(text, match.end()):
            return "points" if operation == "percent" and declared == "points" else operation
    return declared


def _direction(before: str) -> int:
    """1 when the written sign is the direction, -1 when words state a fall, 0 when the words say something else."""
    if _FALL.search(before):
        return -1
    return 1 if _SIGNED.match(before) or _RISE.search(before) else 0


def _derived(match, text, offset, statistic, declared, befores, afters, preceding) -> Derived | None:
    value, direction = _reply_value(match), _direction(preceding)
    if value is None or not direction:
        return None
    operation = _unit(match, text, declared)
    results = _results(befores, afters, statistic, operation)
    signed = -value if direction < 0 and match["number"][0].isdigit() else value
    quantum = Decimal(1).scaleb(value.as_tuple().exponent)
    fits = [raw is not None and _rounds_to(raw, quantum, signed) for _, _, raw in results]
    if not results or not all(fits) and len({raw for _, _, raw in results}) > 1:
        return None
    (before, after, raw), holds = results[0], all(fits)
    return Derived(offset + match.start("number"), offset + match.end("number"), match["number"], statistic, operation,
                   before, after, raw, holds)


def _statistic(label: str, column: str, terms: Sequence[str]) -> Statistic | None:
    term = _named_term(label, terms)
    names = [_plain(_outside_parentheses(column)), _plain(column)]
    if term is None:
        plain = _plain(_outside_parentheses(label))
        return ("", _MODEL_LABELS.get(plain, plain)) if plain else None
    rest = _plain(label.replace(term, "", 1))
    named = _FIELDS.get(rest.strip("()（）")) or (None if _plain(_outside_parentheses(label.replace(term, "", 1))) else "estimate")
    headed = next((_FIELDS[name] for name in names if name in _FIELDS), None)
    return (term, headed or named) if headed or named else None


def _operation(header: str) -> str | None:
    core = header.replace("*", "").strip()
    return next((name for name, pattern in _HEADERS if pattern.search(core) or pattern.search(_outside_parentheses(core))), None)


def _subtraction(header: str, names: Sequence[str]) -> tuple[int, int] | bool:
    """(before, after) columns of a header written ``after − before``; True when it subtracts something else."""
    sides = re.split(r"\s+[−–-]\s+|[−–]", header.strip("* "))
    if len(sides) != 2:
        return False
    found = []
    for side in sides:
        inside = [i for i, name in enumerate(names) if (core := _plain(_outside_parentheses(name))) and core in _plain(side)]
        longest = max((len(_plain(_outside_parentheses(names[i]))) for i in inside), default=0)
        found.append([i for i in inside if len(_plain(_outside_parentheses(names[i]))) == longest])
    return (found[1][0], found[0][0]) if all(len(item) == 1 for item in found) and found[0] != found[1] else True


def _first(cell: str) -> re.Match[str] | None:
    match = _REPLY_NUMBER.search(cell)
    return match if match and _SIGNED.match(str(cell)[:match.start()]) else None


def _grid_derivations(grid: Grid, models: Sequence[ModelStatistics], terms: Sequence[str]) -> Iterator[Derived]:
    header = [text for _, text in grid[0]]
    operations = [None, *(_operation(name) or ("difference" if isinstance(_subtraction(
        name, [other for other in header[1:] if other != name]), tuple) else None) for name in header[1:])]
    if not any(operations):
        return
    operands = [i for i in range(1, len(header)) if operations[i] is None]
    fitting = {}
    for column in operands:
        checks = []
        for row in grid[1:]:
            statistic, match = _statistic(row[0][1], header[column], terms), _first(row[column][1])
            if statistic and match and any(statistic in model.values for model in models):
                checks.append((statistic, *_shown(match, row[column][1])))
        fitting[column] = [m for m in models if checks and all(v is not None and _has(m, s, v, p) for s, v, p in checks)]
    for column, operation in enumerate(operations):
        if operation is None:
            continue
        ordered = _subtraction(header[column], [header[i] for i in operands]) or (
            _subtraction(re.sub(r".*[(（]([^()（）]*)[)）].*", r"\1", header[column]), [header[i] for i in operands]))
        for row in grid[1:]:
            offset, cell = row[column]
            statistic = _statistic(row[0][1], header[column], terms)
            if statistic is None:
                continue
            same = [i for i in operands if _statistic(row[0][1], header[i], terms) == statistic and _first(row[i][1])]
            if isinstance(ordered, tuple):
                same = [operands[i] for i in ordered if operands[i] in same]
            elif ordered:
                continue
            if len(same) != 2 or not all(fitting[i] for i in same):
                continue
            end = 0
            for match in _REPLY_NUMBER.finditer(cell):
                derived = _derived(match, cell, offset, statistic, operation, fitting[same[0]], fitting[same[1]],
                                   re.sub(r"^\s*[%％)）,，;；/]*", "", cell[end:match.start()]))
                end = match.end()
                if derived:
                    yield derived


def _tables(reply: str) -> Iterator[Grid]:
    for _, rows in groupby(_table_rows(reply), key=lambda row: row.table):
        grid = [list(zip(row.starts, row.cells)) for row in rows]
        if len(grid) > 1 and all(len(row) == len(grid[0]) for row in grid) and len(grid) * len(grid[0]) <= MAX_CELLS:
            yield grid


def _fit_mentions(text: str) -> list[tuple[int, Statistic | None]]:
    return [(m.start(), None if m["other"] else ("", "r_squared_adj" if m["adjusted"] else "r_squared"))
            for m in _PROSE_LABEL.finditer(text)]


def _term_mentions(text: str, terms: Sequence[str]) -> Iterator[tuple[str, re.Match[str]]]:
    words = sorted((word for word in _FIELDS if len(word) > 2), key=len, reverse=True)
    role = "|".join(map(re.escape, words)) + r"|SE|standard error"
    for term in (term for term in terms if term in text):
        for m in re.finditer(rf"(?<![A-Za-z0-9_.:]){re.escape(term)}(?![A-Za-z0-9_.:(])[*`\s]*(?:的|'s)?[*`\s]*(?P<role>(?i:{role}))?", text):
            yield term, m


def _mentions(sentence: str, terms: Sequence[str]) -> list[tuple[int, Statistic | None]]:
    """Where the sentence names a statistic; None where it names one this check cannot identify."""
    found = _fit_mentions(sentence)
    for term, m in _term_mentions(sentence, terms):
        named = _FIELDS.get(_plain(m["role"])) if m["role"] else "estimate"
        found.append((m.start(), (term, named) if named else None))
    return sorted(found, key=lambda item: item[0])


def _operands(tokens, text, statistic, holders):
    """The first two displayed values of the statistic that identify their models, with those models in the order written."""
    shown = [[h for h in holders if (value := _reply_value(t)) is not None
              and _has(h, statistic, value, bool(_PERCENT.match(text, t.end())))] for t in tokens]
    used, _ = head((i for i, owners in enumerate(shown) if owners), 2)
    return used, [shown[i] for i in used]


def _prose_derivations(reply: str, models: Sequence[ModelStatistics], terms: Sequence[str]) -> Iterator[Derived]:
    """Changes a sentence states for the one statistic it names; an unproved one is left to the general check."""
    for sentence in _SENTENCE.finditer(reply):
        text = sentence[0]
        if "|" in text or not _REPLY_NUMBER.search(text):
            continue
        mentions = _mentions(text, terms)
        for (start, statistic), (end, _) in zip(mentions, [*mentions[1:], (len(text), None)]):
            holders = [m for m in models if statistic and m.values.get(statistic) is not None]
            if len(holders) < 2:
                continue
            assert statistic is not None
            tokens = [m for m in _REPLY_NUMBER.finditer(text, start, end) if "." in m["number"]]
            operands, owners = _operands(tokens, text, statistic, holders)
            if len(operands) == 2:
                befores, afters = owners
            elif len(holders) == 2 and not operands:
                befores, afters = [holders[0]], [holders[1]]
            else:
                continue
            for i, token in enumerate(tokens):
                if i in operands or len(operands) == 2 and i < operands[1]:
                    continue
                preceding = text[start:token.start()]
                if not (_RISE.search(preceding) or _FALL.search(preceding) or token["number"][0] in "+−–-"):
                    continue
                direction = preceding if _RISE.search(preceding) or _FALL.search(preceding) else ""
                derived = _derived(token, text, sentence.start(), statistic, "difference", befores, afters, direction)
                if derived and derived.holds:
                    yield derived


def model_derivations(reply: str, sources: Sequence[tuple[Any, Any]]) -> list[Derived]:
    """Every value of the reply that states a change between two identified models, with what it should be."""
    models = model_statistics(sources)
    if not 2 <= len(models) <= MAX_MODELS:
        return []
    terms = sorted({term for model in models for term, _ in model.values if term}, key=len, reverse=True)
    found: dict[int, Derived] = {}
    for grid in _tables(reply):
        for view in (grid, [list(column) for column in zip(*grid)]):
            for item in _grid_derivations(view, models, terms):
                found.setdefault(item.start, item)
    for item in _prose_derivations(reply, models, terms):
        found.setdefault(item.start, item)
    return list(found.values())



_ROLE = re.compile(rf"(?:{'|'.join(sorted(map(re.escape, _FIELDS), key=len, reverse=True))})(?![A-Za-z])", re.I)


class FitChanges:
    """Changes in the fit of two models that the reply itself shows, for a sentence that says one of them again.

    The sentence may say the change before the two values it comes from, or say it in percentage points after a
    table gave it. The change must be the one of the statistic the clause names. A clause about something this
    check cannot identify may mean any change the reply shows, unless the bracket after the number names one.
    """

    def __init__(self, reply: str, sources: Sequence[tuple[Any, Any]]) -> None:
        models = model_statistics(sources)
        self.terms = sorted({term for model in models for term, _ in model.values if term}, key=len, reverse=True)
        self.shown: dict[Statistic, set[Decimal]] = {}
        if not 2 <= len(models) <= MAX_MODELS:
            return
        for item in model_derivations(reply, sources):
            if item.holds and item.raw is not None and item.operation in {"difference", "points"}:
                self._add(item.statistic, [item.raw / 100 if item.operation == "points" else item.raw])
        for statistic in (("", "r_squared"), ("", "r_squared_adj")):
            holders = [model for model in models if model.values.get(statistic) is not None]
            for sentence in _SENTENCE.finditer(reply):
                named = [start for start, name in _fit_mentions(sentence[0]) if name == statistic]
                self._between(sentence[0][named[0]:] if named else "", statistic, holders)
            if len(holders) == 2 and all(self._displays(reply, statistic, model) for model in holders):
                self._add(statistic, [raw for *_, raw in _results([holders[0]], [holders[1]], statistic, "difference")])

    def _add(self, statistic: Statistic, raws: Sequence[Decimal | None]) -> None:
        if statistic[1] in {"r_squared", "r_squared_adj"} and len(set(raws)) == 1 and raws[0] is not None:
            self.shown.setdefault(statistic, set()).add(raws[0])

    def _between(self, text: str, statistic: Statistic, holders: Sequence[ModelStatistics]) -> None:
        used, owners = _operands([m for m in _REPLY_NUMBER.finditer(text) if "." in m["number"]], text, statistic, holders)
        if len(used) == 2:
            self._add(statistic, [raw for *_, raw in _results(*owners, statistic, "difference")])

    @staticmethod
    def _displays(text: str, statistic: Statistic, model: ModelStatistics) -> bool:
        return any(value is not None and _has(model, statistic, value, percentage)
                   for value, percentage in (_shown(m, text) for m in _REPLY_NUMBER.finditer(text) if "." in m["number"]))

    def _meant(self, text: str, start: int, end: int) -> set[Decimal]:
        """The shown changes that the clause around ``text[start:end]`` can mean."""
        clause = max(text.rfind(mark, 0, start) for mark in "，,") + 1
        verb = _RISE.search(text, 0, start) or _FALL.search(text, 0, start)
        subject = text[clause:max(clause, verb.start() if verb else start)]
        if not re.search(r"\w", subject):
            subject = str(text)[:clause]
        fits = _fit_mentions(subject)
        roles = [m.start() for _, m in _term_mentions(subject, self.terms)
                 if m["role"] or not re.search(r"\w", subject[m.end():]) or _ROLE.match(subject, m.end())]
        if roles and roles[-1] > (fits[-1][0] if fits else -1):
            return set()
        bracket = re.compile(r"[^\w(（]*(?:个?百分点|percentage[ -]points?|pp)?[\s*]*[(（]([^)）]*)", re.I).match(text, end)
        fits = fits or [*islice(_fit_mentions(bracket[1]), 1)] if bracket else fits
        if fits:
            return self.shown.get(fits[-1][1], set()) if fits[-1][1] else set()
        return set().union(*self.shown.values())

    def says(self, reply: str, match: re.Match[str]) -> bool:
        """Whether the number is one of those changes, with the sign, direction and unit the sentence gives it."""
        value, (low, high) = _reply_value(match), sentence_at(reply, match.start())
        text, start, end = reply[low:high], match.start("number") - low, match.end("number") - low
        if value is None or not self.shown or "|" in text or _PERCENT.match(text, end) or _TIMES.match(text, end):
            return False
        signed = text[start] in "+−–‑-"
        direction = ("rise" if _RISE.search(text, 0, start) else "fall" if _FALL.search(text, 0, start)
                     else stated_direction(reply, match.start("number"), match.end("number")))
        if not signed and direction is None and not _HEADERS[-1][1].search(text, 0, start):
            return False
        written = -value if direction == "fall" and not signed else value
        if signed and direction and (value < 0) != (direction == "fall"):
            return False
        scale, quantum = (100 if _POINTS.match(text, end) else 1), Decimal(1).scaleb(value.as_tuple().exponent)
        return any(_rounds_to(change * scale, quantum, written) for change in self._meant(text, start, end))
