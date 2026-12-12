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


def _pack_input(operation_id, bindings, options):
    operation = p7_pack_registry.get(operation_id)
    return operation, {"operation_id": operation_id, "input_mode": operation.input_mode,
                       "column_bindings": bindings, "options": options}


@pytest.mark.parametrize(("operation_id", "roles", "options"), [
    ("iv.gmm", {"outcome": "values", "exog": ["w0"], "endog": ["w1"], "instruments": ["w2"]}, {}),
    ("iv.weak_instruments", {"outcome": "values", "exog": ["w0"], "endog": ["w1"], "instruments": ["w2"]}, {}),
    ("roc.curve", {"truth": "label", "scores": "values"}, {"positive_label": "yes"}),
    ("roc.calibration", {"truth": "label", "scores": "values"},
     {"positive_label": "yes", "score_semantics": "probability", "calibration_method": "equal_width", "n_bins": 2}),
    ("resampling.bootstrap", {"values": "values"},
     {"statistic_id": "mean", "n_resamples": 199, "seed": 17, "confidence_level": 0.95, "interval_method": "percentile"}),
    ("resampling.permutation", {"left": "w0", "right": "values"},
     {"statistic_id": "difference_in_means", "n_resamples": 199, "seed": 17, "alternative": "two-sided"}),
    *((operation_id, {"values": "values", "weights": ["w0", "w1", "w2", "w3"]}, None)
      for operation_id in ("spatial.moran_i", "spatial.geary_c", "spatial.getis_ord_g")),
])
def test_finite_roles_match_the_executor_without_coercing_labels(operation_id, roles, options):
    from tests.test_p7_adoption_calls import _spatial_frame

    frame, spatial_options = _spatial_frame()
    frame = frame.assign(values=["0.1", "0.2", "0.4", "0.8"], label=["no", "no", "yes", "yes"])
    operation, request = _pack_input(operation_id, roles, spatial_options if options is None else options)
    operation.preflight_inputs(frame, request)
    invalid = frame.assign(values=float("inf"))
    operation.preflight(invalid, request)
    for validate in (operation.preflight_inputs, operation.execute):
        with pytest.raises(ValueError, match="non-finite values: values"):
            validate(invalid, request)


def test_finite_roles_report_only_the_bound_column_for_conversion_errors():
    frame, _ = _synthetic_control_case()
    operation, request = _pack_input("roc.curve", {"truth": "d1", "scores": "treated"}, {"positive_label": 1})
    with pytest.raises(ValueError, match="treated") as refusal:
        operation.preflight_inputs(frame.assign(treated="confidential"), request)
    assert "confidential" not in str(refusal.value), "Do not expose observed values in preflight receipts."


@pytest.mark.parametrize("operation_id", ["meta.combine", "meta.effect_size"])
def test_study_count_matches_the_existing_kernel_limit(operation_id):
    frame, _ = _synthetic_control_case()
    options = {"effect_measure": "direct"}
    if operation_id == "meta.combine":
        options["method"] = "fixed_effect"
    operation, request = _pack_input(operation_id, {"study_id": "d1", "effect": "d2", "variance": "d3"}, options)
    operation.preflight_inputs(frame, request)
    for validate in (operation.preflight_inputs, operation.execute):
        with pytest.raises(ValueError, match="META_TOO_FEW_STUDIES"):
            validate(frame.head(1), request)


