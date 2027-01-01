"""The first-fit tool states each family's fields and corrects a wrong call field by field."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from workbench.agent import genesis_upload
from workbench.agent.tools import ToolRegistry
from workbench.lineage.op_contract import genesis_model_editor_schema
from workbench.lineage.upload_store import store_upload_bytes
from workbench.projects import create_project
from workbench.services.draft_materialization import create_genesis_draft

COLUMNS = ("state", "year", "outcome", "policy_intensity", "first_treated_year")
FAMILIES = genesis_model_editor_schema(None, COLUMNS)[1][0]["options"]


@pytest.fixture
def registry(tmp_path, monkeypatch):
    root = create_project(tmp_path, "panel").root
    data = (",".join(COLUMNS) + "\n" + "".join(f"s{i % 4},{2000 + i // 4},{i},{i % 3},2003\n" for i in range(24))).encode()
    sha = store_upload_bytes(root, data, filename="panel.csv")
    draft = create_genesis_draft(root, upload_sha256=sha, filename="panel.csv", columns=COLUMNS, sheet_names=())
    ref = {"draft_id": draft.draft["draft_id"], "draft_hash": draft.draft_hash}
    monkeypatch.setattr(genesis_upload, "selection", lambda repository, session_id: ref)
    submitted = []

    def admit(request, **_):
        submitted.append(request)
        return SimpleNamespace(proposal=SimpleNamespace(to_dict=lambda: {"changes": request.changes}))

    orchestrator = SimpleNamespace(repository=SimpleNamespace(root=root / "workbench"), operation_denied=lambda name: False,
                                   admit_operation_request=admit, confirmed_fit_receipt=lambda *_, **__: None)
    tools = ToolRegistry()
    for tool in genesis_upload.tools_for(orchestrator, "main"):
        tools.register(tool)
    tools.submitted = submitted
    return tools


def call(registry, tool, arguments):
    return asyncio.run(registry.execute({"tool_id": tool, "tool_call_id": "call", "arguments": arguments}, session_id="main"))


@pytest.mark.parametrize("family", FAMILIES)
def test_every_required_field_is_advertised_before_the_first_call(registry, family):
    tool = next(item for item in registry.descriptors() if item["tool_id"] == "propose_uploaded_fit")
    fields = tool["input_schema"]["properties"]["model_params"]["properties"]
    assert ", ".join(FAMILIES) in fields["model_type"]["description"]
    for control in genesis_model_editor_schema(family, COLUMNS)[1]:
        if control["key"] != "model_type" and control.get("required"):
            text = fields[control["key"]]["description"]
            assert "Required." in text or family in text.split("Required by", 1)[1], control["key"]
    assert not any(name in json.dumps(tool) for name in COLUMNS)


def test_the_advertised_schema_stays_small(registry):
    tool = next(item for item in registry.descriptors() if item["tool_id"] == "propose_uploaded_fit")
    assert len(json.dumps(tool)) < 6000


@pytest.mark.parametrize("family", FAMILIES)
def test_the_reader_lists_every_field_of_a_family(registry, family):
    listed = call(registry, "inspect_uploaded_draft", {"model_type": family}).output
    assert listed["columns"] == list(COLUMNS)
    controls = genesis_model_editor_schema(family, ())[1]
    assert [item["field"] for item in listed["model_fields"]["fields"]] == [control["key"] for control in controls]


@pytest.mark.parametrize("params, needles, fix", [
    ({"model_type": "did", "outcome": "outcome", "treatment": "first_treated_year", "unit": "state", "time": "year",
      "controls": ["policy_intensity"], "cluster": "state", "never_treated_control": True},
     ("does not accept cluster, controls", "also needs", "entity_col", "time_col"), "next_call"),
    ({"y": "outcome", "entity_col": "state", "time_col": "year", "treatment_col": "first_treated_year"},
     ("model_type is missing",), "choices"),
    ({"model_type": "ols", "x": ["invented"], "y": "outcome"},
     ("x names columns that are not in this upload: invented",), "next_call"),
    ({"model_type": "ols", "y": "outcome", "x": ["policy_intensity"], "covariance": "nonrobust"},
     ("covariance must be one of", "unadjusted"), "choices"),
    ({"model_type": "survival_cox", "y": "outcome", "x": ["policy_intensity"], "model_options": {"bogus": 1}},
     ("model_options",), "next_call"),
])
def test_recorded_wrong_calls_name_the_field_and_the_next_action(registry, params, needles, fix):
    reply = call(registry, "propose_uploaded_fit", {"model_params": params})
    assert not reply.ok and not registry.submitted
    text = json.dumps(reply.error_details)
    assert all(needle in text for needle in needles), text
    assert fix in reply.error_details[0], text


def test_an_unregistered_family_is_answered_with_the_nearest_one(registry):
    reply = call(registry, "propose_uploaded_fit", {"model_params": {"model_type": "panel", "y": "outcome"}})
    assert not reply.ok
    detail, = reply.error_details
    assert detail["field"] == "model_params.model_type" and detail["choices"][0] == "panel_ols"


@pytest.mark.parametrize("extra", [{}, {"cs_cluster_var": "state"}])
def test_a_did_without_covariates_is_proposed(registry, extra):
    params = {"model_type": "cs_did", "y": "outcome", "x": [], "entity_col": "state", "time_col": "year",
              "cohort_col": "first_treated_year", **extra}
    reply = call(registry, "propose_uploaded_fit", {"model_params": params})
    assert reply.ok, reply.error_details
    assert registry.submitted[0].changes["model_params"] == params
