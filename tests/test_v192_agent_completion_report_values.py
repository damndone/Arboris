"""A selected journal requires the actual principal estimate in the displayed Results."""
import pytest

from tests.test_manual_reports import draft, report_case
from tests.test_v192_agent_completion_report_intent import full_report, registry
from workbench.agent.report_intent import validate_text
from workbench.agent.tools import ToolVisibleError
from workbench.services.manual_reports import list_manual_reports


@pytest.mark.parametrize("replacement", ["coefficient/x/p_value", "model/nobs"])
def test_a_registered_but_different_value_cannot_replace_the_principal_estimate(report_case, replacement):
    _, _, run, _ = report_case
    data = draft(report_case)
    facts = {f["field"]: f for f in data["facts"]}
    count, effect, wrong = [facts[field]["id"] for field in ("model/nobs", "coefficient/x/estimate", replacement)]
    intent = {"report_standard": "journal_full_v1", "run_id": run.run_id,
              "source_fingerprint": data["source_fingerprint"], "report_id": None,
              "fact_ids": list(dict.fromkeys([count, effect, wrong])), "figure_ids": []}
    call = registry(report_case)
    result = call("save_report_version", intent, title="Results", text=full_report(count, wrong))
    assert not result.ok and "principal_result_missing" in str(result.error_details)
    assert list_manual_reports(run.root) == []
    result = call("save_report_version", intent, title="Results", text=full_report(count, effect))
    assert result.ok and list_manual_reports(run.root)[0]["id"] == result.output["report_id"]


def test_a_literal_next_to_a_value_marker_does_not_inherit_its_citation(report_case):
    facts = draft(report_case)["facts"]
    fields = {f["field"]: f["id"] for f in facts}
    effect = fields["coefficient/x/estimate"]
    body = full_report(fields["model/nobs"], effect)
    text = body.replace("estimate [[v:", "estimate 976.54 [[v:")
    with pytest.raises(ToolVisibleError, match="numeric_citation_missing|numeric_value_mismatch"):
        validate_text(text, {"facts": facts, "figures": []})
