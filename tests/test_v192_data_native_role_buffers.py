import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import borrow_design_columns


def test_n60_borrow_roles_in_requested_order_even_with_duplicate_row_labels():
    frame = pd.DataFrame({"a": [1., 2.], "b": [2., 3.], "c": [3., 4.], "d": [4., 5.]}, index=[4, 4])
    names = ["a", "c", "d", "b"]
    selected = borrow_design_columns(frame, names)
    pd.testing.assert_frame_equal(selected, frame.loc[:, names])
    for name in names:
        assert np.shares_memory(frame[name].to_numpy(), selected[name].to_numpy()), "Borrow each role before packing the design"
    with pytest.raises(KeyError, match="absent"):
        borrow_design_columns(frame, ["a", "absent"])


def test_n60_preserve_nullable_storage_and_nonunique_selection():
    frame = pd.DataFrame({"a": [1., 2.], "b": pd.array([None, 2], dtype="Int64")})
    for names in (["b", "a"], ["b", "b"]):
        pd.testing.assert_frame_equal(borrow_design_columns(frame, names), frame.loc[:, names])


@pytest.mark.parametrize("step", [1, 2, -1])
def test_n61_select_strided_numeric_rows_without_materializing_a_matrix(step, monkeypatch):
    from workbench.data_v2 import bitmaps, complete_case_count, complete_numeric_design

    values = np.arange(60., dtype=float).reshape(-1, 3)
    values[0, 0], values[3, 1], values[4, 2], values[6, 0] = -0., np.nan, np.nan, np.inf
    frame = pd.DataFrame(values[::step], columns=["y", "x", "z"], copy=False)
    frame["constant"] = 1.
    raw = frame.to_numpy()
    positions = np.flatnonzero(~np.isnan(raw).any(axis=1))
    expected = np.insert(raw[positions], 1, 1., axis=1).T
    borrowed = borrow_design_columns(frame, ["y", "x", "z", "constant"])
    assert not borrowed.y.to_numpy().flags.c_contiguous
    if bitmaps.library() is not None:
        def forbid_matrix(*args, **kwargs):
            pytest.fail("Pass aligned byte strides to the native row selector")
        monkeypatch.setattr(pd.DataFrame, "to_numpy", forbid_matrix)
    assert complete_case_count([borrowed.y, borrowed.x, borrowed.z]) == len(positions)
    kept, sample = complete_numeric_design(borrowed)
    assert np.array_equal(kept, positions)
    assert sample.tobytes() == expected.tobytes()


def test_n61_broadcast_and_invalid_strides():
    from workbench.data_v2 import bitmaps, complete_case_count

    repeated = pd.Series(np.broadcast_to(np.nan, 8), copy=False)
    other = pd.Series(np.arange(8.)[::-1], copy=False)
    assert repeated.to_numpy().strides == (0,)
    assert complete_case_count([repeated, other]) == 0
    if (lib := bitmaps.library()) is not None:
        pointers = np.array([other.to_numpy().ctypes.data], dtype=np.uintp)
        for stride in (1, np.iinfo(np.intp).min):
            steps = np.array([stride], dtype=np.intp)
            assert lib.arboris_data_complete_strided(pointers.ctypes.data, steps.ctypes.data, 1, 2, None) == -1
