"""Column references in model formulas: ``Q(<Python string literal>)``.

Formulas name every column through patsy's ``Q()``, so any column name is
safe in a formula. The literal is ``repr(column)``: ``Q('x')``, ``Q("o'brien")``
when the name holds a single quote, and backslash escapes when it holds both
quotes or a backslash. Every reader turns a term back into the user's column
through this module, which evaluates the literal rather than stripping quote
characters (V1811-PUBLIC-TERM-QUOTE).

Standard library only.
"""

from __future__ import annotations

import ast
import re

#: A Python string literal in either quote style, with backslash escapes, as
#: ``repr`` writes one (never a raw newline). For readers that search longer
#: text; the match is decoded with ``literal_value``.
STRING_LITERAL = r"""(?:'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*")"""

#: ``Q(<literal>)``, the literal captured as ``literal``.
QUOTED_COLUMN = rf"Q\((?P<literal>{STRING_LITERAL})\)"

_QUOTED_COLUMN = re.compile(rf"^{QUOTED_COLUMN}$")

#: A treatment-coded level of a categorical column: ``C(Q('g'))[T.b]``, with an
#: optional contrast (``C(Q('g'), Sum)``) and the bare ``C(g)[T.b]`` form.
_CATEGORICAL_LEVEL = re.compile(
    rf"^C\((?:{QUOTED_COLUMN}|(?P<bare>[^,()]+?))(?:\s*,[^\[]*)?\)\[T\.(?P<level>.+)\]$"
)


def quote_column(column: str) -> str:
    """The formula reference to ``column``."""
    return f"Q({column!r})"


def literal_value(literal: str) -> str:
    """The string a matched ``STRING_LITERAL`` denotes.

    Raises ValueError for text the pattern matches but Python cannot decode
    (``'\\N'`` without a name, a truncated ``'\\x4'``): such a term was not
    written by ``quote_column`` and names no column.
    """
    try:
        value = ast.literal_eval(literal)
    except (SyntaxError, ValueError) as exc:
        raise ValueError(f"not a decodable string literal: {literal!r}") from exc
    if not isinstance(value, str):
        raise ValueError(f"not a string literal: {literal!r}")
    return value


def _decoded(literal: str) -> str | None:
    try:
        return literal_value(literal)
    except ValueError:
        return None


def unquote_column(term: str) -> str | None:
    """The column a whole ``Q(...)`` term names, or None for any other term."""
    match = _QUOTED_COLUMN.match(term)
    return None if match is None else _decoded(match.group("literal"))


def public_term(term: object) -> str:
    """The user's column for a ``Q(...)`` term; any other term unchanged."""
    text = str(term)
    column = unquote_column(text)
    return text if column is None else column


def categorical_level(term: str) -> tuple[str, str] | None:
    """``(column, level)`` for a treatment-coded categorical term, else None."""
    match = _CATEGORICAL_LEVEL.match(term)
    if match is None:
        return None
    literal = match.group("literal")
    column = _decoded(literal) if literal is not None else match.group("bare").strip()
    return None if column is None else (column, match.group("level"))


def treatment_level(term: str) -> tuple[str, str] | None:
    """Include a text column expanded implicitly by the formula builder."""
    implicit = re.fullmatch(rf"{QUOTED_COLUMN}\[T\.(?P<level>.+)\]", term)
    if implicit:
        column = _decoded(implicit["literal"])
        return (column, implicit["level"]) if column is not None else None
    return categorical_level(term)


def interaction_factors(term: str) -> tuple[str, ...]:
    """Split only formula-level colons, preserving quoted columns and levels.

    A colon in Q('visit:week') or [T.before:after] belongs to the name.
    Malformed/unbalanced encodings stay literal instead of inventing factors.
    """
    parts: list[str] = []
    start = 0
    stack: list[str] = []
    quote: str | None = None
    escaped = False
    for index, char in enumerate(term):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        # Patsy's [T.level] contains display values, not Python literals.
        if char in {"'", '"'} and (not stack or stack[-1] != "["):
            quote = char
        elif char in "([":
            stack.append(char)
        elif char in ")]":
            expected = "(" if char == ")" else "["
            if not stack or stack.pop() != expected:
                return (term,)
        elif char == ":" and not stack:
            parts.append(term[start:index])
            start = index + 1
    if quote is not None or stack:
        return (term,)
    parts.append(term[start:])
    return tuple(parts) if all(parts) else (term,)
