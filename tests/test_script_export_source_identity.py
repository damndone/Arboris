"""Models fitted on filtered or derived data export through the source run that registered the upload."""
import hashlib
import io
import json
import shutil

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from tests.operation_request_fixtures import assert_status
from tests.test_pipeline_drafts_api import _wait_terminal
from tests.workflow_fixtures import dependent_step, model_branch, workflow_step
from workbench.app import app
from workbench.artifacts import sha256_file, write_json
from workbench.code_execution import CodeExecuteSpecV1, preview_code_execute
from workbench.config import WorkbenchConfig
from workbench.data_operations.casts import dataset_node_artifact_id
from workbench.data_operations.frames import _read_frame
from workbench.ingestion import _read_frame as ingested_frame
from workbench.lineage.hashing import dag_hash
from workbench.lineage.run_inputs import write_run_inputs
from workbench.lineage.upload_store import store_upload_bytes
from workbench.projects import create_project
from workbench.sandbox import isolation_backend
from workbench.script_export.builder import build_script_plan
from workbench.script_export.plan import ScriptExportRefusal
from workbench.script_export.render import export_script
from workbench.statistical_exploration_persist import resolve_statistical_source


def _run(client, root, request_id, target, steps):
    body = {"mode": "preview", "request_id": request_id, "target": target, "steps": steps}
    preview = client.post("/operations/run", params={"project_root": str(root)}, json=body)
    assert_status(preview, 200)
    preview = preview.json()
    done = client.post("/operations/run", params={"project_root": str(root)}, json={
        "mode": "confirm", **{key: preview[key] for key in ("request_id", "preview_id", "fingerprint")}})
    assert_status(done, 200)
    assert done.json()["status"] == "completed", done.json()
    return done.json()


def _fit(predictors, **spec):
    return workflow_step("fit", "model.genesis", {"model_family": "ols", "covariance": "unadjusted",
        "branches": [model_branch("base", "score", predictors)], **spec})


def _model_run(result):
    return next(item["run_id"] for step in result["steps"] for item in step["artifact_refs"]
                if item.get("artifact_id") == "ols_1")


def _derived(root, result, step_id):
    step = next(step for step in result["steps"] if step["step_id"] == step_id)
    node, = step["node_refs"]
    return _dataset(root, node["run_id"], node["node_id"])


def _dataset(root, run_id, node_id):
    return {"kind": "dataset_node", "run_id": run_id, "node_id": node_id,
            "artifact_id": dataset_node_artifact_id(root, run_id, node_id)}


FILTER = workflow_step("adults", "data.subset", {"filters": [{"column": "age", "op": "ge", "value": 30}]})


def _on(step_id):
    return {"source": {"from_step": step_id, "output": "produced_dataset"}}


@pytest.fixture(scope="module")
def study(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("export-identity"), "study").root
    rng = np.random.default_rng(1924)
    frame = pd.DataFrame({"age": rng.integers(18, 65, 240), "training": np.tile([0, 1], 120)})
    frame["score"] = 20 + 5 * frame["training"] + .1 * frame["age"] + rng.normal(size=240)
    raw = frame.to_csv(index=False).encode()
    upload = {"kind": "upload", "upload_sha256": store_upload_bytes(root, raw, filename="panel.csv"),
              "filename": "panel.csv"}
    with TestClient(app) as client:
        runs = {"upload": _model_run(_run(client, root, "upload", upload, [_fit(["training", "age"])]))}
        filtered = _run(client, root, "filter", upload, [FILTER])
        saved = _derived(root, filtered, "adults")
        runs["filtered"] = _model_run(_run(client, root, "filtered", saved, [_fit(["training", "age"])]))
        same = _dataset(root, runs["filtered"], "stage:raw")
        runs["model_source"] = _model_run(_run(client, root, "again", same, [_fit(["training"])]))
        renamed = dependent_step("renamed", "data.rename", ["adults"], {"mapping": {"age": "years"}, **_on("adults")})
        recoded = dependent_step("grouped", "data.recode", ["renamed"], {"column": "training", "output": "arm",
            "rules": [{"from": 1, "to": 10}, {"from": "else", "to": "copy"}], **_on("renamed")})
        chained = _run(client, root, "chain", upload, [FILTER, renamed, recoded])
        runs["multi_step"] = _model_run(_run(client, root, "chained", _derived(root, chained, "grouped"),
                                             [_fit(["arm", "years"])]))
    return root, runs


@pytest.fixture(scope="module")
def sheets(study):
    """The same rows on the second worksheet, filtered before a fit and fitted directly."""
    root, runs = study
    frame = pd.read_csv(root / "runs" / _source_run(root, runs).name / "raw_snapshot" / "panel.csv")
    runs = dict(runs)
    with TestClient(app) as client:
        book = io.BytesIO()
        with pd.ExcelWriter(book) as writer:
            frame.assign(score=0.0).head(50).to_excel(writer, sheet_name="Notes", index=False)
            frame.to_excel(writer, sheet_name="Data", index=False)
        sheet = {"kind": "upload", "filename": "panel.xlsx", "sheet_names": ["Data"],
                 "upload_sha256": store_upload_bytes(root, book.getvalue(), filename="panel.xlsx")}
        chosen = _run(client, root, "sheet", sheet, [FILTER])
        runs["worksheet"] = _model_run(_run(client, root, "sheet-fit", _derived(root, chosen, "adults"),
                                            [_fit(["training", "age"])]))
        sheet_run = json.loads((root / "runs" / runs["worksheet"] / "run_inputs.json").read_text())
        sheet_source = _dataset(root, sheet_run["dataset_source"]["source_run_id"], "stage:raw")
        runs["worksheet_direct"] = _model_run(_run(client, root, "sheet-direct", sheet_source, [_fit(["training"])]))
    return root, runs


