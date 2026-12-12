import numpy as np
import pandas as pd

from workbench.canonical import sha256_canonical
from workbench.data_v2 import FiniteSeries, bitmaps, finite_series
from workbench.engine.packs.ets.input import ETSModelOptions, prepare_ets_input


def test_n108_finite_extent_ignores_edge_gaps_and_preserves_scale_extremes(monkeypatch):
    values = np.array([np.nan, -0., np.inf, -2., np.nan, 1e-100, -np.inf, np.nan])
    for reference in (False, True):
        if reference:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        assert finite_series(values) == FiniteSeries(3, 1, 6, 2, 2, 1, 1, 2., 1e-100)
        assert finite_series(values[::2]) == FiniteSeries(0, 4, 4, 4, 2, 0, 0, 0., np.inf)
        assert finite_series(values[:2]) == FiniteSeries(1, 1, 2, 2, 0, 1, 0, 0., np.inf)
        assert finite_series(values[:0]).count == 0


def test_n108_ets_uses_the_legacy_fingerprint_after_trimming_only_edges():
    values = [0., -0., 3.4, 2., 1., 12., 0.01, 1e-9, 6., 5., 8., 10.]
    options = ETSModelOptions.from_dict({"time_column": "date", "value_column": "y", "error": "add",
                                         "trend": "add", "seasonal": None})
    frame = pd.DataFrame({"date": pd.date_range("2020-01-01", periods=14), "y": [np.nan, *values, np.inf]})
    sample = prepare_ets_input(frame.iloc[::-1], options)
    assert sample.sample_fingerprint == sha256_canonical({
        "endog": "y", "time": "date", "first_timestamp": str(frame.date.iloc[1]),
        "last_timestamp": str(frame.date.iloc[-2]), "n_obs": len(values), "values": values,
    })
    assert sample.endog.tobytes() == np.array(values).tobytes()


def test_n109_calendar_gaps_use_raw_intervals_before_display_rounding():
    from workbench.contracts.model.arma_garch import ArmaGarchAnalysisContract
    from workbench.engine.packs.arma_garch.input import audit_time_value_input

    def audit(times, semantics):
        contract = ArmaGarchAnalysisContract.from_dict({
            "dataset_ref": "dataset:test:1", "time_column": "t", "value_column": "y",
            "time_index_semantics": semantics, "transform": "level", "transform_confirmed": True,
            "validation": {},
        })
        return audit_time_value_input(pd.DataFrame({"t": times, "y": np.arange(len(times))}), contract)

    regular = audit(pd.to_datetime([0, 1, 4, 7, 9], unit="s"), "regular_calendar")
    assert regular.time_index.internal_gap_count == 5
    irregular = audit(pd.to_datetime([0, 10000000, 20000001, 30000001], unit="s"), "regular_calendar")
    assert irregular.time_index.internal_gap_count == 0
    assert irregular.time_index.adjacent_delta_distribution == {"1e+07s": 3}
    zeros = audit([0., -0., 0., -0.], "observation_order")
    assert zeros.time_index.adjacent_delta_distribution == {"-0": 2, "0": 1}
