from collections import Counter

import numpy as np
import pytest

from workbench.data_v2 import bitmaps, rows


@pytest.fixture(params=['native', 'unbuilt'])
def match(request, monkeypatch):
    if request.param == 'unbuilt':
        monkeypatch.setattr(bitmaps, 'library', lambda: None)
    elif bitmaps.library() is None:
        pytest.skip('optional native/data_core build absent')
    return rows.retains_flagged


def test_count_duplicates_after_selection_ignore_missing_rows_and_merge_signed_zeros(match):
    primary = np.array([[1, -0.], [1, 0.], [np.nan, 2], [2, 1], [3, 4]])
    primary.flags.writeable = False
    flagged = primary[[0, 2, 4]]
    kept = primary[3:0:-1]
    assert not match(primary, flagged, kept)
    assert match(primary, flagged, primary[[1, 3, 1]])
    assert match(primary, flagged, primary[[4]])
    assert not match(primary, flagged[:0], primary)
    assert not match(primary, flagged, primary[:0])
    assert not match(primary, flagged, np.array([[3., np.nextafter(4., 5.)]]))


def test_matrix_comparison_matches_complete_row_counts(match):
    rng = np.random.default_rng(842)
    for width in (1, 2, 5):
        for _ in range(20):
            primary = rng.choice([0., -0., 1., 2., np.inf, np.nan], size=(30, width))
            flagged = primary[::4]
            kept = primary[rng.integers(0, len(primary), size=14)]

            def counts(values):
                return Counter(tuple(row) for row in values if not np.isnan(row).any())

            total, excluded, left = map(counts, (primary, flagged, kept))
            expected = any(left[key] > total[key] - count for key, count in excluded.items())
            assert match(primary, flagged, kept) is expected, 'Compare complete float rows with multiplicity'


def test_reject_invalid_comparison_dimensions(match):
    matrix = np.ones((2, 2))
    for malformed in (matrix[0], matrix[:, :1], matrix[:, :0]):
        with pytest.raises(ValueError):
            match(matrix, matrix, malformed)


def test_native_rejects_invalid_buffers_before_reading():
    lib = bitmaps.library()
    if lib is None:
        pytest.skip('optional native/data_core build absent')
    compare = lib.arboris_data_retains_flagged
    matrix = np.ones((1, 2))
    ptr = matrix.ctypes.data
    assert compare(None, 1, ptr, 1, ptr, 1, 2) == -1
    assert compare(ptr, 1, ptr + 1, 1, ptr, 1, 2) == -1
    assert compare(ptr, 1, ptr, 1, ptr, 1, 0) == -1
    assert compare(ptr, 1, ptr, 1, ptr, np.iinfo(np.intp).max, 2) == -1


def test_native_errors_do_not_turn_into_verified_comparisons(monkeypatch):
    from types import SimpleNamespace

    broken = SimpleNamespace(arboris_data_retains_flagged=lambda *args: -1)
    monkeypatch.setattr(bitmaps, 'library', lambda: broken)
    matrix = np.ones((1, 2))
    with pytest.raises(ValueError, match='invalid sample comparison buffers'):
        rows.retains_flagged(matrix, matrix, matrix)
