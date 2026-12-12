import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps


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
