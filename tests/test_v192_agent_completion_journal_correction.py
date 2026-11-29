"""Public report correction retains the registered estimate under one shared retry budget."""
import json

import pytest

from tests.test_llm_chat import _install_upstream, _ok_upstream, api, configured_env, isolated_provider_store
from tests.test_report_quality import _complete_report


@pytest.mark.parametrize("repair", [True, False])
@pytest.mark.parametrize("error", ["wrong_value", "missing_estimate", "uncited"])
def test_final_journal_attempt_supplies_the_actual_estimate(api, configured_env, monkeypatch, error, repair):
    packet = {"report_standard": "journal_full_v1", "report_scope": {"run_id": "fit", "node_count": 1},
              "fact_table": [{"id": "c1", "field": "coefficient/x/estimate", "value": 1.25},
                             {"id": "c2", "field": "coefficient/x/p_value", "value": 0.01},
                             {"id": "c3", "field": "coefficient/z/estimate", "value": 98.5}],
              "figures": [], "excluded_fact_ids": ["c3"], "required_capabilities": ["regression"],
              "capability_manifest": [{"capability_id": "regression", "provider_id": "evidence.regression.v1"}]}
    body = {"mode": "workbench_report_v1", "question": "Write a report.", "packet": packet}
    supported = "1.25 [[c:c1]]"
    valid = _complete_report().replace("[[fig:coef_plot]]", "").replace("2.0 [[c:c1]]", supported)
    table = "| Variable | Estimate | p-value |\n| --- | --- | --- |\n| x | 1.25 [[c:c1]] | 0.01 [[c:c2]] |"
    valid = valid.replace("### Main estimate", "### Main estimate\n\n" + table)
    bad = valid.replace(supported, {"wrong_value": "125 [[c:c1]]", "missing_estimate": "[[c:c1]]",
                                    "uncited": "125"}[error])
    prompts = []
    def handler(request):
        messages = json.loads(request.content)["messages"]
        assert "Markdown table in Results" in messages[0]["content"]
        assert "open the Abstract with the principal conclusion" in messages[0]["content"]
        prompts.append(messages[-1]["content"])
        if repair and len(prompts) == 3 and supported in prompts[-1]:
            return _ok_upstream(valid)
        return _ok_upstream(bad)
    _install_upstream(monkeypatch, handler)
    response = api.post("/llm/chat", json=body)
    assert len(prompts) == 3, response.text
    for prompt in prompts[1:]:
        assert supported in prompt and "98.5 [[c:c3]]" not in prompt
        assert "no numeric tokens anywhere" not in prompt
    if repair:
        assert response.status_code == 200, response.text
        assert response.json()["report_quality"]["status"] == "exportable"
        assert table in response.json()["text"]
    else:
        assert response.status_code == 502 and response.json()["error"]["details"]["retry_count"] == 2

def test_final_correction_keeps_attributed_fact_values_under_the_project_egress_policy(
    api, configured_env, monkeypatch, tmp_path
):
    from workbench.egress import EgressPolicy, save_policy

    save_policy(tmp_path, EgressPolicy(columns={"sensitive": "restricted"}))
    packet = {"report_standard": "journal_full_v1", "report_scope": {"run_id": "fit", "node_count": 1},
              "fact_table": [{"id": "c1", "field": "coefficient/x/estimate", "value": 91.243,
                              "column": "sensitive"}], "figures": [], "required_capabilities": []}
    seen = _install_upstream(monkeypatch, lambda request: _ok_upstream("## Results\nUncited 450"))
    reply = api.post("/llm/chat", json={"project_root": str(tmp_path), "mode": "workbench_report_v1",
                                       "question": "Write a report.", "packet": packet})
    assert reply.status_code == 502 and len(seen) == 3, reply.text
    assert all("91.243" not in request.content.decode() for request in seen)
