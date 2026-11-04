"""Which engine fits a model: the reference libraries (default) or the opt-in native engine.

``reference`` is the default and keeps every result bit for bit. ``fast`` asks for the native
engine (`native/engine`, Rust): it computes the same estimator by the same definitions and agrees
with the reference within ``AGREEMENT_RELATIVE`` on the validated fixtures, but not bit for bit.
A request the fast engine does not cover runs on the reference, and the result says why.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

REFERENCE = "reference"
FAST = "fast"
ENGINE_CHOICES = (REFERENCE, FAST)
FAST_ENGINE_NAME = "arboris-engine"
# Every validated fixture agrees with the reference library within this relative difference
# (absolute 1e-12 near zero); tests/test_fast_engine_iv.py holds the measured maximum below it.
AGREEMENT_RELATIVE = 1e-9
AGREEMENT_ABSOLUTE = 1e-12
# n R^2-type statistics: the reference forms them as n - SSR, whose rounding error grows with n,
# while the fast engine sums the explained part directly (scripts/oracles/iv_high_precision.py).
AGREEMENT_ABSOLUTE_PER_ROW = 1e-15


class EstimationEngineError(ValueError):
    """An engine choice the product does not know."""


def normalize_engine_choice(value: Any) -> str:
    text = "" if value is None else str(value).strip().lower()
    if text in {"", REFERENCE}:
        return REFERENCE
    if text == FAST:
        return FAST
    raise EstimationEngineError(
        f"ESTIMATION_ENGINE_UNKNOWN: estimation_engine is one of {', '.join(ENGINE_CHOICES)} (got {value!r})."
    )


def stored_choice(value: Any) -> str:
    """The choice as a run stores it: "" for the reference, so a default run keeps its exact inputs."""
    choice = normalize_engine_choice(value)
    return "" if choice == REFERENCE else choice


@dataclass(frozen=True)
class EngineSelection:
    """What was asked for, what ran, and why the fast engine stood aside when it did."""

    requested: str
    used: str
    reason: str | None = None
    build: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        record: dict[str, Any] = {"requested": self.requested, "used": self.used}
        if self.reason:
            record["reason"] = self.reason
        if self.used == FAST_ENGINE_NAME:
            record["agreement_with_reference"] = {
                "relative": AGREEMENT_RELATIVE, "absolute": AGREEMENT_ABSOLUTE,
                "absolute_per_row_for_n_r_squared_statistics": AGREEMENT_ABSOLUTE_PER_ROW,
                "basis": "bounded fixtures against the reference library, R and finite high-precision arithmetic; not a universal error bound",
                "field_rules": {
                    "counts_degrees_and_applicability": "exact",
                    "standard_errors": "relative only, no absolute floor",
                    "covariance": "also bounded relative to sqrt(diagonal products)",
                    "probabilities": "positive tails require relative and log agreement; reference tails use survival functions",
                },
            }
            record["bit_identical_to_reference"] = False
        if self.build:
            record["build"] = dict(self.build)
        return record
