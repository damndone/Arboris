"""An explicitly requested 2SLS design needs source-bound roles in first-turn advice."""
import json

import pytest

from tests.test_v192_advisor_design import facts
from workbench.agent.prefetch_design import project_guarded_prefetch


def projected_advice(roles, denials=()):
    data = facts(columns=["instrument"], **roles)
    data["schema"] = "workbench.initial_plan_facts.v1"
    data["project_denials"] = list(denials)
    packet = {"context": {"protocol_version": "initial-plan-facts/v1", "observations": data}}
    message = {"role": "system", "name": "workbench_data_prefetch", "content": json.dumps(packet)}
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
