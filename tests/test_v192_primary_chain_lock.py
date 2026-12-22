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
        with pytest.raises(PlanError, match="Primary chain lock"):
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
