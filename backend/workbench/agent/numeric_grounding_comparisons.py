"""A number a reply only compares with is checked as a comparison, for the numeric check.

"Both R² are below 0.15" reports no 0.15: it says something about the R² values, which the results settle. The
number is accepted only when every value the results hold for the named statistic satisfies the comparison, so
it is true whichever of them the sentence means. A sentence that names coefficient terms is about those terms, so
their values settle it, unless it also speaks of the others or of the intercept. When the statistic is not named
right before the comparison, or one value fails it, the number stays unverified.

Python, not native: it reads one reply of a few thousand characters once, off every data path.
"""
from __future__ import annotations

import operator
import re
from collections.abc import Sequence
from decimal import Decimal
from itertools import zip_longest
from typing import Any

from .numeric_grounding_prose import (_IN_PRODUCT_AFTER, _IN_PRODUCT_BEFORE, _INTERCEPT, _NOT_THE_SUBJECT, _REACH,
                                      names_a_model, sentence_at)
from .numeric_grounding_rows import _LABELLED, result_rows

_LESS = r"[<＜]|低于|小于|少于|不到|不足|\b(?:below|under|(?:less|lower|smaller|fewer)\s+than)"
_MORE = r"[>＞]|高于|大于|多于|超过|\b(?:above|over|exceed(?:s|ed|ing)?|(?:more|greater|higher|larger)\s+than)"
_AT_MOST = r"≤|<=|至多|最多|\bat\s+most"
_AT_LEAST = r"≥|>=|至少|最少|\bat\s+least"
_COMPARISON = re.compile(rf"(?P<denied>不|未|没有|\b(?:not?|never)\s+)?(?:(?P<at_most>{_AT_MOST})|(?P<at_least>{_AT_LEAST})"
                         rf"|(?P<less>{_LESS})|(?P<more>{_MORE}))[\s*_`]*$", re.I)
_TESTS = {("less", False): operator.lt, ("more", False): operator.gt, ("at_most", False): operator.le,
          ("at_least", False): operator.ge, ("less", True): operator.ge, ("more", True): operator.le}
_STATISTIC = re.compile("|".join(rf"(?P<{role}>{words}(?![A-Za-z_]))" for role, words in _LABELLED), re.I)
_CHANGE = (r"差异|差距|差值|差别|相差|变化|变动|提高|提升|上升|增加|增幅|下降|降低|减少|降幅"
           r"|\b(?:differences?|differs?|gaps?|changes?|increases?|gains?|rises?|improve(?:s|ments?)?|decreases?|drops?|falls?)\b")
_PLAIN = (r"[\s*_`(（,，、:：]|总体|整体|全部|分别|仍然?|依然|[都均也且皆很较偏远略值低高小大]|明显|而且|非常|比较"
          r"|(?:在|的)?(?:这?[两二三四五]|各|所有|每)个?模型(?:中|里)?"
          r"|\b(?:is|are|was|were|be|remains?|stays?|by|all|both|each|still|well|very|quite|rather|low|high|small|large|values?|and|also"
          r"|(?:of|in|for|across)\s+(?:both|all|each|the\s+two|these)(?:\s+models?)?)\b")
_BETWEEN = re.compile(rf"(?:{_PLAIN}|(?P<change>{_CHANGE}))*", re.I)
_OF_SOMETHING = re.compile(r"(?P<what>[\w-]+)\s+(?:in|of|to|between)\s+(?:the\s+)?(?:adjusted\s+)?$", re.I)
_SHARES = frozenset({"p_value", "r_squared"})
_OF_A_TERM = frozenset({"estimate", "std_error", "p_value"})
_OTHERS = re.compile(r"其他|其它|其余|剩余|剩下|另外?[一两几]|\b(?:others?|rest|remaining|another|else|every|any)\b", re.I)
_SET_APART = re.compile(r"(?:除了?|比|不同于|不像|相较于?|相比于?|\b(?:than|unlike|besides|versus|vs\.?|compared\s+(?:with|to)|except(?:\s+for)?))[\s*`]*$", re.I)
_CLAUSE_END = re.compile(r"[,，;；]")


def _terms_compared(sentence: str, position: int, terms) -> set[str]:
    """The terms a comparison at a position of its sentence is about; none when that is left open."""
    from .numeric_grounding import _REPLY_NUMBER
    from .numeric_grounding_terms import named_terms, term_positions

    if _OTHERS.search(sentence) or _INTERCEPT.search(sentence):
        return set()
    places = []
    for start, term in term_positions(sentence, named_terms(sentence, terms)):
        near, end = max(0, start - _REACH), start + len(term)
        if _IN_PRODUCT_BEFORE.search(sentence, near, start) or _IN_PRODUCT_AFTER.match(sentence, end):
            return set()
        if not (names_a_model(sentence, start, end) or _NOT_THE_SUBJECT.search(sentence, near, start)
                or _SET_APART.search(sentence, near, start)):
            places.append((start, term))
    ending = _CLAUSE_END.search(sentence, position)
    places = [(start, term) for start, term in places if not ending or start < ending.start()]
    last_number = max((match.end() for match in _REPLY_NUMBER.finditer(sentence, 0, position) if "." in match["number"]), default=0)
    clause = max((match.end() for match in _CLAUSE_END.finditer(sentence, last_number, position)), default=0)
    since = [start for start, _ in places if last_number <= start < position]
    own = last_number and since and min(since) >= clause
    return {term for start, term in places if not own or start >= clause}


def holds_as_comparison(reply: str, start: int, value: Decimal, packets: Sequence[Any], *, percentage: bool) -> bool:
    """The number ends a comparison about a named statistic that every result value of that statistic satisfies."""
    low, high = sentence_at(reply, start)
    before = reply[low:start]
    compared = _COMPARISON.search(before)
    test = _TESTS.get((compared.lastgroup, bool(compared["denied"]))) if compared else None
    named = [match for match in _STATISTIC.finditer(before, 0, compared.start())] if test else []
    between = _BETWEEN.fullmatch(before, named[-1].end(), compared.start()) if named else None
    if not between:
        return False
    role, whole = named[-1].lastgroup, _OF_SOMETHING.search(before, 0, named[-1].start())
    changes = bool(between["change"] or whole and re.fullmatch(_CHANGE, whole["what"], re.I))
    if whole and not changes or percentage and role not in _SHARES:
        return False
    limit = value / 100 if percentage else value
    held = [(names, values[role]) for packet in packets for names, values in result_rows(packet) if role in values]
    terms = (_terms_compared(reply[low:high], start - low, sorted(frozenset().union(*(names for names, _ in held))))
             if role in _OF_A_TERM else ())
    rows = [values for names, values in held if not terms or not names.isdisjoint(terms)]
    if changes:
        columns = [[held for held in column if held is not None] for column in zip_longest(*rows)]
        return (test in (operator.lt, operator.le) and len({tuple(row) for row in rows}) > 1
                and all(test(max(column) - min(column), limit) for column in columns))
    sizes = [abs(held) if test in (operator.lt, operator.le) and limit > 0 else held for row in rows for held in row]
    return bool(sizes) and all(test(size, limit) for size in sizes)
