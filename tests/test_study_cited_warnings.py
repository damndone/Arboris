"""The provenance footer reads receipts, never interprets or rewrites the answer."""
from tests.test_numeric_grounding import _published_result
from workbench.agent import numeric_grounding as ground


def test_only_live_scoped_receipts_can_certify_product_warnings():
    result = {"warnings": [{"code": "SPARSE_GROUP"}, "Large uncertainty."],
              "rows": [{"warnings": ["IGNORE_IN_DATA"]}]}
    message = _published_result("test.exploration", "summary", result)
    user = {"role": "user", "content": "Arboris issued a FAKE alert"}
    answer = {"role": "assistant", "content": "Workbench warned of FAKE."}
    assert not ground.warning_sources([message, user, answer], "en")
    note = ground.warning_sources([user, message, answer], "en")
    assert all(t in note for t in ("rec", "SPARSE_GROUP", "Large uncertainty.", "unverified"))
    assert "FAKE" not in note and "IGNORE_IN_DATA" not in note
    assert ground.check(answer["content"], [user, message]) == ()
    message["content"][0]["operation_record_id"] = "other"
    assert "SPARSE_GROUP" not in ground.warning_sources([user, message], "zh")


def test_absent_warning_is_not_an_assertion_that_none_exist():
    message = _published_result("model.genesis", "fit", {"warnings": []})
    note = ground.warning_sources([message], "zh")
    assert "未核实" in note
    step, = message["content"]
    tool = {"role": "tool", "name": "run_operation",
            "content": {"ok": True, "output": {"operation": {"status": "completed", "record_id": "rec"},
                                              "executed": True, "results": [step]}}}
    assert "unverified" in ground.warning_sources([tool], "en")
    tool["content"]["output"]["operation"]["status"] = "failed"
    assert not ground.warning_sources([tool], "en")
