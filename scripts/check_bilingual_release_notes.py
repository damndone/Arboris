"""Compare the English and Chinese halves of bilingual release notes.

A bilingual note starts with a language switch, holds the whole note in English
after the ``<id>-en`` anchor and the whole note in Chinese after ``<id>-zh``.
Both halves must carry the same headings, lists, tables, code, links, commit
hashes and numbers. Month names and the units 万 and "million" are converted
before numbers are compared. Links to the two README languages count as equal.

Usage: python3 scripts/check_bilingual_release_notes.py FILE [FILE ...]
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

SWITCH = re.compile(r"\A\[English\]\(#(?P<id>[a-z0-9-]+)-en\) · \[中文\]\(#(?P=id)-zh\)\n\n")
FENCE = re.compile(r"^[ ]{0,3}(```+|~~~+)[^\n]*\n.*?^[ ]{0,3}\1[ ]*$", re.M | re.S)
INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.S)
LINK = re.compile(r"\]\((\S+?)\)")
BARE_URL = re.compile(r"https?://[^\s)>]+")
HEADING = re.compile(r"^(#{1,6}) ", re.M)
BULLET = re.compile(r"^( *)(?:> ?)?[-*] ", re.M)
ORDERED = re.compile(r"^ *(?:> ?)?\d+\. ", re.M)
TABLE_ROW = re.compile(r"^ *\|.*\|[ ]*$", re.M)
HTML_TAG = re.compile(r"</?(details|summary|strong|sub|sup|br|table|tr|td)\b[^>]*>")
COMMIT = re.compile(r"(?<![0-9a-zA-Z])(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![0-9a-zA-Z])")
NUMBER = re.compile(r"−?\d+(?:,\d{3})+(?:\.\d+)?|−?\d+(?:\.\d+)*")
CHINESE = re.compile(r"[\u4e00-\u9fff]")
MONTHS = (
    "January February March April May June July August September October November December"
).split()
MONTH = re.compile(r"\b(" + "|".join(MONTHS) + r")\b")
LARGE_UNIT = re.compile(r"(\d+(?:\.\d+)?)\s*(万|million\b)")
UNIT_VALUE = {"万": Decimal(10_000), "million": Decimal(1_000_000)}


def split_halves(text: str) -> tuple[str, str]:
    switch = SWITCH.match(text)
    if switch is None:
        raise ValueError("start the note with [English](#<id>-en) · [中文](#<id>-zh)")
    english_anchor = f'<a id="{switch["id"]}-en"></a>\n\n'
    chinese_anchor = f'\n\n---\n\n<a id="{switch["id"]}-zh"></a>\n\n'
    body = text[switch.end():]
    if not body.startswith(english_anchor) or body.count(chinese_anchor) != 1:
        raise ValueError("put one <id>-en anchor first and one <id>-zh anchor after a --- rule")
    english, chinese = body[len(english_anchor):].split(chinese_anchor)
    return english, chinese


def expand_unit(match: re.Match[str]) -> str:
    value = Decimal(match[1]) * UNIT_VALUE[match[2]]
    return format(value.normalize(), "f") + " "


def number_tokens(prose: str) -> Counter[str]:
    prose = MONTH.sub(lambda match: f" {MONTHS.index(match[1]) + 1} ", prose)
    prose = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", prose)
    prose = LARGE_UNIT.sub(expand_unit, prose)
    return Counter(NUMBER.findall(prose))


def link_target(target: str) -> str:
    return re.sub(r"README(\.zh-CN)?\.md(#[^)]*)?$", "README.md", target)


def features(half: str) -> dict[str, Counter[str] | list[str]]:
    fences = [match[0] for match in FENCE.finditer(half)]
    prose = FENCE.sub("", half)
    inline = Counter(" ".join(match[2].split()) for match in INLINE_CODE.finditer(prose))
    plain = INLINE_CODE.sub(" ", prose)
    links = Counter(link_target(target) for target in LINK.findall(plain))
    plain = BARE_URL.sub(" ", LINK.sub("]", plain))
    return {
        "headings": HEADING.findall(prose),
        "list items": [str(len(indent)) for indent in BULLET.findall(prose)],
        "numbered items": Counter({"items": len(ORDERED.findall(prose))}),
        "table rows": [str(row.count("|") - row.count("\\|")) for row in TABLE_ROW.findall(plain)],
        "html tags": HTML_TAG.findall(prose),
        "bold markers": Counter({"**": plain.count("**")}),
        "code blocks": fences,
        "inline code": inline,
        "links": links,
        "commit hashes": Counter(COMMIT.findall(plain)),
        "numbers": number_tokens(COMMIT.sub(" ", ORDERED.sub("", plain))),
    }


def describe(name: str, english: Counter[str] | list[str], chinese: Counter[str] | list[str]) -> str:
    left, right = Counter(english), Counter(chinese)
    if left == right:
        return f"{name}: same items in a different order"
    return f"{name}: English only {dict(left - right)}, Chinese only {dict(right - left)}"


def translated_placeholders(english: Counter[str], chinese: Counter[str]) -> bool:
    """Accept command placeholders such as ``models [模型]`` written in each language."""
    left, right = english - chinese, chinese - english
    return left.total() == right.total() and all(CHINESE.search(span) for span in right)


def compare(text: str) -> list[str]:
    try:
        english, chinese = split_halves(text)
    except ValueError as error:
        return [str(error)]
    left, right = features(english), features(chinese)
    if translated_placeholders(left["inline code"], right["inline code"]):
        del left["inline code"]
    problems = [describe(name, left[name], right[name]) for name in left if left[name] != right[name]]
    if not CHINESE.search(chinese):
        problems.append("the Chinese half has no Chinese text")
    untranslated = [
        line for line in INLINE_CODE.sub("", FENCE.sub("", LINK.sub("]", english))).splitlines()
        if CHINESE.search(line)
    ]
    problems += [f"Chinese text in the English half: {line.strip()}" for line in untranslated]
    return problems


def main(paths: list[str]) -> int:
    if not paths:
        print(__doc__)
        return 2
    failed = 0
    for path in paths:
        problems = compare(Path(path).read_text(encoding="utf-8"))
        failed += bool(problems)
        print(f"{'DIFF' if problems else 'OK  '} {path}")
        for problem in problems:
            print(f"     {problem}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
