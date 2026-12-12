import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pytest

from workbench.data_v2 import bounded_distinct_count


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
