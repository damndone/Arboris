from __future__ import annotations

from pathlib import Path

from tests.test_cli_params import _invoke


def test_cli_run_passes_imputation_json_to_workflow(tmp_path: Path, monkeypatch):
    captured = _invoke(monkeypatch, tmp_path, ["--imputation", '{"method":"mice"}'])
    assert captured["imputation"] == {"method": "mice"}
