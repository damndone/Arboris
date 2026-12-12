import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, ordered_page
from workbench.services import dataset_view


@pytest.mark.parametrize("native", [True, False])
def test_stable_page_positions_match_whole_sort_in_both_directions(native, monkeypatch):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    for values in (
        np.tile([np.inf, 0., np.nan, -np.inf, 1., -0., np.nan, 2., -2.], 10),
        np.array([-(2**63), 2**63 - 1, 2**61 + 1, 2**61, -2, 0, 0]),
        np.arange(70, dtype=np.uint64) % 9 + 2**63,
        np.full(42, np.nan),
        np.empty(0),
        pd.array([2, 1, 2, None], dtype="Int64"),
        pd.Categorical(["a", "b", None, "b"], categories=["b", "a"]),
    ):
        column = pd.Series(values)
        for descending in (False, True):
            expected = column.sort_values(ascending=not descending, kind="mergesort", na_position="last")
            for start in range(0, len(column) + 6, 5):
                actual = ordered_page(column, offset=start, limit=5, descending=descending)
                np.testing.assert_array_equal(actual, expected.index[start:start + 5])


def test_dataset_page_reads_only_selected_rows_in_stored_order_on_ties(monkeypatch):
    frame = pd.DataFrame({"key": [0., 1., 1., np.nan, 2.], "id": list("abcde")}, index=[20, 6, 80, 7, 1])
    monkeypatch.setattr(dataset_view, "load_dataset", lambda *_: ({"source_artifact_id": "x"}, frame))
    with monkeypatch.context() as page_check:
        page_check.setattr(pd.DataFrame, "sort_values", lambda *_a, **_k: pytest.fail("sort only the key column"))
        page = dataset_view.dataset_page(".", "r", "n", sort_by="key", offset=1, limit=2, descending=True)
    assert page["row_numbers"] == [2, 3]
    assert page["rows"] == [{"key": 1., "id": "b"}, {"key": 1., "id": "c"}]
    assert frame.id.str.cat() == "abcde"
    frame.index.name = "key"
    with pytest.raises(ValueError, match="ambiguous"):
        dataset_view.dataset_page(".", "r", "n", sort_by="key")
