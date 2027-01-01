"""What a sentence itself says about its numbers, for the numeric check.

Each rule reads the source of a number, never the subject of the sentence: arithmetic written out is
recomputed, a direction word carries the sign, a whole number needs a source whatever it counts, and a
sentence about one coefficient term may not carry another term's statistic.

Python, not native: it reads one reply of a few thousand characters once, off every data path.
"""
from __future__ import annotations

import re
from decimal import Decimal
from statistics import NormalDist

_SENTENCE = re.compile(r"(?:[^。！？!?；;\n.]|\.(?=[\w]))+")
_FALL = (r"下降|降低|减少|减小|下跌|回落|缩短|缩小|(?<!最)低(?!于)|(?<![至多不很])少|(?:多|再|共)降|↓|负向|负相关"
         r"|\b(?:lower(?:s|ed|ing)?|less|fewer|smaller|shorter|weaker|cheaper|slower|minus|negative(?:ly)?|down|loss|lost|loses?"
         r"|decreas\w*|declin\w*|reduc\w*|drop\w*|fall(?:s|en|ing)?|fell|shr[iau]nk\w*)\b")
_RISE = (r"上升|提升|提高|增加|增大|增长|升高|上涨|高(?!度)|(?<!至)多|↑|正向|正相关"
         r"|\b(?:higher|more|greater|larger|longer|stronger|up|positive(?:ly)?|increas\w*|ris(?:e|es|en|ing)|rose|rais\w*|gain\w*"
         r"|gr[eo]w\w*|improv\w*)\b")
_DIRECTION = re.compile(rf"(?P<fall>{_FALL})|(?P<rise>{_RISE})", re.I)
_DENIED = re.compile(r"(?:没有|并未|未|不|无|\b(?:not?|without|never|neither|denies)\b)[^，,]{0,12}$", re.I)
_STATED_VALUE = re.compile(
    r"(?:[=≈:：(（\[]|系数|估计值?|[βb]|\bcoefficient|\bestimate)\s*(?:约为|约|about|approximately)?[\s*]*$", re.I)
_EQUATED = re.compile(r"(?:为|是|\b(?:is|was|are|were|equals?))\s*(?:约为|约|大约|about|approximately|roughly)?[\s*]*$", re.I)
_COMPARED = re.compile(r"\bfrom\b.+\bto\b|从.+(?:到|至)|\b(?:vs|versus)\b", re.I)
_REACH = 60
_UNIT_WORDS = r"[\s*_`]*(?:[%％]|(?!(?:below|above|is|are|was|were|and|or|but|to|of|which)\b)[A-Za-z][\w-]*[\s*_`]*){0,4}"
_GAP_AFTER = re.compile(rf"{_UNIT_WORDS}[\s*_`]*\b(?:(?P<fall>below)|(?P<rise>above))\b(?![^,.;，。；]{{0,24}}\d)", re.I)
_GAP_BEFORE = re.compile(r"\b(?:(?P<fall>below)|(?P<rise>above))\b[^,.;，。；\d]{0,60}\bby\s+(?:about|approximately|roughly|only|just|some)?[\s*_`$]*$", re.I)


def sentence_at(text: str, position: int) -> tuple[int, int]:
    for match in _SENTENCE.finditer(text):
        if match.start() <= position < match.end():
            return match.span()
    return position, position


