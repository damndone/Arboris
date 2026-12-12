import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps


@pytest.fixture(params=["native", "reference"])
def route(request, monkeypatch):
    if request.param == "reference":
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")


def test_n1_zero_one_support_needs_no_sorted_or_boxed_values(route):
    from workbench.data_v2 import all_zero_one

    for sample in ([], [0.], [-0., 0., 1.], [1., 1.], [1., 2.], [0., np.nextafter(1., 0.)],
                   [np.nan], [0., np.inf], [0., 1., -1.]):
        values = np.asarray(sample, dtype=float)
        values.flags.writeable = False
        for view in (values, values[::-1]):
            assert all_zero_one(view) is (set(sample) <= {0., 1.})


def test_n2_measurement_level_bound_keeps_ten_but_skips_eleven(route):
    from workbench.data_v2 import bounded_distinct_count
    from workbench.measurement import build_advisory

    frame = pd.DataFrame({"x": [*range(1, 11), np.nan], "y": range(1, 12)})
    result = build_advisory(frame, ["x", "y"], routed_as={"x": "continuous", "y": "continuous"})
    assert [entry["column"] for entry in result["entries"]] == ["x"]
    for series in (frame.x, frame.y, pd.Series([-0., 0., np.nan, np.inf, -np.inf]),
                   pd.Series(np.arange(20) + 2**60), pd.Series([1, pd.NA, 1], dtype="Int64")):
        for limit in (1, 3, 11, 16, 17):
            assert bounded_distinct_count(series, limit=limit) == min(limit, series.nunique())


def test_n3_finite_arrays_preserve_python_sum_pair_order_and_missing_rows(route):
    from workbench import statistical_test_kernels as kernels
    from workbench.statistical_test_evidence import _build_advanced_evidence_results

    sample = np.array([1e16, 1., -1e16])
    assert kernels._finite_values(sample, label="test") is sample
    assert kernels.one_sample_t_test(sample, population_mean=0.)["effect_size"]["value"] == sum(map(float, sample)) / len(sample)
    with pytest.raises(ValueError, match="requires finite paired differences"):
        kernels.paired_t_test([1e308, 1e308], [-1e308, -1e308])
    for invalid in (np.nan, np.inf, -np.inf):
        with pytest.raises(ValueError, match="requires finite"):
            kernels.paired_t_test([1., 2.], [1., invalid])
    frame = pd.DataFrame({"x": [1., 3., np.nan, 6., 5.], "y": [2., np.nan, 6., 1., 3.]})
    rows = _build_advanced_evidence_results(frame, numeric=["x", "y"], categorical=[],
                                            reference_means={"x": 1.}, paired_columns=[("x", "y")])
    one, pair, rank = rows
    assert one["nobs"] == 4 and one["effect_size"]["value"] == 2.75
    assert pair["nobs"] == rank["nobs"] == 3
    assert pair["effect_size"]["value"] == rank["effect_size"]["value"] == 2.
    assert pair["means"] == rank["means"] == {"x": 4., "y": 2.}


@pytest.mark.parametrize("comparison", ["lte", "gte"])
def test_n4_threshold_preserves_nullable_flags_counts_and_preview(route, comparison):
    from workbench.statistical_exploration_compute import _derived_boolean_series
    from workbench.statistical_exploration_spec import ExplorationSpec

    spec = ExplorationSpec(operation="derive_boolean", selected_columns=("x",),
                           options={"percentile": 50, "comparison": comparison, "output_name": "flag"})
    for dtype in (float, "Float64"):
        source = pd.Series([np.nan, -0., 0., -2., 4.] * 5, dtype=dtype, index=range(55, 30, -1))
        actual, info = _derived_boolean_series(source.to_frame("x"), spec)
        assert info["threshold"] == 0.
        expected = source.le(0.) if comparison == "lte" else source.ge(0.)
        expected = expected.astype("boolean").mask(source.isna())
        pd.testing.assert_series_equal(actual, expected)
        assert info["counts"] == {"true": 15, "false": 5, "missing": 5}
        assert info["preview"] == [None if pd.isna(v) else bool(v) for v in expected.iloc[:20]]


def test_n5_exact_count_validation_and_total_limit(route):
    from workbench.data_v2 import all_nonnegative_integers
    from workbench.statistical_exploration_compute import execute_exploration
    from workbench.statistical_exploration_spec import ExplorationSpec, StatisticalExplorationValidationError

    assert all_nonnegative_integers(np.array([-0., 1., 2.**53]))
    for bad in (-np.nextafter(0., 1.), np.nextafter(1., 2.), np.inf, np.nan):
        assert not all_nonnegative_integers(np.array([1., bad]))
    spec = ExplorationSpec(operation="tabulate", selected_columns=("x",), options={"frequency_weight": "w"})
    frame = pd.DataFrame({"x": ["a", "b"], "w": [2**53, 0]})
    assert execute_exploration(frame, spec)["weighted_count"] == 2**53
    with pytest.raises(StatisticalExplorationValidationError, match="integer counts"):
        execute_exploration(frame.assign(w=[1 + 1j, 2 + 0j]), spec)
    frame.loc[1, "w"] = 1
    with pytest.raises(StatisticalExplorationValidationError, match="exact-count limit"):
        execute_exploration(frame, spec)


def test_n6_missing_counts_keep_infinities_and_nullable_integer_masks(route):
    from workbench.statistical_exploration_compute import execute_exploration
    from workbench.statistical_exploration_spec import ExplorationSpec

    frame = pd.DataFrame({"x": [np.inf, -np.inf, np.nan, -0.], "y": [0, 1, 2, 3],
                          "z": pd.Series([pd.NA, 1, pd.NA, 3], dtype="Int64"),
                          "t": [None, "a", "", "z"]})
    spec = ExplorationSpec(operation="misstable", selected_columns=tuple(frame.columns))
    for sample in (frame, frame.iloc[::-1], frame.iloc[:0]):
        result = execute_exploration(sample, spec)
        assert result["variables"] == {
            c: {"missing": int(sample[c].isna().sum()), "nonmissing": int(sample[c].notna().sum())}
            for c in sample
        }
