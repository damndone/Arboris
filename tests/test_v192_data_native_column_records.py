import math

import numpy as np
import pandas as pd
import pytest

from workbench import native_io


def test_n96_column_records_preserve_output_types_nulls_shape_and_order(monkeypatch):
    values = np.resize([np.inf, -0., np.nan, -1.25], 4097)[::-1]
    ids = np.arange(4097, dtype=np.int64) + 2**61
    columns = {"name": "B", "x": values, "id": ids, "label": ["x", "y"] * 2048 + [None]}
    for fallback in (False, True):
        if fallback:
            monkeypatch.setattr(native_io, "module", lambda: None)
        rows = native_io.column_records(columns, null_nonfinite=True)
        assert len(rows) == 4097 and list(rows[0]) == list(columns)
        assert rows[-1] == {"name": "B", "x": None, "id": 2**61 + 4096, "label": None}
        assert type(rows[1]["id"]) is int and type(rows[1]["x"]) is float
        assert math.copysign(1., rows[3]["x"]) == -1. and rows[2]["x"] is None
        assert native_io.column_records({"x": np.empty(0), "name": "A"}) == []
        with pytest.raises(ValueError, match="vectors"):
            native_io.column_records({"x": values, "y": np.empty(1)})
        with pytest.raises(ValueError, match="vectors"):
            native_io.column_records({"x": np.ones((3, 1))})


def test_n97_chart_fields_follow_declared_estimation_rows_through_gaps(monkeypatch):
    from types import SimpleNamespace
    from workbench.engine.packs.arma_garch import runner

    frame = pd.DataFrame({
        runner.ROW_ID_COLUMN: ["x", "y", "z", "w"], runner.PARSED_TIME_COLUMN: [1., 2., 3., 4.],
        runner.PARSED_VALUE_COLUMN: [1., -2., 0., 4.], runner.TRANSFORMED_VALUE_COLUMN: [0., -3., 2., 4.],
    }, index=[1, 1, 0, 2])
    conditional = {"volatility": [None, .2, .3, .4], "variance": [None, np.inf, .09, .16],
                   "standardized_residual": [1, "bad", -3.], "mean": [1., 2., 3.], "residual": [-1., 1., 0.]}
    monkeypatch.setattr(pd.DataFrame, "iterrows", lambda *_: pytest.fail("Read declared columns directly"))
    result = runner._chart_payloads(
        transformed=frame, split=SimpleNamespace(estimation_view=frame.iloc[:3]), conditional_series=conditional,
        mean_diagnostics={}, final_diagnostics={}, rolling={}, comparison={}, final_spec={},
    )
    assert result["ts.chart.conditional_variance"]["rows"] == [{"row_id": "z", "time": "3", "conditional_variance": .09}]
    assert [r["row_id"] for r in result["ts.chart.conditional_volatility"]["rows"]] == ["x", "y", "z"]
    assert [r["row_id"] for r in result["ts.chart.standardized_residual_series"]["rows"]] == ["x", "z"]
    assert [r["row_id"] for r in result["ts.chart.in_sample_interval_comparison"]["rows"]] == ["y", "z"]


def test_n98_transform_profiles_use_numeric_arrays_and_reuse_the_default_adf(monkeypatch):
    from workbench.engine.packs.arma_garch import transforms
    from tests.models.arma_garch.test_dofile_adf_variants import _view

    calls = []
    original = transforms.adfuller

    def counted(values, **kwargs):
        calls.append((kwargs.get("regression", "c"), kwargs.get("autolag")))
        return original(values, **kwargs)

    monkeypatch.setattr(transforms, "adfuller", counted)
    monkeypatch.setattr(transforms, "apply_transform", lambda *_: pytest.fail("Attach lineage only to the selected transform"))
    profiles = transforms.build_transform_profiles(_view(n=42))
    assert calls.count(("c", "AIC")) == len(profiles), "Reuse the identical constant ADF for each profile"
    for profile in profiles.values():
        default = next(v for v in profile.adf_variants if v["regression"] == "c" and v["lags"] is None)
        assert (profile.adf_statistic, profile.adf_p_value) == (default["statistic"], default["p_value"])


def test_probability_outputs_keep_declared_labels_and_do_not_scan_per_cell():
    from workbench.engine.packs.v186_model_families.runtime import _ordinal_probability_rows, _probability_columns

    labels = ["mid", "low", "high"]
    values = np.array([[.5, .2, .3], [-0., np.inf, np.nan]])
    columns = _probability_columns(values, labels)
    assert all(np.shares_memory(column, values) for column in columns.values())
    assert [columns[label][0] for label in sorted(labels)] == [.3, .2, .5]
    rows = _ordinal_probability_rows(values, labels)
    assert list(rows[0]["probabilities"]) == labels
    assert rows[1] == {"row": 1, "probabilities": {"mid": -0., "low": None, "high": None}}
    assert math.copysign(1., rows[1]["probabilities"]["mid"]) == -1.