STEPS = {
    "upload": ["data.cleaning", "model.ols"],
    "filtered": ["data.subset", "data.cleaning", "model.ols"],
    "model_source": ["data.subset", "data.cleaning", "model.ols"],
    "multi_step": ["data.subset", "data.rename", "data.recode", "data.cleaning", "model.ols"],
    "worksheet": ["data.subset", "data.cleaning", "model.ols"],
    "worksheet_direct": ["data.cleaning", "model.ols"],
}


@pytest.mark.parametrize("source", STEPS)
def test_every_data_source_plans_its_whole_path_and_lists_targets(request, source):
    root, runs = request.getfixturevalue("sheets" if source.startswith("worksheet") else "study")
    built = build_script_plan(root, runs[source], "model:ols_1")
    assert [step.operation for step in built.plan.steps] == STEPS[source]
    with TestClient(app) as client:
        response = client.get(f"/runs/{runs[source]}/script-export/targets",
                              params={"project_root": str(root), "model_target": "model:ols_1"})
    assert_status(response, 200)
    assert response.json()["targets"] == [{"target": "model:ols_1", "label": "Model only"}]


@pytest.mark.parametrize("language", ["python", "r", "stata"])
@pytest.mark.parametrize("source", ["model_source", "multi_step", "worksheet", "worksheet_direct"])
def test_exported_script_reproduces_the_saved_numbers(request, source, language):
    from test_script_export_data_oracles import execute, fresh_directory

    root, runs = request.getfixturevalue("sheets" if source.startswith("worksheet") else "study")
    built = build_script_plan(root, runs[source], "model:ols_1")
    directory = fresh_directory()
    for name, raw in built.files.items():
        (directory / name).write_bytes(raw)
    exported = export_script(built.plan, language, result_snapshots={})
    code, output = execute(exported, directory, built.plan)
    assert code == 0, output


def _sheet_source(root, runs):
    inputs = json.loads((root / "runs" / runs["worksheet"] / "run_inputs.json").read_text())
    return inputs["dataset_source"]["source_run_id"]


def test_every_data_reader_uses_the_worksheet_the_upload_was_registered_with(sheets):
    root, runs = sheets
    run_id = _sheet_source(root, runs)
    artifact = dataset_node_artifact_id(root, run_id, "stage:raw")
    _, frame = resolve_statistical_source(
        root, source_run_id=run_id, source_node_id="stage:raw", source_artifact_id=artifact)
    assert list(frame.columns) == ["age", "training", "score"] and len(frame) == 240
    if isolation_backend() is not None:
        preview = preview_code_execute(root, CodeExecuteSpecV1(
            source_run_id=run_id, source_node_id="stage:raw",
            source_artifact_id=artifact, code="result = df[df['score'] != 0]"))
        assert preview.row_count_after == 240, preview


def test_a_changed_worksheet_record_is_refused_instead_of_reading_another_sheet(sheets, tmp_path):
    root, runs = sheets
    copy = tmp_path / "study"
    shutil.copytree(root, copy)
    run_id = _sheet_source(copy, runs)
    _edit(copy / "runs" / run_id / "run_inputs.json", lambda value: value["form"].update(sheet_name="Notes"))
    with pytest.raises(ValueError, match="do not match"):
        resolve_statistical_source(copy, source_run_id=run_id, source_node_id="stage:raw",
                                   source_artifact_id=dataset_node_artifact_id(copy, run_id, "stage:raw"))


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_a_transposed_upload_keeps_its_orientation_for_every_reader(tmp_path, suffix):
    frame = pd.DataFrame({"name": ["x", "y"], "first": [1, 2], "second": [3, 4], "third": [5, 7]})
    run = tmp_path / "runs" / "run_1"
    path = run / "raw_snapshot" / f"wide{suffix}"
    path.parent.mkdir(parents=True)
    frame.to_csv(path, index=False) if suffix == ".csv" else frame.to_excel(path, index=False)
    form, digest = {"mode": "ols", "transpose": "true"}, sha256_file(path)
    write_json(run / "run_manifest.json", {"run_id": "run_1", "mode": "ols"})
    write_run_inputs(run, form=form, upload={"sha256": digest, "filename": path.name}, rerun_of=None, from_node=None,
                     rerun_reason="", override_hash=None, dag_hash=dag_hash(digest, form))
    pd.testing.assert_frame_equal(_read_frame(path), ingested_frame(path, WorkbenchConfig(), transpose=True))


