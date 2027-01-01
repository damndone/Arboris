"""Numbers a reply reports together must come from one result row.

An estimate, its standard error, its interval and its p-value are written side by side whatever the language,
the model family or the name used for the variable. Their positions and labels say what each number is, so the
row they came from can be found from the numbers themselves. When one row holds all of them, that row is their
source. When a row holds all but one, the odd one was taken from another row or column.

Python, not native: it reads one reply of a few thousand characters once, off every data path.
"""
from __future__ import annotations

import bisect
import math
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from decimal import Decimal
from typing import Any, NamedTuple

_COLUMNS = (
    ("estimate", re.compile(r"estimate|coef(?:ficient)?|mean_difference|difference|att|effect")),
    ("std_error", re.compile(r"se|std_?err(?:or)?|standard_error|robust_se")),
    ("p_value", re.compile(r"p|(?:\w+_)?p_?value(?:_(?!display).*)?|p_adj\w*")),
    ("ci_lower", re.compile(r"(?:ci_|conf_)?low(?:er)?")),
    ("ci_upper", re.compile(r"(?:ci_|conf_)?(?:upper|high)")),
    ("statistic", re.compile(r"(?:test_)?statistic|[tz](?:_?(?:stat(?:istic)?|value))?")),
    ("mean", re.compile(r"mean|average")),
    ("std_dev", re.compile(r"std|sd|std_?dev(?:iation)?|standard_deviation")),
    ("median", re.compile(r"median|p50|q50|50%")),
    ("skewness", re.compile(r"skew(?:ness)?")),
    ("kurtosis", re.compile(r"(?:excess_)?kurt(?:osis)?")),
    ("r_squared", re.compile(r"(?:\w+_)?(?:r_?squared|r2|rsquared)(?:_\w+)?")),
)
_EFFECT = ("estimate", "ci_lower", "ci_upper")
_FAMILY = {**dict.fromkeys((*_EFFECT, "std_error", "p_value", "statistic", "bracketed"), "effect"), "r_squared": "fit"}
_BRACKETED = ("std_error", "p_value", "statistic")
_COEFFICIENT = r"(?<!correlation )(?<!skewness )(?<!kurtosis )coef(?:ficients?|s?\.?)(?![A-Za-z]|\s+of\b)|(?<!相关)(?<!偏度)(?<!峰度)(?<!变异)(?<!决定)(?<!膨胀)系数"
_NAMES = ("term", "name", "variable", "display_name", "label")

_SIGN = r"[+\-−–‑]?"
_N = rf"(?P<{{}}>(?<![A-Za-z0-9_.])(?:{_SIGN})(?:\d+(?:,\d{{{{3}}}})*(?:\.\d+)?|\.\d+)(?:[eE][-−+]?\d+|\s*[×x·]\s*10[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)?)"
_MARK = r"[\s*_`]*"
_UNITS = rf"{_MARK}(?:%|％|个百分点|percentage points?|pp)?{_MARK}"
_PAIR = re.compile(
    r"(?:(?P<open>[\[(（])" + _MARK + r"|(?:CI|置信区间|confidence interval)[^\d\n\[(（+\-−–‑]{0,40})"
    + _N.format("low") + _UNITS + r"(?:,|，|;|；|to|至|到|–|—|~|～|-)" + _MARK + _N.format("high") + _UNITS
    + r"(?(open)[\])）])", re.I)
_LABELLED = (
    ("std_dev", r"(?<![A-Za-z])(?:SD|s\.d\.|std\.?\s*dev(?:iation)?\.?|standard\s+deviation|标准差)"),
    ("mean", r"(?<![A-Za-z])(?:mean(?!\s+(?:difference|squared?))|average|均值|平均值)"),
    ("median", r"(?<![A-Za-z])(?:median(?!\s+difference)|中位数)"),
    ("skewness", r"(?<![A-Za-z])(?:skew(?:ness)?|偏度)"),
    ("kurtosis", r"(?<![A-Za-z])(?:(?:excess\s+)?kurtosis|峰度)"),
    ("r_squared", r"(?<![A-Za-z])(?:R²|R\^2|R2|R-squared)"),
    ("std_error", r"(?<![A-Za-z])(?:SE|s\.e\.|std\.?\s*err(?:or)?\.?|standard\s+error|(?:稳健|聚类)?标准误)"),
    ("p_value", r"(?<![A-Za-z])p(?:\s*值|[- ]?values?)?"),
    ("estimate", r"(?<![A-Za-z])(?:estimate|" + _COEFFICIENT + r"|mean\s+difference|ATT|ATE|HR|OR|IRR|估计值?|效应|β(?:_\w+)?)"),
)
_LABEL = [(role, re.compile(words + ("[)）]?" if role == "estimate" else "")
                            + r"[\s*_`]*(?:(?:=|≈|:|：|is|was|of|为|是|约为|约)[\s*_`约]*)?[$¥￥€£]?" + _N.format("value"), re.I))
          for role, words in _LABELLED]
