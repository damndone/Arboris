"""Totals, intervals and tests come from the operation that reports them, and a refusal no column choice repairs comes first.

Panel 80dc0464 against v1.9.1: qrdata 054 rebuilt a total as n * mean (8 -> 17 answered calls), 110 rebuilt a
paired interval with a remembered critical value (3 -> 10), and 116 and 171 sent sixty binary columns to
causal_direction, refused for their count before the binary refusal that settles the question (3 -> 9, 4 -> 9).
"""
import pandas as pd
import pytest

from workbench.agent import request_projection
from workbench.agent.analysis_integrity import ANALYSIS_INTEGRITY_RULES
from workbench.statistical_test_causal_direction import MAX_COLUMNS, check_columns
from workbench.statistical_tests import StatisticalTestContractError


def test_both_protocols_take_totals_and_intervals_from_operations():
    compact = open(request_projection.__file__).read()
    assert "options.frequency_weight" in compact and "never from n * mean or a remembered critical value" in compact
    assert "interval and test from test.evidence, not from calculate" in ANALYSIS_INTEGRITY_RULES


def test_the_compact_rule_bounds_the_causal_graph_to_continuous_columns():
    compact = open(request_projection.__file__).read()
    assert "the continuous measured variables that may be their common causes (at most 20" in compact


def test_too_many_binary_columns_are_refused_as_binary_first():
    frame = pd.DataFrame({f"c{i}": [0, 1] * 5 for i in range(MAX_COLUMNS + 40)})
    with pytest.raises(StatisticalTestContractError) as refused:
        check_columns(frame, list(frame.columns))
    message = str(refused.value)
    assert "binary or constant: c0, c1, c2, c3, c4, c5, c6, c7 and 52 more" in message
    assert "test.chi_square" in message


def test_too_many_continuous_columns_are_still_refused_for_their_count():
    frame = pd.DataFrame({f"c{i}": [float(j * j + i * j) for j in range(10)] for i in range(MAX_COLUMNS + 1)})
    with pytest.raises(StatisticalTestContractError, match=f"takes 2 to {MAX_COLUMNS}"):
        check_columns(frame, list(frame.columns))