@pytest.mark.parametrize(("operation_id", "options", "preserve_order"), [
    ("diagnostics.vif", {}, False),
    ("diagnostics.breusch_pagan", {}, False),
    ("diagnostics.white", {}, False),
    ("diagnostics.reset", {"reset_powers": [2, 3]}, False),
    ("diagnostics.breusch_godfrey", {"lag": 1, "time_order": "declared_order"}, True),
    ("diagnostics.influence", {}, True),
])
def test_diagnostic_rows_match_execution_without_fitting(operation_id, options, preserve_order, monkeypatch):
    from workbench.agent.p7_pack_adapters import diagnostics

    monkeypatch.setattr(diagnostics, "_diagnostic_design", lambda *args: pytest.fail(
        "Preflight must stop before building or fitting the diagnostic design."
    ))
    frame, _ = _synthetic_control_case()
    bindings = {"design": ["d1", "d2"]}
    if operation_id != "diagnostics.vif":
        bindings["response"] = "treated"
    operation, request = _pack_input(operation_id, bindings, options)
    operation.preflight_inputs(frame, request)
    frame.loc[frame.index[0], "d1"] = float("nan")
    operation.preflight(frame, request)
    if preserve_order:
        reason = "depends on row positions"
    else:
        operation.preflight_inputs(frame, request)
        frame.loc[frame.index[1:4], "d2"] = float("nan")
        reason = "2 of 6 rows are complete"
    for validate in (operation.preflight_inputs, operation.execute):
        with pytest.raises(ValueError, match=reason):
            validate(frame, request)


def test_bounded_input_checks_reuse_existing_checks_and_exclude_passthrough():
    frame, options = _synthetic_control_case()
    real, request = _pack_input("synthetic_control.fit", {"outcomes": list(frame)}, options)
    assert real.has_input_preflight, "Retain existing source checks on the bounded path."
    with pytest.raises(ValueError, match="SYNTHETIC_CONTROL_PERIOD_COUNT_MISMATCH"):
        real.preflight_inputs(frame.head(5), request)
    deferred, request = _pack_input("missingness.profile", {}, {})
    assert not deferred.has_input_preflight, "Do not promote parameter-only handlers to source validators."
    with pytest.raises(ValueError, match="No input check is declared"):
        deferred.preflight_inputs(frame, request)


@pytest.mark.parametrize("operation_id", [
    "nonparametric.mann_whitney", "nonparametric.wilcoxon_signed_rank",
    "nonparametric.spearman", "nonparametric.kendall", "nonparametric.robust_summary",
])
def test_nonparametric_samples_share_the_executor_numeric_check(operation_id):
    frame, _ = _synthetic_control_case()
    bindings = {"values": "d1"} if operation_id == "nonparametric.robust_summary" else {"x": "d1", "y": "d2"}
    operation, request = _pack_input(operation_id, bindings, {})
    operation.preflight_inputs(frame.astype(str), request)
    for column in bindings.values():
        invalid = frame.assign(**{column: float("nan")})
        operation.preflight(invalid, request)
        for validate in (operation.preflight_inputs, operation.execute):
            with pytest.raises(ValueError, match=f"non-finite values: {column}"):
                validate(invalid, request)


@pytest.mark.parametrize("operation_id", [
    "nonparametric.kruskal_wallis", "multiple_comparisons.games_howell", "multiple_comparisons.scheffe",
])
def test_group_values_include_missing_keys_and_leave_labels_untouched(operation_id, monkeypatch):
    import pandas as pd

    frame = pd.DataFrame({
        "key": pd.Categorical(["A", "A", "B", "B", None, None], categories=["A", "B", "unused"]),
        "value": ["1", "2", "3", "4", "5", "6"],
    })
    operation, request = _pack_input(operation_id, {"group": "key", "value": "value"}, {})
    with monkeypatch.context() as patch:
        patch.setattr(pd.DataFrame, "groupby", lambda *args, **kwargs: pytest.fail(
            "Validate only the value column, without constructing groups in preflight."
        ))
        operation.preflight_inputs(frame, request)
    frame.loc[5, "value"] = "inf"
    for validate in (operation.preflight_inputs, operation.execute):
        with pytest.raises(ValueError, match="non-finite values"):
            validate(frame, request)


def test_nonparametric_matrix_stays_deferred_without_a_bounded_input_check():
    operation = p7_pack_registry.get("nonparametric.friedman")
    assert not operation.has_input_preflight, "Do not apply scalar checks to matrix inputs in the same family."
