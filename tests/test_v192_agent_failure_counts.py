"""A reply may repeat how many observations a recorded failure stopped on, and nothing more.

Live acceptance B1 on 21d3d62cd (2026-12-26): HC3 did not exist because one observation fitted itself. The reply said so
and named data row 7, and the number check called its "1 observation" unsupported.
"""
import json

import pytest

from workbench.agent.numeric_grounding import check
from workbench.agent.operation_outcome import published_outcome, recorded_failure

REASON = ("workflow did not complete; failed steps: fit: OLS_HC3_UNDEFINED: HC3 standard errors do not exist for this "
          "model, because 1 observation(s) fit themselves exactly (leverage 1): data row 7. Merge that category.")
REPLY = "数据中有 1 个观测（第 7 行）完全拟合自身，因此 HC3 未定义。"


def asked(reason=REASON, status="failed"):
    facts = {"operation_id": "operation.multi_step", "proposal_id": "p", "operation_record_id": "oprec_a", "status": status,
             "error": {"type": "ValueError", "message": reason}}
    return {"role": "system", "name": "workbench_operation_result", "content": published_outcome(facts)}


def automatic(reason=REASON, status="failed"):
    return {"role": "tool", "name": "run_operation", "content": json.dumps({"ok": True, "output": {
        "executed": False, "operation": {"record_id": "oprec_a", "status": status, "error": {"message": reason}}}})}


def said(reply, *results):
    return [finding.text for finding in check(reply, [{"role": "user", "content": "做 OLS。"}, *results])]


@pytest.mark.parametrize("receipt", [asked, automatic])
def test_the_count_a_recorded_failure_names_can_be_repeated(receipt):
    assert recorded_failure(receipt()) == REASON
    assert said(REPLY, receipt()) == []
    assert said("One category has 1 observation, so HC3 is undefined.", receipt()) == []


def test_a_receipt_restored_as_plain_text_reads_the_same():
    restored = asked()
    restored["content"] = str.__str__(restored["content"])
    assert said(REPLY, restored) == []


@pytest.mark.parametrize("receipt", [asked, automatic])
def test_another_count_or_a_sample_size_is_still_flagged(receipt):
    assert said(REPLY.replace("1 个观测", "3 个观测"), receipt()) == ["3"]
    assert said("模型的样本量为 1。", receipt()) == ["1"]
    assert said("n = 1", receipt()) == ["1"]


def test_a_failure_certifies_no_statistic():
    assert said("dose 的标准误是 0.162。", asked(REASON + " The standard error was 0.162.")) == ["0.162"]


@pytest.mark.parametrize("reason", [
    "needs at least 30 observations", "fewer than 30 rows remain", "use 2 to 30 rows",
    'This line writes a count as a sample size: "we kept 30 observations". Remove it.',
])
def test_a_requirement_or_quoted_text_is_no_count(reason):
    assert said("用了 30 个观测。", asked(reason)) == ["30"]


def test_a_long_reason_that_was_cut_still_names_its_count():
    cut = asked(REASON + " x" * 600)
    assert recorded_failure(cut).startswith("workflow did not complete")
    assert said(REPLY, cut) == []


@pytest.mark.parametrize("message", [
    asked(status="completed"), automatic(status="completed"),
    {"role": "tool", "name": "run_operation", "content": json.dumps({"ok": False, "error": REASON})},
    {"role": "assistant", "content": REASON}, {"role": "tool", "name": "run_operation", "content": "not json"},
])
def test_only_an_operation_that_ran_and_failed_has_a_recorded_reason(message):
    assert recorded_failure(message) is None
