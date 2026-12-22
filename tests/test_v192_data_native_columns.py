"""Column views preserve observation identity and the exact estimation buffers."""

import json

import numpy as np
import pandas as pd
import pytest

from tests.test_data_column_cast import _source_project
from workbench.artifacts import sha256_file
from workbench.data_v2 import bitmaps
from workbench.estimation_v2.linear import _prepare_frame
from workbench.statistical_exploration import (
    ExplorationSpec,
    FilterSpec,
    execute_exploration,
    exploration_fingerprint,
    persist_exploration,
)
from workbench.survey import SurveyDesign, SurveyEngineError
from workbench.survey.replicates import build_replicates, replicate_columns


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


@pytest.mark.parametrize("cluster", [None, "unit"])
def test_streamed_and_materialized_columns_keep_first_seen_strata_and_replicate_order(cluster):
    frame = pd.DataFrame({"w": [1., 3., 2., 4.], "s": ["b", "a", "b", "a"], "unit": [1, 1, 2, 2]})
    design = SurveyDesign(frame, weight="w", strata="s", psu=cluster)
    columns, scales = replicate_columns(design, "jackknife")
    assert iter(columns) is columns
    expected = np.array([[0., 3., 4., 4.], [2., 3., 0., 4.], [1., 0., 2., 8.], [1., 6., 2., 0.]])
    np.testing.assert_array_equal(np.stack(list(columns)), expected)
    matrix, recorded = build_replicates(design, "jackknife")
    assert recorded == scales == [0.5] * 4
    assert matrix.flags.c_contiguous and matrix.tobytes() == expected.T.tobytes()
    boot, scales = replicate_columns(design, "bootstrap")
    rng = np.random.default_rng(20260805)
    for sample in (next(boot), next(boot)):
        expected = np.zeros(4)
        for rows in ([0, 2], [1, 3]):
            counts = np.bincount(rng.choice(2, size=1, replace=True), minlength=2)
            expected[rows] = design.weights[rows] * (1. + np.sqrt(2.) * (counts * 2 - 1.))
        assert sample.tobytes() == expected.tobytes()


def test_late_lonely_stratum_is_refused_before_returning_any_columns():
    frame = pd.DataFrame({"w": [1., 1., 1.], "s": ["first", "first", "last"]})
    design = SurveyDesign(frame, weight="w", strata="s")
    with pytest.raises(SurveyEngineError, match="last"):
        replicate_columns(design, "jackknife")


@pytest.mark.parametrize("strata,cluster", [(1, False), (3, True), (4, False), (17, True)])
def test_streamed_brr_keeps_sylvester_row_order_and_custom_signs(strata, cluster, monkeypatch):
    from scipy.linalg import hadamard

    from workbench.data_v2 import bitmaps

    rows = np.tile(np.arange(strata)[::-1], 4 if cluster else 2)
    second = np.arange(len(rows)) // strata % 2 == 1
    weights = np.linspace(.125, 1.75, len(rows))
    weights[0] = -0.
    frame = pd.DataFrame({"s": [f"h{i:02}" for i in rows], "u": ~second, "w": weights})
    design = SurveyDesign(frame, weight="w", strata="s", psu="u" if cluster else None)
    expected = hadamard(1 << strata.bit_length())

    def check(matrix):
        columns, scales = replicate_columns(design, "brr")
        assert scales == [1. / len(matrix)] * len(matrix)
        for actual, signs in zip(columns, matrix, strict=True):
            keep = (signs[rows + 1] < 0) == second
            assert actual.tobytes() == np.where(keep, weights * 2., 0.).tobytes()

    check(expected)
    with monkeypatch.context() as fallback:
        fallback.setattr(bitmaps, "library", lambda: None)
        check(expected)
    design.hadamard_matrix = (expected[::-1] > 0).astype(int).tolist()
    check(expected[::-1])


@pytest.mark.parametrize("dtype", ["int64", "Int64", "UInt64", "float32", "Float64"])
@pytest.mark.parametrize("fallback", [False, True])
def test_n58_match_original_linear_buffers(dtype, fallback, monkeypatch):
    data = pd.DataFrame({
        "y": [-0., np.nan, 3., 8., 15., np.inf, 22.],
        "x": [2**60 + 13, 3, 4, 8, 9, 2**53 + 1, 17],
        "z": [1., 5., 7., 9., 21., 27., 12.],
        "w": [1., -0., np.nan, 0., .02, 3., 5.],
    }, index=[1] * 7)
    if dtype == "UInt64":
        data["x"] = pd.array([2**64 - 1, None, 4, 5, 2**63 + 4095, 0, 17], dtype=dtype)
    else:
        data["x"] = data["x"].astype(dtype)
    if fallback:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    values = data[["y", "z", "x", "w"]].to_numpy(dtype=float, na_value=np.nan)
    keep = np.flatnonzero(~np.isnan(values).any(axis=1) & (values[:, -1] > 0))
    design = np.column_stack([np.ones(len(keep)), values[keep, 1:3]]).T
    monkeypatch.setattr(pd.DataFrame, "to_numpy",
                        lambda *_a, **_k: pytest.fail("Pack the design without a dense frame conversion"))
    names, positions, y, x, w = _prepare_frame(data, "y", ["z", "x"], "w")
    assert names == ("Intercept", "z", "x")
    for actual, expected in [(positions, keep), (y, values[keep, 0]), (x, design), (w, values[keep, -1])]:
        assert actual.flags.c_contiguous and actual.tobytes() == expected.tobytes()


