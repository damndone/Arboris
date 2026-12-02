import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool, fixture


DESIGN = {"id": "two_group_two_period", "outcome": "wage", "group": "group", "period": "event",
          "control": "b", "treated": "a", "pre": 1, "post": 0}


def propose(fixture, design, **extra):
    args = _arguments(fixture, [])
    return _execute_tool(fixture, "run_operation", {**args, "changes": {"playbook": design}, **extra})


def test_labelled_groups_and_reversed_periods_need_one_editable_proposal(fixture):
    result = propose(fixture, DESIGN)
    assert result.ok and result.output["requires_confirmation"], result
    steps = result.output["proposal"]["changes"]["steps"]
    assert [s["spec"]["filters"][0]["value"] for s in steps[:2]] == [1, 0]
    assert [s["spec"]["parameters"]["mapping"] for s in steps[2:4]] == [{"b": 0, "a": 1}, {"1": 0, "0": 1}]
    assert steps[-1]["spec"]["branches"][0]["predictors"][-1] == steps[-2]["spec"]["output"]


@pytest.mark.parametrize("extra", [{}, {"prepare_only": True}])
def test_extra_observed_period_is_refused_before_admission(fixture, extra):
    result = propose(fixture, {**DESIGN, "period": "period", "pre": 1, "post": 2}, **extra)
    assert not result.ok and "exactly" in str(result).lower(), result
    assert fixture.orchestrator.operation_store.list_records() == []


def design_fixture(tmp_path, monkeypatch, frame):
    from tests.test_data_column_cast import _register_source_node_identity
    from tests.test_read_only_analysis import _Fixture
    from workbench.lineage.run_inputs import write_run_inputs
    from workbench.lineage.upload_store import store_upload_bytes

    monkeypatch.setattr("tests.test_read_only_analysis._frame", lambda: frame)
    case = _Fixture(tmp_path)
    _register_source_node_identity(case.project_root, case.run_id)
    digest = store_upload_bytes(case.project_root, frame.to_csv(index=False).encode(), filename="survey.csv")
    write_run_inputs(case.project_root / "runs" / case.run_id, form={"model_type": "auto", "y": "", "x": ""},
                     upload={"sha256": digest, "filename": "survey.csv"}, rerun_of=None,
                     from_node=None, rerun_reason="initial", override_hash=None, dag_hash="survey")
    return case


def confirm(case, result):
    import asyncio

    proposal = result.output["proposal"]
    context = dict(current_context_fingerprint=proposal["preconditions"]["context_fingerprint"],
                   current_active_head_run_id=case.run_id)
    record = case.orchestrator.confirm_proposal(proposal["proposal_id"], revision=proposal["revision"],
        fingerprint=proposal["fingerprint"], actor_type="user", **context)
    return asyncio.run(case.orchestrator.execute_confirmed_operation(record.record_id,
                         project_root=case.project_root, **context))


@pytest.mark.parametrize("levels,expected", [
    ((0, 1, 0, 1), 7), (("A", "B", 1, 0), -7),
])
def test_confirmed_fit_matches_the_four_unbalanced_cell_means(tmp_path, monkeypatch, levels, expected):
    import pandas as pd
    from workbench.agent.context_tools import InspectProjectModelCoefficientsRequest

    control, treated, pre, post = levels
    rows = [(g, t, 12 + 2 * (g == treated) + t + 7 * (g == treated) * t + dev)
            for g in (control, treated) for t in (0, 1)
            for dev in ([-1, 0, 1] if g == control else [-1, 1]) * 10]
    sample_n = len(rows)
    if isinstance(control, str):
        rows.extend([(control, pre, None), (None, post, 123), (treated, None, 456), ("unobserved", pre, None)])
    frame = pd.DataFrame(rows, columns=["g", "t", "y"]).assign(did_interaction=100)
    case = design_fixture(tmp_path, monkeypatch, frame)
    result = propose(case, {"id": DESIGN["id"], "outcome": "y", "group": "g", "period": "t",
                            "control": control, "treated": treated, "pre": pre, "post": post})
    assert result.ok and result.output["requires_confirmation"], result
    record = confirm(case, result)
    assert record.status == "completed", record.error
    public = case.orchestrator.context_provider.executed_workflow_results(record)
    summaries = {s["step_id"]: s["artifacts"][0]["result"]["groups"] for s in public if s["step_id"] in {"pre", "post"}}
    counts = [c["y"]["obs"] for groups in summaries.values() for c in groups]
    assert sum(counts) == sample_n
    means = {name: {c["value"]: c["y"]["mean"] for c in groups} for name, groups in summaries.items()}
    assert (means["post"][treated] - means["pre"][treated]) - (means["post"][control] - means["pre"][control]) == expected
    runs = [p.name for p in (case.project_root / "runs").iterdir() if p.is_dir() and p.name != case.run_id]
    models = case.orchestrator.context_provider.inspect_project_model_coefficients(
        InspectProjectModelCoefficientsRequest(run_ids=tuple(runs), terms=("did_interaction_2",)))["models"]
    [model] = [m for m in models if m.get("coefficients")]
    assert model["nobs"] == sample_n
    assert model["coefficients"][0]["estimate"] == pytest.approx(expected)


