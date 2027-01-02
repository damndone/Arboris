"""Manual discovery stays in sync with the executable declarations."""

from dataclasses import replace
import json

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS
from workbench.contracts.common.errors import OperationValidationError
from workbench.services.operation_catalog import operation_catalog


def _client():
    from workbench.http.operation_routes import router

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_catalog_covers_live_registry_without_creating_project_records(tmp_path):
    from workbench.agent.operations import OperationRegistry

    response = _client().get("/operations", params={"project_root": str(tmp_path)})
    assert response.status_code == 200
    payload = response.json()
    entries = {item["id"]: item for item in payload["operations"]}
    assert set(OperationRegistry().operation_ids()) <= set(entries)
    assert payload["total"] == len(entries)
    assert list(entries) == sorted(entries)
    assert not list(tmp_path.iterdir())
    assert entries["data.aggregate"]["availability"]["status"] == "needs_target"
    assert entries["data.aggregate"]["execution"]["path"] == "/operations/run"
    assert entries["model.custom"]["availability"]["status"] == "unavailable"


def test_workflow_risk_and_confirmation_follow_the_selected_step(monkeypatch):
    from workbench.agent.operations import OperationRegistry
    from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS as steps
    registry = OperationRegistry()
    before = registry.require("model.genesis")
    for altered in (False, True):
        if altered:
            monkeypatch.setitem(steps, "data.aggregate", replace(
                steps["data.aggregate"], risk_level="high", confirmation_policy="dedicated_only",
            ))
        entries = {entry["id"]: entry for entry in operation_catalog()["operations"]}
        for name, step in steps.items():
            item = entries[name]
            if item["execution"]["kind"] == "workflow":
                assert item["risk_level"] == step.risk_level, name
                assert item["confirmation_policy"] == step.confirmation_policy, name
        if altered:
            assert entries["data.aggregate"]["availability"]["reason_code"] == "AUTHORIZED_GATEWAY_REQUIRED"
            assert entries["data.aggregate"]["execution"]["kind"] == "unavailable"
        assert OperationRegistry().require("model.genesis").risk_level == before.risk_level


def test_operation_registry_does_not_build_agent_tools_or_revive_disabled_exports(monkeypatch):
    from workbench.agent.operations import OperationRegistry
    from workbench.agent.context_tools_support import tool_specs
    from workbench.agent import export_operations

    def fail(**kwargs):
        pytest.fail("Build export options from their declaration without projecting every chain tool")

    monkeypatch.setattr(tool_specs, "chain_tool_specs", fail)
    if hasattr(export_operations, "chain_tool_specs"):
        monkeypatch.setattr(export_operations, "chain_tool_specs", fail)
    registry = OperationRegistry()
    assert export_operations.EXPORT_OPERATIONS <= set(registry.chain_tool_operation_ids())
    for operation in export_operations.EXPORT_OPERATIONS:
        definition = registry.require(operation)
        monkeypatch.setitem(registry._definitions, (operation, definition.operation_version),
                            replace(definition, natural_language_enabled=False))
        assert operation not in registry.chain_tool_operation_ids()


@pytest.mark.parametrize("surface", ["http", "reachability"])
def test_catalog_uses_one_live_registry_and_manifest_per_call(monkeypatch, surface):
    from workbench.services.capability_contract import capability_reachability_guard
    from workbench.services.operation_registry import OperationRegistry
    from workbench.engine import capabilities

    client = _client()
    calls = {"registry": 0, "manifest": 0}
    init = OperationRegistry.__init__
    build = capabilities.build_capabilities

    def create(self):
        calls["registry"] += 1
        init(self)

    def assemble(**kwargs):
        calls["manifest"] += 1
        return build(**kwargs)

    monkeypatch.setattr(OperationRegistry, "__init__", create)
    monkeypatch.setattr(capabilities, "build_capabilities", assemble)
    for attempt in (1, 2):
        if surface == "http":
            assert client.get("/operations").status_code == 200
        else:
            assert capability_reachability_guard().inventory
        assert calls == {"registry": attempt, "manifest": attempt}, "Share declarations for one request and refresh on the next"