def stated_direction(reply: str, start: int, end: int) -> str | None:
    """Whether the words nearest to an unsigned number say "fall" or "rise"; none when it is given as a signed value.

    "19.5 packs below its comparison" and "below it by 19.5" state a gap. "Below 0.05" states a limit, and gives none.
    "From A to B" and "A vs B" also give the order of two groups, which the contrast check reads against the result.
    """
    low, high = sentence_at(reply, start)
    before, after = reply[max(low, start - _REACH):start], reply[end:min(high, end + _REACH)]
    if _STATED_VALUE.search(before) or _COMPARED.search(before):
        return None
    gap = _GAP_BEFORE.search(before) or _GAP_AFTER.match(after)
    if gap:
        return None if _DENIED.search(before[:gap.start()] if gap.string is before else before) else gap.lastgroup
    leading = [match for match in _DIRECTION.finditer(before)]
    following = _DIRECTION.search(after)
    nearest = leading[-1] if leading else None
    if following and (nearest is None or following.start() < len(before) - nearest.end()):
        return None if _DENIED.search(before) else following.lastgroup
    if nearest is None or _EQUATED.search(before) or re.search(r"[(（][^)）]*$", before[nearest.end():]):
        return None
    return None if _DENIED.search(before[:nearest.start()]) else nearest.lastgroup


def states_a_decrease(reply: str, start: int, end: int) -> bool:
    return stated_direction(reply, start, end) == "fall"


_WRITTEN = r"(?<![\w.−–-])\d[\d,]*(?:\.\d+)?(?![\d,]*\.?\d)"
_AROUND = r"(?:约为|约|大约|近|about|approximately|roughly|around|nearly)?[\s*_`$]*"
_CHANGED_UP = r"升高|上升|提升|提高|增加|增大|增长|上涨|升|增|涨"
_CHANGED_DOWN = r"降低|下降|减少|减小|下跌|回落|缩小|缩短|降|减|跌"
_CHANGES = (
    re.compile(rf"(?:由|从)[^。！？；，,;\n\d]{{0,20}}(?P<a>{_WRITTEN})[\s*_`]*(?P<ua>[%％]|个百分点|[^\W\d]{{0,3}}?)[\s*_`]*"
               rf"(?:(?P<rise>{_CHANGED_UP})|(?P<fall>{_CHANGED_DOWN}))[\s*_`]*(?:至|到|为)[\s*_`]*{_AROUND}"
               rf"(?P<b>{_WRITTEN})[\s*_`]*(?P<ub>[%％]|个百分点|[^\W\d]{{0,3}})"),
    re.compile(rf"\b(?:(?P<rise>increas(?:e|es|ed|ing)|ris(?:e|es|en|ing)|rose|gr[eo]w(?:s|n|ing)?|rais(?:es|ed|ing)|climb(?:s|ed|ing)?)"
               rf"|(?P<fall>decreas(?:e|es|ed|ing)|declin(?:e|es|ed|ing)|reduc(?:e|es|ed|ing)|drop(?:s|ped|ping)?|fall(?:s|en|ing)?|fell"
               rf"|shr[iau]nk(?:s|ing)?|lower(?:s|ed|ing)))\b(?P<object>(?:\s+[*_`]*[\w²-]+[*_`]*){{0,4}}?)\s+from[\s*_`$]+{_AROUND}"
               rf"(?P<a>{_WRITTEN})[\s*_`]*(?P<ua>[%％]|[A-Za-z]*)[\s*_`]*?\s*to[\s*_`$]+{_AROUND}(?P<b>{_WRITTEN})[\s*_`]*(?P<ub>[%％]|[A-Za-z]*)", re.I),
)
_OTHER_VERB = re.compile(r"\b(?:goes|going|went|moves?|moving|moved|changes?|changing|changed|as|while|when|and|or)\b", re.I)
_COUNTED_DOWN = re.compile(r"排名|名次|位次|\b(?:rank\w*|place)\b|绝对值|幅度|\b(?:magnitude|absolute)\b", re.I)
_SCALE = re.compile(r"^(?:[千万亿百kmb]|thousand|million|billion|trillion|bn)", re.I)
_TIME = re.compile(r"^(?:[年月周天日期岁季时]|小时|(?:years?|months?|weeks?|days?|hours?|quarters?|waves?)$)", re.I)


def _unit(word: str) -> str:
    if word.lower() in {"%", "％", "percent"}:
        return "%"
    return word if word == "个百分点" or _SCALE.match(word) else ""


