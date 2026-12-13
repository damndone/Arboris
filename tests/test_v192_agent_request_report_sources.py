"""Approved report sources survive the same projection used for outbound HTTP."""
import json

from tests.test_v192_agent_request_projection import append_result, setup
from workbench.egress import policy_path


def test_http_receipt_keeps_only_approved_bounded_source_options(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    options = [{"step_id": step, "method": method, "result_ref": {
        "run_id": run, "artifact_id": artifact, "role": "diagnostic"}}
        for step, method, run, artifact in [
            ("fit-a", "method-a", "run-one", "result-one"),
            ("fit-b", "method-b", "run-two", "result-two")]]
    selection = {"operation_id": "report.compose", "parameter": "spec.result_refs", "options": options}
    wide = [{**item, "method": "測" * 200, "step_id": "期" * 200} for item in options * 4]
    for call_id, tool, executed, chosen in [
        ("approved", "run_operation", True, {**selection, "local_note": "private-note"}),
        ("pending", "run_operation", False, selection),
        ("other", "update_plan", True, selection),
        ("oversize", "run_operation", True, {**selection, "options": wide}),
    ]:
        append_result(repo, "chain", tool, call_id, {
            "executed": executed, "delivery_check": {"status": "partial", "report_source_options": chosen},
            "local_detail": "x" * 8000})
    body = ask("Compare the confirmed results.")
    receipts = {m["tool_call_id"]: json.loads(m["content"])["output"] for m in body["messages"] if m["role"] == "tool"}
    assert receipts["approved"]["delivery_check"] == {"status": "partial", "report_source_options": selection}
    for call_id in ("pending", "other", "oversize"):
        assert receipts[call_id]["delivery_check"] == {"status": "partial"}

    policy = policy_path(tmp_path)
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(json.dumps({"version": 1, "providers": {"remote": {"allow": ["aggregate"]}}}))
    restricted = ask("Check the approved results again.")
    receipt = next(m for m in restricted["messages"] if m.get("tool_call_id") == "approved")
    assert json.loads(receipt["content"])["egress_withheld"]
    assert "result-one" not in json.dumps(restricted)


def test_compact_transport_only_exposes_the_supported_public_reference_shape():
    from workbench.agent.report_source_options import projected_report_source_options

    checked = {"operation_id": "report.compose", "parameter": "spec.result_refs", "options": [
        {"step_id": "fit", "method": "estimate", "result_ref": {
            "run_id": "run", "artifact_id": "document", "role": "diagnostic"}}]}
    assert projected_report_source_options({**checked, "private_packet": "hidden"}) == checked
    stored = checked["options"][0]
    for ref in ({**stored["result_ref"], "hidden": "value"}, {**stored["result_ref"], "role": "primary"}):
        assert projected_report_source_options({**checked, "options": [{**stored, "result_ref": ref}]}) is None
    assert projected_report_source_options(None) is None
    assert projected_report_source_options({**checked, "options": checked["options"] * 9}) is None
