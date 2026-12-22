"""Column gathering, metadata and records preserve order, types and ownership."""

import math

import numpy as np
import pandas as pd
import pytest

from workbench import native_io, native_ridge
from workbench.data_v2 import bitmaps, gather_numeric_column, is_complete_key
from workbench.metadata import infer_schema


def test_n70_ordered_training_keeps_exact_values_and_checkpoints(monkeypatch):
    frame = pd.DataFrame({
        "a": [-0., 1., np.nextafter(0., 1.), np.finfo(float).max],
        "b": np.array([0, 1, 2**53, 2**53 - 1], dtype=np.uint64),
        "y": [-(2**53), -1, 3, 2**53], "time": [2, 1, 1, 0],
    }).iloc[::-1]
    order, *_ = native_ridge._time_order(frame, "time")
    expected = frame[["b", "a", "y"]].to_numpy(dtype=float)
    calls = []
    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(native_ridge.np, "isfinite", lambda *_: pytest.fail("Validate while gathering the ordered rows"))
        for indices in (None, order):
            design, target = native_ridge._sample_values(frame, ["b", "a"], "y", indices, lambda: calls.append(1))
            reference = expected if indices is None else expected[indices]
            assert design.flags.c_contiguous and target.flags.c_contiguous
            assert np.column_stack((design, target)).tobytes() == reference.tobytes()
    assert len(calls) == 6
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    parts = native_ridge._sample_values(frame, ["b", "a"], "y", order, None)
    assert np.column_stack(parts).tobytes() == expected[order].tobytes()


def test_n70_validate_strict_bounds_and_keep_column_failure_order():
    for value in (2**53 + 2, -(2**63), np.uint64(2**64 - 1), np.inf, np.nan):
        frame = pd.DataFrame({"y": [1, 2], "x": np.array([value, value])})
        message = "finite numeric" if isinstance(value, float) else "exact binary64 range"
        with pytest.raises(ValueError, match="RIDGE_INVALID_DATA: column 'x'.*" + message):
            native_ridge._sample_values(frame, ["x"], "y", None, None)
    if bitmaps.library() is not None:
        for row in (-1, 2):
            with pytest.raises(RuntimeError, match="invalid numeric gather"):
                gather_numeric_column(np.arange(2), np.empty(1), np.array([row]))


def test_n71_pack_selected_design_with_existing_binary64_conversions(monkeypatch):
    from workbench import data_v2

    frame = pd.DataFrame({
        "y": [np.nan, -0., -np.inf, 5., 8.],
        "x": np.array([2, 2**64 - 1, 2**53 + 3, 4, 7], dtype=np.uint64),
        "z": [1, -(2**63), -(2**53 + 1), 6, 9],
        "w": [1., 4., 1., 0., 2.],
    }).iloc[::-1]
    expected = np.insert(frame.to_numpy(dtype=float)[[0, 2, 3]], 1, 1., axis=1).T
    native = data_v2.gather_numeric_column
    gathered = []

    def track(*args, **kwargs):
        gathered.append(native(*args, **kwargs))
        return gathered[-1]

    monkeypatch.setattr(data_v2, "gather_numeric_column", track)
    selected, matrix = data_v2.complete_numeric_design(frame, weighted=True)
    assert np.array_equal(selected, [0, 2, 3]) and matrix.tobytes() == expected.tobytes()
    if bitmaps.library() is not None:
        assert gathered == [True] * 4, "Write selected rows directly to each solver column"
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    monkeypatch.setattr(pd.DataFrame, "to_numpy",
                        lambda *_a, **_k: pytest.fail("Project selected design columns without a second dense matrix"))
    assert data_v2.complete_numeric_design(frame, weighted=True)[1].tobytes() == expected.tobytes()


