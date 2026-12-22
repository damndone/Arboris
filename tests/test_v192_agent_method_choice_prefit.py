"""A fit that departs from delivered design advice is refused before it runs unless it carries its pre-fit reason.

On the dev18 survival task the advice, built from the seed OLS run, named only ols; the Agent fitted Cox, learned of
the missing pre-fit reason only from the completion check, and could then never finish (2026-12-06).
"""
import pytest

from workbench.agent.completion_method_choice import _unexplained_departures
from workbench.design_advisor import departs_from_advice
import json
from pathlib import Path
from types import SimpleNamespace
from workbench.agent import completion, plan_preflight, prefetch_design
from workbench.agent.completion_method_choice import bind_declarations
from workbench.agent.initial_plan_facts import _structure
from workbench.contracts.common.errors import OperationValidationError
from workbench.agent.initial_plan_facts import facts_message
from workbench.egress import INITIAL_PLAN_FACTS_SCHEMA

ADVICE = {"outcome": "months", "candidates": [{"family": "ols"}]}


def workflow(family, outcome="months", branch="main"):
    step = {"step_id": "fit", "operation_id": "model.genesis",
            "spec": {"model_family": family, "branches": [{"branch_id": branch, "outcome": outcome}]}}
    return {"operation_id": "operation.multi_step", "changes": {"steps": [step]}}, [step]


@pytest.mark.parametrize(("family", "departs"), [
    ("ols", False), ("ols_robust", False), ("survival_cox", True), ("glm", False),
])
def test_departure_is_judged_only_for_families_fixed_before_the_fit(family, departs):
    assert departs_from_advice(ADVICE, family) is departs
    assert departs_from_advice({"outcome": "months", "candidates": []}, family) is False


def test_an_unexplained_departure_names_the_fit_and_the_advised_families():
    arguments, steps = workflow("survival_cox")
    message = _unexplained_departures(arguments, steps, ADVICE, [])
    assert "survival_cox" in message and "(ols)" in message and "step_id fit, branch_id main" in message
    assert _unexplained_departures(arguments, steps, ADVICE, [{"step_id": "fit", "branch_id": "main", "reason": "r"}]) is None


def test_fits_of_other_outcomes_and_advised_families_need_no_reason():
    for arguments, steps in (workflow("survival_cox", outcome="age"), workflow("ols")):
        assert _unexplained_departures(arguments, steps, ADVICE, []) is None


def test_a_rerun_that_switches_family_needs_one_reason():
    rerun = {"operation_id": "model.rerun", "changes": {"model_type": "survival_cox"}}
    assert "one item with only reason" in _unexplained_departures(rerun, [], ADVICE, [])
    assert _unexplained_departures(rerun, [], ADVICE, [{"reason": "censored durations"}]) is None
    assert _unexplained_departures({"operation_id": "model.rerun", "changes": {}}, [], ADVICE, []) is None


@pytest.mark.parametrize(("key", "named"), [
    ((None, None), "no step_id or branch_id"), (("report", "main"), "step_id report, branch_id main"),
])
def test_a_misplaced_reason_lists_the_fits_and_says_advised_fits_need_none(key, named):
    """dev5 leverage (2026-12-07): the Agent attached a generic reason to an OLS workflow and a diagnostics step and
    spent its requests on refusals that never said the reason was unnecessary."""
    from workbench.agent.completion_method_choice import _unmatched_reason

    _, steps = workflow("ols")
    message = _unmatched_reason(key, steps, ADVICE)
    assert named in message and "step_id fit, branch_id main (ols)" in message
    assert "remove method_choice_reasons" in message


def test_a_family_genesis_cannot_run_is_left_to_its_own_refusal():
    """2026-12-14 did_2x2: a result type copied as model_family was refused as a departure, not as unknown."""
    from workbench.contracts.common.errors import OperationValidationError
    from workbench.contracts.model.family import model_family_contract

    arguments, steps = workflow("did_twfe")
    assert _unexplained_departures(arguments, steps, ADVICE, []) is None
    with pytest.raises(OperationValidationError, match="workflow-executable family"):
        model_family_contract("did_twfe")


