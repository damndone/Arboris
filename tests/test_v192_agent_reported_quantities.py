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
    assert "(tabulate is the only operation that takes it)" in compact and "never from n * mean or a remembered critical value" in compact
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


def _proposals(monkeypatch, tmp_path, frame):
    import workbench.statistical_exploration as exploration
    from workbench.agent.orchestration_proposals import OrchestrationProposals

    proposals = OrchestrationProposals.__new__(OrchestrationProposals)
    proposals.context_provider = type("Provider", (), {"project_root": tmp_path})()
    proposals.repository = type("Repository", (), {"root": tmp_path / "workbench"})()
    monkeypatch.setattr(exploration, "resolve_statistical_source",
                        lambda *a, **k: ({"source_sha256": "sha"}, frame))
    return proposals


def _causal(columns):
    return {"target": {"run_id": "run", "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"},
            "changes": {"steps": [{"step_id": "causal", "operation_id": "test.causal_direction", "spec": {
                "input_mode": "frame", "column_bindings": {"columns": columns}, "options": {}}}]}}


def test_a_missing_column_refusal_carries_the_refusal_of_the_columns_that_exist(monkeypatch, tmp_path):
    from workbench.contracts.common.errors import OperationValidationError

    frame = pd.DataFrame({"pain": [0, 1] * 20, "radiculopathy": [1, 0] * 20, "age": [float(i) for i in range(40)]})
    proposals = _proposals(monkeypatch, tmp_path, frame)
    with pytest.raises(OperationValidationError) as refused:
        proposals._preflight_workflow_columns(_causal(["pain", "radiculopathy", "invented_name"]))
    message = str(refused.value)
    assert "missing column(s): invented_name" in message
    assert "Also, with the columns that exist, step causal is refused too" in message
    assert "binary or constant: pain, radiculopathy" in message


def test_a_missing_column_refusal_stays_alone_when_the_existing_columns_pass(monkeypatch, tmp_path):
    import numpy as np
    from workbench.contracts.common.errors import OperationValidationError

    rng = np.random.default_rng(0)
    frame = pd.DataFrame({"x": rng.uniform(size=60), "y": rng.uniform(size=60)})
    proposals = _proposals(monkeypatch, tmp_path, frame)
    with pytest.raises(OperationValidationError) as refused:
        proposals._preflight_workflow_columns(_causal(["x", "y", "invented_name"]))
    assert "Also" not in str(refused.value)


def test_a_constant_column_is_refused_as_constant_not_as_binary():
    """Exploratory c0bbbd57, qrdata 116: a column that is 0 in every row was refused as "binary or constant", and the
    reply took a direction from the mechanism; the run that read the summary saw no variation and answered from it."""
    frame = pd.DataFrame({"pain": [0, 1] * 20, "radiculopathy": [0] * 40})
    with pytest.raises(StatisticalTestContractError) as refused:
        check_columns(frame, ["pain", "radiculopathy"])
    message = str(refused.value)
    assert "constant (one value in every row): radiculopathy" in message
    assert "cannot show it causing or being caused by any variable" in message and "binary" not in message
