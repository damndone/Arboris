from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from workbench.cli import app


def invoke_run(monkeypatch, tmp_path: Path, extra_args: list[str], *, commit=True):
    """The keyword arguments `workbench run` hands the workflow.

    The CLI submits through the same run service as POST /runs (v1.8.12), so
    the seam is the service's workflow call, after the form is parsed.
    """
    captured: dict[str, object] = {}
    run_ids = []

    def fake_run_workflow(*_args, **kwargs):
        run_ids.append(_args[1])
        captured.update(kwargs)
        receipt = {"run_id": _args[1], "status": "completed"}
        if commit:
            path = _args[0] / "run_manifest.json"
            path.write_text(json.dumps({**json.loads(path.read_text()), **receipt}))
        return receipt

    import workbench.cli as cli_module
    import workbench.services.run_service as run_service

    monkeypatch.setattr(run_service, "_run_workflow", fake_run_workflow)
    monkeypatch.setattr(cli_module, "_lineage_url", lambda root, run_id: f"http://example/runs/{run_id}")

    CliRunner().invoke(app, ["create", str(tmp_path), "proj"])
    project = tmp_path / "proj"
    data = tmp_path / "data.csv"
    data.write_text("y,x\n1,2\n3,4\n", encoding="utf-8")

    result = CliRunner().invoke(
        app, ["run", str(project), str(data), "y", "--x", "x", *extra_args]
    )
    if not commit:
        assert result.exit_code == 1 and "interrupted" in result.output, result.output
    else:
        assert result.exit_code == 0, result.output
    assert len(run_ids) == 1
    return captured, result, run_ids[0]


def _invoke(monkeypatch, tmp_path: Path, extra_args: list[str], *, commit=True):
    return invoke_run(monkeypatch, tmp_path, extra_args, commit=commit)[0]


def test_cli_does_not_accept_a_completed_notification_without_a_saved_result(tmp_path, monkeypatch):
    _invoke(monkeypatch, tmp_path, [], commit=False)


def test_cli_passes_panel_params(tmp_path: Path, monkeypatch):
    captured = _invoke(
        monkeypatch, tmp_path,
        ["--model-type", "panel_ols", "--entity-col", "firm", "--time-col", "year"],
    )
    assert captured["entity_col"] == "firm"
    assert captured["time_col"] == "year"


def test_cli_passes_iv_params(tmp_path: Path, monkeypatch):
    captured = _invoke(
        monkeypatch, tmp_path,
        ["--iv-endog", "educ", "--iv-instruments", "nearc4", "--iv-instruments", "age"],
    )
    assert captured["iv_endog"] == ["educ"]
    assert captured["iv_instruments"] == ["nearc4", "age"]


def test_cli_passes_did_params(tmp_path: Path, monkeypatch):
    captured = _invoke(
        monkeypatch, tmp_path,
        ["--model-type", "did", "--did-mode", "twfe",
         "--did-cohort-col", "g", "--did-treat-col", "d", "--did-post-col", "post"],
    )
    assert captured["did_mode"] == "twfe"
    assert captured["did_cohort_col"] == "g"
    assert captured["did_treat_col"] == "d"
    assert captured["did_post_col"] == "post"


def test_cli_passes_cs_and_honest_params(tmp_path: Path, monkeypatch):
    captured = _invoke(
        monkeypatch, tmp_path,
        ["--model-type", "did", "--did-mode", "cs",
         "--cs-control-group", "notyettreated", "--cs-est-method", "dr",
         "--cs-base-period", "universal", "--cs-cluster-var", "state",
         "--cs-anticipation", "1", "--honest-did"],
    )
    assert captured["cs_control_group"] == "notyettreated"
    assert captured["cs_est_method"] == "dr"
    assert captured["cs_base_period"] == "universal"
    assert captured["cs_cluster_var"] == "state"
    assert captured["cs_anticipation"] == 1
    assert captured["honest_did"] is True


def test_cli_passes_prediction_params(tmp_path: Path, monkeypatch):
    captured = _invoke(
        monkeypatch, tmp_path,
        ["--prediction-model-type", "prediction_lasso",
         "--prediction-cv-folds", "5",
         "--prediction-sampling-method", "smote"],
    )
    assert captured["prediction_model_type"] == "prediction_lasso"
    assert captured["prediction_cv_folds"] == 5
    assert captured["prediction_sampling_method"] == "smote"


def test_cli_defaults_pin_back_compat(tmp_path: Path, monkeypatch):
    """No new flags → engine defaults, so old invocations don't accidentally
    enter panel/IV/DID/prediction paths."""
    captured = _invoke(monkeypatch, tmp_path, [])
    assert captured["entity_col"] == ""
    assert captured["time_col"] == ""
    assert captured["covariance"] == "hc3"
    assert not captured["iv_endog"]
    assert not captured["iv_instruments"]
    assert captured["did_mode"] == ""
    assert captured["did_cohort_col"] == ""
    assert captured["cs_anticipation"] == 0
    assert captured["honest_did"] is False
    assert captured["prediction_model_type"] == ""
    assert captured["prediction_cv_folds"] == 0
    assert captured["prediction_sampling_method"] == ""