def _edit(path, change):
    value = json.loads(path.read_text())
    change(value)
    path.write_text(json.dumps(value))


def _source_run(root, runs):
    inputs = json.loads((root / "runs" / runs["filtered"] / "run_inputs.json").read_text())
    return root / "runs" / inputs["dataset_source"]["source_run_id"]


def _swap_upload(source):
    raw = b"age,training,score\n40,1,2\n"
    (source / "raw_snapshot" / "panel.csv").write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()

    def index(value):
        for item in value["artifacts"]:
            if item["artifact_type"] == "raw_data":
                item["sha256"] = digest
    _edit(source / "artifacts_index.json", index)
    _edit(source / "run_inputs.json", lambda value: value.update(
        dag_hash=digest, upload={**value["upload"], "sha256": digest}))
    _edit(source / "run_manifest.json", lambda value: value["lineage"][0].update(source_sha256=digest))


TAMPER = {
    "worksheet": lambda source: _edit(source / "run_inputs.json", lambda v: v["form"].update(sheet_name="Sheet2")),
    "form": lambda source: _edit(source / "run_inputs.json", lambda v: v["form"].update(transpose="true")),
    "file_name": lambda source: _edit(source / "run_inputs.json", lambda v: v["upload"].update(filename="other.csv")),
    "input_hash": lambda source: _edit(source / "run_inputs.json", lambda v: v.update(dag_hash="0" * 64)),
    "owner": lambda source: _edit(source / "run_inputs.json",
                                  lambda v: v["source_lineage"].update(workflow_source_run_id="another")),
    "lineage": lambda source: _edit(source / "run_inputs.json", lambda v: v.update(rerun_of="another")),
    "manifest": lambda source: _edit(source / "run_manifest.json",
                                     lambda v: v["lineage"][0].update(source_sha256="0" * 64)),
    "no_manifest_lineage": lambda source: _edit(source / "run_manifest.json", lambda v: v.update(lineage=[])),
    "kind": lambda source: _edit(source / "run_manifest.json", lambda v: v.update(mode="auto")),
    "raw_bytes": lambda source: (source / "raw_snapshot" / "panel.csv").write_bytes(b"age\n1\n"),
    "consistent_upload_swap": _swap_upload,
}


@pytest.mark.parametrize("change", TAMPER)
def test_a_changed_source_record_is_refused(study, tmp_path, change):
    root, runs = study
    copy = tmp_path / "study"
    shutil.copytree(root, copy)
    TAMPER[change](_source_run(copy, runs))
    with pytest.raises(ScriptExportRefusal):
        build_script_plan(copy, runs["filtered"], "model:ols_1")


def test_an_executed_run_cannot_pass_as_a_source_run(study, tmp_path):
    root, runs = study
    copy = tmp_path / "study"
    shutil.copytree(root, copy)
    run = copy / "runs" / runs["filtered"]
    _edit(run / "run_manifest.json", lambda value: value.update(mode="notebook_source"))
    with pytest.raises(ScriptExportRefusal, match="source inputs"):
        build_script_plan(copy, runs["filtered"], "model:ols_1")
    _edit(run / "run_manifest.json", lambda value: value.update(mode="auto"))
    _edit(run / "run_inputs.json", lambda value: value["form"].update(x="training"))
    with pytest.raises(ScriptExportRefusal, match="executed inputs"):
        build_script_plan(copy, runs["filtered"], "model:ols_1")


def test_a_source_changed_after_approval_stops_the_export(study, tmp_path):
    from workbench.script_export.builder import script_approval_sources
    from workbench.services.script_export import export_analysis_script

    root, runs = study
    copy = tmp_path / "study"
    shutil.copytree(root, copy)
    approved = script_approval_sources(copy, runs["filtered"], "model:ols_1").fingerprint
    source = _source_run(copy, runs)
    _edit(source / "run_inputs.json", lambda value: value.update(note="edited"))
    with pytest.raises(ScriptExportRefusal, match="changed"):
        export_analysis_script(copy, runs["filtered"], "model:ols_1", "python", approved_source_fingerprint=approved)
    assert not list((copy / "runs" / runs["filtered"] / "exports").rglob("*.zip"))


def test_the_data_node_model_entry_reads_the_registered_worksheet(sheets, tmp_path):
    root, runs = sheets
    copy = tmp_path / "study"
    shutil.copytree(root, copy)
    run_id = _sheet_source(copy, runs)
    with TestClient(app) as client:
        started = client.post("/data-operations/model-run", params={"project_root": str(copy)}, json={
            "source_run_id": run_id, "source_node_id": "stage:raw", "y": "score", "x": ["training"],
            "source_artifact_id": dataset_node_artifact_id(copy, run_id, "stage:raw"), "covariance": "unadjusted"})
        assert_status(started, 200)
        assert _wait_terminal(client, str(copy), started.json()["run_id"]) == "completed"
    run = copy / "runs" / started.json()["run_id"]
    direct = json.loads((copy / "runs" / runs["worksheet_direct"] / "model_results" / "ols_1.json").read_text())
    result = json.loads((run / "model_results" / "ols_1.json").read_text())
    assert result["nobs"] == direct["nobs"] == 240
