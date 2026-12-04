from workbench.agent.report_source_options import report_source_options


def option(index):
    run = f"approved_{index}"
    return {"method": f"method_{index}", "step_id": f"fit_{index}",
            "model": {"run_id": run, "artifact_id": "fit", "sha256": "b" * 64},
            "diagnostic": {"run_id": run, "artifact_id": "document", "sha256": "a" * 64}}


def test_report_choice_uses_only_approved_companions_and_public_selection_roles():
    first = option(1)
    other = option(2)
    other["diagnostic"]["run_id"] = "earlier_same_source"
    check = {"effect_fit_candidates": [first, other], "verified_artifacts": [other["diagnostic"]]}
    received = report_source_options(check)
    assert received == {"operation_id": "report.compose", "parameter": "spec.result_refs", "options": [
        {"step_id": "fit_1", "method": "method_1", "result_ref": {
            "run_id": "approved_1", "artifact_id": "document", "role": "diagnostic"}}]}
    assert report_source_options({"primary_candidates": [first], "verified_artifacts": [first["diagnostic"]]}) is None


def test_additional_options_remain_discoverable_without_inflating_every_receipt():
    received = report_source_options({"effect_fit_candidates": [option(i) for i in range(12)]})
    assert len(received["options"]) == 8 and received["omitted"] == 4
    assert received["read_all_with"] == "inspect_analysis_completion"


def test_compact_transport_only_exposes_the_supported_public_reference_shape():
    from workbench.agent.report_source_options import projected_report_source_options

    checked = report_source_options({"effect_fit_candidates": [option(1)]})
    assert projected_report_source_options({**checked, "private_packet": "hidden"}) == checked
    stored = checked["options"][0]
    for ref in ({**stored["result_ref"], "hidden": "value"}, {**stored["result_ref"], "role": "primary"}):
        assert projected_report_source_options({**checked, "options": [{**stored, "result_ref": ref}]}) is None
    assert projected_report_source_options(None) is None
    assert report_source_options({"effect_fit_candidates": [{"model": None}, None]}) is None
