"""Native IV evidence, certified inversion, and the actual M0 failure input."""
import hashlib
import json
from pathlib import Path

import pytest

from workbench.agent.workflow import compile_workflow, execute_workflow
from workbench.agent.workflow_runtime_parts.projection import collect_post_estimation_results


def build_products(root):
    from workbench.projects import create_project
    from workbench.orchestrator import run_workflow
    from workbench.reporting import render_html_report
    from tests.test_agent_completion import artifact
    source = next((Path(__file__).parent / 'fixtures/agent_completion/iv_valid.open.r1/project/runs').glob('*/raw_snapshot/iv_valid.csv'))
    project = create_project(root, 'iv-completion')
    runs = []
    for exog in [['experience'], []]:
        result = run_workflow(project.root, [source], mode='auto', model_type='iv_2sls', y='log_wage',
            x=exog, iv_endog=['education'], iv_instruments=['near_college'], covariance='robust')
        assert result['status'] == 'completed', result
        runs.append(result['run_id'])
    main, alternate = runs
    source_path = project.root / 'runs' / main / 'processed/cleaned_dataset.parquet'
    contract = {'playbooks': ['iv'], 'source': {'run_id': main, 'artifact_id': 'cleaned_dataset',
        'sha256': hashlib.sha256(source_path.read_bytes()).hexdigest()}}
    evidence = {'models': [{'run_id': main, 'artifact_id': 'iv_2sls_1'}],
        'diagnostics': [{'run_id': main, 'artifact_id': 'iv_2sls_1.completion'}],
        'sensitivity': [{'run_id': alternate, 'artifact_id': 'iv_2sls_1'}],
        'report': {'run_id': main, 'artifact_id': 'report'}}
    artifact(project.root, main, 'collection', 'report_collection', {
        'schema_version': 'workflow-report-collection.v1', 'status': 'completed', 'steps': {
        'primary': {'status': 'completed', 'artifact_ids': [f'{main}:iv_2sls_1', f'{main}:iv_2sls_1.completion',
                                                        f'{alternate}:iv_2sls_1']}}})
    render_html_report({'title': 'IV analysis', 'facts': [], 'claims': [], 'warnings': [], 'descriptive_stats': []},
        project.root / 'runs' / main, artifact_id='report', inputs=['collection'])
    return project.root, contract, evidence


@pytest.fixture(scope='module')
def products(tmp_path_factory):
    return build_products(tmp_path_factory.mktemp('iv-native'))


def test_default_iv_is_partial_until_explicit_ar_is_requested(products):
    from workbench.agent.completion import evaluate
    project, contract, evidence = products
    result = evaluate(project, contract, evidence)
    assert result['status'] == 'partial'
    assert 'iv:diagnostics:ar_unavailable' in result['missing']
    assert result['scientific_validity'] == 'not_certified'
    companion = json.loads((project / 'runs' / contract['source']['run_id'] / 'model_results/iv_2sls_1.completion.json').read_text())
    assert companion['nobs'] == 1500
    diag = companion['diagnostics']['iv']
    assert diag['weak_instruments']['first_stage_f'] is None
    assert diag['weak_instruments']['anderson_rubin_95']['kind'] == 'not_computed'
    assert diag['endogeneity']['test'] == 'wooldridge_regression'


def test_explicit_iv_inspection_discovers_native_binding_but_keeps_ar_gap(products):
    from workbench.agent.completion import evaluate
    project, contract, evidence = products
    supplied = {**evidence, 'models': evidence['models'] + evidence['sensitivity'],
                'report': {**evidence['report'], 'artifact_id': 'wrong_report_id'}}
    result = evaluate(project, contract, supplied, suggest=True)
    assert result['status'] == 'partial'
    assert result['repair_steps'][0]['reason'] == 'ambiguous_primary'
    main = next(m for m in result['evidence_catalog']['models'] if m['ref'] == evidence['models'][0])
    assert main['diagnostics'] == evidence['diagnostics']
    assert main['diagnostics_meet_requirements'] is False
    assert 'iv:diagnostics:ar_unavailable' in main['diagnostic_findings']
    assert any(r['ref'] == evidence['report'] for r in result['evidence_catalog']['reports'])


def test_same_iv_fit_is_not_a_sensitivity_comparison(products):
    from workbench.agent.completion import evaluate
    project, contract, evidence = products
    result = evaluate(project, contract, {**evidence, 'sensitivity': evidence['models']})
    assert 'iv:sensitivity:distinct_point_estimation' in result['missing']


def test_iv_singular_and_empty_ar_sets_remain_completion_gaps():
    from workbench.agent.completion_profiles import native_findings
    for kind, reason in [('unavailable', 'ar_unavailable'), ('empty', 'ar_empty_requires_model_revision')]:
        values = [{'diagnostics': {'iv': {'weak_instruments': {'anderson_rubin_95': {'kind': kind}}}}}]
        assert f'iv:diagnostics:{reason}' in native_findings('iv', values)


