from __future__ import annotations

import pandas as pd
import pytest

from tests.operation_request_fixtures import post_project, post_csv_run, fetch_run
from workbench.artifacts import read_json
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


def _frame() -> pd.DataFrame:
    import numpy as np

    rng = np.random.default_rng(11)
    before = rng.normal(10.0, 2.0, 120)
    return pd.DataFrame({
        "before": before.round(4),
        "after": (before + rng.normal(1.5, 1.0, 120)).round(4),
        "score": (0.4 * before + rng.normal(0.0, 1.0, 120)).round(4),
    })


def _run(tmp_path, name, **kwargs):
    source = tmp_path / f"{name}.csv"
    _frame().to_csv(source, index=False)
    project = create_project(tmp_path, name)
    outcome = run_workflow(
        project.root, [source], mode="auto", y="score", x=["before"], **kwargs
    )
    return project.root / "runs" / outcome["run_id"], outcome


def _evidence(run_root):
    path = run_root / "statistical_tests" / "evidence.json"
    return read_json(path)["results"] if path.exists() else []


def test_declared_pairs_produce_paired_tests_in_an_ordinary_run(tmp_path) -> None:
    """Deliverable 14 asks for paired tests in the user-reachable packet."""
    run_root, outcome = _run(
        tmp_path, "paired", statistical_tests={"paired_columns": [["before", "after"]]}
    )
    assert outcome["status"] == "completed", outcome
    kinds = {row["test_type"] for row in _evidence(run_root)}
    assert "paired_t_test" in kinds, kinds
    assert "wilcoxon_signed_rank" in kinds, kinds
    inputs = read_json(run_root / "run_inputs.json")
    for form in (inputs["form"], inputs["executable_payload"]["form"]):
        assert form.get("statistical_tests") == {"paired_columns": [["before", "after"]]}, "Retain declared tests for reruns"


def test_rerun_declarations_preserve_typed_tests_and_column_boundaries():
    from workbench.services.run_service import merge_form_overrides, parse_column_selector

    patch = {"x": ["Sales, USD", "Area"], "statistical_tests": {"reference_means": {"Area": 5}}}
    merged = merge_form_overrides({}, patch)
    assert merged["statistical_tests"] == patch["statistical_tests"], "Keep rerun tests as a structured request"
    assert parse_column_selector(merged["x"]) == patch["x"], "Retain comma-containing names"


def test_statistical_declarations_refuse_secret_keys_before_any_direct_run_is_created(tmp_path):
    from workbench.model_options import ModelOptionsError
    root = create_project(tmp_path, "demo").root
    src = tmp_path / "s.csv"
    _frame().rename(columns={"score": "token_count"}).to_csv(src, index=False)
    with pytest.raises(ModelOptionsError) as error:
        run_workflow(root, [src], mode="auto", y="token_count", x=["before"],
                     statistical_tests={"reference_means": {"token_count": 1.0}})
    assert error.value.code == "MODEL_OPTIONS_SECRET_KEY_FORBIDDEN"
    assert not list(root.glob("runs/*/run_inputs.json")), "Apply the shared redaction guard before creating a broken rerun"


def test_declared_reference_mean_produces_a_one_sample_test(tmp_path) -> None:
    run_root, outcome = _run(
        tmp_path, "onesample", statistical_tests={"reference_means": {"score": 6.0}}
    )
    assert outcome["status"] == "completed", outcome
    rows = [row for row in _evidence(run_root) if row["test_type"] == "one_sample_t_test"]
    assert rows, {row["test_type"] for row in _evidence(run_root)}
    assert rows[0]["test_id"] == "one_sample_t_test:score"


def test_pairing_is_never_guessed_from_column_order(tmp_path) -> None:
    """A malformed pair must fail closed with an actionable code, not be guessed."""
    from workbench.orchestrator._errors import WorkflowValidationError

    with pytest.raises(WorkflowValidationError) as error:
        _run(tmp_path, "guess", statistical_tests={"paired_columns": [["before"]]})

    assert error.value.error_code == "STATISTICAL_TESTS_PAIR_INVALID"
    assert "never inferred from column" in str(error.value)


def test_absent_reference_column_fails_closed(tmp_path) -> None:
    from workbench.orchestrator._errors import WorkflowValidationError

    with pytest.raises(WorkflowValidationError) as error:
        _run(tmp_path, "absent", statistical_tests={"reference_means": {"nope": 1.0}})

    assert error.value.error_code == "STATISTICAL_TESTS_REFERENCE_MEAN_INVALID"


def test_http_run_accepts_declared_paired_columns(tmp_path) -> None:
    """The declaration has to be reachable from the API, not only in-process."""
    import io
    import time

    from fastapi.testclient import TestClient

    from workbench.app import app

    client = TestClient(app)
    root = post_project(client, tmp_path, "paired-http").json()["project_root"]
    response = post_csv_run(client, {
        "project_root": root,
        "mode": "auto",
        "model_type": "ols",
        "y": "score",
        "x": "before",
        "statistical_tests": '{"paired_columns": [["before", "after"]]}',
    }, "paired.csv", io.BytesIO(_frame().to_csv(index=False).encode()))
    assert response.status_code == 200, response.text
    run_id = response.json()["run_id"]
    for _ in range(200):
        detail = fetch_run(client, run_id, root).json()
        if detail.get("status") in {"completed", "failed", "blocked", "partial"}:
            break
        time.sleep(0.1)
    assert detail["status"] == "completed", detail

    kinds = {row["test_type"] for row in detail["statistical_evidence"]["results"]}
    assert "paired_t_test" in kinds, kinds
    assert "wilcoxon_signed_rank" in kinds, kinds
