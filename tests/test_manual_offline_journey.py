"""Representative offline HTTP composition, with report values pinned to evidence."""
from __future__ import annotations

import hashlib
import json
import math

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pandas as pd
import pytest

from tests.operation_request_fixtures import assert_status
from tests.workflow_fixtures import workflow_step
from tests.test_iv_gmm_pack import _iv_data
from workbench.api_errors import register_error_handlers
from workbench.lineage.upload_store import store_upload_bytes
from workbench.projects import create_project


def test_http_manual_recode_tests_iv_pca_and_report_without_provider(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("The manual journey must not load or call a provider")

    monkeypatch.setattr("workbench.agent.model.OpenAICompatibleModelAdapter.__init__", forbidden)
    monkeypatch.setattr("workbench.llm.config.load_llm_config", forbidden)
    monkeypatch.setattr("workbench.llm.client.chat_completion", forbidden)
    from workbench.app import app
    from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS
    from workbench.services.results_service import read_model_results

    client = TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})
    root = create_project(tmp_path, "manual-offline").root
    # Reuse the well-conditioned pack fixture; no independent estimator or
    # tolerance policy is introduced by this surface-composition acceptance.
    y, exog, endog, instruments = _iv_data()
    frame = pd.DataFrame({"y": y, "const": exog[:, 0], "x": exog[:, 1],
                          "endog": endog[:, 0], "z1": instruments[:, 0], "z2": instruments[:, 1]})
    upload = frame.to_csv(index=False).encode()
    uploaded = client.post("/uploads", data={"project_root": str(root)}, files={"file": ("iv.csv", upload, "text/csv")})
    assert_status(uploaded, 200)
    sha = uploaded.json()["sha256"]
    source = {"from_step": "recode", "output": "produced_dataset"}
    steps = [
        workflow_step("recode", "data.recode", {
            "column": "x", "output": "group", "rules": [
                {"from": {"low": -100, "high": 0}, "to": 0}, {"from": "else", "to": 1}]}),
        workflow_step("describe", "statistical.explore", {
            "operation": "summarize", "selected_columns": ["y", "x"], "source": source}),
        workflow_step("ttest", "test.t_tests", {
            "input_mode": "frame", "column_bindings": {"columns": ["y", "group"]}, "options": {}, "source": source}),
        workflow_step("iv", "model.genesis", {
            "model_family": "iv_2sls", "iv_endog": ["endog"], "iv_instruments": ["z1", "z2"],
            "branches": [{"branch_id": "iv", "outcome": "y", "predictors": ["x"]}], "source": source}),
        workflow_step("weak", "iv.weak_instruments", {
            "input_mode": "typed", "column_bindings": {"outcome": "y", "exog": ["const", "x"],
                "endog": ["endog"], "instruments": ["z1", "z2"]}, "options": {}, "source": source}),
        workflow_step("pca", "multivariate.pca", {
            "input_mode": "frame", "column_bindings": {"columns": ["x", "endog", "z1"]},
            "options": {"matrix": "correlation", "component_selection": "all", "include_scores": False,
                        "max_score_rows": 100}, "source": source}),
        workflow_step("wald", "postestimation.wald", {
            "model_ref": "step:iv:iv", "constraints": [{"terms": {"endog": 1}, "value": 0}]}),
    ]
    assert all(step["operation_id"] in WORKFLOW_STEP_SPEC_CONTRACTS for step in steps)
    params = {"project_root": str(root)}
    catalog = client.get("/operations", params={**params, "target": json.dumps({
        "kind": "upload", "upload_sha256": sha, "filename": "iv.csv"})})
    assert_status(catalog, 200)
    entries = {item["id"]: item for item in catalog.json()["operations"]}
    assert all(entries[step["operation_id"]]["execution"]["kind"] == "workflow" for step in steps)

    preview_response = client.post("/operations/run", params=params, json={
        "mode": "preview", "request_id": "offline-journey", "target": {
            "kind": "upload", "upload_sha256": sha, "filename": "iv.csv"}, "steps": steps})
    assert_status(preview_response, 200)
    preview = preview_response.json()
    assert preview["status"] == "awaiting_confirmation"
    assert not list((root / "runs").iterdir())
    confirmation = {"mode": "confirm", "request_id": preview["request_id"],
                    "preview_id": preview["preview_id"], "fingerprint": preview["fingerprint"]}
    response = client.post("/operations/run", params=params, json=confirmation)
    assert_status(response, 200)
    executed = response.json()
    assert executed["status"] == "completed", executed
    by_step = {step["step_id"]: step for step in executed["steps"]}
    assert set(by_step) == {step["step_id"] for step in steps}
    assert all(step["status"] == "completed" and step["artifact_refs"] for step in by_step.values())
    assert client.post("/operations/run", params=params, json=confirmation).json() == executed
    source_run = by_step["recode"]["node_refs"][0]["run_id"]
    source_node = by_step["recode"]["node_refs"][0]["node_id"]
    source_root = root / "runs" / source_run
    graph = json.loads((source_root / "graph.json").read_text())
    data_path = source_root / graph["nodes"][source_node]["payload_ref"]
    recoded = pd.read_parquet(data_path) if data_path.suffix == ".parquet" else pd.read_csv(data_path)
    assert recoded["group"].tolist() == (frame["x"] > 0).astype(int).tolist()
    assert len(recoded) == len(frame) == 240

    def artifact(ref):
        run_root = root / "runs" / ref["run_id"]
        records = json.loads((run_root / "artifacts_index.json").read_text())["artifacts"]
        record = next(item for item in records if item["artifact_id"] == ref["artifact_id"])
        path = run_root / record["path"]
        content = path.read_bytes()
        assert hashlib.sha256(content).hexdigest() == record["sha256"]
        return record, json.loads(content) if path.suffix == ".json" else None

    descriptions = [artifact(ref)[1] for ref in by_step["describe"]["artifact_refs"]]
    summary = next(payload["result"] for payload in descriptions if payload and "variables" in payload.get("result", {}))
    assert summary["filtered_row_count"] == 240
    for column in ("x", "y"):
        assert summary["variables"][column]["mean"] == pytest.approx(recoded[column].mean())

    # The source file and model are read only through returned, owned artifact
    # identities. Report tests below compare against these actual executions.
    model_run = next(ref["run_id"] for ref in by_step["iv"]["artifact_refs"] if ref["run_id"] != source_run)
    model_root = root / "runs" / model_run
    [model] = read_model_results(model_root)
    assert model["nobs"] == 240
    listed = client.get("/runs", params=params)
    assert_status(listed, 200)
    roles = next(row for row in listed.json()["runs"] if row["run_id"] == model_run)
    assert roles["iv_endog"] == ["endog"] and "endog" not in roles["x"]
    assert "iv" in str(model.get("model_type") or model.get("model"))
    model_catalog = client.get("/operations", params={**params, "target": json.dumps({
        "kind": "model_node", "run_id": model_run, "node_id": f"model:{model['model_id']}"})})
    assert_status(model_catalog, 200)
    model_entries = {item["id"]: item for item in model_catalog.json()["operations"]}
    assert model_entries["postestimation.wald"]["availability"]["status"] == "needs_parameters"
    refusal = model_entries["postestimation.lr"]["availability"]
    assert refusal["reason_code"] == "INTERFACE_UNAVAILABLE"
    from types import SimpleNamespace
    from workbench.services.operation_catalog import check_workflow_inputs

    checks = []
    step = SimpleNamespace(step_id="compare", operation_id="postestimation.lr", depends_on=(),
                           spec={"model_ref": f"model:{model['model_id']}", "restricted_model_ref": "step:prev:small"})
    check_workflow_inputs([step], None, checks, project_root=root, target={"run_id": model_run})
    assert [(c["status"], c["code"], c["message"]) for c in checks] == [
        ("blocked", refusal["reason_code"], refusal["message"])]

    # A model dependency follows the fitted model's evidence, not the data
    # frame consumed by recode/IV. No second request or guessed model id.
    inputs = json.loads((model_root / "run_inputs.json").read_text())
    assert inputs["dataset_source"]["source_run_id"] == source_run
    assert inputs["dataset_source"]["op_node_id"] == source_node

    def numeric_fields(value, prefix=""):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from numeric_fields(item, f"{prefix}/{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                yield from numeric_fields(item, f"{prefix}/{index}")
        elif isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value):
            yield "post_estimation" + prefix, value

    evidence = {}
    for step_id in ("ttest", "wald", "weak", "pca"):
        records = [(ref, artifact(ref)[1]) for ref in by_step[step_id]["artifact_refs"]]
        ref, payload = next((ref, payload) for ref, payload in records if payload and isinstance(payload.get("result"), dict))
        evidence[step_id] = (ref, payload["result"])
        assert dict(numeric_fields(payload["result"])), step_id
    # Registered workflow evidence is projected at its owning source run. A
    # model-child draft separately exposes the fitted IV coefficient evidence.
    draft_response = client.get(f"/runs/{source_run}/manual-reports/draft", params=params)
    assert_status(draft_response, 200)
    draft = draft_response.json()
    assert client.get(f"/runs/{source_run}/manual-reports/draft", params=params).json() == draft
    selected = []
    for step_id in ("ttest", "wald", "weak", "pca"):
        ref, result = evidence[step_id]
        facts = [fact for fact in draft["facts"] if ref["artifact_id"] in fact["source"]["artifact_ids"]]
        assert facts, f"Missing {step_id} report evidence"
        assert all(fact["source"]["run_id"] == ref["run_id"] for fact in facts)
        actual_numbers = dict(numeric_fields(result))
        numeric = [fact for fact in facts if isinstance(fact["value"], (float, int)) and not isinstance(fact["value"], bool)]
        assert numeric and all(actual_numbers[fact["field"]] == fact["value"] for fact in numeric)
        selected.extend(facts)
    model_draft = client.get(f"/runs/{model_run}/manual-reports/draft", params=params)
    assert_status(model_draft, 200)
    wald_ref, wald_result = evidence["wald"]
    wald_facts = [fact for fact in draft["facts"] if wald_ref["artifact_id"] in fact["source"]["artifact_ids"]]
    assert wald_facts and all(fact["source"]["run_id"] == source_run for fact in wald_facts)
    wald_numbers = dict(numeric_fields(wald_result))
    assert all(wald_numbers[fact["field"]] == fact["value"] for fact in wald_facts
               if isinstance(fact["value"], (int, float)) and not isinstance(fact["value"], bool))
    coefficients = model["coefficients"]
    for term, coefficient in coefficients.items():
        assert any(fact["field"] == f"coefficient/{term}/estimate" and fact["value"] == coefficient["estimate"]
                   for fact in model_draft.json()["facts"])

    original_model = (model_root / "model_results" / f"{model['model_id']}.json").read_bytes()
    save = {"id": "mrpt_offline_journey", "source_fingerprint": draft["source_fingerprint"],
            "title": "Offline analysis",
            "text": "User interpretation of the registered test and PCA evidence: [[v:%s]]." % next(
                fact["id"] for fact in selected if isinstance(fact["value"], float)),
            "fact_ids": [fact["id"] for fact in selected], "figure_ids": []}
    saved = client.post(f"/runs/{source_run}/manual-reports", params=params, json=save)
    assert_status(saved, 200)
    record = saved.json()["record"]
    assert record["author"] == "user" and record["draft_origin"] == "deterministic"
    assert {fact["id"]: fact for fact in record["facts"]} == {fact["id"]: fact for fact in selected}
    history = client.get(f"/runs/{source_run}/manual-reports", params=params)
    assert history.status_code == 200 and history.json()["reports"] == [record]
    exported = client.get(f"/runs/{source_run}/manual-reports/{save['id']}/export", params={**params, "format": "html"})
    assert_status(exported, 200)
    assert "User interpretation" in exported.text and "Evidence behind the numbers" in exported.text
    assert any(str(fact["value"]) in exported.text for fact in selected if isinstance(fact["value"], float))
    # A second immutable, run-bound report preserves fitted IV coefficient
    # evidence; cross-run report aggregation is not silently invented here.
    model_snapshot = model_draft.json()
    model_facts = [fact for fact in model_snapshot["facts"] if fact["field"].startswith("coefficient/")]
    # A report shows only its own run's values; the first report's text
    # shows a fact of the other run and would be refused here.
    model_save = {**save, "id": "mrpt_offline_model", "source_fingerprint": model_snapshot["source_fingerprint"],
                  "text": "User interpretation of the IV coefficients.",
                  "fact_ids": [fact["id"] for fact in model_facts]}
    model_saved = client.post(f"/runs/{model_run}/manual-reports", params=params, json=model_save)
    assert_status(model_saved, 200)
    assert {fact["id"]: fact for fact in model_saved.json()["record"]["facts"]} == {fact["id"]: fact for fact in model_facts}
    model_export = client.get(f"/runs/{model_run}/manual-reports/{model_save['id']}/export", params={**params, "format": "html"})
    assert model_export.status_code == 200 and "Evidence behind the numbers" in model_export.text
    assert (model_root / "model_results" / f"{model['model_id']}.json").read_bytes() == original_model


