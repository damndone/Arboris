"""An explicit fit can be proposed from the first real Ask request."""
import json

import pytest

from tests.test_agent_initial_plan_facts import RUN_ID, panel_seed
from tests.test_egress import REMOTE
from tests.test_v192_agent_prefetch import chain, initial_packets
from workbench.agent.request_design_methods import requested_design_family
from workbench.agent.initial_plan_facts import facts_message


def fit_contract(body):
    return next((json.loads(m["content"])["observations"] for m in body["messages"]
                 if m.get("name") == "workbench_fit_contract"), None)


def test_explicit_fit_first_request_binds_live_workflow(panel_seed, monkeypatch):
    focus = {"kind": "node", "id": "model:ols_1", "run_id": panel_seed[1].name}
    _, _, send = chain(panel_seed, monkeypatch, focus=focus)
    payload = fit_contract(send("Fit 2SLS to the registered data."))
    assert payload is not None
    assert payload["iv_workflow_fields"]["changes.steps[].spec.model_family"] == "iv_2sls"
    target = payload["inspected_address"]["target"]
    assert target == {"node_ref": focus["id"], "run_id": panel_seed[1].name}
    assert payload["inspected_address"]["preconditions"]["active_head_run_id"] == target["run_id"]
    assert fit_contract(send("Fit GMM instead of 2SLS.")) is None
    assert fit_contract(send("只读取保存的结果，不要重新拟合。比较当前 IV/2SLS 与同源 OLS。")) is None


def test_progressive_explicit_fit_declares_a_workflow_within_the_starter(panel_seed, monkeypatch):
    from tests.test_progressive_disclosure import SWITCH, attach_protocol, offered

    monkeypatch.setenv(SWITCH, "1")
    focus = {"kind": "node", "id": "model:ols_1", "run_id": panel_seed[1].name}
    _, core, send = chain(panel_seed, monkeypatch, focus=focus)
    attach_protocol(core.repository, core.session_id)
    body = send("Fit 2SLS to the registered data.")
    assert fit_contract(body)["iv_workflow_fields"]
    assert len(offered(body)) <= 12
    props = offered(body)["run_operation"]["parameters"]["properties"]
    assert props["operation_id"]["enum"] == ["operation.multi_step"] and "fit_ref" not in props


def test_narrowed_or_stale_scope_skips_bound_fit(panel_seed, monkeypatch):
    from tests.test_v192_agent_prefetch import REMOTE
    from workbench.egress import EgressPolicy, save_policy

    run = panel_seed[1].name
    focus = {"kind": "node", "id": "model:ols_1", "run_id": run}
    orch, core, send = chain(panel_seed, monkeypatch, focus=focus)
    question = "Fit two-stage least squares."
    save_policy(panel_seed[0].project_root, EgressPolicy(providers={REMOTE.provider_id: frozenset({"metadata"})}))
    assert "inspected_address" not in (fit_contract(send(question)) or {})
    save_policy(panel_seed[0].project_root, EgressPolicy())
    tools = core.tools
    core.attach_tools([t for t in tools if t["tool_id"] != "inspect_operation_contract"], core.tool_runtime)
    assert fit_contract(send(question)) is None
    core.attach_tools(tools, core.tool_runtime)
    orch.repository.append("session", "custom_message", {
        "message_type": "agent_focus", "name": "workbench_agent_focus", "audience": "model",
        "content": "A different focus.", "metadata": {"focus": {**focus, "run_id": "different-run"}},
    })
    assert fit_contract(send(question)) is None


def test_project_high_denial_stops_prefetch_before_contract_inspection(panel_seed, monkeypatch):
    from workbench.agent.permissions import PermissionClass, Rule, Rules

    focus = {"kind": "node", "id": "model:ols_1", "run_id": panel_seed[1].name}
    orch, core, send = chain(panel_seed, monkeypatch, focus=focus)
    orch.permission_rules = Rules(deny=(Rule(PermissionClass.EXTERNAL), Rule(PermissionClass.HIGH)))
    def unexpected_read(*args, **kwargs):
        raise AssertionError("denied workflow must not inspect its contract")
    monkeypatch.setattr(core.tool_runtime, "execute", unexpected_read)
    body = send("Fit 2SLS to the registered data.")
    assert fit_contract(body) is None
    policy, = [json.loads(m["content"])["observations"] for m in body["messages"] if m.get("name") == "workbench_fit_policy"]
    assert policy["denied"] and "model.genesis" in policy["reason"]
    assert "target" not in policy and "preconditions" not in policy
    tool = next(t["function"] for t in body["tools"] if t["function"]["name"] == "inspect_operation_contract")
    assert "iv_workflow_fields" not in tool.get("description", "")
    comparison = send("Compare the two saved models without refitting.")
    assert all(m.get("name") != "workbench_fit_policy" for m in comparison["messages"])
    assert any(t["function"]["name"] == "inspect_project_model_coefficients" for t in comparison["tools"])
    core.attach_tools([t for t in core.tools if t["tool_id"] != "inspect_operation_contract"], core.tool_runtime)
    narrower = send("Fit 2SLS to the registered data.")
    assert not any(m.get("name") in {"workbench_fit_policy", "workbench_fit_contract"} for m in narrower["messages"])


@pytest.mark.parametrize(("question", "requested"), [
    ("Fit 2SLS using the declared instrument.", True),
    ("Fit OLS instead of 2SLS.", False),
    ("Fit OLS. Compare with the saved 2SLS result.", False),
    ("拟合 OLS，不要使用 2SLS。", False),
    ("Compare the saved OLS and 2SLS results.", False),
])
def test_requested_estimator_reaches_the_normal_ask_packet(panel_seed, monkeypatch, question, requested):
    focus = {"kind": "node", "id": "model:ols_1", "run_id": panel_seed[1].name}
    _, _, send = chain(panel_seed, monkeypatch, focus=focus)
    body = send(question)
    packets = initial_packets(body)
    assert any(p.get("design", {}).get("requested_family") == "iv_2sls" for p in packets) == requested
    assert (fit_contract(body) is not None) == requested
    if requested:
        assert packets[0]["design_advice"]["candidates"] == []
        assert any("instrument" in note for note in packets[0]["design_advice"]["needs_confirmation"])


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


def test_method_profile_expires_with_the_user_command(panel_seed, monkeypatch):
    from workbench.agent.context import ContextBuilder

    orch, _, _ = chain(panel_seed, monkeypatch)
    repo = orch.repository
    cid = "first"
    repo.append("session", "message", {"role": "user", "content": REQUEST, "command_id": cid})
    repo.append("session", "custom_message", {"name": "workbench_data_prefetch",
                "message_type": "agent_data_prefetch", "content": "Bound design",
                "metadata": {"source_run_id": RUN_ID, "request_command": cid}})
    context = ContextBuilder(repo)
    assert any(m.get("name") == "workbench_data_prefetch" for m in context.build("session").messages)
    repo.append("session", "message", {"role": "user", "content": "Define TWFE.", "command_id": "next"})
    assert all(m.get("name") != "workbench_data_prefetch" for m in context.build("session").messages)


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
    note = {"role": "system", "name": "workbench_data_prefetch", "content": facts_message(facts, "Prefetched.")}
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
