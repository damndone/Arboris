"""A compact workflow must retain every policy requirement of the underlying evidence."""
import json

import pytest

from workbench.agent.operation_outcome import outcome_text
from workbench.egress import EgressPolicy, egress_project, guard_outgoing_messages, save_policy


def _receipt():
    return {"intent": {"design": "difference_in_differences", "group": "city", "time": "period",
                       "outcome": "balance", "treated_group": "PrivateLevel"},
            "assumptions": [], "results": [{"label": "OLS interaction", "value": 9812.75, "refs": ["run:model"]}],
            "columns": ["city", "period", "balance"], "minimum_cell_size": 2, "includes_model": True}


def _guard(tmp_path, receipt, policy, form):
    save_policy(tmp_path, policy)
    facts = {"status": "completed", "operation_id": "operation.multi_step", "results": [{"research": receipt}]}
    if form == "confirmation":
        messages = [{"role": "system", "name": "workbench_operation_result", "content": outcome_text(facts)}]
    else:
        messages = [{"role": "assistant", "tool_calls": [{"id": "test", "type": "function", "function": {
            "name": "run_operation", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "test", "content": json.dumps({"ok": True, "output": facts})}]
    with egress_project(tmp_path):
        return guard_outgoing_messages(messages, base_url="https://remote.example/v1")[-1]["content"]


@pytest.mark.parametrize("form", ["confirmation", "tool"])
def test_research_summary_requires_all_underlying_evidence_permissions(tmp_path, form):
    normal = EgressPolicy()
    protected = EgressPolicy(columns={"balance": "restricted"})
    state = EgressPolicy(providers={"remote": frozenset({"workbench_state"})})
    aggregate = EgressPolicy(providers={"remote": frozenset({"workbench_state", "schema", "metadata", "aggregate"})})
    receipt = _receipt()
    assert "9812.75" in _guard(tmp_path, receipt, normal, form)
    legacy = {k: receipt[k] for k in ("intent", "assumptions", "results")}
    for item, policy in [(receipt, protected), (receipt, state), (receipt, aggregate), (legacy, normal),
                         (dict(receipt, minimum_cell_size=1), normal)]:
        content = _guard(tmp_path, item, policy, form)
        assert "9812.75" not in content and "PrivateLevel" not in content, "Withhold the entire derived receipt"


def test_descriptive_receipt_does_not_require_model_access_or_leak_when_oversized(tmp_path):
    policy = EgressPolicy(providers={"remote": frozenset({"workbench_state", "schema", "metadata", "aggregate"})})
    cells = dict(_receipt(), includes_model=False, results=[{"label": "Control pre mean", "value": 9812.75}])
    assert "9812.75" in _guard(tmp_path, cells, policy, "confirmation")
    oversized = {**cells, "assumptions": ["x" * 10000]}
    assert "9812.75" not in _guard(tmp_path, oversized, policy, "confirmation")