def reversed_changes(reply: str) -> list[tuple[int, str, str, str, str]]:
    """Each "rose from A to B" whose two written values go the other way: position, words, A, B and direction.

    Only two unsigned decimals in the same unit are compared. A rank, a size without its sign and a pair of whole
    numbers, which may be dates or ages, can go either way.
    """
    found = []
    for pattern in _CHANGES:
        for match in pattern.finditer(reply or ""):
            low, high = sentence_at(reply, match.start())
            before, first, second = reply[low:match.start()], match["a"], match["b"]
            if ("." not in first and "." not in second or _COUNTED_DOWN.search(reply, low, high) or _DENIED.search(before)
                    or _OTHER_VERB.search(match.groupdict().get("object") or "")):
                continue
            if _unit(match["ua"]) != _unit(match["ub"]) or _TIME.match(match["ua"]) or _TIME.match(match["ub"]):
                continue
            start, end = Decimal(first.replace(",", "")), Decimal(second.replace(",", ""))
            if (end < start) if match["rise"] else (end > start):
                found.append((match.start(), " ".join(match[0].split()), first, second, "fall" if match["rise"] else "rise"))
    return found


_PERCENT = re.compile(r"[\s*]*(?:[%％]|个百分点|percent(?:age)?\b|pp\b)", re.I)
_BESIDE = re.compile(r"[\s*_`]*[(（,，]?[\s*_`]*(?:(?:即|也就是|约为?|相当于|about|approximately|roughly|i\.e\.,?|or|[≈~=])[\s*_`]*)*", re.I)
_RATIO = re.compile(r"(?:(?<![A-Za-z])(?:HR|OR|IRR|RR)|(?:hazard|odds|rate|risk)\s+ratio|发生率比|风险比|优势比|比值比)[\s*_`]*(?:=|≈|:|：|is|of|为|是)?[\s*_`]*(?:约|about)?[\s*_`]*$", re.I)


def restates_in_percent(reply: str, start: int, end: int, value: Decimal, verified, share_differences=()) -> bool:
    """The number is a verified number in percent: a difference of shares, a decimal of its line or a ratio's change.

    A calculated difference of two shares is a change in percentage points wherever it is said. Beside a decimal
    the number may be rounded further; elsewhere on the line it must have the same digits. A ratio is known by its
    label. The direction the sentence gives must be that of the number restated.
    """
    from .numeric_grounding import _rounds_to

    if not _PERCENT.match(reply, end):
        return False
    low, high = reply.rfind("\n", 0, start) + 1, reply.find("\n", end)
    quantum = Decimal(1).scaleb(value.as_tuple().exponent)
    signed, direction = reply[start] in "+-−–‑", stated_direction(reply, start, end)
    falls = direction == "fall"

    def agrees(change: Decimal, *, exact: bool) -> bool:
        if signed and (change < 0) != (value < 0) or falls and change > 0 or direction == "rise" and change < 0:
            return False
        return abs(change) == abs(value) if exact else _rounds_to(abs(change), quantum, abs(value))

    if any(agrees(difference * 100, exact=False) for difference in share_differences):
        return True
    for first, last, stated in verified:
        if first < low or last > (high if high >= 0 else len(reply)):
            continue
        near = reply[last:start] if last <= start else reply[_PERCENT.match(reply, end).end():first]
        if agrees(stated * 100, exact=not _BESIDE.fullmatch(near)):
            return True
        if _RATIO.search(reply, low, first) and (falls or stated > 1) and agrees((stated - 1) * 100, exact=False):
            return True
    return False


_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_EXPRESSION = re.compile(r"(?:sqrt|exp|ln|log|(?<=\d),(?=\d{3})|[0-9.()+*/×·÷^√²³⁴⁵⁶⁷⁸⁹\-−–%％ ])+$")
_FORWARD = re.compile(r"(?:sqrt|exp|ln|log|(?<=\d),(?=\d{3})|[0-9.()+*/×·÷^√²³⁴⁵⁶⁷⁸⁹\-−–%％ ])+")
_RESULT = re.compile(r"[=≈]\s*")
_OPERATION = re.compile(r"[\d)]\s*[+*/^×·÷−–-]+\s*[\d(se√]|√|sqrt|exp|ln|log|\d[²³⁴⁵⁶⁷⁸⁹]")
_START = re.compile(r"(?<![\w.])(?:\d|\(|-|sqrt|exp|ln|log)")
MAX_EQUATION = 160


