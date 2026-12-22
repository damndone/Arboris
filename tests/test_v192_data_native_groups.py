"""Stable group keys, partitions, row indices and panel ordering."""

import json

import numpy as np
import pandas as pd
import pytest

from workbench import native_kernels, network_analysis
from workbench.combinators.by_group import plan_groups, run_by_group
from workbench.data_v2 import bitmaps, finite_labels, numeric_group_sizes
from workbench.engine.cs_attgt import cohort_rows
from workbench.engine.packs import survival_analysis as survival
from workbench.router import classify_dataset
from workbench.statistical_exploration_compute import execute_exploration
from workbench.statistical_exploration_spec import ExplorationSpec


@pytest.mark.parametrize("native", [True, False])
def test_group_subsets_preserve_original_order_duplicates_and_missing_groups(native, monkeypatch):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    for values in (np.array([1., -0., 2., 0., np.nan, np.inf, *range(16), 1., np.nan]),
                   np.arange(40) % 13 + 2**60,
                   np.arange(40, dtype=np.uint64) % 13 + 2**63,
                   pd.array([1, 2, 1, 3], dtype="Int64"),
                   np.array([str(v % 3) for v in range(20)])):
        frame = pd.DataFrame({"g": values, "id": range(len(values))}, index=[5] * len(values))
        expected = plan_groups(frame, "g")
        actual = run_by_group(frame, "g", lambda rows: tuple(rows.id))
        assert [entry["key"] for entry in actual] == [group.key for group in expected]
        for entry, group in zip(actual, expected, strict=True):
            assert entry["result"] == tuple(frame.loc[group.mask, "id"])
            assert entry["nobs"] == group.nobs


def test_numeric_group_positions_share_one_stable_index_and_preserve_exploration():
    from workbench.combinators.by_group import group_selections

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"g": np.arange(100) % 20, "x": np.arange(100) / 3})
    selectors = [selection for _, _, selection in group_selections(frame, "g")]
    assert all(s.dtype == np.intp and s.base is selectors[0].base for s in selectors)
    assert sum(s.size for s in selectors) == len(frame)
    spec = ExplorationSpec(operation="summarize", selected_columns=("x",), options={"group_by": "g"})
    result = execute_exploration(frame, spec)
    for group in result["groups"]:
        expected = frame.loc[frame.g == group["value"], "x"]
        assert group["variables"]["x"]["mean"] == expected.mean()


@pytest.mark.parametrize("dtype", ["Int64", "Float64", "boolean", "string"])
def test_nullable_groups_partition_every_position_once_including_missing(dtype):
    values = pd.array([1, None, 0, 1, None], dtype=dtype)
    frame = pd.DataFrame({"g": values, "x": [1, 2, 3, 4, 5]}, index=[3, 3, 4, 4, 4])
    groups = run_by_group(frame, "g", lambda part: tuple(part.x))
    assert [row["result"] for row in groups] == [(3,), (1, 4), (2, 5)]
    assert [row["nobs"] for row in groups] == [1, 2, 2]
    spec = ExplorationSpec(operation="summarize", selected_columns=("x",), options={"group_by": "g"})
    summaries = execute_exploration(frame, spec)["groups"]
    assert [row["variables"]["x"]["mean"] for row in summaries] == [3, 2.5, 3.5]


@pytest.mark.parametrize("dtype", ["string[python]", "string[pyarrow]"])
def test_n66_stable_group_positions_follow_declared_labels_with_missing(dtype):
    from workbench.combinators.by_group import group_selections
    from workbench.statistical_test_pairs import _PreparedGroups

    if bitmaps.library() is None:
        pytest.skip("Native data_core not built")
    values = pd.array(([f"组{i}" for i in range(17, 0, -1)] + [None, ""]) * 2, dtype=dtype)
    frame = pd.DataFrame({"g": values, "x": np.arange(len(values))}, index=[4] * len(values))
    grouped = list(group_selections(frame, "g"))
    assert [row[1] for row in grouped] == [*sorted(set(values.dropna())), None]
    for _, label, positions in grouped:
        mask = frame.g.isna() if label is None else frame.g.eq(label).fillna(False)
        assert positions.dtype == np.intp
        assert np.array_equal(positions, np.flatnonzero(mask))
    samples = _PreparedGroups(frame, "x", "g")
    for index, label in enumerate(samples.labels):
        assert np.array_equal(samples.sample(index), frame.x[frame.g == label])


