"""Only a requested estimator and a registered selected source can seed method advice."""
import pytest

from tests.test_agent_initial_plan_facts import RUN_ID, panel_seed
from tests.test_v192_agent_prefetch import chain, initial_packets
from workbench.agent.request_design_methods import requested_design_family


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
