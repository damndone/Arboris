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