@pytest.fixture
def cleaned_analysis(tmp_path):
    from tests.test_postestimation_workflow_steps import _run
    from workbench.http.operation_routes import router
    from workbench.config import WorkbenchConfig
    from workbench.ingestion import ingest_files
    from workbench.services.results_service import read_model_results

    root, run_id = _run(tmp_path, "cleaned", model_type="ols", y="y", x=["x1", "x2"])
    graph = json.loads((root / "runs" / run_id / "graph.json").read_text())
    source_path = root / "runs" / run_id / graph["nodes"]["stage:cleaned"]["payload_ref"]
    assert source_path.suffix == ".parquet"
    expected = pd.read_parquet(source_path)
    unbound = root / "runs" / "unbound"
    (unbound / "raw_snapshot").mkdir(parents=True)
    with pytest.raises(ValueError, match="verified dataset source"):
        ingest_files([source_path], unbound, WorkbenchConfig())
    assert not list((unbound / "raw_snapshot").iterdir())
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    client = TestClient(app)
    params = {"project_root": str(root)}
    response = client.post("/operations/run", params=params, json={
        "mode": "preview", "request_id": "cleaned-parquet", "target": {
            "kind": "dataset_node", "run_id": run_id, "node_id": "stage:cleaned", "artifact_id": "cleaned_dataset"},
        "steps": [workflow_step("fit", "model.genesis", {
            "model_family": "ols", "branches": [{"branch_id": "base", "outcome": "y", "predictors": ["x1", "x2"]}]})]})
    assert_status(response, 200)
    preview = response.json()
    response = client.post("/operations/run", params=params, json={
        "mode": "confirm", "request_id": preview["request_id"],
        "preview_id": preview["preview_id"], "fingerprint": preview["fingerprint"]})
    assert_status(response, 200)
    result = response.json()
    assert result["status"] == "completed", result
    child = next(ref["run_id"] for ref in result["steps"][0]["artifact_refs"] if ref["run_id"] != run_id)
    child_root = root / "runs" / child
    [model] = read_model_results(child_root)
    assert model["nobs"] == len(expected)
    inputs = json.loads((child_root / "run_inputs.json").read_text())
    assert inputs["upload"]["sha256"] == hashlib.sha256(source_path.read_bytes()).hexdigest()
    assert inputs["dataset_source"]["source_artifact_id"] == "cleaned_dataset"
    assert inputs["dataset_source"]["op_node_id"] == "stage:cleaned"
    return root, child, source_path, inputs