_LEADING = re.compile(_N.format("value") + _UNITS + r"(?:[^\W\d_]{1,12})?" + _MARK + r"[,，;；]?" + _MARK
                      + r"(?=[(（\[]?" + _MARK + r"(?:9\d(?:\.\d)?\s*[%％]|\[|SE\b|s\.e\.|CI\b|(?:稳健|聚类)?标准误|p\s*(?:值|[- ]?value)?\s*[=<≈])"
                      + r"|[^\d()（）\[\]。;；,，\n|]{1,60}[(（]" + _MARK + r"(?:9\d(?:\.\d)?\s*[%％]|SE\b|CI\b|(?:稳健|聚类)?标准误))", re.I)
_OTHER_STATISTIC = re.compile(r"[<>≤≥＜＞][\s*_`]*$|\d\s*[–—~～至到-]\s*$|(?<![A-Za-z])(?:F|t|z|n|N|df|LM|VIF|AIC|BIC|χ²|χ2|chi2?|R²|R2|R\^2)(?:\([^()]*\))?[\s*_`]*[=≈:：][\s*_`]*$")
_TIMES = re.compile(r"[\s*]*(?:倍|times\b|[x×](?!\w))", re.I)
_ADJUSTED = re.compile(r"(?:adjusted|corrected|Holm|Bonferroni|Sidak|Tukey|FDR|BH|bootstrap\w*|permutation|校正|调整后|自助|置换)[^,，;；\n]*$", re.I)
_BESIDE = re.compile(
    r"<\s*br\s*/?>|[(（][^()（）\d]*[)）]|[<≤＜][\s*_`]*0?\.\d+|9\d(?:\.\d)?\s*[%％]|HC[0-3]|CR[0-3]|(?<![A-Za-z])(?:CI|SE|s\.e\.|p|P|std\.?|err(?:or)?"
    r"|standard|robust|clustered|confidence|interval|values?|and|with|is|of|percentage|points?|pp)(?![A-Za-z])"
    r"|标准差|均值|平均值|中位数|偏度|峰度|(?<![A-Za-z])(?:mean|median|average|SD|deviation|skew(?:ness)?|kurtosis)(?![A-Za-z])"
    r"|置信区间|标准误|稳健|聚类|个百分点|值|为|是|约|和|[^\w]|_", re.I)
_UNIT_WORD = re.compile(r"^[\s*]*[^\W\d_]{1,12}(?=[\s*]*(?:[\n(（,，;；|]|$))")
_REMARK = 3
_WITH_ERROR = re.compile(_N.format("value") + r"[\s*_`]*[(（][\s*_`]*(?P<error>\d+\.\d+)[\s*_`]*[)）]")
_HEADERS = (
    ("interval", re.compile(r"\bCI\b|置信区间|confidence interval|interval", re.I)),
    ("std_error", re.compile(r"标准误|\bS\.?E\.?\b|std\.?\s*err|standard error", re.I)),
    ("std_dev", re.compile(r"标准差|\bS\.?D\.?\b|std\.?\s*dev|standard deviation|^\W*std\W*$", re.I)),
    ("mean", re.compile(r"^\W*(?:平均值?|均值|mean|average)\W*$", re.I)),
    ("median", re.compile(r"^\W*(?:中位数|median|P50)\W*$", re.I)),
    ("skewness", re.compile(r"^\W*(?:偏度|skew(?:ness)?)\W*$", re.I)),
    ("kurtosis", re.compile(r"^\W*(?:峰度|(?:excess )?kurtosis)\W*$", re.I)),
    ("r_squared", re.compile(r"^\W*(?:(?:adjusted |adj\.? |within |调整后? ?)?(?:R²|R2|R\^2|R-squared))\W*$", re.I)),
    ("p_value", re.compile(r"^\W*(?:p|p\s*值|p[- _]?value)\W*$", re.I)),
    ("estimate", re.compile(_COEFFICIENT + r"|估计|效应|\b(?:estimates?|effect|ATT|ATE|HR|OR|IRR|beta)\b|β", re.I)),
)