def test_n66_nonmissing_first_occurrence_dispatch_stays_ordered():
    from workbench.data_v2 import stable_groups

    groups = list(stable_groups(np.array([5, 4, 5, 2, 4])))
    assert [(key, tuple(pos)) for key, pos in groups] == [(5, (0, 2)), (4, (1, 4)), (2, (3,))]


@pytest.mark.parametrize("mixed", [False, True])
def test_n67_preserve_crosstab_and_named_proportions_on_text_groups(mixed, monkeypatch):
    from workbench import statistical_test_pairs as pairs
    from workbench import statistical_test_proportions as proportions

    if bitmaps.library() is None:
        pytest.skip("Native data_core not built")
    frame = pd.DataFrame({
        "arm": pd.array(["乙", "甲", "甲", "乙", None, "甲", "乙"], dtype="string[pyarrow]"),
        "event": [0., -0., 1., 1., 1., np.nan, 1.] if mixed else
                 pd.array(["no", "no", "yes", "yes", "yes", None, "yes"], dtype="string[python]"),
    }, index=np.arange(7)[::-1])
    options = {"group_column": "arm", "outcome_column": "event", "event_value": 1 if mixed else "yes"}
    with monkeypatch.context() as reference:
        reference.setattr(bitmaps, "library", lambda: None)
        table = pairs._prepare_contingency_table(frame, "arm", "event")
        result = proportions.two_proportions(frame, options)

    def forbid_rows(*args, **kwargs):
        pytest.fail("Pass dictionary codes directly into the bounded contingency kernel")

    monkeypatch.setattr(pairs, "_pairwise", forbid_rows)
    monkeypatch.setattr(proportions, "complete_cases", forbid_rows)
    pd.testing.assert_frame_equal(pairs._prepare_contingency_table(frame, "arm", "event"), table, check_exact=True)
    assert proportions.two_proportions(frame, options) == result


def test_n67_unbounded_labels_and_ambiguous_rows_retain_pandas_handling():
    from workbench.data_v2 import numeric_crosstab

    frame = pd.DataFrame({"a": pd.array(["a", "b", "c"], dtype="string"), "b": [1, 2, 1]})
    assert numeric_crosstab(frame.a, frame.b, max_levels=2) is None
    frame.index = [0, 0, 1]
    assert numeric_crosstab(frame.a, frame.b, max_levels=3) is None


def test_n37_size_summary_keeps_groups_without_observations_and_exact_router_evidence(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frames = [
        pd.DataFrame({"id": [-0., 0., 2., np.nan], "t": [1., 2., np.nan, 3.]}),
        pd.DataFrame({"id": [2**60, 2**60 + 1] * 2, "t": [0, 0, 1, 1]}),
        pd.DataFrame({"id": [np.nan, np.nan], "t": [1., 2.]}),
        pd.DataFrame({"id": [1, 1, 2], "t": [0., -0., np.nan]}),
        pd.DataFrame({"id": [1, 2], "t": [np.inf, np.inf]}),
        pd.DataFrame({"id": [], "t": []}),
    ]
    assert numeric_group_sizes(frames[0].id, frames[0].t) == (2, 0, 2)

    def routes():
        return [classify_dataset(frame, ids, ["t"]) for frame in frames for ids in (["id"], [])]

    with monkeypatch.context() as patch:
        patch.setattr(pd.DataFrame, "groupby", lambda *_: pytest.fail("Group each eligible numeric key once"))
        native = routes()
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert native == routes()


def test_n37_ambiguous_group_key_still_raises_and_invalid_native_status_is_visible(monkeypatch):
    frame = pd.DataFrame({"id": [0, 1], "t": [2, 3]})
    frame.index.name = "id"
    with pytest.raises(ValueError, match="ambiguous"):
        classify_dataset(frame, ["id"], ["t"])
    broken = type("Broken", (), {"arboris_data_group_sizes": lambda *_: -1})()
    monkeypatch.setattr(bitmaps, "library", lambda: broken)
    with pytest.raises(RuntimeError, match="group buffers"):
        classify_dataset(frame, [], ["t"])


def test_n38_design_candidates_reuse_counts_and_preserve_missing_parent_semantics(monkeypatch):
    from workbench.design_precheck import collect_design_findings

    frame = pd.DataFrame({
        "psu": [0, 1, 2, 3, 4, 5] * 2,
        "district": [0., 0., 1., 1., 2., np.nan] * 2,
        "region": [0., 0., 1., 1., 2., 2., np.nan, 0., 1., 1., 2., 2.],
        "school": [0, 1, 2, 3, 4, 5] * 2,
    })
    groupby = pd.DataFrame.groupby
    keys = []

    def capture(frame, column, **kwargs):
        keys.append(column)
        return groupby(frame, column, **kwargs)

    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.DataFrame, "groupby", capture)
            patch.setattr(pd.Series, "nunique", lambda *_: pytest.fail("Reuse numeric group sizes"))
        findings = collect_design_findings(frame, modelled_columns=["school"])
        if bitmaps.library() is not None:
            assert keys == ["psu"], "Group only the child with a strictly smaller candidate parent"
    assert [item["column"] for item in findings] == ["psu", "district", "region"]
    assert findings[0]["evidence"] == {
        "n_distinct": 6, "rows_per_level": {"min": 2, "max": 2}, "nests_within": "region",
    }
    assert findings[1]["evidence"]["rows_per_level"] == {"min": 2, "max": 4}
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert collect_design_findings(frame, modelled_columns=["school"]) == findings


