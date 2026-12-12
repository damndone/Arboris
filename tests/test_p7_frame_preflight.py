"""A compiled pack request counts as data-checked only when its declared validator ran."""

import pytest

from tests.test_p7_adoption_calls import _synthetic_control_case
from workbench.agent.p7_pack_registry import p7_pack_registry
from workbench.agent.plan_preflight import check_workflow_inputs
from workbench.agent.workflow import compile_workflow


def _preflight(frame, operation_id, bindings, options):
    draft = compile_workflow(
        workflow_id="pack-preflight",
        target={"run_id": "run", "node_ref": "stage:source", "artifact_id": "source"},
        preconditions={"context_fingerprint": "sha256:pack-preflight"},
        steps=[{"step_id": "analysis", "operation_id": operation_id, "spec": {
            "input_mode": p7_pack_registry.get(operation_id).input_mode,
            "column_bindings": bindings, "options": options,
        }}],
        available_columns=list(frame) if frame is not None else None,
    )
    checks = []
    check_workflow_inputs(draft.steps, frame, checks)
    [check] = checks
    assert check["level"] == "L1" and check["workflow_step_id"] == "analysis"
    return check


@pytest.mark.parametrize(("operation_id", "options"), [
    ("missingness.profile", {}),
    ("power_analysis.solve", {"design": "independent_t", "solve_for": "power"}),
])
def test_parameter_validation_alone_defers_the_pack_data_check(operation_id, options):
    frame, _ = _synthetic_control_case()
    check = _preflight(frame, operation_id, {}, options)
    assert (check["status"], check["code"]) == ("deferred", "OWNER_CHECK_UNAVAILABLE"), (
        "Do not count a wrapped passthrough as a completed data check."
    )
    assert p7_pack_registry.get(operation_id).has_frame_preflight is False


@pytest.mark.parametrize(("rows", "status", "code"), [
    (6, "passed", "OWNER_CHECK_PASSED"),
    (5, "blocked", "OWNER_CHECK_FAILED"),
    (None, "deferred", "SOURCE_CHECK_DEFERRED"),
])
def test_typed_pack_checks_the_resolved_frame_when_available(rows, status, code):
    frame, options = _synthetic_control_case()
    operation_id = "synthetic_control.fit"
    source = frame.head(rows) if rows is not None else None
    check = _preflight(source, operation_id, {"outcomes": list(frame)}, options)
    assert (check["status"], check["code"]) == (status, code), (
        "Use the resolved source for a declared frame check even with typed inputs.", check
    )
    if status == "blocked":
        assert "SYNTHETIC_CONTROL_PERIOD_COUNT_MISMATCH" in check["message"]
        assert check["columns"] == sorted(frame)
        assert "options.periods" in check["parameter_fields"]
    assert p7_pack_registry.get(operation_id).has_frame_preflight is True


@pytest.fixture
def long_panel():
    frame, options = _synthetic_control_case()
    panel = frame.assign(period=options.pop("periods")).melt(
        id_vars="period", var_name="unit", value_name="value"
    )
    return panel, {**options, "unit_column": "unit", "time_column": "period"}


@pytest.mark.parametrize("available", [False, True])
def test_long_panel_pins_all_three_columns_without_pivoting(long_panel, available, monkeypatch):
    frame, options = long_panel
    monkeypatch.setattr(type(frame), "pivot", lambda *args, **kwargs: pytest.fail(
        "Preflight must inspect the panel keys without materializing a second wide table."
    ))
    check = _preflight(frame if available else None, "synthetic_control.fit", {"outcomes": ["value"]}, options)
    assert check["columns"] == ["period", "unit", "value"], "Include column-valued options in source bindings."
    assert check["status"] == ("passed" if available else "deferred")


@pytest.mark.parametrize("key", ["unit_column", "time_column"])
def test_long_panel_requires_both_declared_source_keys(long_panel, key):
    from workbench.contracts.common.errors import OperationValidationError

    frame, options = long_panel
    del options[key]
    with pytest.raises(OperationValidationError, match="SYNTHETIC_CONTROL_LONG_SHAPE"):
        _preflight(frame, "synthetic_control.fit", {"outcomes": ["value"]}, options)
    options[key] = "missing_key"
    with pytest.raises(OperationValidationError, match="missing column.*missing_key"):
        _preflight(frame, "synthetic_control.fit", {"outcomes": ["value"]}, options)


def test_long_panel_validator_refuses_unusable_key_pairs_and_period_labels(long_panel):
    frame, options = long_panel
    duplicate = frame.copy()
    duplicate.loc[1, "period"] = duplicate.loc[0, "period"]
    for bad_frame, changes, reason in (
        (duplicate, {}, "do not identify one row each"),
        (frame.iloc[1:], {}, "not balanced"),
        (frame, {"post_periods": [30]}, "SYNTHETIC_CONTROL_INVALID_PERIODS"),
        (frame, {"treated_unit": "absent"}, "treated_unit absent"),
    ):
        check = _preflight(bad_frame, "synthetic_control.fit", {"outcomes": ["value"]}, {**options, **changes})
        assert check["status"] == "blocked" and reason in check["message"], (
            "Check the resolved long-panel keys and periods before reporting a data check as passed.", check
        )


def test_long_panel_preserves_gap_checks_for_categorical_time(long_panel):
    frame, options = long_panel
    frame["period"] = frame["period"].astype("category")
    check = _preflight(frame, "synthetic_control.fit", {"outcomes": ["value"]},
                       {**options, "pre_periods": [0, 2], "post_periods": [3, 5]})
    assert check["status"] == "blocked" and "SYNTHETIC_CONTROL_PERIOD_GAPS" in check["message"], (
        "Check observed period labels even when their categorical codes are unordered."
    )


def test_long_panel_names_the_unit_with_an_incomplete_outcome(long_panel):
    frame, options = long_panel
    frame.loc[0, "value"] = None
    check = _preflight(frame, "synthetic_control.fit", {"outcomes": ["value"]}, options)
    assert check["status"] == "blocked" and "treated" in check["message"], (
        "Keep affected unit labels in the long-panel refusal without building the full matrix."
    )
