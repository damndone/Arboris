import numpy as np
import pandas as pd
import pytest

from workbench.cleaning import clean_frame
from workbench.data_operations import transforms
from workbench.data_v2 import bitmaps, complete_case_count, duplicate_count, numeric_traits
from workbench.design_precheck import collect_design_findings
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
