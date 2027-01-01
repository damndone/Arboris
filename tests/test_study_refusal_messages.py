import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from linearmodels import panel

from workbench.agent.tool_arguments import _validate_arguments
from workbench.agent.tool_feedback import explain_rejection
from workbench.agent.toolsets import _LEGACY_UPDATE_PLAN_SCHEMA
from workbench.agent.turn_messages import proposal_summary
from workbench.econometrics.panel_design import panel_ols_model
from workbench.http.llm_routes import _upstream_error
from workbench.llm.client import LLMUpstreamError


@pytest.mark.parametrize("name", ["assigned", "group assignment"])
def test_bad_panel_design_names_the_dependent_columns(name):
    x = np.arange(24, dtype=float)
    frame = pd.DataFrame({"y": np.cos(x), name: x, "other": np.sin(x), "exposure": 2*x+1},
                         index=pd.MultiIndex.from_product([range(6), range(4)]))
    with pytest.raises(ValueError) as caught:
        panel_ols_model(panel, frame, y="y", regressors=["exposure", name, "other"],
                        entity_effects=True, time_effects=True)
    msg = str(caught.value)
    assert name in msg and "exposure" in msg and "other" not in msg and "check_rank" not in msg


@pytest.mark.parametrize("code, reason", [(404, "model_unavailable"), (410, "model_retired"), (503, None)])
def test_model_error_is_actionable(code, reason):
    err = _upstream_error(LLMUpstreamError("refused", code))
    assert err.details["upstream_status"] == code
    assert err.details.get("reason") == reason


def test_whole_plan_required_list_includes_all_incomplete_steps():
    schema = _LEGACY_UPDATE_PLAN_SCHEMA
    args, errors = _validate_arguments(schema, {"steps": [{} for _ in range(9)]})
    details = explain_rejection(SimpleNamespace(is_read_only=lambda _: False),
        SimpleNamespace(tool_id="update_plan", input_schema=schema), {}, args, args, errors,
        reader_schema=None, session_id="test", metadata={})
    shown = json.dumps(details)
    assert all(field in shown for field in ["title", "operation_ids", "step_id", "whole plan", "steps.8"])
    assert args["steps"] == [{} for _ in range(9)]


def test_fixed_proposal_follows_language_and_keeps_variable_names():
    spec = {"model_family": "ols", "branches": [{"outcome": "earnings", "predictors": ["training"]}]}
    proposal = {"operation_id": "operation.multi_step",
                "changes": {"steps": [{"operation_id": "model.genesis", "spec": spec}]}}
    zh, en = [proposal_summary(proposal, lang) for lang in ("zh", "en")]
    assert "Estimate" in en and "Estimate" not in zh
    assert "training" in zh and "earnings" in zh and "估计" in zh


def test_new_plan_asks_for_question_and_steps_together():
    from workbench.agent.plan_updates import PlanUpdate
    from workbench.agent.plans import PlanError

    with pytest.raises(PlanError) as caught:
        PlanUpdate(None, "one", {}).revise(None)
    assert all(word in str(caught.value) for word in ("question", "steps", "whole plan"))


@pytest.mark.parametrize("status, reason", [(404, "model_unavailable"), (410, "model_retired")])
def test_agent_error_carries_the_http_reason(status, reason):
    from workbench.agent.model import _error_label

    label = _error_label(LLMUpstreamError("refused", status))
    assert reason in label and f"upstream_{status}" in label
