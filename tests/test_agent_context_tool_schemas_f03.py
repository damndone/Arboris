import asyncio
import json

import pytest
from jsonschema import Draft202012Validator

from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.operations import OperationRegistry
from workbench.agent.toolsets import build_chain_tool_registry


DRAFT = "draft_92118b69b2b34461bbb614ce9c27e9dc"
RUN = "20261202_174355_153666_69444aab"


@pytest.fixture
def registry(tmp_path):
    provider = NodeOperationContextProvider(tmp_path)
    tools = provider.global_tool_definitions(session_id="main")
    chain = provider.tool_definitions(chain_id="main", session_id="main")
    tools.extend(t for t in chain if t.tool_id in {"list_project_datasets", "inspect_operation_contract"})

    def unauthorized(args, ctx):
        pytest.fail("A refused argument reached the plan or execution handler")

    return build_chain_tool_registry(context_tools=tools, proposal_tool_schema=OperationRegistry().proposal_tool_schema,
                                     update_plan=unauthorized, run_operation=unauthorized,
                                     plan_analysis=unauthorized, inspect_analysis_completion=unauthorized)


def invoke(registry, name, args, session="main"):
    return asyncio.run(registry.execute({"tool_id": name, "tool_call_id": "replay", "arguments": args},
                                        session_id=session))


@pytest.mark.parametrize(("tool", "args", "fix"), [
    ("list_project_datasets", {"detail_for": [DRAFT]}, ("run_id", "node_id", "{}")),
    ("list_project_datasets", {"detail_for": json.dumps([DRAFT])}, ("run_id", "node_id", "{}")),
    ("list_project_datasets", {"detail_for": [{"draft_id": DRAFT}]}, ("run_id", "node_id")),
    ("inspect_notebook_state", {"notebook_id": DRAFT}, ("nb_", "Notebook", "notebook_id")),
    ("inspect_notebook_state", {}, ("nb_", "Notebook", "notebook_id")),
    ("inspect_project_model_coefficients", {"run_id": RUN}, ("run_ids", "terms")),
    ("inspect_project_model_coefficients", {"run_ids": [RUN], "terms": []}, ("terms", "overview")),
])
def test_recorded_reads_name_the_correction(registry, tool, args, fix):
    result = invoke(registry, tool, args)
    assert not result.ok
    for needle in fix:
        assert needle in json.dumps(result.error_details)


def test_listing_needs_no_invented_dataset_or_notebook(registry):
    assert invoke(registry, "list_project_datasets", {}).output["datasets"] == []
    assert not invoke(registry, "list_project_datasets", {}, session="other").ok
    assert not invoke(registry, "inspect_notebook_state", {"notebook_id": "nb_other"}, session="other").ok


def test_plan_update_names_extra_id_and_preserves_criterion_index_type(registry):
    result = invoke(registry, "update_plan", {"plan_id": "plan-1"})
    assert "arguments.plan_id" in result.error_details[0]["unexpected_paths"]
    requirement = {"id": "r1_cohort_counts", "covers": {"criterion_index": 1},
                   "operation": {"step_id": "s1_cohort_counts", "operation_id": "statistical.explore",
                                 "spec": {"operation": "tabulate", "selected_columns": ["first_treated_year"]}}}
    completion = {"scope": "analysis", "playbooks": ["did", "panel"], "requirements": [requirement],
                  "source": {"run_id": RUN, "artifact_id": "cleaned_dataset"}}
    result = invoke(registry, "update_plan", {"completion": completion})
    assert any(d["path"] == "completion.requirements.0.covers" and d["expected_type"] == "array"
               for d in result.error_details)
    spec = next(t for t in registry.descriptors() if t["tool_id"] == "update_plan")["input_schema"]
    valid = Draft202012Validator(spec)
    requirement["covers"] = [{"criterion_index": 1}]
    assert valid.is_valid({"completion": completion})
    requirement["covers"] = [{"criterion_index": [1]}]
    assert not valid.is_valid({"completion": completion})


def test_recorded_plan_identity_is_not_an_operation_precondition(registry):
    arguments = {"operation_id": "operation.multi_step", "operation_version": "v1",
                 "target": {"node_ref": "stage:cleaned", "run_id": RUN},
                 "preconditions": {"active_head_run_id": RUN, "context_fingerprint": "nocv1:4c3fc384",
                                   "context_version": "node-operation-context/v1",
                                   "owner_resolution": "active_head_contains_node", "plan_id": "plan_b95d7cb96f20"},
                 "changes": {"steps": [{"step_id": "s1_cohort_counts", "operation_id": "statistical.explore",
                                        "spec": {"operation": "tabulate", "selected_columns": ["first_treated_year"]}}]},
                 "evidence_refs": [], "expected_effect": [], "risks": []}
    result = invoke(registry, "run_operation", arguments)
    assert not result.ok
    assert any("arguments.preconditions.plan_id" in d.get("unexpected_paths", []) for d in result.error_details)