class Reported(NamedTuple):
    """One number of a reply with what it is, and whether the reply names that or only its place suggests it."""

    role: str
    text: str
    start: int
    value: Decimal
    named: bool = False


class Rows(NamedTuple):
    """What the rows say: numbers of another row, the names of the row each other number was found in, and its estimate."""

    findings: tuple
    sourced: Mapping[int, frozenset[str]]
    estimates: Mapping[int, Reported]

    def of(self, start: int, name: str) -> bool:
        """Whether the number at a position was found in the row of this name."""
        return name in self.sourced.get(start, ())


def _role_of(column: str) -> str | None:
    if column == "log_p_value":
        return None
    return next((role for role, names in _COLUMNS if names.fullmatch(column.lower())), None)


def result_rows(value: Any, key: str = "") -> Iterator[tuple[frozenset[str], dict[str, list[Decimal]]]]:
    """The statistics of each result row by role, with the names of the row."""
    if isinstance(value, Mapping):
        row: dict[str, list[Decimal]] = {}
        for column, item in value.items():
            if type(item) in (int, float) and math.isfinite(item) and (role := _role_of(str(column))):
                row.setdefault(role, []).append(Decimal(repr(item)))
        if row:
            yield frozenset({key, *(str(value[name]) for name in _NAMES if isinstance(value.get(name), str))} - {""}), row
        for column, item in value.items():
            yield from result_rows(item, str(column))
    elif isinstance(value, list):
        for item in value:
            yield from result_rows(item)


def _held_as(role: str) -> tuple[str, ...]:
    """The statistics a number may be: one in brackets after an estimate is not named."""
    return _BRACKETED if role == "bracketed" else (role,)


def _said(role: str) -> str:
    return "value there" if role == "bracketed" else role.replace("_", " ")


def _number(text: str) -> Decimal:
    from .numeric_grounding import _SUPERSCRIPT

    mantissa, *power = re.split(r"\s*[×x·]\s*10", text)
    value = Decimal(re.sub(r"[−–‑]", "-", mantissa).replace(",", ""))
    return value.scaleb(int(power[0].translate(_SUPERSCRIPT))) if power else value


def _tokens(text: str, offset: int = 0) -> list[Reported]:
    """The numbers of a passage that a label, a bracket or an interval identifies, in order."""
    from .numeric_grounding import _rounds_to

    found: dict[int, Reported] = {}
    pairs = [match for match in _PAIR.finditer(text) if "." in match["low"] and "." in match["high"]
             or "." in match["low"] + match["high"] and _number(match["low"]) <= _number(match["high"])]
    for match in pairs:
        for role, group in (("ci_lower", "low"), ("ci_upper", "high")):
            found[match.start(group)] = Reported(role, match[group], offset + match.start(group), _number(match[group]))
    inside = [match.span() for match in pairs]

    def add(role, match, group="value", named=False):
        at = match.start(group)
        if at not in found and "." in match[group] and not any(low <= at < high for low, high in inside):
            found[at] = Reported(role, match[group], offset + at, _number(match[group]), named)

    for role, pattern in _LABEL:
        for match in pattern.finditer(text):
            adjusted = role == "p_value" and _ADJUSTED.search(text[max(0, match.start() - 24):match.start()])
            if not adjusted and not (role == "std_error" and _TIMES.match(text, match.end())):
                add(role, match, named=True)
    for match in _LEADING.finditer(text):
        if not _OTHER_STATISTIC.search(text[max(0, match.start("value") - 24):match.start("value")]):
            add("estimate", match)
    for match in _WITH_ERROR.finditer(text):
        value, error = _number(match["value"]), _number(match["error"])
        if not _rounds_to(error, Decimal(1).scaleb(value.as_tuple().exponent), value) and (
                match.start("value") not in found or found[match.start("value")].role == "estimate"):
            add("estimate", match)
            add("bracketed", match, "error")
    return [found[at] for at in sorted(found)]