@pytest.mark.parametrize("kind", ["dataset", "node", "mixed", "partial", "missing_head"])
def test_custom_proposal_and_validator_name_a_single_source(kind):
    from jsonschema import Draft202012Validator
    from workbench.services.operation_registry import OperationRegistry

    item = OperationRegistry().require("model.custom")
    dataset = {"dataset_source_id": "upload"}
    node = {"run_id": "run", "node_ref": "node", "node_hash": "sha", "forest_node_key": "key"}
    target = {"dataset": dataset, "node": node, "mixed": {**dataset, **node},
              "partial": {**dataset, "run_id": "run"}, "missing_head": node}[kind]
    context = {"context_version": "v1", "context_fingerprint": "hash", "owner_resolution": "source"}
    if kind not in {"dataset", "missing_head"}:
        context["active_head_run_id"] = "run"
    payload = {"target": target, "preconditions": context,
               "changes": {"capability_ref": "cap", "binding_ref": "binding", "operation": "fit"}}
    body = dict(payload, operation_id="model.custom", evidence_refs=[], expected_effect=[], risks=[])
    admitted = kind in {"dataset", "node"}
    assert Draft202012Validator(item.proposal_schema).is_valid(body) == admitted, "Match declared target ownership"
    if admitted:
        item.validate(**payload)
    else:
        with pytest.raises(OperationValidationError):
            item.validate(**payload)


def test_export_registry_refuses_invalid_settings_before_reading_sources():
    from workbench.research_specifications import EXPORTS
    from workbench.services.operation_registry import OperationRegistry

    registry = OperationRegistry()
    for operation in EXPORTS:
        with pytest.raises(OperationValidationError) as exc:
            registry.require(operation).validate(target={}, preconditions={}, changes={"unknown": True})
        assert exc.value.refusal_fix["field"] == "changes"


@pytest.mark.parametrize("output", ["csv", "xlsx"])
def test_code_proposal_accepts_reviewed_controls_without_enabling_natural_language(tmp_path, output):
    from jsonschema import Draft202012Validator
    from types import SimpleNamespace
    from unittest.mock import Mock
    from workbench.agent.operations import OperationRegistry
    from workbench.code_execution import CodeExecuteSpecV1
    from workbench.repository.proposals import ProposalStore
    from workbench.services.data_effects import review_data_operation

    registry = OperationRegistry()
    definition = registry.require("code.execute")
    service = SimpleNamespace(operation_registry=registry, events=Mock(), proposal_store=ProposalStore(tmp_path))
    spec = CodeExecuteSpecV1("run", "node", "data", "result = df", output_format=output)
    proposal = review_data_operation(service, "session", "chain", spec,
                                     SimpleNamespace(fingerprint="a" * 64, source_sha256="b" * 64))
    schema = definition.proposal_schema
    request = {key: value for key, value in proposal.to_dict().items() if key in schema["properties"]}
    Draft202012Validator(schema).validate(request)
    assert definition.risk_level == "high" and "code.execute" not in registry.natural_language_operation_ids()
    for invalid in ([], "unknown"):
        with pytest.raises(OperationValidationError) as refused:
            definition.validate(target={**proposal.target, "output_format": invalid},
                                preconditions=proposal.preconditions, changes=proposal.changes)
        assert refused.value.refusal_fix == {"field": "target.output_format", "choices": ["csv", "xlsx"]}


def test_catalog_preserves_nested_form_contracts_and_dedicated_schema():
    entries = {item["id"]: item for item in _client().get("/operations").json()["operations"]}
    aggregate = entries["data.aggregate"]
    assert aggregate["spec_schema"] == WORKFLOW_STEP_SPEC_CONTRACTS["data.aggregate"].to_schema()
    assert aggregate["spec_schema"]["properties"]["aggregations"]["items"]["properties"]["func"]["enum"]
    assert aggregate["field_hints"]["group_by"]["control"] == "list"
    assert entries["code.execute"]["execution"]["path"] == "/data-operations/code-execute/preview"
    assert entries["code.execute"]["execution"]["confirmation_path"] == "/data-operations/code-execute/confirm"
    assert entries["operation.multi_step"]["execution"]["kind"] == "dedicated"
    assert entries["operation.multi_step"]["execution"]["path"] == "/operations/run"
    assert entries["operation.multi_step"]["availability"]["status"] == "needs_parameters"
    custom = entries["model.custom"]
    assert custom["execution"]["kind"] == "dedicated"
    assert custom["execution"]["path"] == "/notebooks/{notebook_id}/options/{option_id}/confirm-and-execute"
    assert "body" in custom["execution"]["request_schema"]["properties"]
    assert "admitted_capability_binding" in custom["target_requirements"]
    assert custom["availability"]["reason_code"] == "AUTHORIZED_GATEWAY_REQUIRED"