def test_n71_keep_empty_selection_and_narrow_column_fallback():
    from workbench.data_v2 import complete_numeric_design

    frame = pd.DataFrame({"y": [1., np.nan], "x": np.array([-5, 3], dtype=np.int16)})
    selected, matrix = complete_numeric_design(frame)
    assert np.array_equal(selected, [0]) and matrix.ravel().tolist() == [1., 1., -5.]
    selected, matrix = complete_numeric_design(frame.iloc[1:])
    assert not len(selected) and matrix.shape == (3, 0)


def test_n76_split_inputs_own_contiguous_predictors_and_outcomes_without_aliasing():
    source = np.arange(30., dtype=np.float64).reshape(10, 3)
    frame = pd.DataFrame(source, columns=["x", "y", "z"], copy=False)
    design, target = native_ridge._sample_values(frame, ["z", "x"], "y", None, None)
    for section in (slice(0, 7), slice(7, None)):
        assert design[section].flags.c_contiguous and target[section].flags.c_contiguous
        assert design[section].tobytes() == source[section][:, [2, 0]].tobytes()
        assert target[section].tobytes() == source[section, 1].tobytes()
    assert design.flags.owndata and target.flags.owndata
    assert not np.shares_memory(design, source) and not np.shares_memory(target, source)


def test_n77_final_scaling_reuses_buffers_and_candidate_scaling_preserves_both():
    sample = np.array([
        [-0., -1e308, 2e-300, 5.],
        [0., 1e308, 3e-300, 5.],
        [-0., 1e307, -3e-300, 5.],
        [1e308, 0., 4e-300, -1e308],
    ])
    raw = sample.copy()
    selection = native_ridge._scale(sample[:3], sample[3:], consume=False)
    assert sample.tobytes() == raw.tobytes()
    final = native_ridge._scale(sample[:3], sample[3:], consume=True)
    assert np.shares_memory(final[0], sample) and np.shares_memory(final[1], sample)
    assert final[1][0, [0, 3]].tobytes() == np.zeros(2).tobytes()
    for actual, reference in zip(final, selection, strict=True):
        assert actual.tobytes() == reference.tobytes(), "Keep the same NumPy reduction order in the private training matrix"


def test_n49_primary_candidates_keep_exact_nonmissing_keys(monkeypatch, tmp_path):
    frame = pd.DataFrame({
        "id": np.arange(40, dtype=np.int64) + 2**60,
        "missing": [np.nan] + list(range(39)),
        "zero": [-0., 0.] + list(range(1, 39)),
        "category": [4, 2] * 20,
        "sparse": [1., np.nan] * 20,
    })
    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("Stop on invalid or ordered keys"))
        schema = infer_schema("dataset", {"source": frame}, tmp_path)
    assert schema.primary_key_candidates == ("id",)
    assert not is_complete_key(frame.id.iloc[:0])
    assert is_complete_key(pd.Series([np.inf, -np.inf, 0.]))
    assert is_complete_key(pd.Series(["a", "b"]))
    assert is_complete_key(pd.Series(np.roll(np.arange(40), 5)))
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert infer_schema("dataset", {"source": frame}, tmp_path).to_dict() == schema.to_dict()


def test_n49_invalid_native_counts_are_not_ignored(monkeypatch):
    broken = type("Broken", (), {"arboris_data_column_counts": lambda *_: -1})()
    monkeypatch.setattr(bitmaps, "library", lambda: broken)
    with pytest.raises(RuntimeError, match="column count"):
        is_complete_key(pd.Series([1, 2]))


def test_n50_exact_counts_across_bounded_ordered_and_unordered_columns():
    from workbench.data_v2 import observed_distinct_counts

    for series in (
        pd.Series([], dtype=float), pd.Series([np.nan, np.nan]), pd.Series([-0., 0., np.nan, np.inf, -np.inf]),
        pd.Series(["类", "类", None, "组"]), pd.Series([1, None, 2], dtype="Int64"),
        pd.Series(np.roll(np.arange(68, dtype=np.uint64), 4)),
        pd.Series([np.nan, *np.repeat(np.arange(42), 2), np.nan]),
        pd.Series(np.arange(64))[::2],
    ):
        assert observed_distinct_counts(series) == (series.notna().sum(), series.nunique())


