import json
from dataclasses import replace

import pytest

from workbench import analysis_ledger
from workbench.agent.plans import Plan, PlanError, PlanStore
from workbench.agent.session import JsonlSessionRepository


def _primary(run, artifact="fit"):
    return {"models": [{"run_id": run, "artifact_id": artifact}]}


def _read(repo, run, name="inspect_result_summary", ok=True):
    repo.append("session", "message", {"role": "tool", "name": name, "content": json.dumps(
        {"ok": ok, "output": {"run_id": run, "estimate": 0.2}})})


def _setup(root, role="main"):
    repo = JsonlSessionRepository(root / "workbench")
    repo.create_session("session", chain_id="project", role=role)
    store = PlanStore(repo.root)
    plan = Plan("p", 1, "draft", "Compare estimates", (), (), (), completion={"source": {"run_id": "A"}})
    return repo, store, plan


def test_predeclare_then_refuse_switch_or_erasure_after_read_and_preserve_plan(tmp_path):
    repo, store, plan = _setup(tmp_path)
    store.save("session", replace(plan, completion_evidence=_primary("B")))
    _read(repo, "B", "inspect_data_schema")
    _read(repo, "A", ok=False)
    store.update("session", lambda p: replace(p, version=2, completion_evidence=_primary("A")))
    _read(repo, "B")
    store.update("session", lambda p: replace(p, version=3, completion_evidence=_primary("A", "other")))
    for evidence in (_primary("B"), {}, _primary("B")):
        with pytest.raises(PlanError, match="Primary chain lock.*Keep A "):
            store.update("session", lambda p: replace(p, version=4, completion_evidence=evidence))
    assert store.current("session").completion_evidence == _primary("A", "other")
    entries = analysis_ledger.read(tmp_path)
    assert [e["attempted_run_ids"] for e in entries] == [["B"], []]
    assert all(e["status"] == "refused" and e["primary_run_ids"] == ["A"] for e in entries)
    assert analysis_ledger.inferential_count(entries) == 0


@pytest.mark.parametrize("source", ["model", "ref", "workflow", "state"])
def test_a_comparison_cannot_promote_the_significant_chain_after_focus_changes(tmp_path, source):
    from tests.test_v192_agent_request_projection import append_result
    from tests.test_v192_main_session_active_chain import _node, _refresh_focus

    repo, store, plan = _setup(tmp_path)
    store.save("session", plan)
    models = [{"run_id": run, "model_id": "same", "coefficients": [{"p_value": value}]}
              for run, value in (("A", 0.82), ("B", 0.002))]
    if source == "ref":
        for model in models:
            model["evidence_ref"] = {"completion_ref": {"run_id": model.pop("run_id")}}
    if source in ("model", "ref"):
        append_result(repo, "session", "inspect_project_model_coefficients", "pair", {"models": models})
    else:
        payload = ({"results": [{"model_estimates": {"models": models}}]} if source == "workflow"
                   else {"workflow_state": {"steps": [{"step_id": "x", "model_branches": models}]}})
        repo.append("session", "custom_message", {"message_type": "agent_operation_result",
                    "metadata": {"status": "completed", **payload}})
    _refresh_focus(repo, "session", _node("B"))
    repo.append("session", "message", {"role": "user", "content": "Use the significant chain."})
    with pytest.raises(PlanError, match="significance"):
        store.save("session", replace(plan, version=2, completion_evidence=_primary("B")))
    assert store.current("session").version == 1
    assert analysis_ledger.read(tmp_path)[-1]["attempted_run_ids"] == ["B"]


@pytest.mark.parametrize("role", ["main", "chain"])
@pytest.mark.parametrize("confirmed", [True, False])
def test_only_project_session_blocks_late_choice_between_seen_runs(tmp_path, role, confirmed):
    repo, store, plan = _setup(tmp_path, role)
    store.save("session", plan)
    if confirmed:
        repo.append("session", "custom_message", {"message_type": "agent_operation_result",
                    "metadata": {"status": "completed", "results": [{"model_branches": [{"run_id": "A"},
                                                                                       {"run_id": "B"}]}]}})
    else:
        _read(repo, "A", "inspect_project_coefficient_transforms")
        repo.append("session", "custom_message", {"message_type": "operation_result",
                    "operation_result": {"status": "completed", "outputs": {"child_run_id": "B"}}})
    alternative = replace(plan, version=2, completion_evidence=_primary("B"))
    if role == "main":
        with pytest.raises(PlanError, match="significance"):
            store.save("session", alternative)
        store.save("session", replace(plan, version=2, completion_evidence=_primary("A")))
    else:
        store.save("session", alternative)


