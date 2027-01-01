"""Categorical columns, dictionaries, missing values and discretization."""

from types import SimpleNamespace
import json

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pytest

from workbench import statistical_test_pairs as pairs
from workbench.data_operations import _recode_into_new_column
from workbench.data_v2 import (
    bitmaps,
    bounded_distinct_count,
    missing_profile,
    numeric_interval_codes,
    sorted_run_bins,
    stable_groups,
)
from workbench.engine.packs.missing_data.diagnostics import diagnose_missingness
from workbench.figure_context import series_summary
from workbench.router import YKind, classify_dataset, detect_y_kind
from workbench.survey import SurveyDesign


def test_n34_recipe_integer_keys_avoid_cardinality_scan_and_keep_label_bytes(monkeypatch):
    from tests.test_feature_recipe_v186 import _recipe
    from workbench.predictive_research import feature_recipe

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")

    def recodes():
        for values, mapping in (
            ([2**60, 2**60 + 1, 2**60 + 2], {str(2**60): 1, str(2**60 + 1): 2}),
            ([1, 2, 1], {1: 7, 2: 8}),
            ([0., -0., np.nan], {"0": -0., "2": 3.}),
            ([1., np.inf, 9.5], {"1": 4}),
        ):
            recipe = _recipe("recode", inputs=("x",), output="group",
                             parameters={"input": "x", "mapping": mapping, "default": 9})
            frame = pd.DataFrame({"x": values}, index=[4, 1, 4])
            yield feature_recipe.apply_feature_recipe(frame, recipe)["group"]

    with monkeypatch.context() as patch:
        patch.setattr(feature_recipe, "_string_key_lookup", lambda *_: pytest.fail("Avoid scanning all unique source values"))
        native = list(recodes())
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    for got, expected in zip(native, recodes(), strict=True):
        pd.testing.assert_series_equal(got, expected, check_exact=True)
        assert got.to_numpy().tobytes() == expected.to_numpy().tobytes()


def test_n35_roles_and_plots_keep_tie_order_and_do_not_box_the_outcome(monkeypatch, tmp_path):
    from unittest.mock import Mock
    from workbench import visualization as plots

    frame = pd.DataFrame({"t": [3, 1, 1, 2], "x": [5, 6, 7, 8], "y": [1., 0., np.nan, 1.], "unused": 9})
    if bitmaps.library() is not None:
        monkeypatch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("Bound numeric plot cardinality"))
    assert plots._classify_columns(frame, list(frame), 2) == (["t", "x"], ["y"])
    axes = Mock()
    monkeypatch.setattr(plots.plt, "subplots", lambda: (Mock(), axes))
    saved = Mock()
    monkeypatch.setattr(plots, "_save", saved)
    monkeypatch.setattr(pd.Series, "tolist", lambda *_: pytest.fail("Do not box outcome rows"))
    plots._plot_time_trend(frame, ["x"], "t", tmp_path, tmp_path, {})
    times, means = axes.plot.call_args.args
    pd.testing.assert_series_equal(times, pd.Series([1, 2, 3], name="t"))
    pd.testing.assert_series_equal(means, pd.Series([6.5, 8., 5.], name="x"))
    axes.set_ylabel.assert_called_once_with("Mean per period")
    assert json.loads(saved.call_args.kwargs["metadata"]["ArborisMeanSeries"]) == [1]
    single = frame.drop_duplicates("t")
    plots._plot_time_trend(single, ["x"], "t", tmp_path, tmp_path, {})
    pd.testing.assert_series_equal(axes.plot.call_args.args[1], single.sort_values("t")["x"])
    assert "metadata" not in saved.call_args.kwargs
    fitted = [("fit", {"fitted_values_preview": [0.75, 0.25]})]
    plots._plot_pred_prob_by_class(frame, "y", fitted, tmp_path, tmp_path, {})
    neg, pos = axes.hist.call_args_list
    np.testing.assert_array_equal(neg.args[0], [0.25])
    np.testing.assert_array_equal(pos.args[0], [0.75])