def test_plot_positions_retain_only_visible_rows_and_design_limits_stop_early():
    from workbench.data_v2 import first_group_positions

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    keys = pd.Series([*range(1000), 0, 1])
    positions = list(first_group_positions(keys, limit=2))
    assert [tuple(group) for group in positions] == [(0, 1000), (1, 1001)]
    assert positions[0].base.size == 4
    assert not list(first_group_positions(pd.Series([np.nan]), limit=1))
    assert numeric_group_sizes(keys, max_groups=2) == ()
    assert numeric_group_sizes(keys) == (1000, 1, 2)


def test_n104_posthoc_retains_group_order_and_legacy_complex_refusal():
    from workbench.engine.packs.anova.estimation import _posthoc
    from workbench.statistical_tests import posthoc_anova

    frame = pd.DataFrame({"g": pd.Series([2, 10, None, 10, 2, 2, 10], dtype="Int64"),
                          "y": [1., 3., 999., 5., 1.5, np.nan, 3.5]})
    frame.index = np.zeros(len(frame), dtype=int)
    expected = posthoc_anova({"10": [3., 5., 3.5], "2": [1., 1.5]}, correction="bonferroni")
    result = _posthoc(frame, y="y", categorical=["g"], correction="bonferroni")
    assert result["comparisons"] == [{**row, "factor": "g"} for row in expected["comparisons"]]
    with pytest.raises(TypeError, match="complex"):
        _posthoc(frame.assign(y=frame.y.astype(complex)), y="y", categorical=["g"], correction="bonferroni")


def test_n104_tied_treatment_cuts_retain_only_supported_contrasts():
    from workbench.engine.goodman_bacon import goodman_bacon_decompose

    panel = pd.DataFrame({"id": np.repeat([1, 2, 3], 3), "t": np.tile([1, 4, 7], 3),
                          "cohort": np.repeat([2, 3, 0], 3), "y": [1., 3., 5., 2., 3., 5., 1., 1., 1.]})
    result = goodman_bacon_decompose(panel.sample(frac=1, random_state=3), y="y", time="t",
                                     entity="id", cohort="cohort")
    assert [row["estimate"] for row in result["components"]] == [3., 2.]
    assert result["forbidden_weight"] == 0


def test_n105_balanced_cells_use_typed_first_occurrences_and_preserve_declared_empty_level_errors():
    from workbench.engine.packs import repeated_measures_anova as pack

    request = pack.RepeatedMeasuresAnovaInput(
        operation_id=pack.MIXED_DESIGN_OPERATION_ID, response_column="y", subject_column="s",
        within_factor_columns=("w",), between_factor_column="g", correction="none",
    )
    frame = pd.DataFrame({"s": np.array([4, 3, 1, 2, 1, 2, 3, 4], dtype=np.int64) + 2**53,
                          "w": [-0., 2., 2., 0., 0., 2., 0., 2.],
                          "g": ["x", "y", "x", "y", "x", "y", "y", "x"],
                          "y": np.arange(8.)})
    design = pack._prepare_design(frame, request)
    assert tuple(value - 2**53 for value in design.subject_values) == (4, 3, 1, 2)
    assert np.signbit(design.within_values[0])
    assert design.subject_group_indices == (0, 1, 0, 1)
    np.testing.assert_array_equal(design.y, [[0., 7.], [6., 1.], [4., 2.], [3., 5.]])
    invalid = frame.assign(g=pd.Categorical(frame.g, categories=["y", "z", "x"]))
    with pytest.raises(pack.RepeatedMeasuresAnovaPackError, match="declares an empty level"):
        pack._prepare_design(invalid, request)