def _clusters(tokens: Sequence[Reported], text: str, offset: int) -> Iterator[list[Reported]]:
    """Split a passage where a new estimate starts, a statistic is given twice, or other words come between."""
    group: list[Reported] = []
    for token in tokens:
        if group:
            between = text[group[-1].start - offset + len(group[-1].text):token.start - offset]
            attached = (group[-1].role == "estimate" and token.role in ("std_error", "ci_lower")
                        and re.match(r"[^\d()（）。;；\n]{0,60}[(（][^()（）。;；\n]*$", between))
            other_words = not attached and len(_BESIDE.sub("", _UNIT_WORD.sub("", between))) > (0 if "\n" in between else _REMARK)
            if (other_words or token.role == "estimate" or _FAMILY.get(token.role) != _FAMILY.get(group[-1].role)
                    or any(token.role == other.role for other in group)):
                yield group
                group = []
        group.append(token)
    if group:
        yield group


def _heading_role(cell: str) -> str | None:
    """The statistic a row is headed with, once remarks in brackets are set aside."""
    plain = re.sub(r"[(（][^()（）]*[)）]|[*_`]", "", cell).strip()
    return next((name for name, words in _HEADERS if words.search(plain)), None)


def _of_table_row(row) -> Iterator[list[Reported]]:
    """What a table row reports: columns named for a statistic belong together, any other cell stands alone."""
    from .numeric_grounding import _REPLY_NUMBER, _reply_value

    named: list[Reported] = []
    heading = _heading_role(row.cells[0])
    columns_named = any(words.search(header) for header in row.headers[1:] for _, words in _HEADERS)
    if len(row.cells) > 2 and heading and (heading == "r_squared" or not columns_named):
        row = row._replace(headers=[row.headers[0], row.cells[0], *[""] * (len(row.cells) - 2)])
    for cell, header, start in zip(row.cells[1:], row.headers[1:], row.starts[1:]):
        tokens = _tokens(cell, start)
        role = next((name for name, words in _HEADERS if words.search(header)), None)
        clusters = list(_clusters(tokens, cell, start))
        if role is None or len(clusters) > 1:
            yield from clusters
            continue
        first = next((match for match in _REPLY_NUMBER.finditer(cell) if "." in match["number"]), None)
        if (first and role != "interval" and not any(token.role == role for token in tokens) and _reply_value(first) is not None
                and not any(token.start == start + first.start() for token in tokens)
                and not re.search(r"[<>≤≥＜＞]\s*$", str(cell)[:first.start()])):
            tokens = [Reported(role, first["number"], start + first.start(), _reply_value(first), True), *tokens]
        named.extend(tokens)
    for family in dict.fromkeys(_FAMILY.get(token.role) for token in named):
        members = [token for token in named if _FAMILY.get(token.role) == family]
        if len({token.role for token in members}) == len(members):
            yield members


def reported_together(reply: str) -> Iterator[list[Reported]]:
    """The numbers each table row, two-column list and passage of prose reports about one thing."""
    from .numeric_grounding_terms import _table_rows

    listed: list[Reported] = []
    for row in _table_rows(reply):
        role = _heading_role(row.cells[0]) if len(row.cells) == 2 else None
        if role is None:
            yield from _of_table_row(row)
            yield listed
            listed = []
            continue
        tokens = next(_of_table_row(row._replace(headers=[row.headers[0], row.cells[0]])), [])
        if any(token.role == other.role for token in tokens for other in listed):
            yield listed
            listed = []
        listed.extend(tokens)
    yield listed
    offset, passage, begin = 0, "", 0
    for line in [*reply.splitlines(keepends=True), "\n"]:
        if not line.strip() or line.lstrip().startswith("|"):
            yield from _clusters(_tokens(passage, begin), passage, begin)
            passage, begin = "", offset + len(line)
        else:
            passage += line
        offset += len(line)


def _shown_as(role: str, values: Sequence[Decimal]) -> Iterator[Decimal]:
    """The forms in which a stored statistic is reported: itself, a percentage, a ratio, a percent change."""
    for value in values:
        yield value
        if role in ("p_value", "statistic", "skewness", "kurtosis"):
            continue
        yield value * 100
        if role in _EFFECT and abs(value) < 50:
            ratio = Decimal(repr(math.exp(float(value))))
            yield ratio
            yield (ratio - 1) * 100