def test_new_declaration_appears_with_defaults_without_catalog_changes(monkeypatch):
    contract = replace(
        WORKFLOW_STEP_SPEC_CONTRACTS["data.aggregate"],
        summary="A newly registered operation.",
        fields={"limit": "Maximum rows."},
        required=(),
        field_types={"limit": "integer"},
        field_schemas={"limit": {"type": "integer", "minimum": 1, "default": 4}},
        field_enums={},
    )
    monkeypatch.setitem(WORKFLOW_STEP_SPEC_CONTRACTS, "data.catalog_probe", contract)
    entries = {item["id"]: item for item in _client().get("/operations").json()["operations"]}
    item = entries["data.catalog_probe"]
    assert item["spec_schema"]["properties"]["limit"]["default"] == 4
    assert item["spec_schema"]["properties"]["limit"]["minimum"] == 1
    assert item["field_hints"]["limit"]["control"] == "number"
    assert item["execution"]["kind"] == "workflow"


def test_unresolvable_target_is_reported_without_any_writes(tmp_path):
    response = _client().get("/operations", params={
        "project_root": str(tmp_path), "source_run_id": "absent",
        "source_node_id": "stage:raw", "source_artifact_id": "raw_data",
    })
    assert response.status_code == 200
    entries = {item["id"]: item for item in response.json()["operations"]}
    assert entries["data.aggregate"]["availability"]["status"] == "unavailable"
    assert entries["data.aggregate"]["availability"]["reason_code"] == "TARGET_INVALID"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("target", ["not-json", "{}", '{"kind":"unknown"}',
    '{"kind":"model_node","run_id":"r","node_id":"m","extra":true}'])
def test_malformed_target_is_rejected(target):
    assert _client().get("/operations", params={"target": target}).status_code == 422


def test_upload_target_discovery_does_not_materialize_a_run(tmp_path, monkeypatch):
    from workbench.projects import create_project
    from workbench.lineage.upload_store import store_upload_bytes

    def forbidden(*args, **kwargs):
        raise AssertionError("Discovery must not load a provider")

    monkeypatch.setattr("workbench.llm.config.load_llm_config", forbidden)
    root = create_project(tmp_path, "catalog").root
    sha = store_upload_bytes(root, b"x,y\n1,2\n3,4\n", filename="data.csv")
    target = {"kind": "upload", "upload_sha256": sha, "filename": "data.csv"}
    params = {"project_root": str(root), "target": json.dumps(target)}
    response = _client().get("/operations", params=params)
    assert response.status_code == 200, response.text
    entries = {item["id"]: item for item in response.json()["operations"]}
    assert entries["data.recode"]["availability"]["status"] == "needs_parameters"
    assert entries["postestimation.wald"]["availability"]["reason_code"] == "MODEL_REFERENCE_REQUIRED"
    assert not list((root / "runs").iterdir())
    assert _client().get("/operations", params={**params, "source_run_id": "r"}).status_code == 422
    target["upload_sha256"] = "f" * 64
    invalid = _client().get("/operations", params={**params, "target": json.dumps(target)})
    entries = {item["id"]: item for item in invalid.json()["operations"]}
    assert entries["data.recode"]["availability"]["reason_code"] == "TARGET_INVALID"


def test_catalog_groups_operations_by_research_domain_and_hides_endpoint_names():
    entries = {item['id']: item for item in _client().get('/operations').json()['operations']}
    assert entries['multivariate.pca']['category'] == 'multivariate'
    assert entries['postestimation.wald']['category'] == 'postestimation'
    assert entries['time_series.var']['category'] == 'time_series'
    assert entries['data.export']['name'] == 'Export data'
    assert entries['model.draft']['name'] == 'New model'
    assert all('Endpoint' not in item['name'] for item in entries.values())