def test_n54_group_tests_reuse_stable_indices_with_identical_result_bytes(monkeypatch):
    from workbench import statistical_test_evidence as evidence
    from workbench import statistical_test_pairs as pairs

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({
        "group": [*range(12), np.nan] * 4,
        "score": np.sin(np.arange(52)) + np.arange(52) % 13,
    }, index=[9, 9, 3, 7] * 13)
    frame.iloc[3, 1] = np.nan

    def results():
        prepared = pairs._PreparedGroups(frame, "score", "group")
        fitted = [method(frame, "score", "group", prepared=prepared)
                  for method in (pairs._anova, pairs._kruskal_wallis)]
        labels, samples = evidence._finite_groups(frame, "score", "group", prepared=prepared)
        return json.dumps(fitted, sort_keys=True), labels, [sample.tobytes() for sample in samples]

    with monkeypatch.context() as patch:
        patch.setattr(bitmaps, "library", lambda: None)
        expected = results()
    selectors = pairs.group_positions
    calls = []

    def capture(*args):
        found = selectors(*args)
        assert found is not None
        calls.append(len(found))
        return found

    monkeypatch.setattr(pairs, "group_positions", capture)
    assert results() == expected
    assert calls == [12], "Use one stable row selector for all tests on this group and outcome"


def test_n54_numeric_conversion_keeps_singletons_and_duplicate_row_labels():
    from workbench.statistical_test_pairs import _PreparedGroups

    groups = [2**60 + i for i in range(11)]
    frame = pd.DataFrame({"group": groups * 2, "value": ["bad", *map(str, range(1, 22))]}, index=[1] * 22)
    prepared = _PreparedGroups(frame, "value", "group")
    assert prepared.labels == groups
    assert prepared.numeric(0).isna().sum() == 1 and prepared.sample(0).iat[0] == 11
    pd.testing.assert_series_equal(prepared.sample(1), pd.Series([1, 12], index=[1, 1], name="value"))


def test_n55_excess_categories_refused_before_sorting_boxing_or_copying_frame(monkeypatch):
    from workbench.model_terms import ModelTermError, expand_branch_terms

    class NativeLevels(np.ndarray):
        def tolist(self):
            pytest.fail("Apply the indicator limit before converting distinct levels to Python")

    frame = pd.DataFrame({"id": [*range(51), np.nan, 3.], "x": 1, "y": 2})
    branch = {"branch_id": "m", "outcome": "y", "predictors": ["x"], "categorical": ["id"]}
    unique = pd.Series.unique
    monkeypatch.setattr(pd.Series, "unique", lambda series: unique(series).view(NativeLevels))
    monkeypatch.setattr(pd.DataFrame, "copy", lambda *_a, **_k: pytest.fail("Check the first category before copying"))
    with pytest.raises(ModelTermError, match="51 levels, above the limit of 50"):
        expand_branch_terms(frame, branch)


def test_n55_supported_levels_keep_typed_reference_and_independent_output():
    from workbench.model_terms import expand_branch_terms

    frame = pd.DataFrame({
        "wave": [2., 1., np.nan, 2.], "region": pd.Categorical(["b", "a", "a", "a"]), "x": 1, "y": 2,
    })
    branch = {"branch_id": "m", "outcome": "y", "predictors": ["x"], "categorical": ["wave", "region"]}
    expanded, columns, references = expand_branch_terms(frame, branch)
    assert columns == ["x", "wave_2", "region_b"] and references == {"wave": 1., "region": "a"}
    np.testing.assert_array_equal(expanded.wave_2, [1, 0, 0, 1])
    expanded.iloc[0, 0] = 4.
    assert frame.wave.iat[0] == 2. and "wave_2" not in frame