def test_n36_first_groups_keep_later_rows_and_original_tie_order(monkeypatch, tmp_path):
    from unittest.mock import Mock
    from workbench import visualization as plots
    from workbench.data_v2 import first_group_positions

    entities = [2**60 + j for j in range(22)]
    frame = pd.DataFrame({"entity": entities + entities[::-1], "time": [1, 1, 2, 1] * 11,
                          "y": np.arange(44, dtype=float)}, index=[3] * 44)
    frame.iloc[2, 2] = np.nan
    expected = frame.dropna()
    keys = expected.entity.drop_duplicates().head(20)
    lines = [expected[expected.entity == key].sort_values("time") for key in keys]
    axes = Mock()
    monkeypatch.setattr(plots.plt, "subplots", lambda: (Mock(), axes))
    monkeypatch.setattr(plots, "_save", lambda *_: None)
    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.Series, "drop_duplicates", lambda *_: pytest.fail("Retain only the first groups"))
        plots._plot_entity_trends(frame, "y", "entity", "time", tmp_path, tmp_path, {})
    for call, line in zip(axes.plot.call_args_list, [line for line in lines if len(line) >= 2], strict=True):
        pd.testing.assert_series_equal(call.args[0], line.time)
        pd.testing.assert_series_equal(call.args[1], line.y)
    series = pd.Series([np.nan, -0., np.inf, 7., 0., 8., np.inf])
    assert [tuple(rows) for rows in first_group_positions(series, limit=2)] == [(1, 4), (2, 6)]
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert [tuple(rows) for rows in first_group_positions(series, limit=2)] == [(1, 4), (2, 6)]


@pytest.mark.parametrize("native", [True, False])
def test_levels_stop_only_after_the_category_and_outcome_cutoff(native, monkeypatch):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    else:
        monkeypatch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("use the bounded distinct scan"))
    for levels in (20, 21, 33):
        frame = pd.DataFrame({"y": [*range(levels), -0., np.nan]})
        assert pairs._categorical_cardinality(frame.y) == (20 if levels == 20 else None)
        assert detect_y_kind(frame, "y") == (YKind.COUNT if levels == 20 else YKind.CONTINUOUS)
        assert detect_y_kind(frame.rename(columns={"y": "count"}), "count") == YKind.COUNT
    assert pairs._categorical_cardinality(pd.Series([0., 1., np.nan])) is None
    sample = pd.DataFrame({"a": [0., -0., 0., 1.], "b": [1., 2., 3., np.nan]})
    assert pairs._prepare_correlation_pair(sample, "a", "b")[1]


def test_dataset_route_preserves_missing_and_duplicate_key_evidence():
    frame = pd.DataFrame({"id": [1, 1, 2, 2], "time": [np.nan, 2., 1., 2.]})
    assert classify_dataset(frame, ["id"], ["time"])["secondary_labels"] == ["panel_unbalanced"]
    frame.loc[1, "time"] = np.nan
    assert classify_dataset(frame, ["id"], ["time"])["secondary_labels"] == ["id_time_not_unique"]


def test_group_positions_are_stable_beyond_byte_sized_codes_and_keep_missing_equality():
    keys = np.arange(600) % 290
    groups = list(stable_groups(keys))
    assert len(groups) == 290
    for key, rows in groups:
        np.testing.assert_array_equal(rows, np.flatnonzero(keys == key))
    with_missing = list(stable_groups(np.array(["q", np.nan, "q", "p"], dtype=object)))
    assert tuple(with_missing[0][1]) == (0, 2)
    assert np.isnan(with_missing[1][0]) and not len(with_missing[1][1])


@pytest.mark.parametrize("cluster", [None, "psu"])
def test_survey_variance_keeps_previous_row_order_and_sum_bits(cluster, monkeypatch):
    frame = pd.DataFrame({"s": ["x", "z", "x", "x", "z", "z"] * 5,
                          "psu": [3, 3, 1, 2, 1, 2] * 5, "w": 1.})
    design = SurveyDesign(frame, weight="w", strata="s", psu=cluster)
    contrib = np.random.default_rng(333).normal(size=(len(frame), 3))
    contrib[::5] *= 1e16
    mask = np.arange(len(frame)) % 4 != 0
    contrib[~mask] = 0.
    strata, psu = design._stratum_key.to_numpy(), design._psu_key.to_numpy()
    expected = np.zeros((3, 3))
    for key in pd.unique(strata):
        rows = strata == key
        values = np.array([contrib[rows & (psu == unit)].sum(axis=0) for unit in pd.unique(psu[rows])])
        centered = values - values.mean(axis=0)
        expected += (len(values) / (len(values) - 1)) * (centered.T @ centered)
    assert design._design_variance(contrib[mask], mask).tobytes() == expected.tobytes()
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert design._design_variance(contrib[mask], mask).tobytes() == expected.tobytes()
    with pytest.raises(IndexError, match="one row per observation"):
        design._design_variance(contrib[:-1])


