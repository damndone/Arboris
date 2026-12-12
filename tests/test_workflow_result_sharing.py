"""Policy parity for confirmed, executed and reopened workflow evidence."""
import json

import pytest

from workbench.agent.operation_outcome import outcome_text
from workbench.egress import EgressPolicy, egress_project, guard_outgoing_messages, save_policy

STATE = EgressPolicy(providers={"remote": frozenset({"workbench_state"})})
TABLES = EgressPolicy(providers={"remote": frozenset({"workbench_state", "schema", "metadata", "aggregate"})})


def send(root, policy, *, steps=None, read=None, confirmation=False, text=None):
    save_policy(root, policy)
    if confirmation:
        facts = {"status": "completed", "operation_id": "operation.multi_step", "results": steps}
        messages = [{"role": "system", "name": "workbench_operation_result", "content": text or outcome_text(facts)}]
    else:
        tool = "inspect_operation_artifact" if read else "run_operation"
        output = read or {"executed": True, "operation": {"status": "completed"}, "results": steps}
        messages = [{"role": "assistant", "tool_calls": [{"tool_call_id": "call", "tool_id": tool}]},
                    {"role": "tool", "tool_call_id": "call", "content": json.dumps({"ok": True, "output": output})}]
    with egress_project(root):
        return guard_outgoing_messages(messages, base_url="https://model.invalid/v1")[-1]["content"]


@pytest.mark.parametrize("mode", ["confirmation", "execution", "read"])
def test_statistical_attachments_have_the_same_disclosure_rules(tmp_path, mode):
    def view(policy, **changes):
        item = {"operation_id": "test.t_tests", "source_columns": ["band", "weight"],
                "results": [{"statistic": 867.125, "group_sizes": [4, 3]}], **changes}
        if mode == "read":
            return send(tmp_path, policy, read={"artifact_evidence": {"available": True, "result": item},
                        "selection": {"field": "label", "matched": 47, "of": 52, "values": ["PrivateBand"]}})
        return send(tmp_path, policy, steps=[{"status": "completed", "artifacts": [{"result": item}]}],
                    confirmation=mode == "confirmation")

    visible = view(TABLES)
    assert "867.125" in visible
    if mode == "read":
        assert json.loads(visible)["output"]["selection"]["matched"] == 47
    hidden = view(EgressPolicy(columns={"band": "restricted"}))
    assert "867.125" not in hidden and "PrivateBand" not in hidden and '"matched"' not in hidden, (
        "Apply protected source checks to the entire result including any selection counts")
    assert "867.125" not in view(STATE)
    assert "867.125" not in view(TABLES, _truncated_keys={"source_columns": "kept 2 of 6"})
    for condition in ({"group_sizes": [4, 1]}, {"group_sizes": [4, 3], "group_sizes_incomplete": True},
                      {"group_sizes": [4], "_truncated_keys": {"group_sizes": "kept 1 of 2"}},
                      {"_omitted_keys": ["group_sizes"]}):
        assert "867.125" not in view(TABLES, results=[{"statistic": 867.125, **condition}]), (
            "Do not infer safe cell sizes from an incomplete list")
    assert "867.125" in view(EgressPolicy(), _omitted_item_count=2, source_columns_incomplete=False)


@pytest.mark.parametrize("confirmation", [True, False])
def test_results_require_their_reader_permissions_but_state_and_identifiers_remain_visible(tmp_path, confirmation):
    def view(policy, *steps):
        return send(tmp_path, policy, steps=list(steps), confirmation=confirmation)

    artifact = {"artifacts": [{"artifact_id": "units", "result": {"average": 981.37}}]}
    fit = {"model_estimates": {"models": [{"estimate": 821.75}]}}
    ids = {"status": "completed", "artifacts": [{"artifact_id": "label-only", "available": False}]}
    assert "label-only" in view(STATE, ids)
    assert "981.37" in view(TABLES, artifact)
    assert "981.37" not in view(STATE, artifact), "Never send aggregate results under only workbench_state"
    assert "821.75" not in view(TABLES, fit), "Inline model output requires the coefficient reader permission"
    assert "821.75" in view(EgressPolicy(), fit)
    assert "821.75" not in view(TABLES, artifact, fit)
    model_only = EgressPolicy(providers={"remote": frozenset({"workbench_state", "model_result"})})
    assert "981.37" not in view(model_only, fit, artifact)
    assert "821.75" in view(model_only, fit)
    if not confirmation:
        assert json.loads(view(STATE, artifact))["output"]["operation"]["status"] == "completed"


def test_legacy_scoped_confirmation_and_broken_result_do_not_escape_filtering(tmp_path):
    facts = {"status": "completed", "operation_id": "operation.multi_step",
             "results": [{"artifacts": [{"result": {"statistic": 791.31}}]}]}
    scoped = outcome_text(facts).replace("again): [", 'again), all read_with {"operation_record_id":"op"}: [')
    assert "791.31" in send(tmp_path, TABLES, confirmation=True, text=scoped)
    assert "791.31" not in send(tmp_path, STATE, confirmation=True, text=scoped)
    assert "791.31" not in send(tmp_path, TABLES, confirmation=True, text=scoped[:-1])