def test_n119_scaled_grouped_sums_keep_source_order_for_repeated_and_empty_codes(monkeypatch):
    values = np.random.default_rng(53).normal(size=(141, 9))
    values[::2] *= 1.e19
    codes = np.arange(141, dtype=np.int64) % 5
    for reference in (False, True):
        if reference:
            monkeypatch.setattr(native_kernels, "_library", lambda: None)
        for matrix in (values, np.asfortranarray(values)):
            for weights in (None, np.linspace(-1., 1., 141)):
                expected = np.zeros((6, 9))
                np.add.at(expected, codes, matrix if weights is None else matrix * weights[:, None])
                actual = native_kernels.grouped_sums(matrix, codes, 6, weights=weights)
                assert actual.tobytes() == expected.tobytes()


def test_n120_matrix_wide_stopping_rule_and_nonconvergence_are_preserved(monkeypatch):
    import pytest

    from workbench.engine import sa_attgt
    from workbench.engine.sa_spec import SASpecError

    values = np.random.default_rng(19).normal(size=(91, 6))
    values[:, 0] *= 1e-12
    units, periods = np.arange(91) // 6, np.arange(91) % 7
    args = units, periods, 16, 7
    before = values.copy()
    candidate = sa_attgt._absorb_two_way(values, *args)
    np.testing.assert_array_equal(values, before)
    with monkeypatch.context() as patch:
        patch.setattr(sa_attgt, "_ABSORB_MAX_ITER", 1)
        with pytest.raises(SASpecError, match="SA_ABSORB_NO_CONVERGE"):
            sa_attgt._absorb_two_way(values, *args)
    monkeypatch.setattr(native_kernels, "_library", lambda: None)
    assert candidate.tobytes() == sa_attgt._absorb_two_way(values, *args).tobytes()


def test_n82_typed_labels_retain_scalar_identity_and_float_spelling(monkeypatch):
    for series in [
        pd.Series([0.0, -0.0, 0.1, 0.1], dtype=np.float16),
        pd.Series([-0.0, 0.0, -0.0, 0.1], dtype=np.float32),
        pd.Series([0.1, 0.0, 0.1, -0.0], dtype="Float32"),
        pd.Series([2**63 + 1, 2**63, 2**63 + 1], dtype="UInt64"),
        pd.Series([False, True, True]),
        pd.Series(["B", "A", "B"], dtype="string"),
        pd.Series([1, True, 1.0, "1", -0.0, 0.0, 1], dtype=object),
    ]:
        expected = [(type(v).__name__, repr(v)) for v in series.tolist()]
        keys = sorted(set(expected))
        index, labels = survival._group_values(series.to_frame("group"), "group", len(series))
        assert [(type(v).__name__, repr(v)) for v in labels] == keys
        assert np.array_equal(index, [keys.index(key) for key in expected])
        codes, levels = network_analysis._edge_labels(series)
        assert [levels[code] for code in codes] == list(map(str, series))

    repeated = pd.DataFrame({"group": [0.0, 0.0, -0.0, 0.0]})
    calls = []
    original = survival._label_key
    monkeypatch.setattr(survival, "_label_key", lambda value: calls.append(value) or original(value))
    survival._group_values(repeated, "group", len(repeated))
    assert len(calls) == 2, "Format each distinct typed label just once"


def test_n82_group_refusal_order_checks_missing_before_infinity_and_capacity():
    labels = np.arange(survival.MAX_SURVIVAL_GROUPS + 1, dtype=float)
    for tail, reason in [
        ([np.inf, np.nan], "SURVIVAL_GROUP_MISSING"),
        ([np.inf], "SURVIVAL_NONFINITE_INPUT"),
        ([], "SURVIVAL_TOO_MANY_GROUPS"),
    ]:
        frame = pd.DataFrame({"group": np.r_[labels, tail]})
        with pytest.raises(survival.SurvivalAnalysisPackError) as exc:
            survival._group_values(frame, "group", len(frame))
        assert exc.value.reason_code == reason


