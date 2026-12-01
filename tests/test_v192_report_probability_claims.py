import pytest

from test_report_quality import _complete_report, _journal_packet
from workbench.report_contract import validate_report_packet
from workbench.report_quality import validate_report_response_quality


def quality(claim, *, estimate=.05, delta=10, extra=None, omit=(), variable="spend_k", outcome="renew_flag"):
    values = {"operation": "discrete_change", "scale": "response_probability",
              "at": "observed_average", "estimate": estimate, "delta": delta,
              "outcome": outcome, "variable": variable, "std_error": .01}
    facts = [{"id": key, "field": f"post_estimation:compare:{key}", "value": value}
             for key, value in values.items() if key not in omit]
    packet = _journal_packet()
    packet["fact_table"] = facts + (extra or [])
    text = (_complete_report().replace("2.0 [[c:c1]]", f"{estimate} [[c:estimate]]")
            .replace("[[c:c1]]", "[[c:estimate]]").replace("[[c:c2]]", "[[c:std_error]]")
            .replace("The question, data", claim + " The question, data"))
    return validate_report_response_quality(text, validate_report_packet(packet))


@pytest.mark.parametrize(("claim", "estimate", "delta"), [
    ("The spending increase reduces renewal probability.", .05, 10),
    ("The spending increase raises renewal probability.", -.05, 10),
    ("The spending decrease raises renewal probability.", -.05, -10),
])
def test_opposite_direction(claim, estimate, delta):
    result = quality(claim, estimate=estimate, delta=delta)
    assert "contrast_direction_mismatch" in {v.code for v in result.violations}


def test_future_guarantee_is_rejected_independently_of_sign():
    result = quality("The spending increase guarantees that every future contract will renew more often.")
    assert "contrast_extrapolation" in {v.code for v in result.violations}


@pytest.mark.parametrize("claim", [
    "The spending increase raises renewal probability.",
    "The spending increase reduces expense volatility.",
    "This study cannot conclude that the spending increase reduces renewal probability.",
    "The spending increase does not guarantee that every future contract will renew more often.",
    "Whether the spending increase reduces renewal probability remains unknown.",
    "Does the spending increase reduce renewal probability?",
    "The price increase reduces renewal probability.",
    "The spending increase reduces renewal probability only in a hypothetical stress scenario.",
])
def test_other_claims_and_qualified_language(claim):
    assert quality(claim).is_exportable


def test_missing_contrast_basis_and_conflicting_selections():
    claim = "The spending increase reduces renewal probability."
    assert quality(claim, omit=("scale",)).is_exportable
    other = [{"id": "other", "field": "post_estimation:second:estimate", "value": -.08}]
    assert quality(claim, extra=other).is_exportable


def test_different_registered_variables_and_zero_difference():
    result = quality("The training increase raises graduation probability.",
                     variable="training_hours", outcome="graduation_flag", estimate=0)
    assert "contrast_direction_mismatch" in {v.code for v in result.violations}
