"""An explicit two-by-two DID request travels beside the admitted source profile."""
import json

import pytest

from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_v192_agent_prefetch import chain, initial_packets
from tests.test_egress import REMOTE
from workbench.artifacts import register_artifact, write_json
from workbench.egress import EgressPolicy, save_policy


QUESTION = ("Two cities participate, one treatment group and one control group. A dummy marks the post "
            "intervention period; zero denotes the pre-intervention period. What was the average increase "
            "in deposits, as estimated by the difference-in-differences approach?")


@pytest.mark.parametrize("question,expected", [
    (QUESTION, True),
    ("Use a 2×2 DID with repeated cross sections without individual panel IDs.", True),
    ("请用双重差分估计处理组与对照组干预前后的变化，两期数据没有面板 ID。", True),
    ("Use a 2×2 DID instead of OLS.", True),
    ("Estimate OLS rather than a 2×2 DID.", False),
    ("估计普通回归，不要用两组两期双重差分。", False),
    ("估计面板模型下的两组两期双重差分。", False),
    ("Estimate a two-group two-period DID.", True),
    ("估计两组两期的双重差分。", True),
    ("Fit OLS using the treatment group and control group before and after.", False),
    ("Estimate the effect using staggered adoption. " + QUESTION, False),
    ("Estimate a two-group two-period DID for panel data.", False),
    ("Use multiple pre-periods. " + QUESTION, False),
    ("Estimate OLS. Do not use a two-group two-period DID.", False),
    ("Estimate a DID with a treatment group and a control group.", False),
])
def test_only_explicit_two_by_two_intent_reaches_first_request(panel_seed, monkeypatch, question, expected):
    _, run = panel_seed
    router = run / "staged" / "analysis_router.json"
    index_path = run / "artifacts_index.json"
    index = json.loads(index_path.read_text())
    index["artifacts"] = [entry for entry in index["artifacts"] if entry["artifact_id"] != "analysis_router"]
    write_json(index_path, index)
    write_json(router, {"kind": "cross_section"})
    register_artifact(run, "analysis_router", router, "metadata", "analysis_router", ["data_profile"])
    _, _, send = chain(panel_seed, monkeypatch)
    facts, = initial_packets(send(question))
    assert (facts["design"].get("comparison_intent") == "two_group_two_period_did") is expected
    assert not {"did_treat_col", "did_post_col"} & facts["design"].keys()


def test_registered_panel_and_denied_profile_do_not_emit_intent(panel_seed, monkeypatch):
    provider, _ = panel_seed
    _, _, send = chain(panel_seed, monkeypatch)
    panel, = initial_packets(send(QUESTION))
    assert "comparison_intent" not in panel["design"]
    save_policy(provider.project_root, EgressPolicy(providers={REMOTE.provider_id: frozenset({"schema"})}))
    private, = initial_packets(send(QUESTION))
    assert private["egress_withheld"] and "design" not in private


def test_method_explanation_does_not_request_a_did_fit(panel_seed, monkeypatch):
    _, _, send = chain(panel_seed, monkeypatch)
    assert initial_packets(send("What is a 2×2 DID?")) == []
