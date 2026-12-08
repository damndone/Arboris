"""W5(a), approved 2026-12-08: a fit's receipt carries what its checks found, so the Agent sees it in the same turn.

Round exp-lane-959bf9c1c: check results reached the model only through inspect_result_summary (13) and
inspect_diagnostics (2); the fit receipt carried estimates and no check at all.
"""
import json

from tests.test_v192_agent_request_projection import setup
from workbench.agent.fit_attention import (
    FIELD, FIT_CHECKS_LINE, MODEL_BYTES, RECEIPT_BYTES, UNUSABLE_INFERENCE, fit_attention, read_fit_checks,
    receipt_attention, split_attention)
from workbench.agent.operation_outcome import outcome_text


def _checks(run_root, model_id, checks):
    folder = run_root / "model_results"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"checks_{model_id}.json").write_text(json.dumps({"model_id": model_id, "checks": checks}))


def _model(rows=None):
    return {"run_id": "r1", "model_id": "ols_1",
            "coefficients": rows if rows is not None else [
                {"term": "x", "estimate": 0.5, "std_error": 0.1, "ci_lower": 0.3, "ci_upper": 0.7}]}


def _check(check_id, status, **extra):
    return {"check_id": check_id, "status": status, "summary": f"{check_id} is {status}.", **extra}


def test_failing_and_cautioned_checks_come_first_and_the_rest_are_counted(tmp_path):
    _checks(tmp_path, "ols_1", [
        _check("fit.heteroskedasticity", "caution", remedy="Use robust (HC1) standard errors."),
        _check("design.rows_per_parameter", "holds"), _check("collinearity.gvif", "not_applicable"),
        _check("fit.overdispersion", "not_checked"),
        _check("fit.separation", "fails", remedy="Use a penalized fit.", suppresses_inference=True)])
    attention = fit_attention(tmp_path, _model())
    assert [item["status"] for item in attention["items"]] == ["fails", "caution"]
    assert attention["items"][1]["remedy"] == "Use robust (HC1) standard errors."
    assert attention["other_checks"] == {"holds": 1, "not_applicable": 1, "not_checked": 1}
    assert attention["next_step"] == UNUSABLE_INFERENCE + " Use a penalized fit."


def test_a_fit_whose_checks_hold_carries_nothing(tmp_path):
    _checks(tmp_path, "ols_1", [_check("design.rows_per_parameter", "holds"), _check("fit.perfect", "not_checked")])
    assert fit_attention(tmp_path, _model()) is None
    assert fit_attention(tmp_path / "no-run", _model()) is None


def test_the_returned_estimates_are_checked_for_numbers_that_cannot_be_right(tmp_path):
    rows = [{"term": "a", "estimate": float("nan"), "std_error": 0.1},
            {"term": "b", "estimate": 1.0, "std_error": 0.0},
            {"term": "c", "estimate": 2.0, "std_error": 0.1, "ci_lower": 2.5, "ci_upper": 3.0},
            {"term": "suppressed", "estimate": 1.0, "std_error": None, "ci_lower": None, "ci_upper": None}]
    items = fit_attention(tmp_path, _model(rows))["items"]
    assert [(item["check_id"], item["status"]) for item in items] == [
        ("estimates.finite", "fails"), ("estimates.standard_error_positive", "caution"),
        ("estimates.interval_contains_estimate", "caution")]
    assert "suppressed" not in json.dumps(items)


def test_a_long_finding_list_keeps_the_failures_and_names_where_to_read_the_rest(tmp_path):
    _checks(tmp_path, "ols_1", [_check(f"fit.c{i}", "caution", summary="s" * 150) for i in range(8)]
            + [_check("fit.separation", "fails")])
    attention = fit_attention(tmp_path, _model())
    assert len(json.dumps(attention, separators=(",", ":")).encode()) <= MODEL_BYTES
    assert attention["items"][0]["check_id"] == "fit.separation" and attention["items_not_shown"] > 0
    assert attention["read_all_with"] == "inspect_diagnostics with owner_run_id r1, op_node_id model:ols_1"


def test_the_receipt_budget_falls_back_to_failures_only():
    entry = {"run_id": "r1", "model_id": "m", "items": [{"check_id": "fit.x", "status": "caution", "summary": "s" * 150}] * 3}
    many = [dict(entry, model_id=f"m{i}") for i in range(4)]
    assert receipt_attention(many) is None
    many[0] = dict(many[0], items=[*many[0]["items"], {"check_id": "fit.separation", "status": "fails", "summary": "x"}])
    kept = receipt_attention(many)
    assert [entry["model_id"] for entry in kept] == ["m0"] and kept[0]["items"][0]["status"] == "fails"
    assert len(json.dumps(kept).encode()) <= RECEIPT_BYTES
    assert split_attention([{"model_id": "m"}]) == ([{"model_id": "m"}], [])


