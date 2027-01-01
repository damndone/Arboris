"""The provider preview describes exactly the plotted values, not individual panel members."""
import json

import pandas as pd
import pytest

from workbench import visualization as charts
from workbench.artifacts import sha256_file
from workbench.figure_context import _mean_series, _time_trend_payload


@pytest.mark.parametrize("repeated", [True, False])
def test_trend_points_match_the_bounded_packet(tmp_path, monkeypatch, repeated):
    frame = pd.DataFrame({"date": [3, 1, 2], "amount": [12., 10., 20.]})
    if repeated:
        frame = pd.concat([frame, pd.DataFrame({"date": [3, 1, 1], "amount": [24., 14., None]})])
    frame.to_parquet(tmp_path / "data.parquet", index=False)
    (tmp_path / "run_inputs.json").write_text(json.dumps({"form": {"time_col": "date"}}))
    captured = []

    def capture(fig, *args, **kwargs):
        ax = fig.axes[0]
        captured.append((ax.lines[0].get_xydata().tolist(), ax.get_ylabel()))
        fig.savefig(tmp_path / "trend.png", **kwargs)
        charts.plt.close(fig)

    monkeypatch.setattr(charts, "_save", capture)
    charts._plot_time_trend(frame, ["amount"], "date", tmp_path, tmp_path, {})
    points, ylabel = captured[0]
    assert points == ([[1, 12], [2, 20], [3, 18]] if repeated else [[1, 10], [2, 20], [3, 12]])
    assert ("mean" in ylabel.lower()) == repeated
    figure = {"path": "trend.png", "sha256": sha256_file(tmp_path / "trend.png")}
    source = {"path": "data.parquet", "sha256": sha256_file(tmp_path / "data.parquet")}
    payload = _time_trend_payload(tmp_path, source, mean_series=_mean_series(tmp_path, figure))
    rows = payload["rows"]["observations"]["rows"]
    assert [[r["date"], r["amount"]] for r in rows] == points
    assert payload["row_count_total"] == 3
    if repeated:
        assert payload["aggregation"] == "mean"
        assert payload["source_row_count"] == len(frame)
