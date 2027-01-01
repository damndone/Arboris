"""Observation selection, sample masks, matching, resampling and treatment paths."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from workbench import native_kernels, statistical_exploration_compute as compute
from workbench.data_operations.common import DataColumnCastValidationError, _subset_filter_mask
from workbench.data_v2 import bitmaps, complete_case_mask
from workbench.engine.dcdh_spec import normalize_treatment_path
from workbench.engine.did_spec import DIDSpecError, normalize_did_input
from workbench.engine.packs.matching.runtime import _nearest_controls, assess_balance
from workbench.engine.packs.v186_model_families import runtime
from workbench.statistical_exploration import ExplorationSpec, FilterSpec
from workbench.statistical_exploration_compute import _apply_filters


@pytest.fixture(params=["native", "reference"])
def route(request, monkeypatch):
    if request.param == "reference":
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")


def test_n7_mask_summary_counts_all_matches_but_returns_only_the_prefix(route):
    mask = np.array([0, 128, 1, 0, 255, 0, 1, 1, 1, 0], dtype=np.uint8).view(bool)
    mask.flags.writeable = False
    for flags in (mask, mask[::-1], mask[:0]):
        for limit in (0, 2, 12):
            count, positions = bitmaps.mask_summary(flags, limit)
            assert count == np.count_nonzero(flags)
            np.testing.assert_array_equal(positions, np.flatnonzero(flags)[:limit])


def test_n7_cast_previews_match_materialized_schema_without_copying_the_source(route, tmp_path, monkeypatch):
    from tests.test_data_column_cast import _source_project
    from workbench.data_operations import casts
    from workbench.data_operations.frames import _schema_fingerprint, _convert_strict

    source = pd.DataFrame({"x": ["1", "a", None, "b", "c", "d", "e", "f", "g"], "z": range(9)})
    project, run_id, artifact_id = _source_project(tmp_path, source)
    source.index = [1] * len(source)
    converted = source.copy()
    converted["x"] = _convert_strict(source.x, "numeric")[0]
    expected = _schema_fingerprint(converted)
    monkeypatch.setattr(casts, "_read_frame", lambda path, *, stream: source)
    monkeypatch.setattr(source, "copy", lambda: pytest.fail("Compute schema changes from dtypes, not a copy"))
    ref = dict(source_run_id=run_id, source_node_id="stage:source", source_artifact_id=artifact_id)
    single = casts.preview_data_column_cast(project, casts.DataColumnCastSpecV1(**ref, column="x", target_dtype="numeric"))
    batch = casts.preview_data_columns_cast(project, casts.DataColumnsCastSpecV1(**ref, casts=(("x", "numeric"),)))
    assert single.schema_fingerprint_after == batch.schema_fingerprint_after == expected
    for item in (single, batch.items[0]):
        assert item.status == "blocked" and item.failure_count == item.new_missing_count == 7
        assert item.success_count == 1 and item.failure_examples == ("a", "b", "c", "d", "e")


def test_n8_apply_each_subset_filter_once_before_numbering_projected_rows(monkeypatch):
    from unittest.mock import Mock
    from workbench.data_operations import transforms

    mask = Mock(wraps=transforms._subset_filter_mask)
    monkeypatch.setattr(transforms, "_subset_filter_mask", mask)
    frame = pd.DataFrame({"id": range(6), "x": [1, 2, 3, 4, 5, 6], "y": [1, 1, 0, 1, 1, 0]},
                         index=[1, 2, 1, 2, 1, 2])
    filters = [{"column": "x", "op": "gt", "value": 1}, {"column": "x", "op": "le", "value": 5}]
    result = transforms._execute_subset(frame, {"columns": ["id"], "equals": {"y": 1},
                                               "filters": filters, "row_indices": [2, 0]})
    assert mask.call_count == len(filters), "Reuse the validated masks during row selection"
    pd.testing.assert_frame_equal(result, pd.DataFrame({"id": [4, 1]}))
    window = transforms._execute_subset(frame, {"columns": ["id"], "row_range": [0, 1]})
    window.iloc[0, 0] = 99
    assert frame.id.iloc[0] == 0


@pytest.mark.parametrize("op", ["in", "not_in"])
def test_n9_numeric_membership_matches_pandas_and_reports_absent_values_in_order(route, op):
    from workbench.data_operations.common import _subset_filter_mask, DataColumnCastValidationError

    for series, requested in (
        (pd.Series([np.nan, -0., 1., np.inf, 1., 0.]), [0., 0, np.inf]),
        (pd.Series([2**60, 2**60 + 1, 2**60 + 2]), [2**60 + 1, 2**60 + 1]),
        (pd.Series([1, 0, pd.NA], dtype="Int64"), [1, 0]),
        (pd.Series(["a", "b", None]), ["a"]),
    ):
        series.name = "field"
        series.index = [2] * len(series)
        spec = {"column": series.name, "op": op, "value": requested}
        actual = _subset_filter_mask(series, spec, "filter")
        expected = series.isin(requested)
        if op == "not_in":
            expected = series.notna() & ~expected
        pd.testing.assert_series_equal(actual, expected.fillna(False).astype(bool))
        with pytest.raises(DataColumnCastValidationError, match="has no value 72, 51, 72"):
            _subset_filter_mask(series, {**spec, "value": [*requested, 72, 51, 72]}, "filter")


def test_n10_numeric_coercion_retains_numpy_rounding_and_missing_counts(route, monkeypatch, tmp_path):
    from unittest.mock import Mock
    from workbench.cleaning import _coerce_numeric_like_columns
    from workbench.services import dataset_view

    frame = pd.DataFrame({"amount": ["1"] * 128 + ["-99"] + ["bad"] * 31})
    actions = []
    _coerce_numeric_like_columns(frame, [], actions)
    assert actions[0]["conversion_rate"] == 0.8062, "Preserve NumPy rounding at 129/160"
    codes = Mock(wraps=dataset_view.code_mask)
    monkeypatch.setattr(dataset_view, "code_mask", codes)
    monkeypatch.setattr(dataset_view, "load_dataset", lambda *args: ({"source_artifact_id": "raw"}, frame))
    monkeypatch.setattr(dataset_view, "run_labels", lambda *args: {"user_missing_values": {"amount": [-99]}})
    item, = dataset_view.dataset_variables(tmp_path, "run", "node")["variables"]
    assert codes.call_count == 1
    assert (item["missing"], item["declared_missing_matches"], item["unique"]) == (31, 1, 2)
    assert item["mean"] == 1 and item["values"] == [{"value": 1., "count": 128}]


@pytest.mark.parametrize("native", [True, False])
def test_numeric_filters_select_exact_keys_and_keep_distinct_absence_policies(native, monkeypatch):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"x": [0., -0., np.nan, 1., np.inf], "id": np.arange(5) + 2**60}, index=[3, 3, 4, 5, 3])
    for column, target in (("x", 0.), ("id", 2**60 + 1)):
        series = frame[column]
        for op in ("eq", "ne"):
            expected = series.eq(target) if op == "eq" else series.notna() & series.ne(target)
            spec = {"column": column, "op": op, "value": target}
            pd.testing.assert_series_equal(_subset_filter_mask(series, spec, "filter"), expected)
            filters = (FilterSpec(column, op, target),)
            pd.testing.assert_frame_equal(_apply_filters(frame, filters), frame[expected])
            with pytest.raises(DataColumnCastValidationError, match="has no value 99"):
                _subset_filter_mask(series, {**spec, "value": 99}, "filter")
    assert _apply_filters(frame, (FilterSpec("x", "eq", 99),)).empty
    selected = _apply_filters(frame, (FilterSpec("x", "not_in", (1., 5.)), FilterSpec("id", "in", [2**60, 2**60 + 2])))
    pd.testing.assert_frame_equal(selected, frame.iloc[[0]])


def test_mask_only_does_not_expand_unmatched_keys_and_admission_still_reports_them():
    from workbench.data_v2 import numeric_membership

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    series = pd.Series([0., np.nan, 2., -0.])
    keys = list(range(1024))
    mask, absent = numeric_membership(series, keys, exclude=False, report_absent=False)
    assert absent is None and mask.tolist() == [True, False, True, True]
    checked, absent = numeric_membership(series, [0, 1, 2, 1], exclude=False)
    assert checked.equals(mask) and absent == [1, 1]


@pytest.mark.parametrize("requested", [None, [4, 2, 4, 55, 3]])
def test_grouped_rows_share_base_selection_and_keep_group_order_and_filters(monkeypatch, requested):
    frame = pd.DataFrame({"g": np.arange(50) % 12, "keep": np.arange(50) % 2, "x": np.arange(50)},
                         index=[3, 5] * 25)
    selected = FilterSpec("keep", "eq", 1)
    options = {"group_by": "g"}
    if requested is not None:
        options["group_values"] = requested
    spec = ExplorationSpec(operation="summarize", selected_columns=("x",), filters=(selected,), options=options)
    calls = []
    original = compute.numeric_membership

    def observe(series, *args, **kwargs):
        calls.append(series.name)
        return original(series, *args, **kwargs)

    monkeypatch.setattr(compute, "numeric_membership", observe)
    result = compute.execute_exploration(frame, spec)
    assert calls.count("keep") == 1
    assert result["filtered_row_count"] == 25
    labels = list(range(12)) if requested is None else requested
    assert [group["value"] for group in result["groups"]] == labels
    for group in result["groups"]:
        value = group["value"]
        expected = frame.loc[(frame.g == value) & (frame.keep == 1), "x"]
        assert group["filtered_row_count"] == len(expected)
        assert group["variables"]["x"]["mean"] == (expected.mean() if len(expected) else None)
        filters = [selected.to_dict()]
        if requested is not None:
            filters.append(FilterSpec("g", "eq", value).to_dict())
        assert group["filters"] == filters


def test_n87_model_families_keep_physical_rows_and_exact_sample_order(monkeypatch):
    source = pd.DataFrame({
        "y": np.arange(27, dtype=float), "x": np.arange(27, dtype=float), "event": np.arange(27) % 2,
        "label": pd.array(["a"] * 26 + [None], dtype="string"), "unused": np.nan,
    }, index=np.arange(27) // 2)
    source.iloc[4, 0] = source.iloc[5, 1] = np.nan
    ctx = SimpleNamespace(data=SimpleNamespace(frame=source))
    for fallback in (False, True):
        if fallback:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        for extra in ([], ["event", "label", "x"]):
            names = list(dict.fromkeys(["y", "x", *extra]))
            selected, target, exog, keep = runtime._frame(ctx, "y", ["x"], extra)
            expected = source[names].dropna()
            np.testing.assert_array_equal(keep, source[names].notna().all(axis=1))
            pd.testing.assert_frame_equal(selected, expected, check_exact=True)
            pd.testing.assert_series_equal(target, expected.y, check_exact=True)
            pd.testing.assert_frame_equal(exog, expected[["x"]], check_exact=True)
    assert complete_case_mask(source[["event"]]).all()
    assert not complete_case_mask(source.iloc[:0]).size
    with pytest.raises(ValueError, match="TOO_SMALL"):
        runtime._frame(ctx, "y", ["x"], ["unused"])


def test_n88_cox_curves_keep_sorted_group_labels_and_delayed_entry_order(monkeypatch):
    duration = np.tile([3., 2., 5.], 16)
    status = np.repeat([1, 0, 1], 16)
    entry = np.tile([0., 1., 1.], 16)
    for group in [
        np.tile([0., -0., *range(14)], 3), np.tile(np.arange(16, dtype=np.uint64) + 2**62, 3),
        np.tile([f"label{i}" for i in range(16)], 3).astype(object),
    ]:
        levels = np.unique(group)
        expected = []
        for label in levels:
            mask = group == label
            curve = runtime._survival_curve(duration[mask], status[mask], entry=entry[mask])
            expected.extend(dict(row, group=str(label)) for row in curve)
        assert runtime._survival_curve(duration, status, group, entry, levels) == expected
        with monkeypatch.context() as patch:
            patch.setattr(bitmaps, "library", lambda: None)
            assert runtime._survival_curve(duration, status, group, entry) == expected


def test_n89_sorted_time_preserves_source_positions_and_retains_original_numeric_dtypes():
    from workbench.engine.packs.time_series.input import prepare_time_series

    frame = pd.DataFrame({"time": [4, 2, 1, 3], "value": pd.array([10, None, 20, 30], dtype="Int16")})
    frame.index = [9, 9, 2, 6]
    options = dict(time_column="time", value_columns=["value"])
    sorted_sample = prepare_time_series(frame, time_order="sort_by_time", **options)
    assert sorted_sample.retained_positions == (0, 2, 3)
    pd.testing.assert_frame_equal(sorted_sample.frame, frame.iloc[[2, 3, 0]].reset_index(drop=True))
    declared = prepare_time_series(frame.sort_values("time"), time_order="declared_monotonic", **options)
    assert declared.retained_positions == (0, 2, 3)
    pd.testing.assert_frame_equal(declared.frame, sorted_sample.frame.astype({"value": float}))


def test_n111_delete_one_keeps_numpy_reduction_tree_and_tied_middle_ranks():
    rng = np.random.default_rng(480)
    for size in (3, 4, 9, 128, 129, 130, 260, 513):
        values = rng.normal(size=size)
        values[::3] = 0.25
        values[1::8] *= 1e22
        for name, reduce in (("mean", np.mean), ("median", np.median)):
            actual = native_kernels.jackknife_statistics(values, name)
            if actual is None:
                pytest.skip("native kernels unavailable")
            expected = np.array([reduce(np.delete(values, i)) for i in range(size)])
            assert actual.tobytes() == expected.tobytes()
    assert native_kernels.jackknife_statistics(np.array([0., -0., 2.]), "median") is None
    assert native_kernels.jackknife_statistics(np.array([-1e308, 1e308, 1e308]), "mean") is None


def test_n112_exact_differences_preserve_both_sides_and_enumeration_order():
    from itertools import combinations
    from math import comb

    values = np.array([1e18, -2., 3., -1e18, -2., 2., 4., 5., 0., 1., 3.])
    for left in (2, 3, 9):
        for name, reduce in (("difference_in_means", np.mean), ("difference_in_medians", np.median)):
            actual = native_kernels.exact_permutation_statistics(values, left, comb(len(values), left), name)
            if actual is None:
                pytest.skip("native kernels unavailable")
            expected = []
            for indices in combinations(range(len(values)), left):
                mask = np.zeros(len(values), dtype=bool)
                mask[list(indices)] = True
                expected.append(reduce(values[mask]) - reduce(values[~mask]))
            assert actual.tobytes() == np.array(expected).tobytes()
    overflow = np.array([1e308, -1e308, 1e308, -1e308])
    assert native_kernels.exact_permutation_statistics(overflow, 2, 6, "difference_in_means") is None


def test_n107_keep_all_distance_boundary_ties_until_logit_and_position_comparison(monkeypatch):
    matrix = np.array([[0., 0.], [3., 4.], [-3., 4.], [4., 3.], [-4., -3.], [0., 1.]])
    logits = np.array([0., 2., 1., -0.5, 0.5, 9.])
    available = np.arange(1, 6)
    args = matrix, np.ones(2), logits, 0, available, 3
    for reference in (False, True):
        if reference:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        np.testing.assert_array_equal(available[_nearest_controls(*args, 5.)], [5, 3, 4])
        np.testing.assert_array_equal(available[_nearest_controls(*args, np.nextafter(5., 0.))], [5])


def test_n107_repeated_controls_keep_multiplicity_and_positional_alignment():
    frame = pd.DataFrame({"id": list("abcd"), "t": [1, 0, 1, 0], "x": [1., 3., 5., 1.]},
                         index=[20, 20, 31, 11])
    pairs = [{"treated_position": treated, "control_position": 1} for treated in (0, 2)]
    result = assess_balance(frame, treatment_column="t", covariate_columns=["x"], id_column="id",
                            matched_pairs=pairs)["result"]
    assert result["covariates"]["x"]["after_smd"] == 0.
    assert result["covariates"]["x"]["after_variance_ratio"] is None
    assert result["matched_pair_count"] == 2


def test_n117_prune_only_strict_norm_misses_and_retain_original_ties_and_calipers(monkeypatch):
    rng = np.random.default_rng(319)
    matrix = rng.normal(size=(47, 7))
    matrix[4:7] = matrix[1]
    scales = np.arange(1., 8.)
    logits = rng.normal(size=len(matrix))
    positions = rng.permutation(np.arange(1, len(matrix)))
    cutoff = np.linalg.norm((matrix[0] - matrix[1]) / scales)

    def runs():
        return [tuple(_nearest_controls(layout, scales, logits, 0, positions, ratio, limit))
                for layout in (matrix, np.asfortranarray(matrix))
                for ratio in (1, 4, 46, 50)
                for limit in (None, 0., cutoff, np.nextafter(cutoff, 0.))]

    selected = runs()
    for values, scale in (([1e308, -1e308], 1.), ([0., 1.], 0.)):
        assert native_kernels.standardized_norm_bounds(
            np.array(values)[:, None], np.array([scale]), 0, np.array([1])
        ) is None
    bounds = native_kernels.standardized_norm_bounds(
        np.array([[0.], [1.e-160], [3.]]), np.ones(1), 0, np.array([1, 2])
    )
    if bounds is not None:
        np.testing.assert_array_equal(bounds, [0., 3.])
    monkeypatch.setattr(native_kernels, "_library", lambda: None)
    assert selected == runs()


def test_n118_first_row_and_subject_variation_keep_nan_and_integer_identity():
    import pandas as pd

    from workbench.data_v2 import group_variation

    labels = pd.Series(["z", "a", "b", "z", "b", "a"], dtype="string")
    first = pd.Series([-0., np.nan, np.nan, 0., 1., np.nan])
    second = pd.Series([2**60, 1, 0, 2**60 + 1, 0, 1])
    profile = group_variation(labels, first, second, sort=True)
    if profile is not None:
        levels, positions, counts, changed = profile
        assert tuple(levels) == ("a", "b", "z")
        np.testing.assert_array_equal(positions, [1, 2, 0])
        np.testing.assert_array_equal(counts, [2, 2, 2])
        np.testing.assert_array_equal(changed, [[False, True, False], [False, False, True]])
    assert group_variation(labels.astype("category"), first, sort=False) is None


@pytest.mark.parametrize("reference", [False, True])
def test_n102_unsorted_path_order_and_absorbing_validation(reference, monkeypatch):
    if reference:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    frame = pd.DataFrame({"id": ["b", "x", "a"] * 3, "d": [0, 0, 1, 1, 0, 0, 1, 0, 0],
                          "y": np.arange(9), "t": np.repeat([2**53 + 1, 2**53, 2**53 + 4], 3)})
    norm = normalize_treatment_path(frame, entity="id", time="t", y="y", treatment="d")
    assert norm.excluded_units == ["b"]
    assert norm.summary["n_eligible_switchers"] == 1
    assert list(norm.frame["_dcdh_first_switch_direction"]) == ["down", "none", "up"] * 3
    with pytest.raises(DIDSpecError, match="DID_NON_ABSORBING: treatment for unit 'a'"):
        normalize_did_input(frame, mode="status", entity="id", time="t", y="y", status="d")


@pytest.mark.parametrize("policy", [5, 6])
def test_n103_switch_back_excludes_prior_switchers_at_later_control_cutoffs(policy, monkeypatch):
    from workbench.contracts.model import result_versions

    if policy == 5:
        monkeypatch.setattr(result_versions, "CURRENT_FIT_POLICY", 5)
    from workbench.engine.dcdh_estimator import dcdh_influence, estimate_dcdh_dynamic

    frame = pd.DataFrame({
        "id": np.repeat(["a", "b", "c"], 5),
        "t": np.tile(np.arange(1, 6), 3),
        "d": [0, 0, 1, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 0, 0],
        "y": [0., 1., 5., 7., 8., 0., 1., 2., 5., 7., 0., 1., np.nan, 2., 3.],
    }).sample(frac=1, random_state=4)
    path = normalize_treatment_path(frame, entity="id", time="t", y="y", treatment="d")
    result = estimate_dcdh_dynamic(path)
    assert result["effect_estimate"] == [3., 5., 5.]
    risk = {r["ell"]: (r["n_switchers"], r["n_controls"]) for r in result["risk_set_by_ell"]}
    if policy == 5:
        assert risk == {-2: (1, 2), 0: (1, 1), 1: (1, 1), 2: (1, 1)}
    else:
        assert risk == {-2: (1, 1), 0: (1, 1), 1: (1, 1), 2: (1, 1)}
    assert all(isinstance(col, np.ndarray) for col in result["_internals"]["if_columns"])
    scores, _, total = dcdh_influence(result)
    assert total == 3 and scores.shape == (3, 4) and scores.flags.f_contiguous