def test_n68_count_labels_once_across_batches_and_stop_after_reaching_the_cap(monkeypatch):
    first = pd.Series(["甲", "乙", "", None] * 1024, dtype="string[pyarrow]")
    data = pd.concat([first, first, pd.Series(["丙", "甲"], dtype=first.dtype)], ignore_index=True)
    observed = []
    unique = pc.unique

    def record(values):
        observed.append(len(values))
        return unique(values)

    monkeypatch.setattr(pc, "unique", record)
    assert bounded_distinct_count(data, limit=3, max_fallback_rows=4096) is None
    assert not observed, "Honor the caller's metadata scan budget before reading text labels"
    assert bounded_distinct_count(data, limit=3) == 3
    assert observed == [4096], "Stop after reaching the requested number of text categories"
    assert bounded_distinct_count(data, limit=5) == 4
    assert max(observed) <= 4096 + 4


@pytest.mark.parametrize("values", [[], [None, None], ["", None, "1", "01", "Ａ", "A", "e\u0301", "é"]])
def test_n68_text_counts_respect_binary_equality_and_exclude_missing(values):
    series = pd.Series(values, dtype="string[pyarrow]")
    for limit in (1, 2, 21, 33):
        assert bounded_distinct_count(series, limit=limit) == min(series.nunique(), limit)


def test_n69_group_and_table_use_exact_arrow_lookups(monkeypatch):
    from workbench.data_v2 import bitmaps, group_positions, numeric_crosstab

    if bitmaps.library() is None:
        pytest.skip("Native data_core not built")
    levels = [f"类{n}" for n in range(17)]
    labels = [*levels, None, *levels[::-1], "类1"]
    frame = pd.DataFrame({
        "a": pd.array(labels, dtype="string[pyarrow]"),
        "b": pd.array(["y", "n", None] * 12, dtype="string[pyarrow]"),
    })
    expected = pd.crosstab(frame.a, frame.b)
    monkeypatch.setattr(pd, "factorize", lambda *a, **k: pytest.fail("Reuse a bounded or known Arrow dictionary"))
    positions = group_positions(frame.a, levels, True)
    assert np.array_equal(positions[1], [1, 33, 35])
    assert np.array_equal(positions[-1], [17])
    assert numeric_crosstab(frame.a, frame.b, max_levels=2) is None
    pd.testing.assert_frame_equal(numeric_crosstab(frame.a, frame.b, max_levels=20), expected)
    with pytest.raises(RuntimeError, match="do not cover"):
        group_positions(frame.a, levels, False)


def test_n84_missing_union_and_patterns_match_mixed_columns_across_byte_boundaries(monkeypatch):
    data = np.arange(5 * 17, dtype=float).reshape(5, 17)
    data[[0, 1, 1, 2, 2], [0, 7, 8, 15, 16]] = np.nan
    data[3, 4] = np.inf
    frame = pd.DataFrame(data[::-1], columns=[f"x{i:02}" for i in range(17)])
    frame["label"] = pd.Series(["a", pd.NA, "b", "a", "a"], dtype="string")
    frame["value"] = pd.Series([1, 2, 3, pd.NA, 2], dtype="Int64")
    frame.index = [2, 2, 3, 0, 2]
    names = sorted(frame)
    mask = frame[names].isna().to_numpy()
    counts = {k: int(v) for k, v in frame.isna().sum().items() if v}
    expected = sorted("".join("1" if x else "0" for x in row) for row in mask)
    monkeypatch.setattr(pd.DataFrame, "itertuples", lambda *_a, **_k: pytest.fail("Pack joint patterns before counting"))
    for fallback in (False, True):
        if fallback:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        missing, excluded = missing_profile(frame, names)
        assert missing == counts
        np.testing.assert_array_equal(excluded, mask.any(axis=1))
        _, packed = missing_profile(frame, names, patterns=True)
        np.testing.assert_array_equal(packed, np.packbits(mask, axis=1))
        result = diagnose_missingness(frame)
        assert result["complete_case_count"] == 1
        assert [p["pattern"] for p in result["joint_patterns"] for _ in range(p["count"])] == expected


def test_n84_empty_shapes_and_native_errors_keep_their_meaning(monkeypatch):
    for frame in (pd.DataFrame(index=[2, 3]), pd.DataFrame({"x": np.empty(0)})):
        result = diagnose_missingness(frame)
        assert result["joint_patterns"] == [] and result["complete_case_count"] == len(frame)
    broken = SimpleNamespace(arboris_data_mark_missing=lambda *_: -1)
    monkeypatch.setattr(bitmaps, "library", lambda: broken)
    with pytest.raises(RuntimeError, match="missing profile"):
        diagnose_missingness(pd.DataFrame({"x": [1.0]}))


