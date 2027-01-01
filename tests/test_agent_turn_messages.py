"""Server-written closing messages: user's language, facts from the proposal."""

from workbench.agent.turn_messages import (
    budget_exhausted_message,
    detect_language,
    matches_language,
    proposal_summary,
    recheck_facts,
)


def test_language_detection() -> None:
    assert detect_language("把 region 作为分类变量加进模型") == "zh"
    assert detect_language("run ols on dataset:demo") == "en"
    assert detect_language("对 wage 做 OLS 回归") == "zh"
    assert detect_language(None) == "en"
    assert not matches_language("I'll submit the proposal now.", "zh")


def test_a_multi_step_proposal_is_summarised_from_its_steps() -> None:
    proposal = {
        "operation_id": "operation.multi_step",
        "changes": {
            "steps": [
                {"operation_id": "data.subset", "spec": {"filters": [{"column": "age", "op": "ge", "value": 25}]}},
                {"operation_id": "model.genesis", "spec": {"model_family": "ols"}},
            ]
        },
    }
    text = proposal_summary(proposal, "zh")
    assert text.startswith("已生成待确认的提案（operation.multi_step），尚未执行")
    # Sentences from the proposal's own content, not raw JSON.
    assert "1. 保留满足 age ≥ 25 的行" in text and "2. 估计 OLS 模型" in text
    assert "Keep rows" not in text and "Estimate" not in text
    english = proposal_summary(proposal, "en")
    assert "1. Keep rows where age ≥ 25" in english and "2. Estimate OLS model" in english
    assert "has not run yet" in english


def test_the_budget_message_says_what_was_tried_and_why_it_stopped() -> None:
    text = budget_exhausted_message(
        "zh", "max_steps_exceeded",
        ["list_project_datasets", "inspect_node_context", "list_project_datasets"],
        "source run does not satisfy the OLS golden-flow contract",
    )
    assert "步数预算已用完" in text
    assert "list_project_datasets、inspect_node_context" in text
    assert "OLS golden-flow" in text


def test_a_rechecked_card_says_what_changed_and_which_card_it_replaces() -> None:
    from workbench.agent.context_compiler import FRESHNESS_DEPENDENCY_FIELDS, FRESHNESS_DEPENDENCY_LABELS

    assert all(set(labels) == set(FRESHNESS_DEPENDENCY_FIELDS) for labels in FRESHNESS_DEPENDENCY_LABELS.values())
    proposal = {"operation_id": "operation.multi_step", "changes": {"steps": []}}
    assert recheck_facts({"proposal": proposal}) is None
    changed = recheck_facts({"changed_dependencies": ["user_focus", "dataset_profile"], "replaces_proposal_id": "p_old"})
    assert "变化的是：目标或模式、数据。旧卡片 p_old 已撤下。" in proposal_summary(proposal, "zh", changed)
    assert "what changed: goal or mode, data. The old card p_old was withdrawn." in proposal_summary(proposal, "en", changed)
    unknown = proposal_summary(proposal, "zh", recheck_facts({"changed_dependencies": None, "replaces_proposal_id": "p"}))
    assert "无法确定具体哪些条件变了" in unknown
    assert "沿用原卡片" in proposal_summary(proposal, "zh", recheck_facts({"changed_dependencies": []}))
    assert "变化" not in proposal_summary(proposal, "zh")


def test_text_after_the_step_list_is_its_own_paragraph() -> None:
    proposal = {"operation_id": "operation.multi_step", "changes": {"steps": [{"operation_id": "model.genesis", "spec": {"model_family": "ols"}}]}}
    recheck = recheck_facts({"changed_dependencies": ["user_focus"], "replaces_proposal_id": "p_old"})
    paragraphs = proposal_summary(proposal, "zh", recheck).split("\n\n")
    assert paragraphs[0].endswith("1. 估计 OLS 模型")
    assert proposal_summary(proposal, "en", recheck).split("\n\n")[0].endswith("1. Estimate OLS model")
    assert paragraphs[1].startswith("已按原方案") and paragraphs[2].startswith("请在提案卡片")
