import pytest

from workbench.agent.report_event_studies import selected_event_study_table


def evidence():
    dynamic = {"label_kind": "event_time", "event_time": [1, -2], "estimate": [4, 2], "se": [0.8, 0.2],
               "pointwise_ci": [[2.3, 5.7], [1.5, 2.5]], "uniform_band": [[1.8, 6.2], [1.2, 2.8]]}
    return {"aggregations": {"dynamic": dynamic, "simple": {"overall": 3.1, "overall_se": 0.2,
                                                             "overall_pointwise_ci": [2.7, 3.5]}},
            "metadata": {"confidence_level": 0.95, "band_type": "simultaneous"},
            "att_gt": [{"event_time": -2, "g": 4, "att": 2.1, "valid": True},
                       {"event_time": -2, "g": 5, "att": None, "valid": False}],
            "warnings": ["One contributing cohort."]}


def test_only_the_exact_selected_fit_can_supply_the_event_grid_and_two_intervals():
    pin = {"run_id": "new", "artifact_id": "diagnostic", "role": "diagnostic", "sha256": "a" * 64}
    approved = {"method": "estimator", "diagnostic": {**pin, "sample_spec": {"base_period": "varying", "control_group": "never"}}, "step_id": "second_step", "model": {"sha256": "b" * 64},
                "operation_record_id": "record", "specification": {"outcome": "wage"}}
    earlier = {**approved, "diagnostic": {**pin, "run_id": "old"}}
    table = selected_event_study_table(evidence(), [earlier, approved], {"estimator": "Named estimator"}, pin)
    assert table["source"]["step_id"] == "second_step" and table["model_source"] == approved["model"]
    assert table["title"] == "Named estimator" and table["overall"]["estimate"] == 3.1
    assert table["rows"] == [[-2, 2, 0.2, 1.5, 2.5, 1.2, 2.8, 1], [1, 4, 0.8, 2.3, 5.7, 1.8, 6.2, None]]
    assert "1 of 1" in table["pretrend_summary"] and table["notes"][0] == table["pretrend_summary"]
    assert "One contributing cohort." in table["notes"]
    assert "Registered base-period convention: sequential (varying)." in table["notes"]
    for candidates in ([earlier], [approved, approved], [{**approved, "diagnostic": {**pin, "sha256": "x" * 64}}]):
        with pytest.raises(ValueError, match="unique approved"):
            selected_event_study_table(evidence(), candidates, {}, pin)


def test_duplicate_times_are_rejected_and_missing_intervals_stay_missing():
    from workbench.agent.report_event_studies import event_study_table

    data = evidence()
    d = data["aggregations"]["dynamic"]
    candidate = {"model": {}, "specification": {}}
    d["uniform_band"][1] = [None, None]
    table = event_study_table(data, candidate, "Fit", {})
    assert table["rows"][0][5:7] == [None, None] and "No pre-treatment" in table["notes"][0]
    d["event_time"] = [1, 1]
    with pytest.raises(ValueError, match="uniquely labelled grid"):
        event_study_table(data, candidate, "Fit", {})
