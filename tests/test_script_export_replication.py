"""A downloaded mixed native/sidecar bundle must execute on its own data."""
import io
import json
from pathlib import Path
import re
import zipfile
import pytest
from fastapi.testclient import TestClient
import native_runner
from workbench.agent.workflow import WorkflowExecutor, compile_workflow
from workbench.agent.workflow_runtime import build_workflow_step_executor
from workbench.app import app
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
import hashlib
import subprocess
import sys
from test_script_export_discrete_change import binary_fit


@pytest.fixture(scope="module")
def saved_contrast(tmp_path_factory):
    project = create_project(tmp_path_factory.mktemp("native-snapshot"), "fit").root
    source = Path(__file__).parent / "fixtures/postestimation/data.csv"
    fit = run_workflow(project, [source], mode="auto", model_type="ols", y="y", x=["x1", "x2"])
    assert fit["status"] == "completed", fit
    run_id = fit["run_id"]
    draft = compile_workflow(
        workflow_id="wf-script-native-parent-level90",
        target={"run_id": run_id, "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"},
        preconditions={"context_version": "node-operation-context/v1",
                       "context_fingerprint": "sha256:script-level90", "active_head_run_id": run_id,
                       "owner_resolution": "single_candidate"},
        available_columns=["y", "x1", "x2"],
        steps=[{"step_id": "contrast", "operation_id": "postestimation.lincom",
                "spec": {"model_ref": "model:ols_1", "terms": {"x1": 1}, "level": 0.9}}],
    )
    state = WorkflowExecutor(project).execute(draft, build_workflow_step_executor(project, draft))
    assert state.status == "completed", state.steps["contrast"].error
    return project, run_id, "artifact:" + state.steps["contrast"].artifact_ids[0]


@pytest.mark.parametrize("language,script", [("stata", "analysis.do"), ("python", "analysis.py"), ("r", "analysis.R")])
def test_native_model_then_snapshot_replays_downloaded_bundle(saved_contrast, language, script, tmp_path, monkeypatch):
    project, run_id, target = saved_contrast
    with TestClient(app) as client:
        response = client.post(f"/runs/{run_id}/script-export", params={"project_root": str(project)},
                               json={"target": target, "language": language})
        assert response.status_code == 200, response.text
        summary = response.json()
        assert not summary["fully_native"]
        assert [(step["operation"], step["status"]) for step in summary["coverage"][-2:]] == [
            ("model.ols", "native"), ("postestimation.lincom", "snapshot")]
        download = client.get(summary["download_url"])
        assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        archive.extractall(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "backend"))
    if language == "r":
        plan = json.loads((tmp_path / "plan.json").read_bytes())
        model, contrast = plan["steps"][-2:]
        script = "verify.R"
        (tmp_path / script).write_text(
            'source("analysis.R", local=TRUE)\n'
            f'stopifnot(is.data.frame(data[["{contrast["step_id"]}"]]), '
            f'identical(data[["{contrast["step_id"]}"]], data[["{model["inputs"][0]}"]]))\n'
        )
    code, stdout, stderr = native_runner.run(language, tmp_path, script, timeout=90)
    if language == "stata":
        log = (tmp_path / "analysis.log").read_text()
        assert not re.search(r"(?m)^r\(\d+\);", log), log
    assert code == 0, stdout + stderr


def test_downloaded_logit_package_documents_and_runs_cleanly(binary_fit, tmp_path):
    project, run_id = binary_fit
    with TestClient(app) as client:
        response = client.post(f"/runs/{run_id}/script-export", params={"project_root": str(project)},
                               json={"target": "model:logit_1", "language": "python", "require_native": True})
        assert response.status_code == 200, response.text
        download = client.get(response.json()["download_url"])
        assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        readme = archive.read("README.md")
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["files"]["README.md"] == hashlib.sha256(readme).hexdigest()
        assert "python3 analysis.py" in readme.decode()
        assert "| model.logit | native |" in readme.decode()
        assert "statsmodels" in readme.decode()
        archive.extractall(tmp_path)
    subprocess.run([sys.executable, "-I", "analysis.py"], cwd=tmp_path, check=True, timeout=60)


def test_instructions_distinguish_native_and_snapshot_replay():
    from workbench.script_export.plan import CoverageEntry, ScriptExport, ScriptPlan
    from workbench.script_export.replication_readme import replication_readme

    plan = ScriptPlan("project", "run", (), (), "1.9.2", "a" * 64)
    coverage = (CoverageEntry("step", "model.cs_did", "snapshot", "Requires the Workbench estimator."),)
    for language, command in [("r", "Rscript analysis.R"), ("stata", "do analysis.do")]:
        exported = ScriptExport(language, command.split()[-1], "", coverage, ("step",), ("workbench",))
        readme = replication_readme(plan, exported).decode()
        assert command in readme
        assert "| model.cs_did | snapshot |" in readme
        assert "load verified Workbench outputs" in readme
