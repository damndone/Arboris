from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, complete_case_mask
from workbench.engine.packs.v186_model_families import runtime


def test_n87_model_families_keep_physical_rows_and_exact_sample_order(monkeypatch):
    source = pd.DataFrame({
        "y": np.arange(27, dtype=float), "x": np.arange(27, dtype=float), "event": np.arange(27) % 2,
        "label": pd.array(["a"] * 26 + [None], dtype="string"), "unused": np.nan,
    }, index=np.arange(27) // 2)
    source.iloc[4, 0] = source.iloc[5, 1] = np.nan
    ctx = SimpleNamespace(data=SimpleNamespace(frame=source))
    for fallback in (False, True):
        if fallback:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        for extra in ([], ["event", "label", "x"]):
            names = list(dict.fromkeys(["y", "x", *extra]))
            selected, target, exog, keep = runtime._frame(ctx, "y", ["x"], extra)
            expected = source[names].dropna()
            np.testing.assert_array_equal(keep, source[names].notna().all(axis=1))
            pd.testing.assert_frame_equal(selected, expected, check_exact=True)
            pd.testing.assert_series_equal(target, expected.y, check_exact=True)
            pd.testing.assert_frame_equal(exog, expected[["x"]], check_exact=True)
    assert complete_case_mask(source[["event"]]).all()
    assert not complete_case_mask(source.iloc[:0]).size
    with pytest.raises(ValueError, match="TOO_SMALL"):
        runtime._frame(ctx, "y", ["x"], ["unused"])


def test_n88_cox_curves_keep_sorted_group_labels_and_delayed_entry_order(monkeypatch):
    duration = np.tile([3., 2., 5.], 16)
    status = np.repeat([1, 0, 1], 16)
    entry = np.tile([0., 1., 1.], 16)
    for group in [
        np.tile([0., -0., *range(14)], 3), np.tile(np.arange(16, dtype=np.uint64) + 2**62, 3),
        np.tile([f"label{i}" for i in range(16)], 3).astype(object),
    ]:
        levels = np.unique(group)
        expected = []
        for label in levels:
            mask = group == label
            curve = runtime._survival_curve(duration[mask], status[mask], entry=entry[mask])
            expected.extend(dict(row, group=str(label)) for row in curve)
        assert runtime._survival_curve(duration, status, group, entry, levels) == expected
        with monkeypatch.context() as patch:
            patch.setattr(bitmaps, "library", lambda: None)
            assert runtime._survival_curve(duration, status, group, entry) == expected
