"""A native completion companion binds the complete model packet the reader opens."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from workbench.agent.completion import _Products
from workbench.artifacts import read_json, write_json
from workbench.canonical import sha256_canonical
from workbench.contracts.model.result_versions import VERSIONS_KEY
from workbench.orchestrator import run_workflow
from workbench.postestimation.core import PostestimationRefusal
from workbench.projects import create_project
from workbench.services.iv_ar import compute_ar

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(("family", "source", "options"), [
    ("survival_cox", "v186_families/families.csv", {
        "y": "duration", "x": ["x1", "grp"], "model_options": {"event_column": "event"},
    }),
    ("panel_ols", "admission/panel_ols/data.csv", {
        "y": "y", "x": ["x1"], "entity_col": "g", "time_col": "time",
    }),
    ("did", "admission/did/data.csv", {
        "y": "y", "x": [], "entity_col": "g", "time_col": "time",
        "did_mode": "cohort", "did_cohort_col": "first_treat",
    }),
    ("iv_2sls", "admission/iv_2sls/data.csv", {
        "y": "y", "x": ["x1"], "iv_endog": ["xe"], "iv_instruments": ["z"],
    }),
])
def test_native_completion_binds_full_versioned_and_legacy_packets(tmp_path, family, source, options):
    project = create_project(tmp_path, family).root
    model_id = family + "_1"

    def fit(engine):
        run = run_workflow(project, [FIXTURES / source], mode="auto", model_type=family, **engine, **options)
        assert run["status"] == "completed", run
        root = project / "runs" / run["run_id"]
        path = root / "model_results" / f"{model_id}.json"
        model = read_json(path)
        companion = read_json(path.with_suffix(".completion.json"))
        assert companion["model_payload_sha256"] == sha256_canonical(model)
        ref = {"run_id": run["run_id"], "artifact_id": model_id}
        reader = _Products(project)
        assert reader.model(ref, reader.load(ref)) is not None
        return root, path, model, companion, ref

    _, _, legacy, _, _ = fit({"estimation_engine": "v1"})
    assert VERSIONS_KEY not in legacy
    root, path, current, companion, ref = fit({})
    assert current[VERSIONS_KEY] == read_json(root / "run_inputs.json")[VERSIONS_KEY][model_id]
    if current[VERSIONS_KEY]["numerical_engine_version"] == "v1":
        assert {key: value for key, value in current.items() if key != VERSIONS_KEY} == legacy

    # Even a re-registered packet must still match the independent companion.
    current[VERSIONS_KEY]["inference_policy_version"] = "changed"
    write_json(path, current)
    index_path = root / "artifacts_index.json"
    index = read_json(index_path)
    next(entry for entry in index["artifacts"] if entry["artifact_id"] == model_id)["sha256"] = (
        hashlib.sha256(path.read_bytes()).hexdigest()
    )
    write_json(index_path, index)
    reader = _Products(project)
    changed = reader.load(ref)
    assert changed is not None
    assert reader.model(ref, changed) is None
    if family == "iv_2sls":
        with pytest.raises(PostestimationRefusal, match="IV_AR_BINDING_UNVERIFIED"):
            compute_ar(root, model_id, companion["source"], None)
