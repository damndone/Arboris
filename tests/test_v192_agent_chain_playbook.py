"""A declared playbook with no fit of its families at all ends in a request for a human plan revision.

exp-lane-80b22207 cs_hetero.open.1 (2026-12-08): the contract declared ols and outcome_family for a log-wage
OLS question. No outcome-family fit existed, the repair said only "bind exactly one eligible primary" with no
candidates, update_plan could not drop the playbook, and the last 16 requests went to that loop."""
from copy import deepcopy
import pytest
from tests.test_agent_plan_preflight import _arguments, _execute_tool, fixture
from workbench.agent.orchestration_tools import OrchestrationTools
from workbench.agent.workflow_contract_parts.graph import validate_workflow_steps
from workbench.contracts.common.errors import OperationValidationError
from workbench.agent.proposals import ProposalConfirmationError
from tests.test_agent_completion import fixture as completion_fixture
from tests.test_agent_plan_criteria import approved_plan


def expand(changes):
    tools = OrchestrationTools()
    tools.context_provider = None
    return tools._canonicalize_workflow_arguments({"changes": changes})["changes"]


BINARY = {"id": "binary_response", "outcome": "adopted", "predictors": ["price", "income"]}


def test_binary_response_compiles_to_a_single_concrete_workflow():
    changes = expand({"playbook": BINARY})
    steps = changes["steps"]
    validate_workflow_steps(steps)
    assert [s["operation_id"] for s in steps] == [
        "model.genesis", "model.genesis", "postestimation.margins", "report.compose"]
    for step, family in zip(steps, ["logit", "probit"]):
        assert step["spec"]["model_family"] == family
        assert step["spec"]["branches"][0]["outcome"] == "adopted"
    assert steps[2]["spec"]["model_ref"] == "step:primary:main"
    assert set(steps[3]["depends_on"]) == {"primary", "sensitivity", "margins"}


@pytest.mark.parametrize("changes", [
    {"steps": [], "playbook": BINARY}, {"playbook": {**BINARY, "id": "unknown"}},
    {"playbook": {**BINARY, "unrecognized": 1}}, {"playbook": {**BINARY, "predictors": []}},
])
def test_invalid_or_ambiguous_playbooks_are_refused(changes):
    with pytest.raises(OperationValidationError):
        expand(changes)