SOURCE = {"run_id": "run_a", "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset", "sha256": "a" * 64}
SOURCE_ADVICE = {"outcome": "score", "candidates": [{"family": "ols"}]}


class Repository:
    root = Path("/project/workbench")

    def __init__(self):
        self.declarations = []

    def append_once(self, session, entry_type, payload, *, key, stage):
        self.declarations.append(payload)
        return SimpleNamespace(entry_id=f"entry{len(self.declarations)}")


@pytest.fixture
def orchestrator(monkeypatch):
    stages = {"stage:cleaned": SOURCE, "stage:raw": {**SOURCE, "node_ref": "stage:raw", "artifact_id": "raw_data"}}

    def registered(root, target):
        if target["node_ref"] not in stages:
            raise plan_preflight.PlanBindingError("not a dataset stage")
        view = stages[target["node_ref"]]
        return plan_preflight.RegisteredSource(view["run_id"], view["node_ref"], view["artifact_id"],
                                               view["sha256"], Path("/data"))

    monkeypatch.setattr(plan_preflight, "registered_workflow_source", registered)
    lineage = {("run_a", "cleaned_dataset"), ("run_b", "derived_dataset")}

    class Products:
        def __init__(self, root):
            pass

        def ancestors(self, ref, *, matching_source):
            assert matching_source["sha256"] == SOURCE["sha256"]
            return [ref] if (ref["run_id"], ref["artifact_id"]) in lineage else []

    monkeypatch.setattr(completion, "_Products", Products)
    monkeypatch.setattr(prefetch_design, "delivered_design_advice", lambda repository, session, *, source: {
        "advice": SOURCE_ADVICE, "request_id": "request", "advice_sha256": "b" * 64})
    plan = SimpleNamespace(completion={"source": {key: SOURCE[key] for key in ("run_id", "artifact_id", "sha256")}})
    return SimpleNamespace(repository=Repository(), _current_plan=lambda session: plan)


def proposal(target, *fits, reasons=None):
    steps = [{"step_id": step, "operation_id": "model.genesis",
              "spec": {"model_family": family, "branches": [{"branch_id": "main", "outcome": outcome}]}}
             for step, family, outcome in fits]
    arguments = {"operation_id": "operation.multi_step", "target": target, "evidence_refs": [],
                 "changes": {"steps": steps}}
    return {**arguments, "method_choice_reasons": reasons} if reasons is not None else arguments


NODE_ONLY = {"run_id": "run_a", "node_ref": "stage:cleaned"}
WITH_ARTIFACT = {**NODE_ONLY, "artifact_id": "cleaned_dataset"}
DERIVED = {"run_id": "run_b", "node_ref": "stage:cleaned", "artifact_id": "derived_dataset"}
REASON = [{"step_id": "fit", "branch_id": "main", "reason": "Each subject is measured at five visits."}]


@pytest.mark.parametrize("target", [NODE_ONLY, WITH_ARTIFACT, DERIVED])
def test_a_departure_on_the_source_or_its_derivative_needs_its_reason(orchestrator, target):
    """Pre-fit method choice reasons bind to the plan source, or a dataset derived from it, however the target names it.
    
    dev18 lmm_repeated (2026-12-13): a mixed model on the dataset derived from the source by an interaction recipe was
    refused as a different source once it carried its pre-fit reason, while the same fit without a reason passed
    unchecked. dev18 panel_fe: a reason attached to a first-difference fit of another outcome refused the whole proposal
    three times.
    """
    with pytest.raises(OperationValidationError, match="departs from the delivered design advice"):
        bind_declarations(orchestrator, "s", proposal(target, ("fit", "linear_mixed_effects", "score")))
    bound = bind_declarations(orchestrator, "s", proposal(target, ("fit", "linear_mixed_effects", "score"),
                                                           reasons=REASON))
    assert bound["evidence_refs"] == ["method_choice:entry1"]
    assert orchestrator.repository.declarations[0]["reasons"] == REASON


