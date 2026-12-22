"""Column traits include time semantics without changing data."""

import numpy as np
import pandas as pd
import pytest

from workbench import native_time_series as series
from workbench.cleaning import clean_frame
from workbench.data_operations import transforms
from workbench.data_v2 import bitmaps, complete_case_count, duplicate_count, numeric_traits
from workbench.design_precheck import collect_design_findings
from workbench.engine.packs.time_series.errors import TimeSeriesPackError
from workbench.orchestrator import _reliability_checks
from workbench.variable_roles import infer_variable_roles


def test_numeric_traits_keep_role_evidence_and_exact_two_level_binary_rule(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({
        "treated": [np.nan, 1., -0., 1.],
        "always_zero": [-0., 0., np.nan, 0.],
        "other": [-2, 1, -2, 1],
        "id": np.arange(4, dtype=np.uint64) + 2**63,
        "duration": [0.25, 1., np.nan, 2.],
        "empty": np.nan,
        "nullable": pd.array([0, 1, None, 1], dtype="Int64"),
    })
    columns = list(frame.columns)
    assert numeric_traits(frame.treated).binary
    roles = infer_variable_roles(frame, columns)
    binary = _reliability_checks._detect_binary_vars(frame, columns)
    assert binary == {"treated", "nullable"}
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert roles == infer_variable_roles(frame, columns)
    assert binary == _reliability_checks._detect_binary_vars(frame, columns)


def test_infinite_values_retain_integer_conversion_order_and_native_failures_surface(monkeypatch):
    frame = pd.DataFrame({"x": [1., np.inf, 2.25]})
    with pytest.raises(OverflowError):
        infer_variable_roles(frame, ["x"])
    assert infer_variable_roles(frame.iloc[::-1].copy(), ["x"])["x"]["roles"]
    failed = type("FailedTraits", (), {"arboris_data_numeric_traits": lambda *_args: -1})()
    monkeypatch.setattr(bitmaps, "library", lambda: failed)
    with pytest.raises(RuntimeError, match="numeric traits"):
        infer_variable_roles(frame, ["x"])


@pytest.mark.parametrize("native", [True, False])
def test_duplicate_counts_match_exact_pandas_keys_and_first_repeat(monkeypatch, native):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    nan = np.array([0x7FF8000000000005], dtype=np.uint64).view(np.float64)[0]
    frame = pd.DataFrame({
        "x": [0., -0., np.nan, nan, nan, np.inf, -np.inf, 0.],
        "id": np.array([0, 0, 1, 1, 2, 2, 2, 0], dtype=np.uint64) + 2**63,
        "day": pd.to_datetime(["2024-01-02"] * 2 + [None] * 6),
    }, index=[3] * 8)
    for data in (frame, frame.iloc[:0], frame.iloc[::2], frame.assign(text=list("aaaabbbb"))):
        for keys in (None, ["x", "id"], ["day", "x"], ["day"]):
            expected = data.duplicated(subset=keys)
            assert duplicate_count(data, keys) == expected.sum()
            assert duplicate_count(data, keys, stop_at_first=True) == int(expected.any())


def test_cleaning_keeps_duplicates_and_operations_reject_ambiguous_keys(monkeypatch):
    frame = pd.DataFrame({"id": [1, 1, 1, 2], "day": pd.to_datetime(["2024-01-02"] * 4)})
    if bitmaps.library() is not None:
        monkeypatch.setattr(pd.DataFrame, "duplicated", lambda *_a, **_k: pytest.fail("use borrowed keys"))
    cleaned, actions = clean_frame(frame, date_candidates=["day"])
    pd.testing.assert_frame_equal(cleaned, frame)
    assert {"action": "duplicate_rows_found", "rows": 2, "kept": True} in actions
    with pytest.raises(ValueError, match="DATA_MERGE_MANY_TO_MANY_BLOCKED"):
        transforms._execute_merge(frame, {"keys": ["id", "day"]}, frame)
    with pytest.raises(ValueError, match="duplicate time keys"):
        transforms._execute_tsset(frame, {"time_column": "day", "panel_id_column": "id", "frequency": "D"})


@pytest.mark.parametrize("native", [True, False])
def test_complete_cases_match_joint_mask_and_keep_design_evidence(native, monkeypatch):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"x": [0., np.inf, np.nan, 1., np.nan],
                          "y": [0., 2., 1., np.nan, np.nan],
                          "id": range(5),
                          "extra": pd.array([1, None, 1, 1, 2], dtype="Int64")}, index=[3, 3, 3, 2, 2])
    for names in (["x", "y"], ["x", "id"], ["id"], ["x", "y", "extra"]):
        count = complete_case_count([frame[column] for column in names])
        assert count == int(frame[names].notna().all(axis=1).sum())
    findings = collect_design_findings(frame, modelled_columns=["x", "y", "id"], survey_design={"n_obs": 2},
                                       rows_before_cleaning=5)
    assert findings[0]["evidence"] == {"rows_before": 5, "rows_analysed": 2, "rows_dropped": 3, "share_dropped": 0.6}


def test_complete_cases_accept_empty_rows_and_reject_misaligned_columns():
    column = pd.Series([], dtype=float)
    assert complete_case_count([column, column]) == 0
    with pytest.raises(ValueError, match="aligned"):
        complete_case_count([pd.Series([1, 2]), pd.Series([2, 1], index=[1, 0])])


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