def test_n83_survival_partitions_keep_ties_and_input_order_with_or_without_native(monkeypatch):
    from workbench.data_v2 import bitmaps

    frame = pd.DataFrame({
        "duration": [5, 2, 3, 2, 3, 5], "event": [0, 1, 1, 0, 1, 1],
        "group": ["B", "A", "A", "C", "B", "C"],
    }, index=[4, 2, 1, 1, 8, 0])
    for fallback in (False, True):
        if fallback:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        prepared = survival._prepare_input(
            frame, duration_column="duration", event_column="event", entry_column=None, group_column="group",
        )
        np.testing.assert_array_equal(prepared.group_rows, [[1, 2], [0, 4], [3, 5]])
        times, risk, events = survival._preaggregate_log_rank_tables(prepared)
        np.testing.assert_array_equal(times, [2, 3, 5])
        np.testing.assert_array_equal(risk, [[2, 2, 2], [1, 2, 1], [0, 1, 1]])
        np.testing.assert_array_equal(events, [[1, 0, 0], [1, 1, 0], [0, 0, 1]])


@pytest.mark.parametrize("reference", [False, True])
def test_n99_first_sign_and_never_treated_rows_survive_alignment(reference, monkeypatch):
    if reference:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    labels = pd.Series([np.inf, -0.0, 2.0, np.nan, 0.0, -np.inf, -1.0, 2.0], index=list("gcadbefh"))
    units = np.sort(labels.index.to_numpy())
    expected = np.array([2.0, 0.0, -0.0, 0.0, 0.0, -1.0, 0.0, 2.0])
    for as_float in (False, True):
        rows, counts = cohort_rows(labels, units, float_keys=as_float)
        assert rows.tobytes() == expected.tobytes()
        assert list(counts.items()) == [(-1.0, 1), (0.0, 2), (2.0, 2)]
        assert np.signbit(list(counts)[1])
        assert type(next(iter(counts))) is (float if as_float else np.float64)
    assert np.isinf(labels.iloc[0])
    assert finite_labels(np.empty(0), replacement=0.0)[1] == {}
    with pytest.raises(KeyError):
        cohort_rows(labels, np.array(["z"]))


def test_n100_partition_keeps_cluster_and_within_cluster_sum_order():
    from workbench.engine.cs_aggregate import _cluster_rows, _se

    values = np.tile([1e16, 1.0, -1e16, -0.1, 0.1, 0.3], 43)
    for labels in (np.arange(values.size), np.arange(values.size) % 13,
                   np.tile(["z", "a", "z", "x", "a", "z"], 43),
                   np.tile([-0.0, np.nan, 0.0, 1.0, np.nan, 2.0], 43)):
        levels = np.unique(labels)
        partition = _cluster_rows(labels)
        for scores in (values, values[::-1]):
            sums = scores if len(levels) == len(labels) else np.array([scores[labels == c].sum() for c in levels])
            expected = np.sqrt(np.sum(sums ** 2)) / len(labels)
            assert _se(scores, labels, len(labels), partition=partition) == expected


def test_n101_sa_scatter_matches_treated_rows_and_sorted_cell_columns():
    from workbench.engine.sa_attgt import sa_influence

    ids = np.arange(4) + 2**53
    result = {"g": [2, 3, 4], "e": [0, 1, 2], "_internals": {
        "all_entity_ids": ids, "treated_entity_ids": ids[[0, 2, 3]], "ent_codes": np.array([2, 1, 0]),
        "kept_keys": [(3, 1), (4, 2), (2, 0)], "N_all": 4, "Dk": np.eye(3),
        "beta_kept": np.zeros(3), "y_abs": np.array([1., -2., 3.])}}
    scores = sa_influence(result)
    assert scores.flags.f_contiguous
    np.testing.assert_array_equal(scores, [[12., 0., 0.], [0., 0., 0.], [0., 0., -8.], [0., 4., 0.]])


def test_n101_cs_cell_uses_entity_first_cohort_on_unsorted_rows():
    from workbench.engine.cs_attgt import att_gt_cell

    frame = pd.DataFrame({"id": ["c", "b", "a", "d"] * 2, "t": [2] * 4 + [1] * 4,
                          "y": [7., 4., 8., 5., 1., 1., 3., 4.],
                          "_did_cohort": [2., np.nan, np.nan, np.inf, 2., np.nan, 2., np.inf]})
    cell = att_gt_cell(frame=frame, entity="id", time="t", y="y", g=2, t=2, base_t=1,
                       control_group="never", anticipation=0, covariates=[], est_method="reg")
    np.testing.assert_array_equal(cell["_D"], [1., 0., 1., 0.])
    np.testing.assert_array_equal(cell["_dY"], [5., 3., 6., 1.])
