"""Outcome shape and a distributional question refine continuous-outcome advice before the primary fit."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from tests.test_agent_initial_plan_facts import RUN_ID, panel_seed
from tests.test_egress import REMOTE
from tests.test_v192_advisor_design import advise, facts, families
from tests.test_v192_agent_prefetch import chain
from workbench.agent.initial_plan_facts import initial_plan_facts, prefetch_message
from workbench.agent.request_design_methods import asks_outcome_distribution
from workbench.artifacts import sha256_file
from workbench.egress import EgressPolicy, save_policy
from workbench.profiling import profile_frame
from workbench.egress import INITIAL_PLAN_FACTS_PROTOCOL

__all__ = ["panel_seed"]


def test_profile_records_minimum_and_sample_skewness_for_numeric_columns():
    profile = profile_frame(pd.DataFrame({"x": [1.0, 2.0, 3.0, 10.0], "empty": pd.Series([None] * 4, dtype="float64"), "name": list("abcd")}))
    x = profile["columns"]["x"]
    assert x["min"] == 1.0 and x["skewness"] == pytest.approx(1.7636326148)
    assert profile["columns"]["empty"]["min"] is None and profile["columns"]["empty"]["skewness"] is None
    assert "skewness" not in profile["columns"]["name"]


def _profile_outcome(run, **stats):
    path = run / "staged" / "data_profile.json"
    profile = json.loads(path.read_text())
    profile["columns"]["outcome"].update(stats)
    path.write_text(json.dumps(profile))
    index = run / "artifacts_index.json"
    registry = json.loads(index.read_text())
    next(r for r in registry["artifacts"] if r["artifact_id"] == "data_profile")["sha256"] = sha256_file(path)
    index.write_text(json.dumps(registry))


@pytest.mark.parametrize(("stats", "expected"), [
    ({"min": 0.4, "skewness": 2.456}, {"column": "outcome", "strictly_positive": True, "skewness": 2.46}),
    ({"min": -1.0, "skewness": 0.1}, {"column": "outcome", "strictly_positive": False, "skewness": 0.1}),
    ({"min": 0.4, "skewness": None}, None),
    ({}, None),
])
def test_initial_facts_carry_the_seed_outcome_shape_from_its_registered_profile(panel_seed, stats, expected):
    provider, run = panel_seed
    _profile_outcome(run, **stats)
    result = initial_plan_facts(provider, owner_run_id=RUN_ID, active_head_run_id=RUN_ID)
    assert result.get("outcome_shape") == expected
    assert all("skewness" not in column for column in result["dataset"]["columns"])


@pytest.mark.parametrize(("policy", "shared"), [
    (None, True),
    (EgressPolicy(providers={REMOTE.provider_id: frozenset({"schema", "metadata", "workbench_state"})}), False),
    (EgressPolicy(columns={"outcome": "restricted"}), False),
])
def test_outcome_shape_is_sent_only_where_aggregates_of_that_column_may_leave(panel_seed, monkeypatch, policy, shared):
    provider, run = panel_seed
    _profile_outcome(run, min=0.4, skewness=2.5)
    if policy is not None:
        save_policy(provider.project_root, policy)
    orch, _, _ = chain(panel_seed, monkeypatch)
    raw = prefetch_message(orch, "a", "session", "Estimate the effect of dose on the outcome.", config=REMOTE)
    assert raw is not None
    assert ("outcome_shape" in json.loads(raw)["context"]["observations"]) is shared


def _skewed(**shape):
    data = facts("continuous")
    data["outcome_shape"] = {"column": "target", "strictly_positive": True, "skewness": 2.5, **shape}
    return data


def test_positive_right_skewed_outcome_asks_for_the_effect_scale_before_the_fit():
    result = advise(_skewed())
    assert families(result) == ["ols"]
    assert result["basis"]["outcome_scale"] == "strictly_positive_right_skewed"
    advice = " ".join(result["needs_confirmation"])
    assert "log(target)" in advice and "recipe_operation_id=log" in advice and "sensitivity" in advice


@pytest.mark.parametrize("shape", [
    {"strictly_positive": False}, {"skewness": 0.6}, {"column": "exposure"}, {"skewness": "2.5"},
])
def test_scale_advice_needs_a_positive_right_skewed_outcome(shape):
    result = advise(_skewed(**shape))
    assert "outcome_scale" not in result["basis"]
    assert not any("log(" in item for item in result["needs_confirmation"])


@pytest.mark.parametrize("kind", ["binary", "count"])
def test_scale_advice_is_for_continuous_outcomes_only(kind):
    data = facts(kind)
    data["outcome_shape"] = {"column": "target", "strictly_positive": True, "skewness": 3.0}
    assert not any("log(" in item for item in advise(data)["needs_confirmation"])


def test_distribution_question_adds_quantile_regression_on_the_full_sample():
    result = advise(facts("continuous", estimand_scope="outcome_distribution"))
    assert families(result) == ["ols", "quantile_regression"]
    assert result["basis"]["estimand_scope"] == "outcome_distribution"
    advice = " ".join(result["needs_confirmation"])
    assert "model_options.quantiles" in advice and "bootstrap_reps" in advice and "Splitting" in advice
    quantile = result["candidates"][1]
    assert quantile["assumptions"] and quantile["checks"]


def test_distribution_question_does_not_add_quantiles_for_a_binary_outcome():
    assert "quantile_regression" not in families(advise(facts("binary", estimand_scope="outcome_distribution")))


@pytest.mark.parametrize(("question", "expected"), [
    ("职业培训对收入的影响，在低收入和高收入的人身上一样吗？", True),
    ("这个政策对整个收入分布的影响是什么？", True),
    ("Does training help low earners as much as high earners? Is the effect the same?", True),
    ("Is the effect different for lower-income and higher-income households?", True),
    ("Estimate the effect at the 10th and 90th percentiles.", True),
    ("我想知道多受一年教育，工资大概会高多少？", False),
    ("What is the average effect of price on demand?", False),
    ("Compare low-dose and high-dose arms.", False),
    ('The file has a column named "quantile". Estimate the mean effect.', False),
])
def test_distribution_intent(question, expected):
    assert asks_outcome_distribution(question) is expected


def test_prefetch_marks_a_distribution_question_and_delivers_quantile_advice(panel_seed, monkeypatch):
    orch, _, _ = chain(panel_seed, monkeypatch)
    question = "请完整分析：dose 对 outcome 的影响在低 outcome 和高 outcome 的单位上一样吗？"
    raw = prefetch_message(orch, "a", "session", question, config=REMOTE)
    design = json.loads(raw)["context"]["observations"]["design"]
    assert design["estimand_scope"] == "outcome_distribution"


def test_a_request_to_complete_a_described_analysis_receives_the_data_prefetch(panel_seed, monkeypatch):
    """dev5 cs_hetero (2026-12-07): words between 完成 and 分析 kept the prefetch, and so all design advice, away."""
    orch, _, _ = chain(panel_seed, monkeypatch)
    question = "我想知道 dose 每增加一单位，outcome 会高多少？请帮我完成一项完整、经得起审稿的分析。"
    raw = prefetch_message(orch, "a", "session", question, config=REMOTE)
    assert json.loads(raw)["context"]["protocol_version"] == INITIAL_PLAN_FACTS_PROTOCOL
