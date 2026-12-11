"""A multiple-choice answer states its chosen option in the question's own words.

The v1.9.1 QR55 sentinel explained that a regression overstated the true effect (the true
impact is lower) and then answered the letter for "higher than". The reasoning and the letter
were never compared because the conclusion was never written in the option's words. When the
final letter's option text does not appear in the reply, the draft is withdrawn once and the
Agent restates its conclusion with that text, checks it against its reasoning, and answers again.
"""
from __future__ import annotations

import re
from typing import Any

MESSAGE_NAME = "option_check"
MAX_REPAIRS = 1

_OPTION = re.compile(r"(?<![A-Za-z0-9])\(?([A-H])[\)\.:：]\s*")
_FINAL = re.compile(
    r"(?:final\s+answer|answer\s+is|answer|答案(?:是|为)?)\s*[:：]?\s*\**\s*\(?([A-H])\)?(?![A-Za-z0-9])", re.I)
_WORDS = re.compile(r"[\w']+", re.UNICODE)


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


_STOP = frozenset("a an the of to in on with and or than that this is are be by as at for from it its our we".split())
COVERAGE = 0.75


def _stems(text: str) -> set[str]:
    return {str(word)[:5] for word in _WORDS.findall(text.casefold()) if word not in _STOP}


def stated(option: str, reply: str) -> bool:
    """Most of the option's content words appear in the reply (word order and inflection aside)."""
    wanted = _stems(option)
    return bool(wanted) and len(wanted & _stems(reply)) >= COVERAGE * len(wanted)


def chosen_letter(reply: str) -> str | None:
    """The letter of the reply's last final-answer statement, upper case, else None."""
    chosen = _FINAL.findall(reply or "")
    return chosen[-1].upper() if chosen else None


def finding(question: str, reply: str) -> dict[str, Any] | None:
    """The chosen option when its own words are absent from the reply, else None."""
    choices = options(question)
    chosen = _FINAL.findall(reply or "")
    if not choices or not chosen or chosen[-1].upper() not in choices:
        return None
    letter = chosen[-1].upper()
    if stated(choices[letter], _FINAL.sub(" ", reply)):
        return None
    return {"letter": letter, "option": choices[letter], "options": choices}


def correction_message(evidence: dict[str, Any]) -> str:
    listed = "; ".join(f"{letter}) {text}" for letter, text in evidence["options"].items())
    return ("[Workbench -- an automatic check, not from the user] This draft was not shown. Its final choice is "
            f"{evidence['letter']} (\"{evidence['option']}\"), but the reply never states its conclusion in that "
            f"option's words. The options are: {listed}. Write your conclusion as one sentence in the question's own "
            "frame using the matching option's words, check that it agrees with your reasoning, and give the letter of "
            "the option that sentence uses.")
