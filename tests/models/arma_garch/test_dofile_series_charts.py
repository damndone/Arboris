"""Do-file series plots that had data but no chart artifact.

The reference plots four series the pack computed and then never emitted:

    tsline ht                 // conditional VARIANCE h_t, not sqrt(h_t)
    tsline zG                 // standardized residuals z_t
    tsline z2G                // standardized squared residuals z_t^2
    tsline e2_arma            // mean-model squared residuals e_t^2

An earlier audit recorded these as covered because their *correlograms* were
emitted; the series themselves were not. Only `ts.chart.residual_series`
(e_t) and `ts.chart.conditional_volatility` (sd_t) existed.
"""

from __future__ import annotations

from pathlib import Path

from tests.models.arma_garch.test_dofile_insample_charts import _run as run_charts


def _run(tmp_path: Path):
    _, records, payload = run_charts(tmp_path, seed=20260721, upload_hash="e" * 64)
    return records, payload


def test_conditional_variance_is_emitted_separately_from_volatility(tmp_path: Path) -> None:
    """`tsline ht` plots h_t. Squaring sd_t in the UI would be the caller
    re-deriving a quantity the model already produced."""

    records, payload = _run(tmp_path)

    assert "ts.chart.conditional_variance" in records
    rows = payload("ts.chart.conditional_variance")["rows"]
    assert rows
    volatility = {r["row_id"]: r["conditional_volatility"] for r in payload("ts.chart.conditional_volatility")["rows"]}
    for row in rows[:5]:
        assert row["conditional_variance"] > 0.0
        # h_t and sd_t are the same object seen twice; they must agree.
        assert row["conditional_variance"] == pytest.approx(volatility[row["row_id"]] ** 2)


def test_standardized_residual_series_is_emitted(tmp_path: Path) -> None:
    records, payload = _run(tmp_path)

    assert "ts.chart.standardized_residual_series" in records
    rows = payload("ts.chart.standardized_residual_series")["rows"]
    assert rows
    for row in rows[:5]:
        assert isinstance(row["standardized_residual"], float)
        assert row["row_id"]


def test_squared_standardized_residual_series_is_emitted(tmp_path: Path) -> None:
    """The Do-file plots z_t^2 to show whether GARCH removed the clustering."""

    records, payload = _run(tmp_path)

    assert "ts.chart.squared_standardized_residual_series" in records
    rows = payload("ts.chart.squared_standardized_residual_series")["rows"]
    z_rows = payload("ts.chart.standardized_residual_series")["rows"]
    assert len(rows) == len(z_rows)
    for squared, plain in zip(rows[:5], z_rows[:5]):
        assert squared["squared_standardized_residual"] == pytest.approx(
            plain["standardized_residual"] ** 2
        )


def test_squared_residual_series_is_emitted(tmp_path: Path) -> None:
    """Only the squared-residual *correlogram* existed; the series did not."""

    records, payload = _run(tmp_path)

    assert "ts.chart.squared_residual_series" in records
    rows = payload("ts.chart.squared_residual_series")["rows"]
    plain = payload("ts.chart.residual_series")["rows"]
    assert len(rows) == len(plain)
    for squared, source in zip(rows[:5], plain[:5]):
        assert squared["position"] == source["position"]
        assert squared["value"] == pytest.approx(source["value"] ** 2)


def test_the_new_series_charts_are_required_artifacts(tmp_path: Path) -> None:
    from workbench.engine.packs.arma_garch.runner import (
        _NODE_BY_ARTIFACT,
        _REQUIRED_LOGICAL_ARTIFACTS,
    )

    for artifact_id in (
        "ts.chart.conditional_variance",
        "ts.chart.standardized_residual_series",
        "ts.chart.squared_standardized_residual_series",
        "ts.chart.squared_residual_series",
    ):
        assert artifact_id in _REQUIRED_LOGICAL_ARTIFACTS
        # A required artifact with no owning node cannot be attributed on the graph.
        assert artifact_id in _NODE_BY_ARTIFACT


import pytest  # noqa: E402  (imported late so the module docstring leads)