class _Held:
    """The distinct result rows, with every form a reply may state a statistic in, sorted for lookup."""

    def __init__(self, packets: Sequence[Any]) -> None:
        unique: dict[tuple, int] = {}
        self.names: list[set[str]] = []
        self.values: list[Mapping[str, Sequence[Decimal]]] = []
        shown: dict[str, list[tuple[float, int, Decimal]]] = {}
        for packet in packets:
            for names, values in result_rows(packet):
                key = tuple((role, tuple(held)) for role, held in sorted(values.items()))
                if key not in unique:
                    unique[key] = len(self.values)
                    self.names.append(set())
                    self.values.append(values)
                    for role, held in values.items():
                        shown.setdefault(role, []).extend((float(form), unique[key], form) for form in _shown_as(role, held))
                self.names[unique[key]].update(names)
        self._shown = {role: sorted(forms) for role, forms in shown.items()}

    def rows(self, token: Reported, mirrored: bool = False) -> set[int]:
        """The rows that hold a number in its role; mirrored, an interval is that of the opposite effect."""
        from .numeric_grounding import _rounds_to

        bound = {"ci_lower": "ci_upper", "ci_upper": "ci_lower"}.get(token.role) if mirrored else None
        signs = (1, -1) if token.role == "estimate" else (-1,) if bound else (1,)
        quantum = Decimal(1).scaleb(token.value.as_tuple().exponent)
        near = float(quantum)
        found = set()
        for role in (bound,) if bound else _held_as(token.role):
            forms = self._shown.get(role, [])
            for sign in signs:
                target = sign * float(token.value)
                for place in range(bisect.bisect_left(forms, (target - near,)), len(forms)):
                    plain, row, form = forms[place]
                    if plain > target + near:
                        break
                    if row not in found and _rounds_to(sign * form, quantum, token.value):
                        found.add(row)
        return found


def row_check(reply: str, messages: Sequence[Mapping[str, Any]], evidence) -> Rows:
    """Numbers reported together that one row holds, and those a row or a label shows to be out of place."""
    from .numeric_grounding import Evidence, Finding, _plain
    from .numeric_grounding_claims import C
    from .result_payloads import payloads

    groups = [group for group in reported_together(reply) if group]
    if not groups:
        return Rows((), {}, {})
    held = _Held(list(payloads(messages)))
    by_role: dict[str, list[Decimal]] = {}
    for values in held.values:
        for role, numbers in values.items():
            by_role.setdefault(role, []).extend(numbers)
    calculated = Evidence(evidence.calculated)
    elsewhere = evidence.without({value for numbers in by_role.values() for value in numbers})
    findings: dict[str, Finding] = {}
    sourced: dict[int, frozenset[str]] = {}
    estimates: dict[int, Reported] = {}

    def report(token, values, reason):
        near = _plain(min(values, key=lambda value: abs(value - token.value)))
        findings.setdefault(token.text, Finding(token.text, (near,), status=C, reason=f"{reason} {near}"))

    for group in groups:
        readings = [[held.rows(token, mirrored) for token in group] for mirrored in (False, True)]
        counts = [Counter(row for rows in reading for row in rows if len(held.values[row]) > 1) for reading in readings]
        best = max((count for counted in counts for count in counted.values()), default=0)
        matches = [(row, tuple(token for token, rows in zip(group, reading) if row not in rows))
                   for reading, counted in zip(readings, counts) for row, count in counted.items() if count == best > 1]
        found = frozenset().union(*(held.names[row] for row, _ in matches))
        if matches and best == len(group):
            sourced.update((token.start, found) for token in group)
            estimates.update((token.start, other) for other in group if other.role == "estimate" for token in group)
            continue
        odd = {missing for _, missing in matches}
        if best == len(group) - 1 and len(odd) == 1:
            token = matches[0][1][0]
            values = [value for row, _ in matches for role in _held_as(token.role) for value in held.values[row].get(role, ())]
            if values and not calculated.supports(token.value):
                sourced.update((other.start, found) for other in group if other != token)
                report(token, values, f"The numbers beside it come from a result row whose {_said(token.role)} is")
                continue
        for place, token in enumerate(group):
            if (token.start in sourced or not token.named or any(reading[place] for reading in readings)
                    or any(elsewhere.supports(value, percentage=True) for value in (token.value, -token.value))):
                continue
            values = [value for role in _held_as(token.role) for value in by_role.get(role, ())]
            if values and evidence.supports(token.value):
                report(token, values, f"The results hold it as another statistic; the closest {_said(token.role)} is")
    return Rows(tuple(findings.values()), sourced, estimates)