def test_the_confirmed_fit_receipt_carries_fit_checks_beside_unchanged_estimates(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    ref = {"run_id": "fit", "model_id": "ols", "artifact_id": "ols", "binding_status": "registered",
           "completion_ref": {"run_id": "fit", "artifact_id": "ols"}}
    attention = {"items": [{"check_id": "fit.heteroskedasticity", "status": "caution",
                            "summary": "Conventional standard errors are not reliable.",
                            "remedy": "Use robust (HC1) standard errors."}], "other_checks": {"holds": 2}}
    model = {"run_id": "fit", "model_id": "ols", "coefficients": [{"term": "x", "estimate": 0.23}],
             "evidence_ref": ref, FIELD: attention}
    facts = {"status": "completed", "proposal_id": "p", "operation_id": "operation.multi_step",
             "results": [{"status": "completed", "operation_id": "model.genesis", "step_id": "fit",
                          "model_branches": [{"branch_id": "primary", "run_id": "fit", "model_id": "ols"}],
                          "model_estimates": {"models": [model], "runs_not_shown": []},
                          "artifacts_without_result_view": ["long-artifact-name"] * 65}]}
    repo.append("chain", "custom_message", {"audience": "model", "message_type": "agent_operation_result",
                "name": "workbench_operation_result", "content": outcome_text(facts), "metadata": facts})
    sent = next(m["content"] for m in ask("Report the confirmed fit.")["messages"]
                if m.get("name") == "workbench_operation_result")
    preview = json.loads(sent)
    fitted, = preview["workflow_fits"][0]["model_estimates"]["models"]
    assert FIELD not in fitted and fitted["coefficients"] == [{"term": "x", "estimate": 0.23}]
    assert preview["fit_checks"] == [{"run_id": "fit", "model_id": "ols", **attention}]


def test_a_confirmed_refit_reads_its_checks_from_the_run_it_produced(tmp_path):
    from tests.test_agent_context_tools import _write_project_run
    from tests.test_agent_refit_outcome_estimates import _record
    from workbench.agent import operation_outcome

    root = tmp_path / "project"
    _write_project_run(root)
    model_id = operation_outcome.outcome_extras(root, "s", _record())["model_estimates"]["models"][0]["model_id"]
    _checks(root / "runs" / "run-a", model_id, [_check("fit.heteroskedasticity", "caution")])
    model, = operation_outcome.outcome_extras(root, "s", _record())["model_estimates"]["models"]
    assert model[FIELD]["items"] == [{"check_id": "fit.heteroskedasticity", "status": "caution",
                                      "summary": "fit.heteroskedasticity is caution."}]


def test_a_single_failing_check_with_long_text_is_shortened_never_dropped(tmp_path):
    _checks(tmp_path, "ols_1", [
        _check("fit.separation", "fails", summary="s" * 400, remedy="r" * 400, suppresses_inference=True),
        *[_check(f"fit.h{i}", "holds") for i in range(5)]])
    attention = fit_attention(tmp_path, _model())
    assert attention is not None and attention["items"][0]["status"] == "fails"
    assert "remedy" not in attention["items"][0] and attention["next_step"].startswith(UNUSABLE_INFERENCE)
    assert len(json.dumps(attention, separators=(",", ":")).encode()) <= MODEL_BYTES


def _bound_step(step_id, run, attention=None, coefficients=None):
    ref = {"run_id": run, "model_id": "ols", "artifact_id": "ols", "binding_status": "registered",
           "completion_ref": {"run_id": run, "artifact_id": "ols"}}
    model = {"run_id": run, "model_id": "ols", "evidence_ref": ref,
             "coefficients": coefficients or [{"term": "x", "estimate": 0.23}]}
    if attention is not None:
        model[FIELD] = attention
    return {"status": "completed", "operation_id": "model.genesis", "step_id": step_id,
            "model_branches": [{"branch_id": step_id, "run_id": run, "model_id": "ols"}],
            "model_estimates": {"models": [model], "runs_not_shown": []}}


def _sent_content(tmp_path, monkeypatch, facts):
    repo, _, ask = setup(tmp_path, monkeypatch)
    repo.append("chain", "custom_message", {"audience": "model", "message_type": "agent_operation_result",
                "name": "workbench_operation_result", "content": outcome_text(facts), "metadata": facts})
    return next(m["content"] for m in ask("Report the confirmed fit.")["messages"]
                if m.get("name") == "workbench_operation_result")


def _sent_receipt(tmp_path, monkeypatch, facts):
    return json.loads(_sent_content(tmp_path, monkeypatch, facts))


def test_checks_of_a_step_not_shown_for_room_still_reach_the_receipt(tmp_path, monkeypatch):
    """exp-lane-03d307d3 collinear.open.1: five fits overflowed the results room, the VIF 2814 caution
    sat on a step named only as a stub, and the receipt carried no fit_checks at all."""
    collinear = {"items": [{"check_id": "collinearity.gvif", "status": "caution",
                            "summary": "price_with_tax is strongly collinear (VIF 2814.3)."}]}
    steps = [_bound_step(f"fit_{i}", f"run{i}", coefficients=[
        {"term": f"x{j}", "estimate": 0.1, "note": "n" * 300} for j in range(8)]) for i in range(4)]
    steps.append(_bound_step("fit_all", "run_all", collinear))
    text = outcome_text({"status": "completed", "proposal_id": "p", "operation_id": "operation.multi_step",
                         "results": steps})
    assert "Not shown for room" in text and "run_all" in text.partition("Not shown for room")[2]
    assert text.count("collinearity.gvif") == 1 and FIELD not in text
    receipt = _sent_receipt(tmp_path, monkeypatch, {"status": "completed", "proposal_id": "p",
                                                     "operation_id": "operation.multi_step", "results": steps})
    assert receipt["fit_checks"] == [{"run_id": "run_all", "model_id": "ols", **collinear}]


def test_a_confirmed_refit_receipt_carries_its_checks(tmp_path, monkeypatch):
    attention = {"items": [{"check_id": "fit.separation", "status": "fails", "summary": "Complete separation."}]}
    estimates = _bound_step("refit", "refit_run", attention)["model_estimates"]
    facts = {"status": "completed", "proposal_id": "p", "operation_id": "model.refit",
             "produced_run_id": "refit_run", "model_estimates": estimates}
    text = outcome_text(facts)
    assert FIELD not in text.partition("model_estimates: ")[2].splitlines()[0]
    sent = _sent_content(tmp_path, monkeypatch, facts)
    assert read_fit_checks(sent) == [{"run_id": "refit_run", "model_id": "ols", **attention}]


def test_estimates_too_large_for_the_receipt_still_leave_their_checks_on_it():
    from workbench.agent.request_projection import _bounded_workflow_fits

    attention = {"items": [{"check_id": "fit.separation", "status": "fails", "summary": "Complete separation."}]}
    step = _bound_step("fit", "fit", attention, [{"term": f"x{i}", "estimate": 0.1, "note": "n" * 400} for i in range(8)])
    assert _bounded_workflow_fits([step]) is None
    text = outcome_text({"status": "completed", "proposal_id": "p", "operation_id": "m", "results": [step]})
    assert read_fit_checks(text) == [{"run_id": "fit", "model_id": "ols", **attention}]
    fitted, = _bounded_workflow_fits([_bound_step("fit", "fit", attention)])[0]["model_estimates"]["models"]
    assert FIELD not in fitted


def test_only_well_formed_fit_checks_within_budget_are_read():
    good = [{"run_id": "r", "model_id": "m", "items": [{"check_id": "c", "status": "fails", "summary": "s"}]}]
    assert read_fit_checks("x\n" + FIT_CHECKS_LINE + json.dumps(good)) == good
    assert read_fit_checks(FIT_CHECKS_LINE + "{not json") is None
    assert read_fit_checks(FIT_CHECKS_LINE + json.dumps([{**good[0], "items": [{"status": "holds"}]}])) is None
    assert read_fit_checks(FIT_CHECKS_LINE + json.dumps(good * 40)) is None
    assert read_fit_checks("no checks here") is None
    separated = [{**good[0], "items": [{**good[0]["items"][0], "summary": "a\u2028b\u0085c"}]}]
    assert read_fit_checks("x\n" + FIT_CHECKS_LINE + json.dumps(separated, ensure_ascii=False)) == separated
    assert outcome_text({"status": "running", "proposal_id": "p", "operation_id": "m",
                         "results": [_bound_step("fit", "fit", good[0] | {"items": good[0]["items"]})]}).count(
        FIT_CHECKS_LINE) == 0
