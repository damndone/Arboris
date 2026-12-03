"""Separate response presentation from substantive requests used for evidence checks."""
from __future__ import annotations

import re


# Keep clauses intact when a formatting instruction also changes what is to be
# analysed. An unknown token leaves the clause for the evidence verifier.
_FORMAT_WORDS = frozenset("""
    a after allowed an analysis and answer answers as at be bullet by choice choices
    colon comma decimal decimals digit digits each end ending exactly final first for
    form format formatted formatting four give hundredth hundredths in integer is it
    label last line lines literal markdown may multiple nearest no number numbers
    numeral of on one only option or output paragraph percent period place places
    plain please prefix precision print provide put quoted reply respond response
    result return round rounded rounding second separate short sign significant single
    spaces start starting symbol tenth tenths text that the then third thousandth
    three to two type use using whole with words write written your zero
""".split())
_PRESENTATION = re.compile(
    r'^(?:please\s+)?(?:round|format|write|end|return|reply|answer|respond|output|print|'
    r'use|give|put|after\b|for\b)', re.I)
_ZH_FORMAT = re.compile(r'(?:请)?(?:将(?:答案|结果))?(?:保留|四舍五入到?)'
                        r'[零一二三四五六七八九十两\d]+位(?:小数|有效数字)')


def _presentation(clause):
    if _ZH_FORMAT.fullmatch(clause):
        return True
    if not _PRESENTATION.match(clause) or '?' in clause or '？' in clause:
        return False
    # Quoted options are literal output choices, never free-form instructions.
    if re.fullmatch(r'(?:please\s+)?(?:answer|reply|respond)(?: only)? (?:with|using) '
                    r'["\'][\w-]+["\'](?:\s*(?:,|or)\s*["\'][\w-]+["\'])+', clause, re.I):
        return True
    words = re.findall(r'[^\W\d_]+', clause.casefold())
    return bool(words) and set(words) <= _FORMAT_WORDS


def focused_clauses(text):
    """Preserve every non-format clause, including follow-up requests and restrictions."""
    clauses = re.split(r'(?<=[.!?])\s+|[。！？；;\n]+', text)
    result = []
    for clause in clauses:
        clause = ' '.join(clause.split()).strip().rstrip('.!?').strip()
        if clause and not _presentation(clause):
            result.append(clause)
    return result
