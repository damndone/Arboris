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


def test_statistical_artifact_reads_check_group_sizes_and_complete_column_bindings(tmp_path):
    from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result

    def read(columns, sizes):
        payload = {"result": {"operation_id": "test.t_tests", "source_columns": columns,
                              "result": {"test_type": "t_tests", "results": [
                                  {"group_sizes": sizes, "statistic": 123.57}]}}}
        item, _ = _public_operation_artifact_result("workflow_capability_result", payload)
        messages = [{"role": "assistant", "tool_calls": [{"id": "a", "type": "function", "function": {
            "name": "inspect_operation_artifact", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "a", "content": json.dumps({"ok": True, "output": {"result": item}})}]
        with egress_project(tmp_path):
            return guard_outgoing_messages(messages, base_url="https://remote.example/v1")[-1]["content"]

    assert "123.57" in read(["income", "arm"], [2, 3])
    assert "123.57" not in read(["income", "arm"], [1, 3])
    assert "123.57" not in read(["ssn", "arm"], [2, 3])
    assert "123.57" not in read([f"x{i}" for i in range(16)] + ["ssn"], [2, 3])
    columns = [f"measure_{i}" for i in range(72)]
    assert "123.57" in read(columns, [2, 3]), "Reserve the complete column binding before optional details"
    assert "123.57" not in read(columns + ["ssn"], [2, 3])
    assert "123.57" not in read(columns, [2, 1])
    assert "123.57" not in read(columns + columns, [2, 3])
    assert "123.57" not in read([f"very_wide_column_{i}" * 9 for i in range(30)], [2, 3])


def test_project_bound_sources_and_group_sizes_before_optional_details():
    from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result

    def project(columns, sizes):
        rows = [{"statistic": 4.1, "group_sizes": sizes, "notes": ["context " * 24] * 16} for _ in range(12)]
        payload = {"result": {"operation_id": "test.t_tests", "source_columns": columns,
                              "result": {"test_type": "t_tests", "results": rows, "source_columns": ["unbound"]}}}
        item, _ = _public_operation_artifact_result("workflow_capability_result", payload)
        assert item["_omitted_item_count"] and item["results"][0]["statistic"] == 4.1
        return item

    names = [f"factor_{i}" for i in range(9)]
    item = project(names, [3, 2])
    assert item["source_columns"] == names and item["source_columns_incomplete"] is False, (
        "Reserve space for the original source bindings before charging optional result text")
    assert item["results"][0]["group_sizes"] == [3, 2]
    assert project(names * 2, [3, 2])["source_columns_incomplete"] is True
    assert project(["wide" * 100], [2, 3])["source_columns_incomplete"] is True
    truncated = project(names, [3] * 16 + [1])["results"][0]
    assert truncated["group_sizes_incomplete"] is True, "Never treat a truncated group list as a safe minimum"


def test_wide_binding_keeps_the_effect_and_group_checks_ahead_of_optional_text():
    from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result

    names = [f"feature_{i}" for i in range(70)]
    row = {"assumptions": ["long text " * 25] * 16, "group_sizes": [12, 13],
           "effect": {"estimate": 0.175, "metric": "risk difference"}}
    payload = {"result": {"operation_id": "test.t_tests", "source_columns": names,
                          "result": {"assumptions": row["assumptions"], "results": [row]}}}
    item, _ = _public_operation_artifact_result("workflow_capability_result", payload)
    assert item["source_columns"] == names and item["source_columns_incomplete"] is False
    assert item["results"][0]["group_sizes"] == [12, 13]
    assert item["results"][0]["effect"] == row["effect"], "Preserve the bound estimate before optional text"


def test_repeated_column_orders_do_not_displace_diagnostics():
    from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result

    names = [f"factor_{i}" for i in range(14)]
    orders = {"ranking": names[::-1], "context": names[1:], "adjustments": names[2:]}
    diagnostics = {f"factor_{i}": i / 17 for i in range(14)}
    effect = {**orders, "scores": diagnostics, "method": "Rank by the declared weights. " * 4,
              "weights": diagnostics}
    row = {"effect": effect, "variables": names[:2], "statistic": 3.2}
    payload = {"result": {"operation_id": "test.t_tests", "source_columns": names,
                          "result": {"results": [row]}}}
    shown, _ = _public_operation_artifact_result("workflow_capability_result", payload)
    assert shown["source_columns"] == names
    displayed = shown["results"][0]
    assert displayed["variables"] == row["variables"]
    view = displayed["effect"]
    assert view["method"] == effect["method"] and view["scores"] == view["weights"] == diagnostics, (
        "Retain method labels and numerical diagnostics when the same source names recur in several orders")
    for key, values in orders.items():
        assert (json.loads(view[key]) if isinstance(view[key], str) else view[key]) == values


def _guard(tmp_path, receipt, policy, form, *, step=None, **extra):
    save_policy(tmp_path, policy)
    facts = {"status": "completed", "operation_id": "operation.multi_step", "results": [{"research": receipt, **(step or {})}], **extra}
    if form == "confirmation":
        messages = [{"role": "system", "name": "workbench_operation_result", "content": outcome_text(facts)}]
    else:
        messages = [{"role": "assistant", "tool_calls": [{"id": "test", "type": "function", "function": {
            "name": "run_operation", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "test", "content": json.dumps({"ok": True, "output": facts})}]
    with egress_project(tmp_path):
        return guard_outgoing_messages(messages, base_url="https://remote.example/v1")[-1]["content"]


@pytest.mark.parametrize("form", ["confirmation", "tool"])
@pytest.mark.parametrize("conflict", [{"step": {"status": "failed"}}, {"operation": {"status": "failed"}},
                                      {"verification": {"passed": False}}])
def test_contradictory_execution_never_shares_a_result_even_when_the_policy_permits_it(tmp_path, form, conflict):
    text = _guard(tmp_path, _receipt(), EgressPolicy(), form, executed=True, **conflict)
    assert "9812.75" not in text and "PrivateLevel" not in text, "Withhold results when the recorded state disagrees"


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


@pytest.mark.parametrize("mode", ["confirmation", "tool", "read"])
def test_treatment_result_uses_model_and_all_source_permissions(tmp_path, mode):
    from tests.test_treatment_effects_pack import _fit, _frame
    from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result

    packet = _fit(_frame(80, 9)[0], "ATT")
    packet["result"]["estimate"] = 9023.1234
    packet["result"]["covariate_columns"] = [f"control{i}" for i in range(22)] + ["private_control"]
    public, _ = _public_operation_artifact_result("p7_analysis", {"result": packet})
    assert public["source_column_count"] == 25
    step = {"operation_id": packet["operation_id"], "artifacts": [{"result": public}]}
    facts = {"status": "completed", "operation_id": "operation.multi_step", "results": [step]}
    if mode == "confirmation":
        messages = [{"role": "system", "name": "workbench_operation_result", "content": outcome_text(facts)}]
    else:
        tool = "run_operation" if mode == "tool" else "inspect_operation_artifact"
        output = facts if mode == "tool" else {"artifact_evidence": {"result": public}}
        messages = [{"role": "assistant", "tool_calls": [{"id": "x", "type": "function", "function": {
            "name": tool, "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "x", "content": json.dumps({"ok": True, "output": output})}]
    limited = EgressPolicy(providers={"remote": frozenset({"workbench_state", "schema", "metadata", "aggregate"})})
    for policy, visible in [(EgressPolicy(), True), (limited, False),
                            (EgressPolicy(columns={"private_control": "restricted"}), False)]:
        save_policy(tmp_path, policy)
        with egress_project(tmp_path):
            content = guard_outgoing_messages(messages, base_url="https://remote.example/v1")[-1]["content"]
        assert ("9023.1234" in content) is visible
        assert ("Influence function" in content) is visible