def test_every_registered_operation_reads_in_plain_words():
    from workbench.services.operation_presentation import FALLBACK_GROUP, GROUPS, PRESENTATION

    entries = {item['id']: item for item in _client().get('/operations').json()['operations']}
    assert set(entries) == set(PRESENTATION), "add or remove the operation's words in operation_presentation.py"
    groups = dict(GROUPS)
    for item in entries.values():
        assert item['group'] in groups and item['group'] != FALLBACK_GROUP[0]
        assert item['group_label'] == groups[item['group']]
        # Sentence case; statistical names keep their own case ("t-test").
        assert item['name'] and (item['name'][0].isupper() or item['name'].startswith('t-')) and len(item['name']) <= 32
        assert item['blurb'].endswith('.') and len(item['blurb']) <= 90
        assert 'frozen' not in item['blurb'] and 'adapter' not in item['blurb']
    assert entries['postestimation.wald']['group_order'] < entries['report.compose']['group_order']


def test_import_names_every_format_the_reader_accepts():
    from workbench.tabular_io import (
        DATABASE_SUFFIXES, PARQUET_SUFFIXES, STATISTICAL_FORMATS, TABULAR_SUFFIXES, WORKBOOK_SUFFIXES)

    words = {".csv": "CSV", ".sav": "SPSS", ".zsav": "SPSS", ".dta": "Stata", **dict.fromkeys(WORKBOOK_SUFFIXES, "Excel"),
             **dict.fromkeys(PARQUET_SUFFIXES, "Parquet"), **dict.fromkeys(DATABASE_SUFFIXES, "SQLite")}
    assert set(STATISTICAL_FORMATS) <= set(words)
    assert set(words) == set(TABULAR_SUFFIXES), "name the new format here and in data.import's words"
    blurb = {item['id']: item for item in _client().get('/operations').json()['operations']}['data.import']['blurb']
    assert [word for word in set(words.values()) if word not in blurb] == []


def test_an_operation_without_words_still_reads_sensibly(monkeypatch):
    contract = replace(WORKFLOW_STEP_SPEC_CONTRACTS["data.aggregate"], summary="Probe the catalog. More detail here.")
    monkeypatch.setitem(WORKFLOW_STEP_SPEC_CONTRACTS, "data.catalog_probe", contract)
    entries = {item["id"]: item for item in _client().get("/operations").json()["operations"]}
    probe = entries["data.catalog_probe"]
    assert (probe["name"], probe["blurb"], probe["group_label"]) == ("Data catalog probe", "Probe the catalog.", "More")


def test_every_dedicated_operation_says_where_it_is_operated():
    entries = {item['id']: item for item in _client().get('/operations').json()['operations']}
    dedicated = {key: item for key, item in entries.items() if item['execution']['kind'] == 'dedicated'}
    assert dedicated, "the catalog binds dedicated endpoints"
    surfaces = {'graph', 'data', 'table', 'notebook', 'new_analysis', 'analyze', 'agent'}
    assert {key: item['execution'].get('surface') for key, item in dedicated.items() if item['execution'].get('surface') not in surfaces} == {}
    assert dedicated['data.import']['execution']['surface'] == 'new_analysis'
    assert dedicated['graph.fork']['execution']['surface'] == 'agent'


