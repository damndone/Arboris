import numpy as np
import pandas as pd
import pytest

from workbench import native_time_series as series
from workbench.data_v2 import bitmaps
from workbench.engine.packs.time_series.errors import TimeSeriesPackError


def test_n72_keep_time_series_integer_bounds_and_private_outcomes(monkeypatch):
    limit = 2**53 - 1
    frame = pd.DataFrame({
        'x': np.array([limit, 0, 5], dtype='uint64'),
        'y': [-limit, -7, limit],
        'z': [-0., np.nan, np.inf],
        'nullable': pd.array([pd.NA, 7, 4], dtype='Int64'),
    }).iloc[::-1]
    expected = frame.to_numpy(dtype=float, na_value=np.nan)
    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.Series, 'min', lambda *_: pytest.fail('Validate integer magnitudes in the copy pass'))
        matrix = series._numeric_design(frame, ['x', 'y', 'z'], excluded=())
        assert matrix.tobytes() == expected[:, :3].tobytes()
        y = series._numeric_buffer(frame.y)
        assert y.flags.c_contiguous and y.flags.owndata and y.tobytes() == expected[:, 1].tobytes()
    for value in [2**53, -(2**53), -(2**63), np.uint64(2**64 - 1)]:
        with pytest.raises(TimeSeriesPackError) as error:
            series._numeric_buffer(pd.Series([value]))
        assert error.value.reason_code == 'TIME_SERIES_OUTCOME_PRECISION'
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert series._numeric_design(frame, frame.columns, excluded=()).tobytes() == expected.tobytes()


def test_n73_preserve_grid_decisions_at_roundoff_and_integer_boundaries(monkeypatch):
    cases = (
        ([0, 1, 2, 3], 3),
        ([-(2**53 - 1), 2**53 - 2], 0),
        ([0, 2, 3], 1),
        ([0., 1. + 1e-10, 2.], 1),
        ([0., np.nextafter(1. + 1e-10, 0.), 2.], 1),
        ([-1e308, 1e308], 0),
        ([0., 2., 1., np.inf], 1),
        (np.array([0., .1, .2, .3], dtype=np.float32), 2),
    )

    def decisions():
        for values, horizon in cases:
            try:
                raw, future, info = series._time_grid(pd.Series(values), horizon)
                yield raw.tobytes(), future, info
            except TimeSeriesPackError as error:
                yield error.reason_code, str(error)

    expected = list(decisions())
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert list(decisions()) == expected, 'Keep the original tolerance, typed refusal and exact forecast origin'


def test_n73_scan_contiguous_grids_without_difference_arrays(monkeypatch):
    from workbench.data_v2 import regular_grid

    if bitmaps.library() is not None:
        monkeypatch.setattr(np, "diff", lambda *_: pytest.fail("Check spacing in a single native pass"))
    assert regular_grid(np.array([0, 2**53, 2**54]))
    assert not regular_grid(np.array([0., 1., 3.]), step=1.5)
    assert regular_grid(np.array([0., 1., 3., 3.]), step=1.) is None


def test_n73_reject_wrapped_increments_in_both_storage_paths(monkeypatch):
    from workbench.data_v2 import regular_grid

    for _ in range(2):
        assert regular_grid(np.array([-(2**63), 2**63 - 1]))
        assert not regular_grid(np.array([0, -(2**63), 0]))
        with pytest.raises(ValueError, match="at least two"):
            regular_grid(np.empty(0))
        monkeypatch.setattr(bitmaps, 'library', lambda: None)
