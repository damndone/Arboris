"""Panel qr55-ask-4684a355: the mechanism rule for a refused pair also covered a test that ran.

224's DirectLiNGAM ran, left the direction undetermined and found no direct edge in most resamples; told to
choose by mechanism and never decline, the Agent picked a direction where the previous panel answered no
relationship. 380 and 381 read the pre-treatment period of a treated-versus-control comparison.
"""
import pytest

from workbench.agent.analysis_integrity import ANALYSIS_INTEGRITY_RULES
from workbench.agent.request_projection import _catalog


def _compact():
    from workbench.agent import request_projection
    return request_projection.__dict__.get("COMPACT_PROTOCOL") or open(request_projection.__file__).read()


@pytest.mark.parametrize("text", [ANALYSIS_INTEGRITY_RULES, _compact()])
def test_mechanism_choice_is_only_for_a_pair_the_test_refuses(text):
    assert "leaves it undetermined" not in text and "cannot orient the pair" not in text
    assert "refuses the pair" in text and "most supported causal relation" in text


@pytest.mark.parametrize("text", [ANALYSIS_INTEGRITY_RULES, _compact()])
def test_a_treated_versus_control_comparison_reads_the_outcome_after_treatment(text):
    assert "treated-versus-control comparison reads the outcome" in text and "after treatment" in text


def test_the_compact_protocol_still_matches_its_pin():
    assert _catalog() != (None, None)


@pytest.mark.parametrize("text", [ANALYSIS_INTEGRITY_RULES, _compact()])
def test_a_quantity_with_several_conventions_is_answered_by_the_matching_definition(text):
    """Panel qr55-ask-4684a355 (403): the plain closeness field was reported where the question summed over all nodes."""
    assert "conventions for one quantity" in text
