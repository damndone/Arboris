import asyncio
import json
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from workbench.agent import genesis_upload
from workbench.agent.request_projection import request_tools
from workbench.agent.tools import ToolRegistry
from workbench.lineage.upload_store import store_upload_bytes
from workbench.projects import create_project
from workbench.services.draft_materialization import create_genesis_draft, _genesis_model_editor_schema


COLUMNS = ("state", "year", "outcome", "policy_intensity", "first_treated_year")


@pytest.fixture
def registered(tmp_path, monkeypatch):
    root = create_project(tmp_path, "panel").root
    sha = store_upload_bytes(root, (",".join(COLUMNS) + "\n").encode(), filename="panel.csv")
    draft = create_genesis_draft(root, upload_sha256=sha, filename="panel.csv", columns=COLUMNS, sheet_names=())
    ref = {"draft_id": draft.draft["draft_id"], "draft_hash": draft.draft_hash}
    monkeypatch.setattr(genesis_upload, "selection", lambda repository, session_id: ref)
    repository = SimpleNamespace(root=root / "workbench")
    orchestrator = SimpleNamespace(repository=repository, operation_denied=lambda name: False)
    registry = ToolRegistry()
    for tool in genesis_upload.tools_for(orchestrator, "main"):
        registry.register(tool)
    return registry


def test_advertised_fields_and_options_follow_every_family(registered):
    descriptors = request_tools(registered.descriptors(), set())
    desc = next(d for d in descriptors if d["tool_id"] == "propose_uploaded_fit")
    validator = Draft202012Validator(desc["input_schema"])
    assert not any(name in json.dumps(desc) for name in ("first_treated_year", "policy_intensity"))
    families = _genesis_model_editor_schema(None, COLUMNS)[1][0]["options"]
    params_schema = desc["input_schema"]["allOf"][0]["properties"]["model_params"]
    for family in families:
        published = dict(params_schema["properties"])
        for rule in params_schema["allOf"]:
            if Draft202012Validator(rule["if"]).is_valid({"model_type": family}):
                published.update(rule["then"].get("properties", {}))
        controls = _genesis_model_editor_schema(family, COLUMNS)[1]
        assert set(published) == {control["key"] for control in controls}, family
        assert set(published["model_type"]["enum"]) == set(families)
        for control in controls:
            key = control["key"]
            if key == "model_type":
                continue
            options = control.get("options", [])
            if options and control["kind"] not in {"column", "columns"}:
                assert published[key]["enum"] == options, (family, key)
                def option_errors(value):
                    if control["kind"] in {"columns", "multiselect"}:
                        value = [value]
                    return [e for e in validator.iter_errors({"model_params": {"model_type": family, key: value}})
                            if key in e.absolute_path]
                assert not option_errors(options[0]), (family, key)
                assert option_errors("_unregistered_"), (family, key)
        errors = list(validator.iter_errors({"model_params": {"model_type": family, "made_up_field": 1}}))
        assert any("made_up_field" in e.message for e in errors), family


@pytest.mark.parametrize(("params", "needles"), [
    ({"model_type": "did", "outcome": "outcome", "treatment": "first_treated_year", "unit": "state",
      "time": "year", "controls": ["policy_intensity"], "cluster": "state", "never_treated_control": True},
     ("entity_col", "time_col", "y")),
    ({"y": "outcome", "entity_col": "state", "time_col": "year", "treatment_col": "first_treated_year"},
     ("model_type",)),
    ({"model_type": "panel", "x": ["policy_intensity"], "y": "outcome", "covariance": "cluster",
      "model_options": {"cluster_col": "state", "entity_col": "state", "entity_fixed_effects": True,
                        "time_col": "year", "time_fixed_effects": True}}, ("model_type", "panel_ols")),
    ({"model_type": "ols", "x": ["invented"], "y": "outcome"}, ("x", "inspect_uploaded_draft")),
    ({"model_type": "ols", "y": "outcome", "x": ["policy_intensity"], "covariance": "nonrobust"},
     ("covariance", "unadjusted")),
])
def test_recorded_calls_get_field_level_corrections(registered, params, needles):
    if params.get("model_type") in {"did", None}:
        params = json.dumps(params)
    result = asyncio.run(registered.execute({"tool_id": "propose_uploaded_fit", "tool_call_id": "fit",
                                             "arguments": {"model_params": params}}, session_id="main"))
    assert not result.ok
    for needle in needles:
        assert needle in json.dumps(result.error_details)
