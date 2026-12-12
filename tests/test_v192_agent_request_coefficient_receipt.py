"""A scoped coefficient lookup must deliver its requested terms on the next HTTP request."""
import json

from tests.test_v192_agent_request_projection import append_result, setup
from workbench.egress import EgressPolicy, save_policy


def test_small_requested_coefficient_table_survives_compaction_and_policy_changes(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    row = {"term": "dose", "estimate": 0.125, "std_error": 0.02, "p_value": 0.0,
           "ci_lower": 0.08, "ci_upper": 0.17, "source_id": "coef.dose"}
    model = {"run_id": "seed", "model_id": "fit", "model_type": "ols", "outcome": "health",
             "covariance": "robust", "confidence_interval": {"level": 0.95, "method": "t"},
             "coefficients": [row], "missing_terms": ["baseline"],
             "coefficient_selectors": [{"term": "dose", "result_id": "coef:" + "a" * 64}],
             "evidence_ref": {"artifact_id": "fit", "run_id": "seed", "registered_sha256": "a" * 64}}
    append_result(repo, "chain", "inspect_project_model_coefficients", "lookup", {
        "models": [model], "omitted_sections": ["unused section " * 400]})

    def receipt():
        body = ask("Read the requested coefficient.")
        return json.loads(next(m["content"] for m in body["messages"] if m.get("tool_call_id") == "lookup"))

    item = receipt()
    assert item["result_ref"]
    assert item["output"]["models"] == [model]
    save_policy(tmp_path, EgressPolicy(providers={"nvidia": frozenset({"metadata"})}))
    redacted = json.dumps(receipt())
    assert "0.125" not in redacted and "coef:" not in redacted


def test_optional_selectors_do_not_displace_a_bounded_coefficient_table():
    from workbench.agent.request_projection import _requested_coefficient_models

    rows = [{"term": str(i) * 250, "estimate": i} for i in range(4)]
    model = {"coefficients": rows, "coefficient_selectors": [
        {"term": row["term"], "result_id": "coef:" + "b" * 64} for row in rows]}
    assert _requested_coefficient_models({"models": [model]}) == [{"coefficients": rows}]
    assert model["coefficient_selectors"], "Keep the original receipt expandable"


def test_oversize_requested_table_stays_behind_one_expandable_reference(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    row = {"term": "dose", "estimate": 0.125, "identified": False, "note": "解释" * 350}
    append_result(repo, "chain", "inspect_project_model_coefficients", "lookup", {
        "models": [{"run_id": "seed", "model_id": "fit", "coefficients": [row]}]})
    body = ask("Read the requested coefficient.")
    receipt = json.loads(next(m["content"] for m in body["messages"] if m.get("tool_call_id") == "lookup"))
    assert receipt["result_ref"]
    assert receipt["output"]["models"] == [{"run_id": "seed", "model_id": "fit"}]


def test_protected_level_is_redacted_before_any_coefficient_preview(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    row = {"term": "group[T.PrivateCategory]", "estimate": 0.125}
    append_result(repo, "chain", "inspect_project_model_coefficients", "lookup", {
        "models": [{"run_id": "seed", "model_id": "fit", "coefficients": [row]}],
        "omitted_sections": ["unused " * 500]})
    save_policy(tmp_path, EgressPolicy(columns={"group": "restricted"}))
    body = ask("Read the requested coefficient.")
    content = next(m["content"] for m in body["messages"] if m.get("tool_call_id") == "lookup")
    assert "PrivateCategory" not in content and "[withheld]" in content
