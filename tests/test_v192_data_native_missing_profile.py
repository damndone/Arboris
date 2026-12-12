from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, missing_profile
from workbench.engine.packs.missing_data.diagnostics import diagnose_missingness


def test_n84_missing_union_and_patterns_match_mixed_columns_across_byte_boundaries(monkeypatch):
    data = np.arange(5 * 17, dtype=float).reshape(5, 17)
    data[[0, 1, 1, 2, 2], [0, 7, 8, 15, 16]] = np.nan
    data[3, 4] = np.inf
    frame = pd.DataFrame(data[::-1], columns=[f"x{i:02}" for i in range(17)])
    frame["label"] = pd.Series(["a", pd.NA, "b", "a", "a"], dtype="string")
    frame["value"] = pd.Series([1, 2, 3, pd.NA, 2], dtype="Int64")
    frame.index = [2, 2, 3, 0, 2]
    names = sorted(frame)
    mask = frame[names].isna().to_numpy()
    counts = {k: int(v) for k, v in frame.isna().sum().items() if v}
    expected = sorted("".join("1" if x else "0" for x in row) for row in mask)
    monkeypatch.setattr(pd.DataFrame, "itertuples", lambda *_a, **_k: pytest.fail("Pack joint patterns before counting"))
    for fallback in (False, True):
        if fallback:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        missing, excluded = missing_profile(frame, names)
        assert missing == counts
        np.testing.assert_array_equal(excluded, mask.any(axis=1))
        _, packed = missing_profile(frame, names, patterns=True)
        np.testing.assert_array_equal(packed, np.packbits(mask, axis=1))
        result = diagnose_missingness(frame)
        assert result["complete_case_count"] == 1
        assert [p["pattern"] for p in result["joint_patterns"] for _ in range(p["count"])] == expected


def test_n84_empty_shapes_and_native_errors_keep_their_meaning(monkeypatch):
    for frame in (pd.DataFrame(index=[2, 3]), pd.DataFrame({"x": np.empty(0)})):
        result = diagnose_missingness(frame)
        assert result["joint_patterns"] == [] and result["complete_case_count"] == len(frame)
    broken = SimpleNamespace(arboris_data_mark_missing=lambda *_: -1)
    monkeypatch.setattr(bitmaps, "library", lambda: broken)
    with pytest.raises(RuntimeError, match="missing profile"):
        diagnose_missingness(pd.DataFrame({"x": [1.0]}))


def test_n85_mixed_effects_use_the_same_complete_rows_for_provenance_and_exclusions():
    from workbench.engine.packs.linear_mixed_effects.input import prepare_lmm_input

    frame = pd.DataFrame({
        "id": np.repeat([100, 23, 44, 1], 3), "time": np.tile([1, 2, 3], 4),
        "arm": pd.Series(["A"] * 6 + ["B"] * 6, dtype="string"),
        "y": np.arange(12, dtype=float), "x": np.arange(12, dtype=float), "extra": np.nan,
    })
    frame.loc[0, ["y", "x"]] = np.nan
    frame.loc[7, "arm"] = pd.NA
    frame.index = [1, 1, 1, 2, 3, 4, 5, 5, 5, 6, 6, 6]
    options = dict(subject_id="id", time="time", group="arm", fit_method="reml", random_slope=True)
    prepared = prepare_lmm_input(frame, outcome="y", controls=["x"], options=options)
    assert prepared.exclusion_counts == {"y": 1, "x": 1, "arm": 1}
    assert tuple(prepared.source_row_positions) == (1, 2, 3, 4, 5, 6, 8, 9, 10, 11)
    pd.testing.assert_frame_equal(prepared.frame, frame.dropna(subset=["y", "x", "arm", "time"]))


def test_n86_treatment_drops_joint_exclusions_once_and_still_requires_both_binary_levels():
    from workbench.engine.packs.treatment_effects import TreatmentEffectsError
    from tests.test_treatment_effects_pack import _fit, _frame

    frame, _ = _frame(104, 5)
    frame.iloc[1, 0] = frame.iloc[2, 0] = frame.iloc[2, 1] = frame.iloc[3, 2] = np.nan
    frame.index = np.arange(len(frame)) // 2
    result = _fit(frame, "ATE")
    report = result["result"].pop("missing_rows")
    assert report == {"rows_total": 104, "rows_used": 101, "missing_by_column": {"t": 2, "y": 1, "x": 1}}
    assert result == _fit(frame.dropna(), "ATE")
    for invalid, spelling in [([-0.0, 0.0], "[-0.0]"), ([1.0], "[1.0]"), ([0.0, 2.0], "[0.0, 2.0]")]:
        with pytest.raises(TreatmentEffectsError) as exc:
            _fit(frame.assign(t=np.resize(invalid, len(frame))), "ATT")
        assert exc.value.reason_code == "TREATMENT_EFFECTS_TREATMENT" and str(exc.value).endswith(spelling)