def test_n50_view_and_report_share_counts_but_keep_declared_missing_policy(monkeypatch, tmp_path):
    from workbench.orchestrator._report_build import _build_descriptive_stats
    from workbench.services import dataset_view

    frame = pd.DataFrame({"id": np.arange(40), "score": [1., np.nan, 2., -99.] * 10})
    monkeypatch.setattr(dataset_view, "load_dataset", lambda *_: ({"source_artifact_id": "raw"}, frame))
    monkeypatch.setattr(dataset_view, "run_labels", lambda *_: {"user_missing_values": {"score": [-99]}})

    def results():
        return dataset_view.dataset_variables(tmp_path, "run", "node"), _build_descriptive_stats(frame)

    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("Reuse observed and distinct counts"))
        view, report = results()
    score = view["variables"][1]
    assert (score["missing"], score["declared_missing_matches"], score["unique"], score["mean"]) == (10, 10, 3, 1.5)
    assert (report[1]["count"], report[1]["missing"], report[1]["unique_count"]) == (30, 10, 3)
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert results() == (view, report)


def test_n51_bounded_detection_respects_suggestive_names_missing_rows_and_limits(monkeypatch, tmp_path):
    from workbench.orchestrator import _column_checks as checks

    frame = pd.DataFrame({
        "group": [0, 1, 2] * 14, "group2": [0., 1.] * 21, "category": [1., 2., 3.] + [np.nan] * 39,
        "region": list(range(20)) * 2 + [0, 0], "codes": list(range(21)) * 2, "x": [0, 1, 2] * 14,
    })

    def classify():
        selected = checks._detect_categorical_x_vars(frame, list(frame))
        issues = []
        checks._check_categorical_candidates(frame, issues, tmp_path, selected)
        return selected, [issue["evidence"]["column"] for issue in issues]

    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("Only count past the category limit"))
            patch.setattr(pd.Series, "dropna", lambda *_a, **_k: pytest.fail("Do not copy present rows"))
        selected, issues = classify()
    assert selected == {"group", "region"}
    assert issues == ["group", "region", "group2", "category"]
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert classify() == (selected, issues)
    assert checks._detect_categorical_x_vars(pd.DataFrame({"x": ["a", "b", None, "a"]}), ["x"]) == {"x"}
    assert checks._detect_categorical_x_vars(pd.DataFrame({"x": [[1], None]}), ["x"]) == set()


def test_n51_dropped_column_causes_preserve_mixed_missing_levels(tmp_path):
    from workbench.orchestrator._column_checks import _check_dropped_variables

    frame = pd.DataFrame({"blank": [np.nan] * 3, "same": [-0., 0., np.nan], "pair": [1., np.nan, 2.]})
    dropped = _check_dropped_variables(
        [*frame, "absent"], [("fit", {"coefficients": {}})], frame, [], tmp_path,
    )
    assert [item["reason"] for item in dropped] == [
        "all_missing_after_cleaning", "zero_variance", "perfect_collinearity", "all_missing_after_cleaning",
    ]


def test_n96_column_records_preserve_output_types_nulls_shape_and_order(monkeypatch):
    values = np.resize([np.inf, -0., np.nan, -1.25], 4097)[::-1]
    ids = np.arange(4097, dtype=np.int64) + 2**61
    columns = {"name": "B", "x": values, "id": ids, "label": ["x", "y"] * 2048 + [None]}
    for fallback in (False, True):
        if fallback:
            monkeypatch.setattr(native_io, "module", lambda: None)
        rows = native_io.column_records(columns, null_nonfinite=True)
        assert len(rows) == 4097 and list(rows[0]) == list(columns)
        assert rows[-1] == {"name": "B", "x": None, "id": 2**61 + 4096, "label": None}
        assert type(rows[1]["id"]) is int and type(rows[1]["x"]) is float
        assert math.copysign(1., rows[3]["x"]) == -1. and rows[2]["x"] is None
        assert native_io.column_records({"x": np.empty(0), "name": "A"}) == []
        with pytest.raises(ValueError, match="vectors"):
            native_io.column_records({"x": values, "y": np.empty(1)})
        with pytest.raises(ValueError, match="vectors"):
            native_io.column_records({"x": np.ones((3, 1))})