def _arithmetic(text: str) -> str:
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text).translate(str.maketrans("×·÷−–％", "**/--%"))
    text = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda match: "**" + match[0].translate(_SUPERSCRIPT), text)
    text = re.sub(r"√\s*(\d[\d.]*)", r"sqrt(\1)", text).replace("√", "sqrt")
    return re.sub(r"(\d[\d.]*)\s*%", r"(\1/100)", text)


def _evaluated(source: str):
    """The value and operands of the longest arithmetic expression that ends ``source``.

    A share of one count in another is left to the frequency-table check, which knows the population.
    """
    from .numeric_grounding import CalculationError, evaluate

    for opening in _START.finditer(source):
        expression = source[opening.start():]
        if not _OPERATION.search(expression):
            break
        try:
            result, operands = evaluate(expression)
        except (CalculationError, ArithmeticError, ValueError):
            continue
        share = "/" in expression and not any("." in operand for operand in operands)
        return None if share else (Decimal(f"{result:.15g}"), operands)
    return None


def written_arithmetic(reply: str, evidence, whole=frozenset()) -> list[Decimal]:
    """Values of the arithmetic written out in the reply that it states correctly, from operands with a source.

    The same rule as the calculate tool: a decimal operand must come from a result. A whole operand must too,
    or be derived in the reply (``whole``), unless it is a small constant of the formula. An operand may be the
    result of an earlier line, and the right side may be the next form of the same quantity (a / b = c / d = e).
    """
    from .numeric_grounding import Evidence, _REPLY_NUMBER, _decimal, _reply_value, _rounds_to

    text = reply.replace("**", "  ")
    found: list[Decimal] = []
    for equals in _RESULT.finditer(text):
        stated = _REPLY_NUMBER.match(text, equals.end())
        span = _EXPRESSION.search(text, max(0, equals.start() - MAX_EQUATION), equals.start())
        written = _evaluated(_arithmetic(span[0].rstrip())) if stated and span else None
        value = _reply_value(stated) if written else None
        earlier = Evidence(found)
        if value is None or not all(_sourced(_decimal(item), evidence, earlier, whole) for item in written[1]):
            continue
        result, following = written[0], _FORWARD.match(text, equals.end(), equals.end() + MAX_EQUATION)[0].rstrip()
        restated = _evaluated(_arithmetic(following)) if _OPERATION.search(following.replace("%", "")) else None
        percent = bool(re.match(r"\s*[%％]", text[stated.end():]))
        if restated:
            if abs(restated[0] - result) <= abs(result) * Decimal("1e-9"):
                found.extend([result, *(_decimal(item) for item in restated[1])])
        elif _rounds_to(result * (100 if percent else 1), Decimal(1).scaleb(value.as_tuple().exponent), value):
            found.append(result)
    return found


def _sourced(operand, evidence, earlier, whole) -> bool:
    if operand is None:
        return False
    if operand == operand.to_integral_value():
        return (abs(operand) <= 10 or operand in (100, 1000) or abs(operand) in whole or earlier.supports_integer(operand)
                or evidence.supports_integer(operand) or evidence.supports_integer(-operand))
    return (evidence.supports(operand) or evidence.supports(operand, percentage=True) or evidence.supports(-operand)
            or earlier.supports(operand) or is_critical_value(operand))


_CRITICAL = tuple(Decimal(repr(value)) for level in (.9, .95, .99)
                  for z in [NormalDist().inv_cdf((1 + level) / 2)] for value in (z, z * z))