def test_http_genesis_accepts_verified_cleaned_parquet_without_public_upload_expansion(cleaned_analysis):
    root, child, source_path, inputs = cleaned_analysis
    from workbench.services.script_export import export_analysis_script
    exported = export_analysis_script(root, child, "model:ols_1", "stata", require_native=True)
    assert exported["coverage"]
    # Internal trust is tied to exact artifact ownership and bytes, not the
    # filename or presence of a dataset_source-shaped client value.
    from workbench.config import WorkbenchConfig
    from workbench.ingestion import _read_verified_dataset_parquet
    isolated = root / "runs" / "forged-binding-test"
    isolated.mkdir()
    input_file = isolated / "run_inputs.json"
    input_file.write_text(json.dumps({**inputs, "dataset_source": None}))
    with pytest.raises(ValueError, match="verified dataset source"):
        _read_verified_dataset_parquet(source_path, isolated, WorkbenchConfig())
    input_file.write_text(json.dumps({**inputs, "dataset_source": {
        **inputs["dataset_source"], "source_artifact_id": "raw_input.csv"}}))
    with pytest.raises(ValueError, match="not owned"):
        _read_verified_dataset_parquet(source_path, isolated, WorkbenchConfig())
    input_file.write_text(json.dumps({**inputs, "upload": {**inputs["upload"], "sha256": "0" * 64}}))
    with pytest.raises(ValueError, match="pinned run upload"):
        _read_verified_dataset_parquet(source_path, isolated, WorkbenchConfig())
    input_file.write_text(json.dumps(inputs))
    with pytest.raises(ValueError, match="row count exceeds limit"):
        _read_verified_dataset_parquet(source_path, isolated, WorkbenchConfig(max_rows=1))