@pytest.mark.parametrize("steps, target, named", [
    ((("fit", "ols", "score"),), {"run_id": "run_a", "node_ref": "stage:raw"}, "stage:raw"),
    ((), DERIVED, "fits no model"),
])
def test_a_reason_no_advice_asks_for_is_left_out_with_a_note(orchestrator, steps, target, named):
    """dev18 on c47f51679: lmm_repeated and ts_cointegrated were refused three times for a reason nothing needed."""
    from workbench.agent import tools as tools_module

    notes = []
    token = tools_module._TOOL_NOTES.set(notes)
    try:
        bound = bind_declarations(orchestrator, "s", proposal(target, *steps, reasons=REASON))
    finally:
        tools_module._TOOL_NOTES.reset(token)
    assert "method_choice_reasons" not in bound and bound.get("evidence_refs", []) == []
    assert len(notes) == 1 and named in notes[0] and "were not needed" in notes[0]
    assert orchestrator.repository.declarations == []


def test_a_reason_for_another_source_is_not_bound(orchestrator):
    target = {"run_id": "run_a", "node_ref": "stage:raw"}
    assert bind_declarations(orchestrator, "s", proposal(target, ("fit", "linear_mixed_effects", "score")))[
        "evidence_refs"] == []


def test_a_reason_for_a_fit_of_another_outcome_is_not_recorded_and_does_not_refuse(orchestrator):
    reasons = [{"step_id": "fd", "branch_id": "main", "reason": "First differences remove firm effects."}]
    bound = bind_declarations(orchestrator, "s", proposal(NODE_ONLY, ("fit", "ols", "score"),
                                                           ("fd", "ols", "d_score"), reasons=reasons))
    assert bound["evidence_refs"] == ["method_choice:entry1"]
    assert orchestrator.repository.declarations[0]["reasons"] == []


def test_a_reason_naming_no_fit_in_the_request_is_still_refused(orchestrator):
    reasons = [{"step_id": "missing", "branch_id": "main", "reason": "r"}]
    with pytest.raises(OperationValidationError, match="not a model.genesis branch"):
        bind_declarations(orchestrator, "s", proposal(NODE_ONLY, ("fit", "ols", "score"), reasons=reasons))


@pytest.mark.parametrize(("router", "panel", "expected"), [
    ({"kind": "cross_section", "evidence": ["no_time_candidate"]}, {},
     {"kind": "cross_section", "repeated_units_checked": False}),
    ({"kind": "cross_section", "evidence": ["id=person has 80 unique values in 80 rows"]}, {},
     {"kind": "cross_section"}),
    ({"kind": "unknown_mixed", "evidence": ["firm-year duplicates"]}, {}, {"kind": "unknown_mixed"}),
])
def test_only_a_cross_section_without_any_unit_or_time_column_is_marked_unchecked(router, panel, expected):
    assert _structure(router, {}, panel) == expected


@pytest.mark.parametrize("checked", [False, None])
def test_the_unchecked_structure_reaches_the_first_turn_guidance(checked):
    design = {"kind": "cross_section", **({"repeated_units_checked": checked} if checked is False else {})}
    facts = {"schema": INITIAL_PLAN_FACTS_SCHEMA, "source": SOURCE, "design": design,
             "dataset": {"row_count": 600, "columns": [{"name": "score", "dtype": "float64", "unique_count": 400}]},
             "model": {"outcome": "score", "model_type": "ols"}}
    message = {"role": "system", "name": "workbench_initial_plan", "content": facts_message(facts, "Prefetched.")}
    guidance = json.loads(prefetch_design.project_guarded_prefetch(message)["content"]).get("guidance", "")
    assert ("independent rows are assumed, not checked" in guidance) is (checked is False)


def test_a_reason_without_delivered_advice_is_left_out_with_a_note(orchestrator, monkeypatch):
    from workbench.agent import prefetch_design
    from workbench.agent import tools as tools_module

    monkeypatch.setattr(prefetch_design, "delivered_design_advice", lambda repository, session, *, source: None)
    notes = []
    token = tools_module._TOOL_NOTES.set(notes)
    try:
        bound = bind_declarations(orchestrator, "s", proposal(NODE_ONLY, ("fit", "linear_mixed_effects", "score"),
                                                               reasons=REASON))
    finally:
        tools_module._TOOL_NOTES.reset(token)
    assert "method_choice_reasons" not in bound
    assert notes == ["method_choice_reasons were not needed and were left out: no delivered design candidates "
                     "were verified for this source."]
