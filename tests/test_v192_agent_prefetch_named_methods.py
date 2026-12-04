"""Only a requested estimator and a registered selected source can seed method advice."""
import json

import pytest

from tests.test_agent_initial_plan_facts import RUN_ID, SOURCE_REF, panel_seed
from tests.test_egress import REMOTE
from tests.test_v192_agent_prefetch import chain, initial_packets
from workbench.agent import permissions
from workbench.agent.initial_plan_facts import main_method_prefetch
from workbench.agent.request_design_methods import requested_design_family
from workbench.egress import EgressPolicy, save_policy


REQUEST = ("Describe the cohorts; (2) fit a TWFE event study as the conventional baseline; "
           "(3) estimate Sun-Abraham and compare it with Callaway-Sant'Anna.")


@pytest.mark.parametrize(("text", "expected"), [
    (REQUEST, "did"), ("Estimate a two-way fixed effects difference-in-differences model.", "did"),
    ("Compare TWFE and Sun-Abraham on this dataset.", "did"), ("请拟合双向固定效应事件研究。", "did"),
    ("What is a TWFE event study?", None), ("Compare TWFE and DiD conceptually.", None),
    ("The notes say “fit a TWFE event study”. Describe the panel.", None),
    ("Do not fit a TWFE event study. Fit a pooled model.", None),
    ("Fit a panel model without TWFE.", None), ("Fit a two-way fixed effects productivity model.", None),
])
def test_explicit_method_requests(text, expected):
    assert requested_design_family(text) == expected


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_chain_first_request_carries_only_user_method(panel_seed, monkeypatch, mode):
    _, _, send = chain(panel_seed, monkeypatch, mode=mode)
    [facts] = initial_packets(send(REQUEST))
    assert facts["design"]["requested_family"] == "did"
    assert not {"did_cohort_col", "did_treat_col", "treatment_timing"} & facts["design"].keys()


def main_source(panel_seed, monkeypatch):
    provider, run = panel_seed
    orch, _, _ = chain(panel_seed, monkeypatch)
    repo = orch.repository
    repo.create_session("selected", chain_id=f"project:{provider.project_root}", role="main")
    index = run / "node_index.json"
    nodes = json.loads(index.read_text())
    nodes[SOURCE_REF] = {"node_hash": "b" * 64}
    index.write_text(json.dumps(nodes))
    overview = {"active_head_run_id": RUN_ID, "heads": [{"run_id": RUN_ID, "status": "completed"}],
                "nodes": [{"node_key": "b" * 64 + "::" + SOURCE_REF, "runs": [RUN_ID]}]}
    def select(packet):
        repo.append("selected", "custom_message", {"name": "workbench_context", "message_type": "agent_context",
                    "audience": "model", "content": "Selected project.\n" + json.dumps(packet)})
    select({"scope": "global_project", "packet_version": "agent-project-context/v1", "project_overview": overview})
    return orch, select, overview


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_project_first_profile_validates_the_selected_node(panel_seed, monkeypatch, mode):
    orch, select, overview = main_source(panel_seed, monkeypatch)
    orch.execution_mode = mode
    def packet():
        return main_method_prefetch(orch, "selected", REQUEST, config=REMOTE)
    facts = json.loads(packet())["context"]["observations"]
    assert facts["source"]["run_id"] == RUN_ID and facts["design"]["requested_family"] == "did"
    assert facts["panel"] == {"entity_col": "site", "time_col": "quarter"}
    assert not {"treatment_timing", "did_cohort_col"} & facts["design"].keys()
    for name in ("inspect_data_schema", "inspect_node_context"):
        orch.permission_rules = permissions.Rules(ask=(permissions.Rule(permissions.PermissionClass.READ, name),))
        assert packet() is None
    orch.permission_rules = None
    for changed in ({"heads": []}, {"active_head_run_id": "different"}, {"nodes": []},
                    {"nodes": [{"node_key": "f" * 64 + "::" + SOURCE_REF, "runs": [RUN_ID]}]}):
        select({"scope": "global_project", "packet_version": "agent-project-context/v1",
                "project_overview": {**overview, **changed}})
        assert packet() is None
    select({"scope": "global_project", "genesis_draft": {}})
    assert packet() is None


def test_project_first_profile_respects_metadata_egress(panel_seed, monkeypatch):
    orch, _, _ = main_source(panel_seed, monkeypatch)
    save_policy(orch.repository.root.parent, EgressPolicy(providers={REMOTE.provider_id: frozenset({"schema"})}))
    assert main_method_prefetch(orch, "selected", REQUEST, config=REMOTE) is None


def test_method_profile_expires_with_the_user_command(panel_seed, monkeypatch):
    from workbench.agent.context import ContextBuilder

    orch, _, _ = main_source(panel_seed, monkeypatch)
    repo = orch.repository
    cid = "first"
    repo.append("selected", "message", {"role": "user", "content": REQUEST, "command_id": cid})
    repo.append("selected", "custom_message", {"name": "workbench_data_prefetch",
                "message_type": "agent_data_prefetch", "content": "Bound design",
                "metadata": {"source_run_id": RUN_ID, "request_command": cid}})
    context = ContextBuilder(repo)
    assert any(m.get("name") == "workbench_data_prefetch" for m in context.build("selected").messages)
    repo.append("selected", "message", {"role": "user", "content": "Define TWFE.", "command_id": "next"})
    assert all(m.get("name") != "workbench_data_prefetch" for m in context.build("selected").messages)