def test_n97_chart_fields_follow_declared_estimation_rows_through_gaps(monkeypatch):
    from types import SimpleNamespace
    from workbench.engine.packs.arma_garch import runner

    frame = pd.DataFrame({
        runner.ROW_ID_COLUMN: ["x", "y", "z", "w"], runner.PARSED_TIME_COLUMN: [1., 2., 3., 4.],
        runner.PARSED_VALUE_COLUMN: [1., -2., 0., 4.], runner.TRANSFORMED_VALUE_COLUMN: [0., -3., 2., 4.],
    }, index=[1, 1, 0, 2])
    conditional = {"volatility": [None, .2, .3, .4], "variance": [None, np.inf, .09, .16],
                   "standardized_residual": [1, "bad", -3.], "mean": [1., 2., 3.], "residual": [-1., 1., 0.]}
    monkeypatch.setattr(pd.DataFrame, "iterrows", lambda *_: pytest.fail("Read declared columns directly"))
    result = runner._chart_payloads(
        transformed=frame, split=SimpleNamespace(estimation_view=frame.iloc[:3]), conditional_series=conditional,
        mean_diagnostics={}, final_diagnostics={}, rolling={}, comparison={}, final_spec={},
    )
    assert result["ts.chart.conditional_variance"]["rows"] == [{"row_id": "z", "time": "3", "conditional_variance": .09}]
    assert [r["row_id"] for r in result["ts.chart.conditional_volatility"]["rows"]] == ["x", "y", "z"]
    assert [r["row_id"] for r in result["ts.chart.standardized_residual_series"]["rows"]] == ["x", "z"]
    assert [r["row_id"] for r in result["ts.chart.in_sample_interval_comparison"]["rows"]] == ["y", "z"]


def test_n98_transform_profiles_use_numeric_arrays_and_reuse_the_default_adf(monkeypatch):
    from workbench.engine.packs.arma_garch import transforms
    from tests.models.arma_garch.test_dofile_adf_variants import _view

    calls = []
    original = transforms.adfuller

    def counted(values, **kwargs):
        calls.append((kwargs.get("regression", "c"), kwargs.get("autolag")))
        return original(values, **kwargs)

    monkeypatch.setattr(transforms, "adfuller", counted)
    monkeypatch.setattr(transforms, "apply_transform", lambda *_: pytest.fail("Attach lineage only to the selected transform"))
    profiles = transforms.build_transform_profiles(_view(n=42))
    assert calls.count(("c", "AIC")) == len(profiles), "Reuse the identical constant ADF for each profile"
    for profile in profiles.values():
        default = next(v for v in profile.adf_variants if v["regression"] == "c" and v["lags"] is None)
        assert (profile.adf_statistic, profile.adf_p_value) == (default["statistic"], default["p_value"])


def test_probability_outputs_keep_declared_labels_and_do_not_scan_per_cell():
    from workbench.engine.packs.v186_model_families.runtime import _ordinal_probability_rows, _probability_columns

    labels = ["mid", "low", "high"]
    values = np.array([[.5, .2, .3], [-0., np.inf, np.nan]])
    columns = _probability_columns(values, labels)
    assert all(np.shares_memory(column, values) for column in columns.values())
    assert [columns[label][0] for label in sorted(labels)] == [.3, .2, .5]
    rows = _ordinal_probability_rows(values, labels)
    assert list(rows[0]["probabilities"]) == labels
    assert rows[1] == {"row": 1, "probabilities": {"mid": -0., "low": None, "high": None}}
    assert math.copysign(1., rows[1]["probabilities"]["mid"]) == -1.
