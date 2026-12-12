from copy import deepcopy

import pytest

from tests.test_treatment_effects_pack import _fit, _frame
from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result
from workbench.agent.request_projection import _bounded_workflow_summaries


@pytest.mark.parametrize("method,expected", [
    ("aipw", "Influence function"), ("ipw", "Influence function with estimated propensity"),
    ("ra", "Bootstrap (7 valid resamples)")])
def test_inference_comes_from_execution_and_survives_history_with_its_reference(method, expected):
    packet = _fit(_frame(90, 11)[0], "ATC", method, bootstrap_replications=7)
    original = deepcopy(packet)
    result, _ = _public_operation_artifact_result("p7_analysis", {"result": packet})
    assert packet == original
    assert result["inference"].startswith(expected)
    reference = {"artifact_id": "a", "operation_record_id": "op", "artifact_type": "p7_analysis", "sha256": "b" * 64}
    artifact = {"artifact_id": "a", "artifact_type": "p7_analysis", "evidence_ref": reference, "result": result}
    step = {"operation_id": packet["operation_id"], "status": "completed", "step_id": "estimate",
            "artifacts": [artifact], "operation_record_id": "op"}
    receipt, = _bounded_workflow_summaries([step])
    assert receipt["inference"] == result["inference"] and receipt["evidence_ref"]["sha256"] == "b" * 64
    assert not _bounded_workflow_summaries([dict(step, operation_record_id="other")])
    for wrong in (None, "bootstrap_bad", "unknown"):
        packet["result"]["se_method"] = wrong
        public, _ = _public_operation_artifact_result("p7_analysis", {"result": packet})
        assert "inference" not in public