def test_binary_response_executes_both_links_and_reports_real_margins(tmp_path):
    from contextlib import closing
    import hashlib
    import json

    import numpy as np
    import pandas as pd
    from openpyxl import load_workbook
    from pypdf import PdfReader

    from tests.test_data_column_cast import _source_project
    from tests.test_workflow_runtime import _compile
    from workbench.agent.workflow import WorkflowExecutor
    from workbench.agent.workflow_runtime import build_workflow_step_executor
    from workbench.lineage.run_inputs import write_run_inputs
    from workbench.lineage.upload_store import store_upload_bytes

    rng = np.random.default_rng(42)
    frame = pd.DataFrame({"adopted": rng.binomial(1, .5, 160),
                          "income": rng.normal(size=160), "price": rng.normal(size=160)})
    project, run, artifact = _source_project(tmp_path, frame)
    digest = store_upload_bytes(project, frame.to_csv(index=False).encode(), filename="survey.csv")
    write_run_inputs(project / "runs" / run, form={"model_type": "auto", "y": "", "x": ""},
                     upload={"sha256": digest, "filename": "survey.csv"}, rerun_of=None,
                     from_node=None, rerun_reason="initial", override_hash=None, dag_hash="survey")
    draft = _compile((run, artifact), frame, workflow_id="binary",
                     steps=expand({"playbook": BINARY})["steps"])
    state = WorkflowExecutor(project).execute(draft, build_workflow_step_executor(project, draft))
    assert state.status == "completed", {k: s.error for k, s in state.steps.items()}
    assert all(state.steps[k].artifact_ids for k in ("primary", "sensitivity", "margins", "report"))
    owner = project / "runs" / run
    index_path = owner / "artifacts_index.json"
    index = json.loads(index_path.read_bytes())
    receipt = state.steps["margins"]
    record, = [entry for entry in index["artifacts"] if entry["artifact_id"] in receipt.artifact_ids]
    path = owner / record["path"]
    payload = json.loads(path.read_bytes())
    assert record["sha256"] == receipt.result_fingerprint == hashlib.sha256(path.read_bytes()).hexdigest()
    pins = json.loads((owner / "artifacts/statistical_exploration/binary.json").read_bytes())["result_sources"]
    assert {pin["step_id"] for pin in pins} == {"primary", "sensitivity", "margins"}
    pin, = [item for item in pins if item["step_id"] == "margins"]
    assert pin["sha256"] == receipt.result_fingerprint
    html = (owner / "reports/binary.html").read_text()
    pdf = " ".join(" ".join(p.extract_text().split()) for p in PdfReader(owner / "reports/binary.pdf").pages)
    assert "Average marginal effects" in html and "Average marginal effects" in pdf
    assert "response" in html and "response" in pdf
    with closing(load_workbook(owner / "exports/binary.xlsx", read_only=True, data_only=True)) as book:
        header, *rows = list(book["Marginal effects 1"].values)
        assert len(rows) == len(BINARY["predictors"])
        for row, item in zip(rows, payload["result"]["effects"], strict=True):
            assert row[0] == item["variable"] and row[0] in html and row[0] in pdf
            for column, value in (("Estimate", item["estimate"]), ("SE", item["std_error"]),
                                  ("CI lower", item["ci"][0]), ("CI upper", item["ci"][1])):
                assert row[header.index(column)] == float(format(value, ".16g"))
                assert format(value, ".6g") in html and format(value, ".6g") in pdf
    from workbench.agent.report_sources import collect_report_sources
    from workbench.agent.workflow import WorkflowExecutionError

    ref = {key: pin[key] for key in ("run_id", "artifact_id", "role")}
    table, = collect_report_sources(project, draft.target, [ref], structured_explorations=True)["exploration_tables"]
    assert table["model_source"]["run_id"] == state.steps["primary"].model_branches[0]["run_id"]
    other, = [item for item in pins if item["step_id"] == "sensitivity"]
    with pytest.raises(WorkflowExecutionError, match="different fit"):
        collect_report_sources(project, draft.target, [ref, other], structured_explorations=True)
    payload["result"]["effects"][0]["estimate"] = -42.0
    path.write_text(json.dumps(payload))
    record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    index_path.write_text(json.dumps(index))
    with pytest.raises(WorkflowExecutionError, match="receipt"):
        collect_report_sources(project, draft.target, [ref], structured_explorations=True)


@pytest.mark.parametrize("prepare_only", [False, True])
def test_one_model_call_yields_one_concrete_proposal(fixture, prepare_only):
    fixture.orchestrator.execution_policy = "proposal_only"
    args = _arguments(fixture, [])
    args["changes"] = {"playbook": {"id": "binary_response", "outcome": "event", "predictors": ["wage"]}}
    if prepare_only:
        args["prepare_only"] = True
    result = _execute_tool(fixture, "run_operation", args)
    assert result.ok, result
    if prepare_only:
        assert result.output["prepared"]
    else:
        assert result.output["requires_confirmation"]
        assert len(result.output["proposal"]["changes"]["steps"]) == 4
    assert fixture.orchestrator.operation_store.list_records() == []


@pytest.mark.parametrize("index", [0, 1])
def test_binary_playbook_confirmation_cannot_be_reused_for_an_edited_model(fixture, index):
    orchestrator = fixture.orchestrator
    args = _arguments(fixture, [])
    args["changes"] = {"playbook": {"id": "binary_response", "outcome": "event", "predictors": ["wage"]}}
    offered = _execute_tool(fixture, "run_operation", args)
    assert offered.ok and offered.output["requires_confirmation"]
    store = orchestrator.proposal_store
    first = store.latest_revision(offered.output["proposal"]["proposal_id"])
    assert [step["spec"]["model_family"] for step in first.changes["steps"][:2]] == ["logit", "probit"]
    changed = deepcopy(first.changes)
    changed["steps"][index]["spec"]["branches"][0]["predictors"] = ["instrument"]
    revised = store.revise(first.proposal_id, base_revision=first.revision, changes=changed)
    assert revised.fingerprint != first.fingerprint and revised.has_valid_fingerprint()
    for version in (first.revision, revised.revision):
        with pytest.raises(ProposalConfirmationError):
            orchestrator.confirm_proposal(revised.proposal_id, revision=version, fingerprint=first.fingerprint,
                actor_type="user", current_context_fingerprint=first.preconditions["context_fingerprint"],
                current_active_head_run_id=fixture.run_id)
    assert orchestrator.operation_store.list_records() == [] and store.latest_status(first.proposal_id) == "pending"


