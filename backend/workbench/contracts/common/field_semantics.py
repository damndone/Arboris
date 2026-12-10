"""Declared meanings of step fields that one concept spells several ways.

Two vocabularies live here, read by the workflow validator that the GUI, the CLI and the Agent share:

* Levels. A field whose value is a significance level (alpha, the probability of rejecting a true null) or a
  confidence level (the coverage of an interval, 1 - alpha) carries ``LEVEL_MARKER`` in its declared schema.
  A field that is merely named like one (a smoothing weight or a penalty called alpha) carries
  ``PARAMETER``, so it is never range-checked or converted. The two kinds mean the same thing written from
  opposite ends: alpha=0.05 and confidence_level=0.95. Writing one where the other is declared used to
  compute silently wrong, which is why a declared level outside its half of (0, 1) is refused and a level
  written under the other kind's name is converted exactly.
* Concepts. A grouping column, an outcome column, a column list and a time column each have several
  names across operations. ``CONCEPTS`` lists, per concept, the names an operation may declare for it and
  the names a caller may write for it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

LEVEL_MARKER = "x-level"
LEVEL_ALIASES_MARKER = "x-level-aliases"
SIGNIFICANCE = "significance"
CONFIDENCE = "confidence"
PARAMETER = "parameter"
LEVEL_KINDS = frozenset({SIGNIFICANCE, CONFIDENCE, PARAMETER})

LEVEL_NAMES: Mapping[str, frozenset[str]] = {
    SIGNIFICANCE: frozenset({"alpha", "significance_level", "significance", "sig_level"}),
    CONFIDENCE: frozenset({"confidence_level", "level", "confidence", "conf_level", "ci_level"}),
}
_OTHER_KIND = {SIGNIFICANCE: CONFIDENCE, CONFIDENCE: SIGNIFICANCE}
_DESCRIPTION = {SIGNIFICANCE: "a significance level, 1 - confidence", CONFIDENCE: "a confidence level, 1 - alpha"}
_LOOKS_LIKE = {SIGNIFICANCE: "a confidence level", CONFIDENCE: "a significance level"}


def level_schema(kind: str, *, aliases: tuple[str, ...] | None = None) -> dict[str, Any]:
    """The marker keys a declared schema adds to say what its number means.

    ``aliases`` limits the names a caller may write for this field; None accepts every name of either
    kind, and an empty tuple accepts none (for an operation whose own vocabulary uses alpha or level for
    a model parameter).
    """

    if kind not in LEVEL_KINDS:
        raise ValueError(f"unknown level kind: {kind!r}")
    marker: dict[str, Any] = {LEVEL_MARKER: kind}
    if aliases is not None:
        marker[LEVEL_ALIASES_MARKER] = list(aliases)
    return marker


def level_kind(schema: Any) -> str | None:
    """The declared kind of a significance or confidence level field, or None."""

    if not isinstance(schema, Mapping):
        return None
    kind = schema.get(LEVEL_MARKER)
    return kind if kind in _OTHER_KIND else None


def accepted_level_names(schema: Mapping[str, Any]) -> frozenset[str]:
    """The names a caller may write for this declared level field."""

    kind = level_kind(schema)
    if kind is None:
        return frozenset()
    names = LEVEL_NAMES[kind] | LEVEL_NAMES[_OTHER_KIND[kind]]
    declared = schema.get(LEVEL_ALIASES_MARKER)
    return names if declared is None else names & frozenset(declared)


def written_level_kind(name: str) -> str | None:
    """The kind a caller's field name states, or None when the name states no level."""

    return next((kind for kind, names in LEVEL_NAMES.items() if name in names), None)


def complement(value: float | int) -> float:
    """1 - value, exact in decimal: complement(0.95) is the float 0.05 a caller would have typed."""

    return float(Decimal(1) - Decimal(str(value)))


def is_level_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def level_problem(path: str, kind: str, value: Any) -> str | None:
    """Why ``value`` cannot be a level of ``kind`` at ``path``, with the corrected value, or None."""

    if kind not in _OTHER_KIND or not is_level_number(value):
        return None
    number = float(value)
    if not 0.0 < number < 1.0:
        return f"{path} is {_DESCRIPTION[kind]}, a fraction strictly between 0 and 1, not {value}"
    if (kind == SIGNIFICANCE and number > 0.5) or (kind == CONFIDENCE and number < 0.5):
        name = path.rsplit(".", 1)[-1]
        return (f"{path}={value} looks like {_LOOKS_LIKE[kind]}; {name} is {_DESCRIPTION[kind]}: "
                f"{complement(value)}")
    return None


@dataclass(frozen=True)
class Concept:
    """Names an operation may declare for one concept, and names a caller may write for it."""

    declared: frozenset[str]
    written: frozenset[str]


CONCEPTS: Mapping[str, Concept] = {
    "group": Concept(
        declared=frozenset({"group", "group_column", "group_by"}),
        written=frozenset({"group", "group_column", "group_col", "group_by", "grouping", "group_variable",
                           "group_var"}),
    ),
    "outcome": Concept(
        declared=frozenset({"outcome", "outcome_column", "response"}),
        written=frozenset({"outcome", "outcome_column", "outcome_col", "outcome_variable", "response",
                           "response_column", "dependent", "dependent_variable", "depvar", "y", "target"}),
    ),
    "columns": Concept(
        declared=frozenset({"columns", "selected_columns", "variables"}),
        written=frozenset({"columns", "selected_columns", "variables", "column_names", "column_list", "cols",
                           "vars"}),
    ),
    "time": Concept(
        declared=frozenset({"time", "time_column", "time_col"}),
        written=frozenset({"time", "time_column", "time_col", "time_variable", "time_var", "date",
                           "date_column"}),
    ),
}


def written_concept(name: str) -> str | None:
    """The concept a caller's field name states, or None."""

    return next((concept for concept, names in CONCEPTS.items() if name in names.written), None)


__all__ = [
    "CONCEPTS",
    "CONFIDENCE",
    "Concept",
    "LEVEL_ALIASES_MARKER",
    "LEVEL_KINDS",
    "LEVEL_MARKER",
    "LEVEL_NAMES",
    "PARAMETER",
    "SIGNIFICANCE",
    "accepted_level_names",
    "complement",
    "is_level_number",
    "level_kind",
    "level_problem",
    "level_schema",
    "written_concept",
    "written_level_kind",
]
