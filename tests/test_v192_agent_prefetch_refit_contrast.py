"""A continuation needs the same user-approved rerun, research command and registered source."""

import pytest

from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_v192_agent_prefetch import chain
from tests.test_egress import REMOTE


@pytest.mark.parametrize("last", ["operation_proposal_declined", "agent_focus", "agent_continuation"])
def test_unbound_continuation_cannot_select_a_fit(panel_seed, monkeypatch, last):
    from workbench.agent.initial_plan_facts import admitted_refit_contrast

    orch, _, _ = chain(panel_seed, monkeypatch)
    orch.repository.append("session", "custom_message", {"message_type": last})
    assert admitted_refit_contrast(orch, "a", "session", config=REMOTE) is None


@pytest.mark.parametrize("revoked", ["metadata", "workbench_state", "predictor", "outcome"])
def test_refit_and_signed_change_follow_current_permissions_on_replay(tmp_path, monkeypatch, revoked):
    import json
    from tests.test_egress import _send
    from workbench.egress import EgressPolicy, REMOTE_DEFAULT_ALLOW, egress_project, save_policy

    facts = {"refit_read_scope": {"owner_run_id": "confirmed-child"},
             "probability_change": {"x": {"y": {"delta": "-37.125"}}}}
    note = {"role": "system", "name": "workbench_data_prefetch", "content": json.dumps(
        {"context": {"protocol_version": "initial-plan-facts/v1", "observations": facts}})}
    with egress_project(tmp_path):
        original = _send(monkeypatch, [note], REMOTE)["messages"][0]["content"]
        assert "confirmed-child" in original and "-37.125" in original
        if revoked in ("metadata", "workbench_state"):
            policy = EgressPolicy(providers={REMOTE.provider_id: REMOTE_DEFAULT_ALLOW - {revoked}})
        else:
            policy = EgressPolicy(columns={("x" if revoked == "predictor" else "y"): "restricted"})
        save_policy(tmp_path, policy)
        sent = _send(monkeypatch, [note], REMOTE)["messages"][0]["content"]
    assert "-37.125" not in sent
    if revoked in ("metadata", "workbench_state"):
        assert "confirmed-child" not in sent