def _check(tmp_path, playbooks):
    from workbench.agent.delivery import delivery_check

    contract, evidence = completion_fixture(tmp_path)
    contract = {**deepcopy(contract), 'playbooks': playbooks}
    plan, _ = approved_plan(tmp_path, contract, evidence)
    return delivery_check(tmp_path, plan, suggest=True)


def test_an_unfitted_outcome_family_playbook_asks_for_a_plan_revision(tmp_path):
    checked = _check(tmp_path, ['ols', 'outcome_family'])
    assert checked['status'] == 'partial'
    assert 'outcome_family:model:served_family' in checked['missing']
    step = next(s for s in checked['repair_steps'] if s.get('family') == 'outcome_family')
    assert step['reason'] == 'declared_playbook_unfitted'
    assert 'human plan revision' in step['action'] and 'do not retry' in step['action']
    assert 'logit' in step['action']
    assert checked['next_step'] == step['action']


def test_the_ols_playbook_alone_is_unaffected(tmp_path):
    checked = _check(tmp_path, ['ols'])
    assert not any(s.get('reason') == 'declared_playbook_unfitted' for s in checked.get('repair_steps', []))
    assert 'declares the' not in (checked.get('next_step') or '')


def test_a_fitted_family_still_gets_the_bind_repair(tmp_path, monkeypatch):
    from workbench.agent import delivery

    def unfitted(products, result):
        return {}, 0
    monkeypatch.setattr(delivery, '_unfitted_playbooks', unfitted)
    checked = _check(tmp_path, ['ols', 'outcome_family'])
    step = next(s for s in checked['repair_steps'] if s.get('family') == 'outcome_family')
    assert step['reason'] == 'no_eligible_primary'


def test_unfitted_playbooks_reads_fitted_model_types(tmp_path):
    from workbench.agent.completion import _Products
    from workbench.agent.delivery import _unfitted_playbooks

    completion_fixture(tmp_path)
    products = _Products(tmp_path)
    repairs = {'repair_steps': [{'family': 'outcome_family', 'reason': 'no_eligible_primary', 'candidates': []},
                                {'family': 'ols', 'reason': 'no_eligible_primary', 'candidates': []},
                                {'family': 'panel', 'reason': 'ambiguous_primary', 'candidates': [{}]}]}
    assert sorted(_unfitted_playbooks(products, repairs)[0]) == ['outcome_family']
    refit = {'family': 'outcome_family', 'reason': 'no_eligible_primary', 'candidates': [],
             'refit': {'operation_id': 'model.rerun'}}
    assert _unfitted_playbooks(products, {'repair_steps': [refit]}) == ({}, 0)
    assert _unfitted_playbooks(products, {}) == ({}, 0)


@pytest.mark.parametrize(("types", "named"), [
    (('did', 'did_twfe', 'twfe_did'), ['did']),
    (('ols', 'ols_robust', 'ols_clustered', 'ols_hac', 'wls'), ['ols']),
    (('time_series', 'arima'), ['time_series', 'arima']),
])
def test_an_unfitted_playbook_names_only_families_genesis_accepts(types, named):
    from workbench.agent.delivery import _fittable

    assert _fittable(types) == named


def test_one_review_discovers_each_run_and_its_registered_candidates_once(tmp_path, monkeypatch):
    import os
    from collections import Counter
    from workbench.agent import delivery
    from workbench.notebook import context as context_compiler
    from workbench.services import server_run_artifacts as registry

    contract, evidence = completion_fixture(tmp_path)
    plan, _ = approved_plan(tmp_path, {**contract, 'playbooks': ['ols', 'outcome_family']}, evidence)
    calls = Counter()
    scans, read, records = os.scandir, context_compiler.read_optional_json, registry._artifact_records

    def directories(path):
        if str(path) == str(tmp_path / 'runs'):
            calls['runs'] += 1
        return scans(path)

    def index(path):
        if path.name == 'artifacts_index.json':
            calls['raw'] += 1
        return read(path)

    def registered(root):
        calls['pinned'] += 1
        return records(root)

    monkeypatch.setattr(os, 'scandir', directories)
    monkeypatch.setattr(context_compiler, 'read_optional_json', index)
    monkeypatch.setattr(registry, '_artifact_records', registered)
    result = delivery.delivery_check(tmp_path, plan, suggest=True)
    assert 'outcome_family:model:served_family' in result['missing']
    assert dict(calls) == {'runs': 1, 'pinned': 1}, 'Discover runs once and use the same verified index for all candidates'


