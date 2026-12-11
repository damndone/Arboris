"""The lettered options of a multiple-choice question and the letter a reply chose.

The option check that withdrew a reply not restating its option's words was removed by the
user's decision of 2026-12-11: over 13 recorded panels it fired 41 times and changed no
graded answer. MESSAGE_NAME stays so drafts it withdrew earlier still show why.
"""
from __future__ import annotations

import re

MESSAGE_NAME = "option_check"

_OPTION = re.compile(r"(?<![A-Za-z0-9])\(?([A-H])[\)\.:：]\s*")
_FINAL = re.compile(
    r"(?:final\s+answer|answer\s+is|answer|答案(?:是|为)?)\s*[:：]?\s*\**\s*\(?([A-H])\)?(?![A-Za-z0-9])", re.I)


def options(question: str) -> dict[str, str]:
    """Lettered options in order (A, B, C...), each with its text up to the next letter."""
    marks = [match for match in _OPTION.finditer(question or "")]
    found: dict[str, str] = {}
    expected = "A"
    for index, match in enumerate(marks):
        letter = match.group(1)
        if letter != expected:
            continue
        end = next((later.start() for later in marks[index + 1:] if later.group(1) == chr(ord(letter) + 1)), None)
        text = question[match.end():end] if end is not None else re.split(r"[?？\n]", question[match.end():])[0]
        text = re.sub(r"[\s,;，；]*(?:\bor\b|或)?[\s,;，；]*$", "", text).strip(" .。")
        if not text:
            break
        found[letter] = text
        expected = chr(ord(letter) + 1)
    return found if len(found) >= 2 else {}


def chosen_letter(reply: str) -> str | None:
    """The letter of the reply's last final-answer statement, upper case, else None."""
    chosen = _FINAL.findall(reply or "")
    return chosen[-1].upper() if chosen else None