def test_compare_reads_a_verified_parquet_prefix_once_and_records_failed_bindings(cleaned_analysis, monkeypatch):
    from unittest.mock import Mock
    import pyarrow.parquet as pq
    from workbench.notebook.evidence import InspectionRequest, RunSource, compile_evidence_pack

    root, child, source, inputs = cleaned_analysis
    requests = tuple(InspectionRequest(name + ".v1", "run:active", {"max_rows": n})
                     for name, n in zip(("profile", "quality", "sample", "time_index"), (4, 3, 2, 1), strict=True))
    path = root / "runs" / child / "run_inputs.json"
    trace = Mock()

    def inspect():
        return compile_evidence_pack(root, source=RunSource(child), requests=requests, trace=trace)

    baseline = pd.read_parquet(source)
    full = compile_evidence_pack(root, source=RunSource(child),
        requests=tuple(InspectionRequest(req.inspection_id, "run:active", {}) for req in requests))
    assert [row.status for row in full.records] == ["completed", "completed", "partial", "completed"]
    assert [m["reason"] for m in full.records[2].omissions] == ["sample_column_cap"]
    assert len(full.records[2].observations["columns"]) == 8
    assert full.records[0].observations["row_count"] == len(baseline)
    batches = []
    original = pq.ParquetFile.iter_batches

    def observe(reader, *args, **kwargs):
        batches.append(kwargs["batch_size"])
        return original(reader, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "iter_batches", observe)
    monkeypatch.setattr(pd, "read_parquet", lambda *_a, **_k: pytest.fail("Do not decode the full parquet for a prefix"))
    pack = inspect()
    assert batches == [4]
    for row, limit in zip(pack.records, (4, 3, 2, 1), strict=True):
        assert row.status == "partial"
        assert any(m["reason"] == "source_row_cap" and m["included_count"] == limit for m in row.omissions)
    assert pack.records[0].observations["row_count"] == 4
    assert pack.records[1].observations["row_count"] == 3
    assert len(pack.records[2].observations["rows"]) == 2
    assert len(json.dumps(pack.to_dict(), ensure_ascii=False).encode()) <= 48 * 1024
    for field, value, reason in (
        ("upload", {**inputs["upload"], "sha256": "0" * 64}, "PARQUET_UPLOAD_MISMATCH"),
        ("dataset_source", None, "PARQUET_BINDING_INVALID"),
        ("dataset_source", {**inputs["dataset_source"], "source_artifact_id": "other"}, "PARQUET_BINDING_INVALID"),
    ):
        path.write_text(json.dumps({**inputs, field: value}))
        trace.reset_mock()
        assert all(r.status == "failed" and r.failure_code == reason for r in inspect().records)
        failed = [c.kwargs["payload"] for c in trace.emit.call_args_list if c.args[0] == "evidence.inspection.failed"]
        assert [item["failure_code"] for item in failed] == [reason] * len(requests)
    path.write_text("[]")
    assert all(r.failure_code == "PARQUET_BINDING_INVALID" for r in inspect().records)
    path.write_text(json.dumps(inputs))
    original_inputs = path.with_suffix(".original")
    path.rename(original_inputs)
    path.symlink_to(original_inputs)
    assert all(r.failure_code == "PARQUET_BINDING_INVALID" for r in inspect().records)
    original_inputs.replace(path)
    with monkeypatch.context() as patch:
        from workbench.config import WorkbenchConfig
        for bounds, reason in (({"max_rows": 1}, "PARQUET_ROW_LIMIT"), ({"max_single_file_gb": 0}, "PARQUET_BYTE_LIMIT")):
            patch.setattr("workbench.notebook.evidence.load_config", lambda _, b=bounds: WorkbenchConfig(**b))
            assert all(r.failure_code == reason for r in inspect().records)
    source.write_bytes(b"changed")
    assert all(r.failure_code == "PARQUET_BINDING_INVALID" for r in inspect().records)
    assert batches == [4]