@pytest.mark.parametrize("surface", ["list", "missing", "ids", "chain", "inventory", "single", "catalog"])
def test_build_only_requested_operation_schemas(monkeypatch, surface):
    from workbench import research_orchestration
    from workbench.agent.capability_contract import capability_inventory
    from workbench.agent.operations import OperationRegistry
    steps = WORKFLOW_STEP_SPEC_CONTRACTS
    declaration = type(next(iter(steps.values())))
    original = declaration.to_schema
    projected = []

    def inspect(self, *args, **kwargs):
        projected.append(id(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(declaration, "to_schema", inspect)
    if surface in {"list", "missing"}:
        def refuse(*_args):
            pytest.fail("Resolve names from Workbench declarations without creating proposal definitions")
        monkeypatch.setattr(OperationRegistry, "__init__", refuse)
        page = research_orchestration.capability_page(capability="unknown.identity" if surface == "missing" else None)
        assert bool(page["total"]) == (surface == "list")
    elif surface == "inventory":
        assert capability_inventory()
    elif surface == "catalog":
        assert operation_catalog()
        assert sorted(projected) == sorted(map(id, steps.values())), "Publish each step schema once"
        return
    else:
        registry = OperationRegistry()
        if surface == "chain":
            assert registry.chain_tool_operation_ids()
        elif surface == "ids":
            assert steps.keys() <= set(registry.operation_ids())
        else:
            name = "data.merge"
            first = registry.require(name)
            assert registry.require(name) is first and first.editable_schema
            assert projected == [id(steps[name])], "Build one step schema and reuse it inside the registry"
            return
    assert not projected, "Use declaration metadata for navigation and scope checks"


def test_lazy_definition_tracks_its_registry_and_is_private_to_that_registry(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from workbench.agent.operations import OperationRegistry
    from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS as steps

    original = OperationRegistry()
    name = "data.merge"
    step = steps[name]
    monkeypatch.setitem(steps, name, replace(step, ui_description="New description"))
    other = OperationRegistry()
    with ThreadPoolExecutor(max_workers=4) as pool:
        first, *rest = pool.map(original.require, [name] * 8)
    assert all(first is value for value in rest)
    assert first.ui_description == step.ui_description
    first.editable_schema["properties"].clear()
    assert other.require(name).ui_description == "New description"
    assert other.require(name).editable_schema["properties"]
    assert name not in original.chain_tool_operation_ids()
    with pytest.raises(ValueError, match="already registered"):
        original.register(first)
    for operation in ("model.custom", "operation.multi_step", "graph.fork", "data.subset"):
        definition = original.require(operation)
        definition.proposal_schema["properties"]["changes"]["properties"].clear()
        assert definition.editable_schema["properties"], "Preserve independent editable and submission schemas"


def test_workflow_and_manual_proposals_preserve_distinct_binding_rules():
    from workbench.services.operation_registry import OperationRegistry

    registry = OperationRegistry()
    for name, version_required, open_context in (
        ("operation.multi_step", False, False), ("model.rerun", False, True), ("data.merge", True, False)
    ):
        schema = registry.require(name).proposal_schema
        assert ("operation_version" in schema["required"]) is version_required
        assert schema["properties"]["preconditions"]["additionalProperties"] is open_context
        assert schema["additionalProperties"] is False
    changes = registry.require("data.merge").proposal_schema["properties"]["changes"]
    key = next(iter(changes["properties"]))
    changes["properties"][key].clear()
    assert registry.require("data.merge").editable_schema["properties"][key], "Detach nested field contracts"


def test_manual_model_form_uses_registered_estimators_and_bound_columns():
    from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
    entries = operation_catalog()["operations"]
    fields = next(item for item in entries if item["id"] == "model.genesis")["spec_schema"]["properties"]
    estimators = fields["model_family"]
    assert set(estimators["enum"]) == set(MODEL_FAMILY_CONTRACTS) - {"auto"}
    assert set(estimators["x-enum-labels"]) == set(estimators["enum"])
    from workbench.engine.capabilities import build_capabilities
    menu = {entry["key"]: entry["label"] for entry in build_capabilities()["model_types"]}
    assert estimators["x-enum-labels"] == {key: menu[key] for key in estimators["enum"]}
    branch = fields["branches"]["items"]
    assert set(branch["required"]) == {"branch_id", "outcome", "predictors"}
    assert branch["properties"]["outcome"]["x-column"]
    assert branch["properties"]["predictors"]["items"]["x-column"]
    forms = estimators["x-model-forms"]
    assert set(forms) == set(estimators["enum"])
    for name, form in forms.items():
        family = MODEL_FAMILY_CONTRACTS[name]
        assert form["x-min-predictors"] == int(family.requires_nonempty_predictors)
        assert set(family.required_column_lists) <= set(form["required"])
        assert ("covariance" in form["properties"]) == family.allows_covariance
        assert set(form["properties"]).isdisjoint(family.forbidden_spec_fields)
    assert "v2" in forms["ols"]["properties"]["estimation_engine"]["enum"]
    assert "v2" not in forms["iv_2sls"]["properties"]["estimation_engine"]["enum"]
    assert forms["iv_2sls"]["properties"]["iv_endog"]["items"]["x-column"]
    assert "iv_endog" not in forms["ols"]["properties"]
    assert len(forms["did"]["oneOf"]) == 3
    assert len(forms["panel_ols"]["anyOf"]) == 2