_CRITICAL_BEFORE = re.compile(r"(?:[±×·*]|临界值|critical\s+value|\bz\b)[^.。\n]{0,40}$", re.I)
_CRITICAL_AFTER = re.compile(r"\s*[×·*]")


def is_critical_value(value: Decimal) -> bool:
    """A two-sided normal critical value, or its square, at 90%, 95% or 99%: a constant, not a result."""
    from .numeric_grounding import _rounds_to

    return value.as_tuple().exponent <= -2 and any(
        _rounds_to(constant, Decimal(1).scaleb(value.as_tuple().exponent), value) for constant in _CRITICAL)


def uses_critical_value(reply: str, start: int, end: int, value: Decimal) -> bool:
    return is_critical_value(value) and bool(
        _CRITICAL_BEFORE.search(reply[max(0, start - 60):start]) or _CRITICAL_AFTER.match(reply, end))


SMALLEST_CHECKED = 11
_CUSTOMARY = frozenset({12, 24, 25, 30, 52, 60, 75, 90, 95, 97, 98, 99, 360, 365, 366, *range(20, 101, 10), *range(200, 1000, 100)})
_NOT_A_QUANTITY_BEFORE = re.compile(r"(?:\d[-:/]|[`#§]|第\s*|(?:编号|代码|模型|表|图|步骤|版本)\s*|\b(?:id|code|model|spec(?:ification)?|equation|version|rows?|lines?|step|table|figure|section|char|page|no\.)\s*(?:\d+\s*(?:,|and|to|-)\s*)*)$", re.I)
_NOT_A_QUANTITY_AFTER = re.compile(
    r"[ *]*(?:[-:/]\d|`|[.)、]\s|[日号月时点]|(?:[\w-]+\s+){0,3}(?:columns?|variables?|features?|labels?)\b|(?:个\s*)?(?:列|变量|字段|特征))", re.I)
MAX_OPERANDS = 60


_SYMBOLIC_DIFFERENCE = re.compile(r"[−–-]\s*[^\W\d][^=\n]{0,40}=\s*\**$")


def derived_whole_numbers(stated, sourced) -> frozenset:
    """The stated whole numbers that are sourced, or a sum or difference of two that are, in two rounds.

    Among very many numbers some pair fits any total by chance, so a long table certifies no sums.
    """
    known = frozenset(sourced)
    for _ in range(2 if len(stated) <= MAX_OPERANDS else 0):
        known |= {number for number in stated if any(number - part in known or number + part in known for part in known)}
    return known


def unsourced_whole_number(reply: str, start: int, end: int, value: Decimal, whole, decimals, evidence, *,
                           percentage: bool) -> bool:
    """A quantity of 11 or more that matches nothing the model was given, whatever noun follows it.

    Customary round figures, dates, positions and counts of columns are prose. What the reply derives from its
    own sourced numbers (``whole``) is sourced, and so are the degrees of freedom of a recorded count. A
    percentage that restates a decimal of the reply is checked there.
    """
    from .numeric_grounding import _rounds_to

    size = abs(value)
    if not SMALLEST_CHECKED <= size < 1000 or size in _CUSTOMARY:
        return False
    if evidence.supports(value, percentage=percentage) or evidence.supports(-value, percentage=percentage):
        return False
    if _NOT_A_QUANTITY_BEFORE.search(reply[max(0, start - 48):start]) or _NOT_A_QUANTITY_AFTER.match(reply, end, end + 80):
        return False
    if percentage and any(_rounds_to(stated * 100, Decimal(1), size) for stated in decimals):
        return False
    if size in whole or any(evidence.supports_count(size + lost) for lost in (1, 2)):
        return False
    return not (_SYMBOLIC_DIFFERENCE.search(reply[max(0, start - 60):start])
                and any(evidence.supports_integer(size + part) or evidence.supports_integer(part - size) for part in whole))


