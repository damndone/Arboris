"""Numerical and safety contracts for declaration-owned gap adapters."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from workbench.agent.workflow_capability_registry import workflow_capability_registry


def _validate_frame(operation, bindings, options):
    return operation.validate({"operation_id": operation.operation_id, "input_mode": "frame",
                               "column_bindings": bindings, "options": options})


@pytest.mark.parametrize("source", ["resample.smote", "model.auto"])
def test_declared_adapter_owns_field_validation_even_without_a_family_prefix(monkeypatch, source):
    from workbench.agent.workflow_contract_parts.registry import WORKFLOW_STEP_SPEC_CONTRACTS as steps

    name = "registered.example"
    monkeypatch.setitem(steps, name, steps[source])
    contract = steps.resolve(name)
    request = dict(operation_id=name, input_mode="frame", column_bindings={"outcome": "y", "features": ["x"]},
                   options={})
    assert contract.adapter.validate(request) == request, "Resolve request fields from the registered adapter"
    for key in ("column_bindings", "options"):
        invalid = {**request, key: {**request[key], "second": True, "first": 2}}
        with pytest.raises(ValueError, match=rf"{key} contains unsupported field\(s\): first, second"):
            contract.adapter.validate(invalid)


def test_a_statistical_family_adapter_is_explicit_and_bounded() -> None:
    operation = workflow_capability_registry().require("test.correlations")
    frame = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0], "y": [2.0, 4.0, 5.0, 8.0]})

    result = operation.execute(frame, _validate_frame(operation, {"columns": ["x", "y"]}, {}))
    operation.validate_result(result)

    assert result["operation_id"] == "test.correlations"
    assert result["family"] == "correlations"
    assert result["source_columns"] == ["x", "y"]
    assert result["result"]["test_type"] == "correlations"
    assert result["assumptions"]


def test_bound_welch_runs_just_the_selected_comparison(monkeypatch):
    from workbench import statistical_tests
    operation = workflow_capability_registry().require("test.t_tests")
    frame = pd.DataFrame({"arm": [0, 0, 1, 1, 1, 2], "y": [1., 2., 3., 5., 6., None]})
    request = dict(operation_id=operation.operation_id, input_mode="frame",
                   column_bindings={"columns": ["arm", "y"]}, options={"group_column": "arm"})
    monkeypatch.setattr(statistical_tests, "run_statistical_tests",
                        lambda *a, **kw: pytest.fail("Use only the explicitly named family"))
    value = operation.execute(frame, operation.validate(request))
    operation.validate_result(value)
    row, = value["result"]["results"]
    assert value["correction_scope"] == "named:t_tests"
    assert row["group_sizes"] == [2, 3] and row["effect"]["difference"] > 0 > row["statistic"]
    assert row["p_value_corrected"] == row["p_value"]
    with pytest.raises(ValueError, match="complete observations in each group"):
        operation.execute(frame.iloc[1:], operation.validate(request))
    with pytest.raises(ValueError, match="declared columns"):
        operation.validate(dict(request, options={"group_column": "unknown"}))


def test_statistical_adapter_rejects_unbound_reference_mean() -> None:
    """An explicit one-sample target must not be silently dropped."""
    operation = workflow_capability_registry().require("test.evidence")
    with pytest.raises(ValueError, match="reference_means.*columns"):
        _validate_frame(operation, {"columns": ["x", "y"]}, {"reference_means": {"missing": 0.0}})


def test_statistical_adapter_rejects_malformed_paired_columns() -> None:
    """A malformed pair must fail closed instead of being ignored by the executor."""
    operation = workflow_capability_registry().require("test.evidence")
    with pytest.raises(ValueError, match="paired_columns"):
        _validate_frame(operation, {"columns": ["x", "y"]}, {"paired_columns": [["x"]]})


def test_one_pair_written_flat_is_read_as_that_pair() -> None:
    operation = workflow_capability_registry().require("test.evidence")
    request = _validate_frame(operation, {"columns": ["x", "y"]}, {"paired_columns": ["x", "y"]})
    assert request["options"]["paired_columns"] == [["x", "y"]]


def test_prediction_adapter_uses_oos_protocol_and_declares_noncausal_output() -> None:
    operation = workflow_capability_registry().require("prediction.prediction_ridge")
    request = _validate_frame(operation, {"outcome": "y", "features": ["x1", "x2"]}, {"random_seed": 7, "cv_folds": 3})
    frame = pd.DataFrame(
        {
            "y": np.linspace(1.0, 12.0, 12),
            "x1": np.linspace(0.0, 11.0, 12),
            "x2": np.tile([0.0, 1.0], 6),
        }
    )

    result = operation.execute(frame, request)
    operation.validate_result(result)

    assert result["protocol"] == "predictive_research_v1"
    assert result["prediction_is_causal"] is False
    assert result["evaluation"]["oos_n"] > 0


def test_prediction_adapter_rejects_a_continuous_target_for_resampling() -> None:
    operation = workflow_capability_registry().require("resample.smote")
    with pytest.raises(ValueError, match="discrete target"):
        operation.execute(
            pd.DataFrame({"y": [0.1, 0.2, 0.3, 0.4], "x": [1, 2, 3, 4]}),
            _validate_frame(operation, {"outcome": "y", "features": ["x"]}, {"random_seed": 7}),
        )


def test_prediction_adapter_rejects_a_group_binding_for_iid_protocol() -> None:
    """A grouped-only binding must not be accepted and then ignored by IID."""
    operation = workflow_capability_registry().require("prediction.prediction_ridge")
    with pytest.raises(ValueError, match="group_column.*grouped"):
        _validate_frame(operation, {"outcome": "y", "features": ["x"]},
                        {"data_structure": "iid", "group_column": "unit"})


def test_prediction_adapter_rejects_an_absent_group_column() -> None:
    """A grouped request must report a typed source error, not leak a KeyError."""
    operation = workflow_capability_registry().require("prediction.prediction_ridge")
    request = _validate_frame(operation,
                  {"outcome": "y", "features": ["x"]},
                  {"data_structure": "grouped", "group_column": "missing_group"})
    with pytest.raises(ValueError, match="source column.*absent"):
        operation.execute(
            pd.DataFrame({"y": np.linspace(1.0, 12.0, 12), "x": np.arange(12.0)}),
            request,
        )


def test_prediction_adapter_rejects_a_missing_group_identity() -> None:
    """Grouped prediction must not turn a missing group into the string ``nan``."""

    operation = workflow_capability_registry().require("prediction.prediction_ridge")
    request = _validate_frame(operation,
                  {"outcome": "y", "features": ["x"]},
                  {"data_structure": "grouped", "group_column": "unit", "cv_folds": 2})
    frame = pd.DataFrame(
        {
            "y": np.linspace(1.0, 24.0, 24),
            "x": np.arange(24.0),
            "unit": [f"unit-{index % 6}" for index in range(24)],
        }
    )
    frame.loc[3, "unit"] = None

    with pytest.raises(ValueError, match="group column.*missing"):
        operation.execute(frame, request)


def test_auto_model_rejects_implicit_complete_case_row_removal() -> None:
    """Auto model selection must not silently discard rows with missing inputs."""

    operation = workflow_capability_registry().require("model.auto")
    request = _validate_frame(operation, {"outcome": "y", "features": ["x"]}, {})
    frame = pd.DataFrame(
        {
            "y": [1.0, 2.0, None, 4.0, 5.0, 6.0],
            "x": [0.0, 1.0, 2.0, 3.0, 4.0, 5.0],
        }
    )

    with pytest.raises(ValueError, match="missing"):
        operation.execute(frame, request)


def test_time_series_adapter_rejects_options_that_override_bound_columns() -> None:
    """Time-series source bindings are server-owned, not option overrides."""
    operation = workflow_capability_registry().require("model.time_series.ets")
    with pytest.raises(ValueError, match="server-owned binding"):
        _validate_frame(operation, {"time": "when", "value": "value"},
                        {"time_index_semantics": "observation_order", "value_column": "attacker_value"})


def test_time_series_adapter_rejects_undeclared_options() -> None:
    """An option absent from the selected pack contract must not be ignored."""
    operation = workflow_capability_registry().require("model.time_series.ets")
    with pytest.raises(ValueError, match="unsupported option"):
        _validate_frame(operation, {"time": "when", "value": "value"},
                        {"time_index_semantics": "observation_order", "typo_policy": "ignore"})


def test_imputation_adapter_rejects_unimplemented_multiple_imputation_count() -> None:
    """An option the adapter cannot execute must fail rather than be ignored."""
    operation = workflow_capability_registry().require("imputation.mice")
    with pytest.raises(ValueError, match="m"):
        _validate_frame(operation, {"columns": ["x", "y"]}, {"m": 5})


@pytest.mark.parametrize("method", ["oversample", "smote", "undersample"])
def test_real_resampling_preserves_positional_target_alignment(method: str) -> None:
    pytest.importorskip("imblearn")
    from workbench.agent.workflow_capability_adapters import _execute_resample
    from workbench.prediction import build_sampler

    frame = pd.DataFrame({"y": [0] * 24 + [1] * 8, "x": np.arange(32, dtype=float), "z": np.arange(32) % 5}, index=np.arange(32) * 3 + 100)
    result = _execute_resample(frame, {
        "operation_id": f"resample.{method}",
        "column_bindings": {"outcome": "y", "features": ["x", "z"]},
        "options": {"random_seed": 7},
    })
    expected_x, expected_y = build_sampler(method, model_type="prediction_ridge", random_seed=7).fit_resample(frame[["x", "z"]], frame["y"])
    output = result.output_frame
    assert output is not None
    assert not output.isna().any().any()
    np.testing.assert_array_equal(output[["x", "z"]].to_numpy(), expected_x.to_numpy())
    np.testing.assert_array_equal(output["y"].to_numpy(), expected_y.to_numpy())
    expected_count = 8 if method == "undersample" else 24
    assert output["y"].value_counts().to_dict() == {0: expected_count, 1: expected_count}


def test_group_tests_send_paired_columns_to_the_paired_test() -> None:
    operation = workflow_capability_registry().require("test.t_tests")
    with pytest.raises(ValueError, match="Use operation_id test.evidence"):
        _validate_frame(operation, {"columns": ["x", "y"]}, {"paired_columns": [["x", "y"]]})


def test_explicit_execution_follows_the_registered_role_not_the_family_name(monkeypatch):
    from workbench import statistical_tests as tests

    frame = pd.DataFrame({"arm": [0, 0, 1, 1, 1], "y": [1., 2., 3., 5., 6.]})
    options = {"group_column": "arm"}
    reference = tests.run_named_statistical_test(frame, family="t_tests", analysis_columns=list(frame), **options)
    monkeypatch.setitem(tests.TEST_FAMILIES, "registered", tests.TEST_FAMILIES["t_tests"])
    actual = tests.run_named_statistical_test(frame, family="registered", analysis_columns=list(frame), **options)
    assert actual["results"] == reference["results"]
    assert actual["correction_scope"] == "named:registered"
    with pytest.raises(ValueError, match="test.evidence"):
        tests.run_named_statistical_test(frame, family="registered", analysis_columns=list(frame),
                                         reference_means={"y": 1}, **options)


def test_named_adapter_reuses_exact_input_and_projects_extra_columns(monkeypatch):
    from workbench import statistical_tests

    operation = workflow_capability_registry().require("test.t_tests")
    frame = pd.DataFrame({"arm": [0, 0, 1, 1], "y": [1., 2., 3., 5.]})
    before = frame.copy()
    request = _validate_frame(operation, {"columns": list(frame)}, {"group_column": "arm"})
    original = statistical_tests.run_named_statistical_test
    inputs = []

    def observe(data, **kwargs):
        inputs.append(data)
        return original(data, **kwargs)

    monkeypatch.setattr(statistical_tests, "run_named_statistical_test", observe)
    for source in (frame, frame.assign(unselected=range(4)), frame[["y", "arm"]]):
        operation.validate_result(operation.execute(source, request))
        pd.testing.assert_frame_equal(inputs[-1], before)
    assert inputs[0] is frame
    pd.testing.assert_frame_equal(frame, before)