def test_n58_reject_weight_even_on_incomplete_row_and_preserve_intercept_only():
    frame = pd.DataFrame({"y": [np.nan, 3., 1.], "w": [-1., 1., 2.]})
    with pytest.raises(ValueError, match="finite and nonnegative"):
        _prepare_frame(frame, "y", [], "w")
    _, rows, y, design, w = _prepare_frame(frame, "y", [])
    assert w is None and np.array_equal(rows, [1, 2])
    assert np.array_equal(y, [3., 1.]) and np.array_equal(design, [[1., 1.]])
    with pytest.raises(ValueError, match="insufficient complete"):
        _prepare_frame(frame.iloc[:1], "y", [])


def test_n59_stage_design_views_and_array_solver_share_exact_sample():
    from workbench.estimation_v2.iv import first_stages_frame, fit_2sls_arrays, fit_2sls_frame

    z1, z2, x, noise = np.random.default_rng(472).normal(size=(4, 45))
    frame = pd.DataFrame({"y": z1 + noise, "d": z1 + z2 - noise, "x": x, "z1": z1, "z2": z2})
    frame.loc[3, "d"] = frame.loc[17, "z2"] = np.nan
    roles = dict(y="y", exog=["x"], endog=["d"], instruments=["z2", "z1"])
    stage = first_stages_frame(frame, **roles)
    views = (stage.outcome, stage.included, stage.instruments, stage.endogenous)
    assert all(view.base is stage.outcome.base for view in views), "Pack IV roles into one ordered buffer"
    retained = frame.dropna()
    assert np.array_equal(stage.row_positions, retained.index)
    expected = retained.assign(const=1.)[["y", "const", "x", "z2", "z1", "d"]].to_numpy()
    assert np.column_stack(views).tobytes() == expected.tobytes()
    point = fit_2sls_arrays(expected[:, 0], expected[:, 1:3], expected[:, 5:], expected[:, 3:5])
    joint = fit_2sls_frame(frame, **roles, first_stage=True)
    assert point.coefficients.tobytes() == joint.coefficients.tobytes()
    assert joint.first_stages[0].covariance.tobytes() == stage.first_stages[0].covariance.tobytes()


def test_n59_preserve_refusals_before_native_iv():
    from workbench.estimation_v2.iv import first_stages_frame, fit_2sls_frame

    roles = dict(y="y", exog=[], endog=["d"], instruments=["z"])
    frame = pd.DataFrame({"y": [np.nan], "z": [2.], "d": [0.]})
    with pytest.raises(ValueError, match="nonempty sample"):
        fit_2sls_frame(frame, **roles)
    with pytest.raises(ValueError, match="nonfinite IV outcome"):
        first_stages_frame(frame.assign(y=np.inf), **roles)
    ambiguous = pd.DataFrame([[1., 2., 3., 4.]], columns=pd.MultiIndex.from_tuples(
        [("y", 1), ("z", 1), ("z", 2), ("d", 1)]))
    with pytest.raises(ValueError, match="unique coefficient and source"):
        first_stages_frame(ambiguous, **roles)


def test_filtered_percentile_marks_all_source_rows_without_overwriting_inputs(tmp_path):
    source = pd.DataFrame(
        {"x": [10., 15., 20., None, 90., 100.], "keep": [1, 0, 1, 1, 0, 0]},
        index=[2, 2, 7, 1, 0, 6],
    )
    original = source.copy()
    project, run, artifact = _source_project(tmp_path, source)
    root = project / "runs" / run
    digest = sha256_file(root / "data.csv")
    spec = ExplorationSpec(
        operation="derive_boolean",
        selected_columns=("x",),
        filters=(FilterSpec(column="keep", operator="eq", value=1),),
        options={"output_name": "x", "percentile": 50, "comparison": "gte"},
    )
    result = execute_exploration(source, spec)
    derived = persist_exploration(
        project, source_run_id=run, source_node_id="stage:source", source_artifact_id=artifact,
        source_sha256=digest, spec=spec, result=result, fingerprint=exploration_fingerprint(digest, spec),
        source_frame=source,
    )["derived"]
    assert derived["threshold"] == 15.
    assert json.loads((root / derived["recipe_path"]).read_text())["definition"] == result["derived"]
    expected = original.reset_index(drop=True)
    expected["x"] = pd.array([False, True, True, None, True, True], dtype="boolean")
    assert (root / derived["artifact_path"]).read_text() == expected.to_csv(index=False)
    pd.testing.assert_frame_equal(source, original)