def test_n85_mixed_effects_use_the_same_complete_rows_for_provenance_and_exclusions():
    from workbench.engine.packs.linear_mixed_effects.input import prepare_lmm_input

    frame = pd.DataFrame({
        "id": np.repeat([100, 23, 44, 1], 3), "time": np.tile([1, 2, 3], 4),
        "arm": pd.Series(["A"] * 6 + ["B"] * 6, dtype="string"),
        "y": np.arange(12, dtype=float), "x": np.arange(12, dtype=float), "extra": np.nan,
    })
    frame.loc[0, ["y", "x"]] = np.nan
    frame.loc[7, "arm"] = pd.NA
    frame.index = [1, 1, 1, 2, 3, 4, 5, 5, 5, 6, 6, 6]
    options = dict(subject_id="id", time="time", group="arm", fit_method="reml", random_slope=True)
    prepared = prepare_lmm_input(frame, outcome="y", controls=["x"], options=options)
    assert prepared.exclusion_counts == {"y": 1, "x": 1, "arm": 1}
    assert tuple(prepared.source_row_positions) == (1, 2, 3, 4, 5, 6, 8, 9, 10, 11)
    pd.testing.assert_frame_equal(prepared.frame, frame.dropna(subset=["y", "x", "arm", "time"]))


def test_n86_treatment_drops_joint_exclusions_once_and_still_requires_both_binary_levels():
    from workbench.engine.packs.treatment_effects import TreatmentEffectsError
    from tests.test_treatment_effects_pack import _fit, _frame

    frame, _ = _frame(104, 5)
    frame.iloc[1, 0] = frame.iloc[2, 0] = frame.iloc[2, 1] = frame.iloc[3, 2] = np.nan
    frame.index = np.arange(len(frame)) // 2
    result = _fit(frame, "ATE")
    report = result["result"].pop("missing_rows")
    assert report == {"rows_total": 104, "rows_used": 101, "missing_by_column": {"t": 2, "y": 1, "x": 1}}
    assert result == _fit(frame.dropna(), "ATE")
    for invalid, spelling in [([-0.0, 0.0], "[-0.0]"), ([1.0], "[1.0]"), ([0.0, 2.0], "[0.0, 2.0]")]:
        with pytest.raises(TreatmentEffectsError) as exc:
            _fit(frame.assign(t=np.resize(invalid, len(frame))), "ATT")
        assert exc.value.reason_code == "TREATMENT_EFFECTS_TREATMENT" and str(exc.value).endswith(spelling)


def test_sorted_bins_split_levels_not_rows_and_exclude_trailing_missing():
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    values = pd.Series([-1., -0., 0., 0., 1., 2., 3., 3., np.nan])
    count, bounds = sorted_run_bins(values, 2)
    assert count == 5
    np.testing.assert_array_equal(bounds, [[0, 4, 5], [5, 6, 8]])
    levels = pd.Series(np.arange(4, dtype=np.uint64) + 2**63)
    assert sorted_run_bins(levels, 1)[0] == 4
    for empty in (values.iloc[:0], values.iloc[-1:]):
        assert sorted_run_bins(empty, 2)[1].shape == (0, 3)


def test_native_time_summary_matches_pandas_including_empty_bins_and_signed_zero(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"t": [1., 3., -0., 0., 1., 2., np.nan, 4., 5.],
                          "x": [np.nan, 1., 1e18, -1e18, 2., -1., 5., 4., 2.],
                          "y": [np.nan] * 9}, index=[1, 2, 3] * 3)

    def summaries():
        return json.dumps([series_summary(frame, "t", ["x", "y"], max_bins=n) for n in (0, 1, 4, 50)])

    actual = summaries()
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert actual == summaries()


