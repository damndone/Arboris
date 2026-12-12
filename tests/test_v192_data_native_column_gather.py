import numpy as np
import pandas as pd
import pytest

from workbench import native_ridge
from workbench.data_v2 import bitmaps, gather_numeric_column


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