@pytest.mark.parametrize("rows,reason", [
    ([(0, 0, 2), (0, 1, 4), (1, 1, 8)] * 10, "four group-by-period cells"),
    ([(0, 0, 2), (0, 1, 4), (1, 0, 5), (1, 1, None)] * 10, "four group-by-period cells"),
])
def test_incomplete_or_cell_only_design_does_not_become_a_fit(tmp_path, monkeypatch, rows, reason):
    import pandas as pd

    case = design_fixture(tmp_path, monkeypatch, pd.DataFrame(rows, columns=["g", "t", "y"]))
    result = propose(case, {"id": DESIGN["id"], "outcome": "y", "group": "g", "period": "t",
                            "control": 0, "treated": 1, "pre": 0, "post": 1})
    assert not result.ok and reason in str(result)


def test_auto_requires_the_plan_and_respects_a_denied_child(fixture):
    from workbench.agent.permissions import PermissionClass, Rule, Rules

    fixture.orchestrator.execution_mode = "auto"
    result = propose(fixture, DESIGN)
    assert result.ok and result.output["plan_required"]
    fixture.orchestrator.permission_rules = Rules(deny=(Rule(PermissionClass.DERIVE, "data.feature_recipe"),))
    result = propose(fixture, DESIGN, prepare_only=True)
    assert result.ok and result.output["denied"], result
    assert result.output["blocked_operations"] == ["data.feature_recipe"]
    assert fixture.orchestrator.operation_store.list_records() == []


def test_approved_auto_plan_keeps_model_genesis_confirmation_floor(fixture):
    from fastapi.testclient import TestClient
    from tests.test_agent_plan_preflight import PLAN, _plan
    from workbench.app import app

    fixture.orchestrator.execution_mode = "auto"
    prepared = propose(fixture, DESIGN, prepare_only=True)
    assert prepared.ok, prepared
    ref = prepared.output["proposal_ref"]
    operations = tuple(dict.fromkeys(prepared.output["operation_ids"]))
    assert _plan(fixture, ref, operations).ok
    with TestClient(app) as client:
        approved = client.post(PLAN + "/approve", json={"version": 1},
                               params={"project_root": str(fixture.project_root)})
    assert approved.status_code == 200, approved.text
    result = _execute_tool(fixture, "run_operation", {"proposal_ref": ref})
    assert result.ok and result.output["requires_confirmation"], result
    assert fixture.orchestrator.operation_store.list_records() == []


def test_changed_column_interpretation_invalidates_the_confirmed_design(fixture):
    result = propose(fixture, DESIGN)
    assert result.ok, result
    path = fixture.project_root / "runs" / fixture.run_id / "data.schema.json"
    path.write_text('{"dtypes": {"wage": "int64"}}')
    from workbench.agent.proposals import ProposalStaleError

    with pytest.raises(ProposalStaleError, match="column types changed"):
        confirm(fixture, result)
    assert len(fixture.orchestrator.operation_store.list_records()) == 1


def test_four_cell_means_return_a_descriptive_workflow(tmp_path, monkeypatch):
    import pandas as pd
    from workbench.agent.plans import PlanProposalRef
    from workbench.agent.plan_preflight import resolve_proposal

    frame = pd.DataFrame({"group": ["a", "b"] * 2, "event": [0, 0, 1, 1], "wage": [12, 9, 23, 10]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    prepared = propose(case, DESIGN, prepare_only=True)
    assert prepared.ok, prepared
    proposal = resolve_proposal(case.repository, "chain-session", PlanProposalRef.from_dict(prepared.output["proposal_ref"]))
    assert [s["operation_id"] for s in proposal.changes["steps"]] == ["statistical.explore"] * 2
    assert any("descriptive" in risk.lower() for risk in proposal.risks)
    from workbench.http.agent_operation_routes import _run_read_only_proposal

    case.orchestrator.read_only_runner = lambda proposal, actor=None: _run_read_only_proposal(
        case.project_root, case.orchestrator, proposal, actor)
    result = _execute_tool(case, "run_operation", {"proposal_ref": prepared.output["proposal_ref"]})
    assert result.ok and result.output["executed"], result
    cells = {step["step_id"]: {c["value"]: c["wage"]["mean"] for c in step["artifacts"][0]["result"]["groups"]}
             for step in result.output["results"]}
    assert cells == {"pre": {"a": 23, "b": 10}, "post": {"a": 12, "b": 9}}


@pytest.mark.parametrize("prepare_only", [True, False])
def test_stale_head_is_checked_before_two_period_source_read(fixture, monkeypatch, prepare_only):
    from workbench import statistical_exploration

    args = _arguments(fixture, [])
    args["preconditions"]["active_head_run_id"] = "previous_head"
    args["changes"] = {"playbook": DESIGN}
    if prepare_only:
        args["prepare_only"] = True
    monkeypatch.setattr(statistical_exploration, "resolve_statistical_source",
                        lambda *a, **kw: pytest.fail("source read before checking chain head"))
    result = _execute_tool(fixture, "run_operation", args)
    assert not result.ok and "ACTIVE_HEAD_MISMATCH" in str(result), result