def test_n30_first_interval_wins_and_recode_matches_pandas_bytes(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    x = pd.Series([np.nan, -0., 0., 1., 2., np.inf, -np.inf], index=[3, 3, 0, 4, 6, 1, 1])
    codes, uncovered = numeric_interval_codes(x, [(0, 1), (1, 2)])
    np.testing.assert_array_equal(codes, [0, 1, 1, 1, 2, 0, 0])
    assert uncovered == 2
    large = pd.Series([2**60, 2**60 + 1, 2**60 + 2])
    codes, uncovered = numeric_interval_codes(large, [(2**60 + 1, 2**60 + 2)])
    np.testing.assert_array_equal(codes, [0, 1, 1])
    assert uncovered == 1
    assert numeric_interval_codes(x, [(2**60, 2**60 + 2)]) is None
    assert numeric_interval_codes(large.iloc[::-1], [(0, 1)]) is None
    assert numeric_interval_codes(x.iloc[:0], [None])[1] == 0

    def recodes():
        for source, labels in [
            (x, [(0, 1), ({"low": 0, "high": 2}, 2), ("else", 3)]),
            (x, [("missing", 1), ("missing", 2), ("else", 3)]),
            (x, [(0, -0.), ("else", 4.5)]),
            (large, [(2**60 + 1, 1), ("else", 2)]),
        ]:
            rules = [{"from": key, "to": target} for key, target in labels]
            yield _recode_into_new_column(source.to_frame("x"), {"column": "x", "output": "y", "rules": rules})

    native = list(recodes())
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    for got, expected in zip(native, recodes(), strict=True):
        pd.testing.assert_frame_equal(got, expected, check_exact=True)
        assert got.y.to_numpy().tobytes() == expected.y.to_numpy().tobytes()


def test_n30_invalid_native_interval_status_is_not_a_pandas_fallback(monkeypatch):
    broken = type("Broken", (), {"arboris_data_interval_codes": lambda *_: -1})()
    monkeypatch.setattr(bitmaps, "library", lambda: broken)
    with pytest.raises(RuntimeError, match="interval"):
        numeric_interval_codes(pd.Series([1, 2]), [(0, 1)])


def test_n31_numeric_missing_declarations_keep_exact_counts_and_mask_order(monkeypatch):
    from workbench import user_missing

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    source = pd.DataFrame({
        "x": [np.nan, -0., 2., 3., 4., np.inf],
        "z": [2**60, 2**60 + 1, 2**60 + 2, 2**60 + 3, 2**60 + 256, 2**60 + 512],
    }, index=[7, 7, 2, 1, 1, 0])
    missing = {
        "x": [0., {"low": 2, "high": 3}, 3.],
        "z": [{"low": 2**60 + 1, "high": 2**60 + 3}],
    }
    with monkeypatch.context() as patch:
        patch.setattr(user_missing, "_matches", lambda *_: pytest.fail("Classify numeric ranges in one pass"))
        result, record = user_missing.apply_user_missing(source, missing)
    assert [item["converted"] for item in record["columns"].values()] == [3, 3]
    assert user_missing.code_mask(source.x, ["missing", "2"]).sum() == 1
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    expected, original_record = user_missing.apply_user_missing(source, missing)
    assert record == original_record
    pd.testing.assert_frame_equal(result, expected, check_exact=True)


def test_n44_exact_keys_keep_first_position_and_missing_separate():
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    keys = [2**60 + i for i in range(255)]
    series = pd.Series([keys[-1], keys[11], keys[0], keys[11], -1])
    codes, unseen = numeric_interval_codes(series, [(key, key) for key in keys])
    np.testing.assert_array_equal(codes, [255, 12, 1, 12, 0])
    assert unseen == 1
    floats = pd.Series([np.nan, -0., 0., np.inf, -np.inf, 4.])
    point_rules = [(-0., -0.), (0., 0.), (np.inf, np.inf), (np.nan, np.nan)]
    codes, unseen = numeric_interval_codes(floats, point_rules, missing_code=4)
    np.testing.assert_array_equal(codes, [4, 1, 1, 3, 0, 0])
    assert unseen == 2


def test_n44_interleaved_ranges_and_points_keep_first_match_priority():
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    values = pd.Series([3, 4, 5, 6, 7, 8])
    rules = [(3, 3), (2, 5), (4, 4), (6, 6), (6, 7), None]
    codes, unseen = numeric_interval_codes(values, rules)
    np.testing.assert_array_equal(codes, [1, 2, 2, 4, 5, 6])
    assert unseen == 0


@pytest.mark.parametrize("dtype", ["int64", "uint64"])
def test_missing_codes_never_round_a_retained_integer(dtype):
    from workbench.user_missing import apply_user_missing

    frame = pd.DataFrame({"id": np.array([1, 2**60 + 1, 2**60 + 2], dtype=dtype)})
    with pytest.raises(ValueError, match="round a retained integer at row 2"):
        apply_user_missing(frame, {"id": [1]})
    assert frame.id.iat[1] == 2**60 + 1
    exact = frame.astype({"id": "UInt64" if dtype.startswith("u") else "Int64"})
    result, _ = apply_user_missing(exact, {"id": [1]})
    assert result.id.isna().sum() == 1
    pd.testing.assert_series_equal(result.id.iloc[1:], exact.id.iloc[1:], check_exact=True)