_INTERCEPT = re.compile(r"(?<!随机)(?:截距项?|常数项)|(?<!random )(?<![A-Za-z0-9_])(?:intercept|_cons|const(?:ant)?(?= term| is|[ *`]*[(（:：=]))(?![A-Za-z0-9_])", re.I)
_PRODUCT = r"(?:[×·]|(?<!\*)\*(?!\*))"
_IN_PRODUCT_BEFORE = re.compile(rf"[^\W\d]\w*[\s`]*{_PRODUCT}[\s`]*$")
_IN_PRODUCT_AFTER = re.compile(rf"[\s`]*{_PRODUCT}[\s`]*[^\W\d]")
_NOT_THE_SUBJECT = re.compile(r"(?:(?P<excluded>无|不含|不加|未加入?|去掉|剔除|排除|\b(?:without|excluding|except|omitting|dropping|no))"
                              r"|控制了?|调整了?|加入了?|\b(?:(?:controlling|adjusting|adjusted)\s+for|adding))[\s*`]*$", re.I)
_CLOSED = re.compile(r"[(（][^()（）]*[)）]")
_INCLUDED = r"(?:(?:(?<!不)(?:包含|含有?)|加上|加|增加|纳入|引入|添加)了?|\b(?:with|including|containing|plus))[\s*`]*$"
_INCLUDED_BEFORE = re.compile(_INCLUDED, re.I)
_LABEL_BEFORE = re.compile(r"^[\s\d*`•.)、-]*" + _INCLUDED, re.I)
_ASIDE_BEFORE = re.compile(r"[(（][\s*`]*" + _INCLUDED, re.I)
_MODEL_BEFORE = re.compile(r"\b(?:models?|specification|regression|fit|version)[\s*`]+" + _INCLUDED, re.I)
_LABEL_AFTER = re.compile(r"[\s*`]*(?:[:：,，]|$)")
_ASIDE_AFTER = re.compile(r"[\s*`]*[)）]")
_MODEL_AFTER = re.compile(r"[\s*`]*(?:的?(?:模型|回归|方程|设定|规格|规范|版本)|[之以]?后|时)")
_OWN_NUMBERS_AFTER = re.compile(r"[\s*`]*[(（\d]")


def names_a_model(text: str, start: int, end: int) -> bool:
    """Whether a term is written to say which model is meant: ``with x: 1.2``, ``model 2 (with x)``, ``含 x 的模型``.

    "The model also includes x (0.3)" reports x itself, so an inclusion alone is not enough.
    """
    near = max(0, start - _REACH)
    return bool(_LABEL_BEFORE.search(text, 0, start) and _LABEL_AFTER.match(text, end)
                or _ASIDE_BEFORE.search(text, near, start) and _ASIDE_AFTER.match(text, end)
                or _INCLUDED_BEFORE.search(text, near, start) and _MODEL_AFTER.match(text, end)
                or _MODEL_BEFORE.search(text, near, start) and not _OWN_NUMBERS_AFTER.match(text, end))


def heads_a_model(label: str, term: str) -> bool:
    """Whether a row label names a model by a term it includes, leaves out or adjusts for."""
    start = label.find(term)
    return bool(_NOT_THE_SUBJECT.search(label, 0, start)) or names_a_model(label, start, start + len(term))