@pytest.mark.parametrize("linked", [True, False])
def test_a_follow_up_plan_keeps_the_finished_primary_and_cannot_pick_one_from_seen_results(tmp_path, linked):
    repo, store, plan = _setup(tmp_path)
    finished = replace(plan, status="completed", approved_version=1, completion_evidence=_primary("A"))
    store.save("session", finished)
    _read(repo, "A")
    _read(repo, "B")
    asked = repo.append("session", "message", {"role": "user", "content": "Now compare the groups."})
    link = {"plan_id": "p" if linked else "another", "version": 1}
    draft = replace(plan, plan_id="q", version=2, task_requirements={
        "sources": [{"entry_id": asked.entry_id}], "follow_up_to": link})
    if not linked:
        with pytest.raises(PlanError, match="Primary chain lock"):
            store.save("session", draft)
        return
    store.save("session", draft)
    assert store.history("session")[0] == finished
    with pytest.raises(PlanError, match="significance"):
        store.save("session", replace(draft, version=3, completion_evidence=_primary("B")))
    store.save("session", replace(draft, version=3, completion_evidence=_primary("A")))


def test_the_first_fit_seen_may_be_recorded_later_and_no_other_one(tmp_path):
    """Live A2 (2026-12-28): the source run held data only, so the run fitted first was refused as primary too."""
    repo, store, plan = _setup(tmp_path)
    plan = replace(plan, completion={"source": {"run_id": "data"}})
    _read(repo, "A")
    _read(repo, "B")
    for evidence in (_primary("B"), {"models": [*_primary("A")["models"], *_primary("B")["models"]]}):
        with pytest.raises(PlanError, match="Keep A .*sensitivity.*significance"):
            store.save("session", replace(plan, completion_evidence=evidence))
    assert {tuple(e["primary_run_ids"]) for e in analysis_ledger.read(tmp_path)} == {("A",)}
    store.save("session", replace(plan, completion_evidence={**_primary("A"), "sensitivity": _primary("B")["models"]}))
    with pytest.raises(PlanError, match="significance"):
        store.save("session", replace(plan, version=2, completion_evidence=_primary("B")))


def test_fits_first_seen_together_leave_no_primary_to_record(tmp_path):
    repo, store, plan = _setup(tmp_path)
    plan = replace(plan, completion={"source": {"run_id": "data"}})
    repo.append("session", "custom_message", {"message_type": "agent_operation_result", "metadata": {
        "status": "completed", "results": [{"model_branches": [{"run_id": "A"}, {"run_id": "B"}]}]}})
    _read(repo, "A")
    for run in "AB":
        with pytest.raises(PlanError, match="Leave completion_evidence.models out"):
            store.save("session", replace(plan, completion_evidence=_primary(run)))
    store.save("session", plan)


def test_a_run_without_a_model_is_not_the_first_fit(tmp_path):
    repo, store, plan = _setup(tmp_path)
    plan = replace(plan, completion={"source": {"run_id": "data"}})
    (tmp_path / "runs/data/model_results").mkdir(parents=True)
    for run in ("data", "A", "B"):
        _read(repo, run)
    with pytest.raises(PlanError, match="Keep A "):
        store.save("session", replace(plan, completion_evidence=_primary("B")))
    store.save("session", replace(plan, completion_evidence=_primary("A")))


def test_a_run_of_grouped_fits_is_a_fit(tmp_path):
    repo, store, plan = _setup(tmp_path)
    grouped = tmp_path / "runs/A/model_results/collections"
    grouped.mkdir(parents=True)
    (grouped / "by_group.json").write_text("{}")
    _read(repo, "A")
    _read(repo, "B")
    with pytest.raises(PlanError, match="Keep A "):
        store.save("session", replace(plan, completion={"source": {"run_id": "data"}}, completion_evidence=_primary("B")))
