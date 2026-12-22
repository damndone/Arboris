"""Use the existing public model-admission inputs as sources; class labels are never features."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json

import pandas as pd
import pytest

from workbench.profiling import profile_frame
from workbench.router import classify_dataset, detect_y_kind
from tests.test_v192_advisor_design import facts
from workbench.agent.prefetch_design import project_guarded_prefetch
from workbench.agent.initial_plan_facts import facts_message
from workbench.egress import INITIAL_PLAN_FACTS_SCHEMA


@pytest.mark.parametrize(("fixture", "units", "times", "roles", "supported"), [
    ("glm_binomial", [], [], {}, "logit"),
    ("glm_poisson", [], [], {}, "poisson"),
    ("glm_negative_binomial", [], [], {}, "negative_binomial"),
    ("panel_ols", ["g"], ["time"], {}, "panel_ols"),
    ("did", ["g"], ["time"], {"did_treat_col": "treat", "did_post_col": "post", "treatment_timing": "common"}, "did"),
    ("iv_2sls", [], [], {"iv_endog": ["xe"], "iv_instruments": ["z"]}, "iv_2sls"),
    ("linear_mixed_effects", ["g"], ["time"], {"subject_id": "g", "time_col": "time", "group": "arm"},
     "linear_mixed_effects"),
])
def test_registered_data_structure_and_declared_roles_support_design(fixture, units, times, roles, supported):
    from workbench.design_advisor import advise_design

    path = Path(__file__).parent / "fixtures" / "admission" / fixture / "data.csv"
    raw = path.read_bytes()
    frame = pd.read_csv(BytesIO(raw))
    profile = profile_frame(frame)
    router = classify_dataset(frame, units, times)
    packet = {
        "source": {"run_id": "seed", "artifact_id": "source", "node_ref": "stage:cleaned",
                   "sha256": sha256(raw).hexdigest()},
        "dataset": {"row_count": profile["row_count"], "columns": [
            {"name": name, "dtype": col["dtype"], "unique_count": col["unique_count"], "missing_rate": col["missing_rate"]}
            for name, col in profile["columns"].items()]},
        "model": {"outcome": "y", "model_type": "ols"},
        "design": {"outcome_type": detect_y_kind(frame, "y").value, "kind": router["kind"], **roles},
    }
    if router["kind"] == "panel":
        packet["panel"] = {"entity_col": units[0], "time_col": times[0]}
    advice = advise_design(packet)
    assert supported in {candidate["family"] for candidate in advice["candidates"]}


def projected_advice(roles, denials=()):
    data = facts(columns=["instrument"], **roles)
    data["schema"] = INITIAL_PLAN_FACTS_SCHEMA
    data["project_denials"] = list(denials)
    message = {"role": "system", "name": "workbench_data_prefetch", "content": facts_message(data, "Prefetched.")}
    projected = project_guarded_prefetch(message)
    return json.loads(projected["content"])["context"]["observations"]["design_advice"]


@pytest.mark.parametrize("denials", [(), ({"class": "external"}, {"class": "high"})])
def test_requested_iv_without_verified_roles_cannot_inherit_seed_ols(denials):
    advice = projected_advice({"requested_family": "iv_2sls"}, denials)
    assert advice["candidates"] == []
    assert any("endogenous" in check and "instrument" in check for check in advice["needs_confirmation"])


@pytest.mark.parametrize(("roles", "expected"), [
    ({}, ["ols"]),
    ({"requested_family": "iv_2sls", "iv_endog": ["exposure"], "iv_instruments": ["instrument"]}, ["iv_2sls"]),
    ({"requested_family": "iv_2sls", "iv_endog": ["exposure"], "iv_instruments": ["exposure"]}, []),
])
def test_neighboring_ols_and_iv_role_evidence_keep_their_own_designs(roles, expected):
    assert [item["family"] for item in projected_advice(roles)["candidates"]] == expected


def test_conditional_proposal_forms_precede_local_validation_in_outbound_advice():
    data = facts(columns=["exposed", "after"], comparison_intent="two_group_two_period_did")
    data["schema"] = INITIAL_PLAN_FACTS_SCHEMA
    message = {"role": "system", "name": "workbench_data_prefetch", "content": facts_message(data, "Prefetched.")}
    view = json.loads(project_guarded_prefetch(message)["content"])["context"]["observations"]
    guidance = " ".join(view["design_advice"]["needs_confirmation"])
    assert "user-stated" in guidance and "one focused question" in guidance
    assert "fit_ref" not in guidance and "playbook" not in guidance
    assert "operation.multi_step changes.steps" in guidance and "all four cells" in guidance
    assert "Confirm continuous outcome and observed group/period codes" not in guidance
    assert "fit_ref" not in view
