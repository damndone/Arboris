"""Separate response presentation from substantive requests used for evidence checks."""
from __future__ import annotations

import re

from ..tabular_io import TABULAR_SUFFIXES


IMPORT_NAME = re.compile(r'(?<![\w./\\-])([\w-]+(?:' + '|'.join(map(re.escape, sorted(TABULAR_SUFFIXES)))
                         + r'))(?![\w/\\-]|\.\w)', re.I)
_STATISTICAL_QUERY = re.compile(
    r'\b(?:means?|averages?|medians?|quantiles?|counts?|rates?|ratios?|proportions?|probabilit(?:y|ies)|'
    r'correlations?|differences?|effects?|coefficients?|confidence intervals?|standard errors?|p[- ]values?)\b'
    r'|均值|平均|中位数|分位数|频数|占比|概率|相关性?|差异|效应|系数|置信区间|标准误', re.I)


def named_import_question(text):
    """Return a single unquoted import name for an explicit statistical inquiry."""
    from .task_requirements import _QUOTED_TEXT

    names = set(IMPORT_NAME.findall(text))
    if len(names) != 1:
        return None
    unquoted = _QUOTED_TEXT.sub(' ', text)
    if (names != set(IMPORT_NAME.findall(unquoted)) or re.search(
            r"\b(?:do not|don['’]t|never|without|ignore|avoid|translate|define)\b|不要|无需|不用|禁止|忽略|别用|翻译", unquoted, re.I)):
        return None
    questions = re.split(r'(?<=[.!?。！？;\n；])', IMPORT_NAME.sub(' ', unquoted))
    if any(clause.endswith(('?', '？')) and not re.search(
            r'\bwhat (?:do|does|is meant by)\b|是什么意思|什么含义', clause, re.I)
            and _STATISTICAL_QUERY.search(clause) for clause in questions):
        return names.pop()
    return None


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
