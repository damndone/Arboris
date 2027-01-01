"""The report reads declared, persisted roles and the same term labels as Tables."""
import json

import pytest

from tests.test_workflow_runtime import _compile, _frame, _uploaded_source
from tests.workflow_fixtures import model_branch, workflow_step
from workbench.contracts.common.errors import OperationValidationError
from workbench.contracts.workflow.validation import validate_model_genesis_spec
from workbench.report_research import research_draft
from workbench.services.workflow import execute_workflow
from workbench.term_labels import term_display_label


@pytest.mark.parametrize("declared", [False, True])
def test_draft_focus_is_explicit_and_indicators_are_readable(declared):
    term = "C(Q('area'))[T.2]"
    source = {"node_key": "model:ols_1", "result_ref": "model_results:ols_1", "run_id": "original"}
    facts = [{"id": f"f_{i:010}", "source": source, "field": field, "value": value} for i, (field, value) in
             enumerate([("model/model_type", "ols"), ("model/id", "ols_1"),
                        ("coefficient/" + term + "/estimate", 3.2), ("coefficient/intervention/estimate", 1.2)])]
    if declared:
        facts.append({"id": "f_0000000005", "source": {**source, "result_ref": "graph.json"},
                      "field": "param/e:role:intervention:focal/role", "value": "focal"})
    text = research_draft(facts, [], [])
    abstract = text.split("## Research question", 1)[0]
    assert term not in text and term_display_label(term) in text
    if declared:
        assert "intervention" in abstract
        assert abstract.index("intervention") < (abstract + term_display_label(term)).index(term_display_label(term))
    else:
        assert "no focal" in abstract.lower() and "area" not in abstract


def test_workflow_carries_verified_focus_to_role_graph(tmp_path):
    frame = _frame(60)
    project, run, table, _ = _uploaded_source(tmp_path, frame)
    spec = {"model_family": "ols", "covariance": "unadjusted", "focal_x": ["rate_b"],
            "branches": [model_branch("fit", "outcome", ["rate_a", "rate_b"])]}
    with pytest.raises(OperationValidationError, match="focal_x"):
        validate_model_genesis_spec({**spec, "focal_x": ["wave"]})
    draft = _compile((run, table), frame, workflow_id="focus", steps=[workflow_step("fit", "model.genesis", spec)])
    state = execute_workflow(project, draft)
    step = state.steps["fit"]
    assert step.status == "completed", step.error
    run = project / "runs" / step.model_branches[0]["run_id"]
    assert "rate_b" in json.loads((run / "run_inputs.json").read_bytes())["form"]["focal_x"]
    assert "e:role:rate_b:focal" in (run / "graph.json").read_text()


def test_refusal_names_the_field_but_never_guesses_the_research_focus():
    from workbench.refusals import refusal_fix

    spec = {"model_family": "ols", "covariance": "unadjusted", "focal_x": ["unknown"],
            "branches": [model_branch("fit", "outcome", ["rate_a", "rate_b"])]}
    with pytest.raises(OperationValidationError, match="focal_x") as error:
        validate_model_genesis_spec(spec)
    remedy = refusal_fix(error.value)
    assert remedy["field"] == "focal_x" and "decide" in remedy and "corrected_arguments" not in remedy