@pytest.mark.parametrize("changed", ["iv_diagnostics", "iv_2sls_1.completion", "alias", "unlisted"])
def test_changed_native_diagnostic_cannot_reuse_the_old_completion_companion(products, tmp_path, changed):
    import shutil
    from workbench.agent.completion import evaluate
    project, contract, evidence = products
    copy = tmp_path / 'copy'
    shutil.copytree(project, copy)
    run = copy / 'runs' / contract['source']['run_id']
    index_path = run / 'artifacts_index.json'
    index = json.loads(index_path.read_text())
    if changed == "alias":
        model = next(a for a in index["artifacts"] if a["artifact_id"] == "iv_2sls_1")
        path = run / "model_results/alias.json"
        shutil.copyfile(run / model["path"], path)
        index["artifacts"].append({**model, "artifact_id": "alias", "path": "model_results/alias.json"})
        evidence = {**evidence, "models": [{**evidence["models"][0], "artifact_id": "alias"}]}
    else:
        name = "iv_2sls_1.completion" if changed == "unlisted" else changed
        entry = next(a for a in index["artifacts"] if a["artifact_id"] == name)
        path = run / entry["path"]
        value = json.loads(path.read_text())
        if changed == "iv_diagnostics":
            value["weak_instruments"]["anderson_rubin_95"] = {"kind": "unavailable", "reason": "changed"}
        else:
            value["diagnostics"]["iv"]["weak_instruments"]["anderson_rubin_95"] = {
                "kind": "interval", "global_certification": {"status": "certified"}}
            if changed == "unlisted":
                value["diagnostic_artifact_ids"] = []
                value["diagnostic_artifact_sha256"] = {}
        path.write_text(json.dumps(value))
        entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    index_path.write_text(json.dumps(index))
    result = evaluate(copy, contract, evidence)
    assert result['status'] == 'partial' and 'iv:model:iv_2sls' in result['missing']


def test_first_stage_workflow_returns_saved_evidence_for_the_model(tmp_path):
    project, contract, _ = build_products(tmp_path / "first-stage-workflow")
    source = contract["source"]
    draft = compile_workflow(
        workflow_id="read-first-stage",
        target={"run_id": source["run_id"], "node_ref": "stage:cleaned", "artifact_id": source["artifact_id"]},
        preconditions={"source_artifact_fingerprint": source["sha256"], "context_fingerprint": "first-stage-test"},
        steps=[{"step_id": "stage", "operation_id": "iv.first_stage",
                "spec": {"model_ref": "iv_2sls_1", "model_run_id": source["run_id"]}}],
    )
    state = execute_workflow(project, draft)
    assert state.status == "completed", state.to_dict()
    [artifact_id] = state.steps["stage"].artifact_ids
    [entry] = [entry for entry in collect_post_estimation_results(project, source["run_id"])
               if entry["artifact_id"] == artifact_id]
    assert entry["operation_id"] == "iv.first_stage"
    result = entry["result"]
    assert result["source"] == source
    assert result["model_id"] == "iv_2sls_1"
    [equation] = result["equations"]
    assert equation["dependent"] == "education"
    assert equation["coefficients"][-1]["term"] == "near_college"
    assert equation["excluded_instruments_test"]["test"] == "wald_chi2"
    assert result["strength_certified"] is False
    assert execute_workflow(project, draft).to_dict() == state.to_dict()


def test_first_stage_manual_confirmation_binds_the_saved_owner(tmp_path):
    from fastapi.testclient import TestClient
    from workbench.app import app

    project, contract, evidence = build_products(tmp_path / "manual")
    source = contract["source"]
    run = source["run_id"]
    target = {"kind": "dataset_node", "node_id": "stage:cleaned",
              "artifact_id": source["artifact_id"], "run_id": run}
    client = TestClient(app, base_url="http://127.0.0.1")
    params = {"project_root": str(project)}
    for request_id, owner in [("foreign", evidence["sensitivity"][0]["run_id"]), ("original", run)]:
        step = {"step_id": "stage", "operation_id": "iv.first_stage",
                "spec": {"model_ref": "model:iv_2sls_1", "model_run_id": owner}}
        preview = client.post("/operations/run", params=params, json={
            "request_id": request_id, "mode": "preview", "target": target, "steps": [step]})
        assert preview.status_code == 200, preview.text
        assert not collect_post_estimation_results(project, run)
        confirm = {key: preview.json()[key] for key in ("request_id", "preview_id", "fingerprint")}
        response = client.post("/operations/run", params=params, json={"mode": "confirm", **confirm})
        assert response.status_code == 200, response.text
        receipt = response.json()
        if owner != run:
            assert receipt["status"] == "failed", receipt
            assert not collect_post_estimation_results(project, run)
            continue
        assert receipt["status"] == "completed", receipt
        [ref] = receipt["steps"][0]["artifact_refs"]
        detail = client.get(f"/runs/{run}", params=params)
        assert detail.status_code == 200, detail.text
        [entry] = detail.json()["post_estimation_results"]
        assert ref == {"run_id": run, "artifact_id": entry["artifact_id"]}
        assert entry["result"]["model_run_id"] == run
        assert entry["result"]["covariance"] == "HC0"
        assert client.post("/operations/run", params=params, json={"mode": "confirm", **confirm}).json() == receipt
        directory = project / "runs" / run
        index = json.loads((directory / "artifacts_index.json").read_bytes())
        [product] = [a for a in index["artifacts"] if a["artifact_id"] == ref["artifact_id"]]
        (directory / product["path"]).write_text("{}")
        retry = client.post("/operations/run", params=params, json={"mode": "confirm", **confirm})
        assert retry.status_code == 409 and "WORKFLOW_RECEIPT_INVALID" in retry.text
