import numpy as np
import pandas as pd
import pytest

from workbench import network_analysis
from workbench.engine.packs import survival_analysis as survival


def test_n82_typed_labels_retain_scalar_identity_and_float_spelling(monkeypatch):
    for series in [
        pd.Series([0.0, -0.0, 0.1, 0.1], dtype=np.float16),
        pd.Series([-0.0, 0.0, -0.0, 0.1], dtype=np.float32),
        pd.Series([0.1, 0.0, 0.1, -0.0], dtype="Float32"),
        pd.Series([2**63 + 1, 2**63, 2**63 + 1], dtype="UInt64"),
        pd.Series([False, True, True]),
        pd.Series(["B", "A", "B"], dtype="string"),
        pd.Series([1, True, 1.0, "1", -0.0, 0.0, 1], dtype=object),
    ]:
        expected = [(type(v).__name__, repr(v)) for v in series.tolist()]
        keys = sorted(set(expected))
        index, labels = survival._group_values(series.to_frame("group"), "group", len(series))
        assert [(type(v).__name__, repr(v)) for v in labels] == keys
        assert np.array_equal(index, [keys.index(key) for key in expected])
        codes, levels = network_analysis._edge_labels(series)
        assert [levels[code] for code in codes] == list(map(str, series))

    repeated = pd.DataFrame({"group": [0.0, 0.0, -0.0, 0.0]})
    calls = []
    original = survival._label_key
    monkeypatch.setattr(survival, "_label_key", lambda value: calls.append(value) or original(value))
    survival._group_values(repeated, "group", len(repeated))
    assert len(calls) == 2, "Format each distinct typed label just once"


def test_n82_group_refusal_order_checks_missing_before_infinity_and_capacity():
    labels = np.arange(survival.MAX_SURVIVAL_GROUPS + 1, dtype=float)
    for tail, reason in [
        ([np.inf, np.nan], "SURVIVAL_GROUP_MISSING"),
        ([np.inf], "SURVIVAL_NONFINITE_INPUT"),
        ([], "SURVIVAL_TOO_MANY_GROUPS"),
    ]:
        frame = pd.DataFrame({"group": np.r_[labels, tail]})
        with pytest.raises(survival.SurvivalAnalysisPackError) as exc:
            survival._group_values(frame, "group", len(frame))
        assert exc.value.reason_code == reason


def test_n83_survival_partitions_keep_ties_and_input_order_with_or_without_native(monkeypatch):
    from workbench.data_v2 import bitmaps

    frame = pd.DataFrame({
        "duration": [5, 2, 3, 2, 3, 5], "event": [0, 1, 1, 0, 1, 1],
        "group": ["B", "A", "A", "C", "B", "C"],
    }, index=[4, 2, 1, 1, 8, 0])
    for fallback in (False, True):
        if fallback:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        prepared = survival._prepare_input(
            frame, duration_column="duration", event_column="event", entry_column=None, group_column="group",
        )
        np.testing.assert_array_equal(prepared.group_rows, [[1, 2], [0, 4], [3, 5]])
        times, risk, events = survival._preaggregate_log_rank_tables(prepared)
        np.testing.assert_array_equal(times, [2, 3, 5])
        np.testing.assert_array_equal(risk, [[2, 2, 2], [1, 2, 1], [0, 1, 1]])
        np.testing.assert_array_equal(events, [[1, 0, 0], [1, 1, 0], [0, 0, 1]])
