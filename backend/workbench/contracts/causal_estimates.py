"""Which operations estimate a causal quantity, and where each records its estimate, outcome and treatment."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CausalEstimate:
    """One operation's declaration. A regression coefficient or an undeclared operation has none."""

    estimate: tuple[str, ...]
    outcome: tuple[str, ...]
    treatment: tuple[str, ...]
    estimand: str | None = None
    """The one quantity the method identifies; None when each result names its own."""
    required: tuple[tuple[tuple[str, ...], object], ...] = ()
    columns_in_request: bool = False
    """The result leaves its columns out, so they are read from the request of the step that produced it."""


CAUSAL_ESTIMATES = {
    "treatment_effects.estimate": CausalEstimate(
        estimate=("estimate",), outcome=("outcome_column",), treatment=("treatment_column",)),
    "matching.att": CausalEstimate(
        estimand="ATT", estimate=("att",), outcome=("matching_policy", "outcome_column"),
        treatment=("matching_policy", "treatment_column"),
        required=((("estimand",), "ATT"), (("causal_claim_eligible",), True))),
    "synthetic_control.fit": CausalEstimate(
        estimand="ATT", estimate=("post_treatment", "gap_mean"), columns_in_request=True,
        outcome=("column_bindings", "outcomes"), treatment=("options", "treated_indicator_column")),
}