def _numbers_by_term(sentence: str, terms):
    """Each number of a sentence with the one term it follows; nothing when the order leaves that open.

    A sentence with a term in an interaction, left out or only adjusted for is about something else. A term that
    only says which model is meant owns nothing. In an
    equation a term owns the number that multiplies it. The intercept has numbers of its own under any name. One
    term named: every number is its own, but for one in brackets closed before it is named. Several: each must
    carry a number before the next is named, so "a and b are 1.2 and 3.4" and "1.2 for a" bind nothing.
    """
    from .numeric_grounding import _REPLY_NUMBER
    from .numeric_grounding_terms import named_terms, term_positions

    numbers = [match for match in _REPLY_NUMBER.finditer(sentence) if "." in match["number"]]
    places = [(start, term) for start, term in term_positions(sentence, named_terms(sentence, terms))
              if not names_a_model(sentence, start, start + len(term))]
    multiplied = [(term, match) for start, term in places for match in numbers if match.end() <= start
                  and re.fullmatch(rf"[\s`]*{_PRODUCT}[\s`]*", sentence[match.end():start])]
    if multiplied or any(_IN_PRODUCT_BEFORE.search(sentence[max(0, start - _REACH):start])
                         or _IN_PRODUCT_AFTER.match(sentence, start + len(term))
                         or _NOT_THE_SUBJECT.search(sentence[max(0, start - _REACH):start]) for start, term in places):
        return multiplied
    named = {start for start, _ in places}
    places = sorted([*places, *((match.start(), "") for match in _INTERCEPT.finditer(sentence) if places and match.start() not in named)])
    if not places or not numbers:
        return []
    if len({term for _, term in places}) == 1:
        aside = [match.span() for match in _CLOSED.finditer(sentence, 0, places[0][0])]
        bound = [(places[0][1], match) for match in numbers if not any(low < match.start() < high for low, high in aside)]
    elif numbers[0].start() < places[0][0]:
        return []
    else:
        bound = []
        for (start, term), (stop, _) in zip(places, [*places[1:], (len(sentence), "")]):
            own = [match for match in numbers if start < match.start() < stop]
            if not own:
                return []
            bound.extend((term, match) for match in own)
    return [(term, match) for term, match in bound if term]


def _column_labels(messages) -> dict[str, str]:
    """The column behind each label the tools showed, where one label names one column."""
    from .result_payloads import payloads

    columns: dict[str, set[str]] = {}

    def collect(value):
        if isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, dict):
            labels = value.get("variable_labels")
            named = [*(labels.items() if isinstance(labels, dict) else ()), (value.get("term"), value.get("label"))]
            for column, label in named:
                if isinstance(label, str) and isinstance(column, str) and label.strip() not in ("", column):
                    columns.setdefault(label.strip(), set()).add(column)
            for item in value.values():
                collect(item)

    for packet in payloads(messages):
        collect(packet)
    return {label: min(named) for label, named in columns.items() if len(named) == 1}


def _with_column_names(reply: str, labels: dict[str, str]) -> str:
    """The reply with each label written as its column, longest first so a label inside another is left alone."""
    if not labels:
        return reply
    written = "|".join(rf"(?<![A-Za-z0-9_]){re.escape(label)}(?![A-Za-z0-9_])" for label in sorted(labels, key=len, reverse=True))
    return re.sub(written, lambda match: f" {labels[match[0]]} ", reply)


def sentence_term_findings(reply: str, messages, evidence):
    """Decimals that only other coefficient terms hold, in a sentence that gives them to one term."""
    from .numeric_grounding import Evidence, Finding, _reply_value
    from .numeric_grounding_comparisons import holds_as_comparison
    from .numeric_grounding_terms import term_statistics
    from .result_payloads import payloads

    statistics = term_statistics(messages)
    if len(statistics) < 2:
        return ()
    own = {term: Evidence(value for row in rows for value in row.values()) for term, rows in statistics.items()}
    general = evidence.without({value for rows in statistics.values() for row in rows for value in row.values()})
    findings, seen = [], set()
    labels = {label: column for label, column in _column_labels(messages).items() if column in statistics}
    for sentence in _SENTENCE.finditer(_with_column_names(reply, labels)):
        if "|" in sentence[0]:
            continue
        for term, match in _numbers_by_term(sentence[0], statistics):
            text, value = match["number"], _reply_value(match)
            if value is None or (term, text) in seen or any(
                    source.supports(value, percentage=True) or source.supports(-value, percentage=True)
                    for source in (own[term], general)):
                continue
            if (any(source.supports(value) for source in own.values())
                    and not holds_as_comparison(sentence[0], match.start(), value, list(payloads(messages)), percentage=False)):
                seen.add((term, text))
                findings.append(Finding(f"{term}: {text}", own[term].closest(value)))
    return tuple(findings)