def test_discovery_refreshes_after_registration_without_reusing_verified_bytes(tmp_path):
    from tests.test_agent_completion import artifact
    from workbench.agent.completion import _Products, _recent_runs

    _, evidence = completion_fixture(tmp_path)
    products = _Products(tmp_path)
    fit = evidence['models'][0]
    assert _recent_runs(products) == (['r'], 0)
    refs = products.candidate_refs('r')
    assert fit in refs and products.load(fit) is not None
    refs[0].clear()
    ref, _ = artifact(tmp_path, 'r', 'fresh', 'model_result', {}, ['data'])
    assert {item['artifact_id'] for item in products.candidate_refs('r')} == {'fit', 'diag', 'alternate', 'report', 'fresh'}
    assert products.load(fit) is None and products.load(ref) is not None
    artifact(tmp_path, 's', 'new', 'model_result', {})
    assert _recent_runs(products) == (['s', 'r'], 0)
    (tmp_path / 'runs/r/fresh.json').write_text('{"tampered":true}')
    assert products.load(ref) is None
    assert _Products(tmp_path).load(ref) is None


def test_candidate_limits_preserve_registration_order_and_reject_ambiguous_ids(tmp_path):
    import json
    from workbench.agent.completion import _Products
    from workbench.agent.context_compiler import completion_candidate_refs

    _, evidence = completion_fixture(tmp_path)
    run = tmp_path / 'runs/r'
    index = run / 'artifacts_index.json'
    fit = next(row for row in json.loads(index.read_bytes())['artifacts'] if row['artifact_id'] == 'fit')
    rows = [dict(fit, artifact_id='x'*201), dict(fit, artifact_type=[]), fit, fit]
    rows.extend(dict(fit, artifact_id=str(i)) for i in range(60))
    index.write_text(json.dumps({'artifacts': rows}))
    review = _Products(tmp_path)
    refs = review.candidate_refs('r')
    assert refs == completion_candidate_refs(run)
    assert [r['artifact_id'] for r in refs] == ['fit', 'fit', *map(str, range(46))]
    assert review.load(evidence['models'][0]) is None
    assert not review.candidate_refs('../r')


def test_rolling_review_does_not_decode_twelve_indexes_again_or_hold_twelve_full_indexes(tmp_path, monkeypatch):
    from workbench.agent.completion import _Products, _recent_runs
    from workbench.services import server_run_artifacts as registry
    from tests.test_agent_completion import artifact

    for i in range(12):
        artifact(tmp_path, f"r{i:02d}", "fit", "model_result", {"model_id": f"m{i}"})
    seen = []
    read = registry._artifact_records

    def registered(root):
        seen.append(1)
        return read(root)

    monkeypatch.setattr(registry, "_artifact_records", registered)
    products = _Products(tmp_path)
    for _ in range(2):
        for run in _recent_runs(products)[0]:
            ref, = products.candidate_refs(run)
            assert products.load(ref) is not None
            assert len(products._indices) <= 8
    assert len(seen) == 12, "Keep compact registration metadata after evicting heavy full indexes"
    assert len(products._references) == 4
    assert all(view._entries == {"fit": {"path": "fit.json"}} for view in products._references.values())
    assert not hasattr(products._references["r09"], "verified")
    assert products.entry("r09", "fit")["artifact_type"] == "model_result"
    assert len(seen) == 13, "Read the full record on demand instead of treating compact paths as evidence"
    (tmp_path / "runs/r11/fit.json").write_text("{}")
    assert products.load({"run_id": "r11", "artifact_id": "fit"}) is None
    added, _ = artifact(tmp_path, "r10", "new", "report", {})
    assert added in products.candidate_refs("r10")
    assert products.load(added) is not None
