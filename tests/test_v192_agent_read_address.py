"""Reads default to the conversation's head and hand back the address a run_operation copies (2026-12-04).

On current code a third of the Agent's tool calls failed in the QR55 exploratory round; most were reads missing
active_head_run_id and run_operation calls missing target or preconditions values the Agent had just read.

Variable metadata belongs to the whole run: the Agent names any node of it, as the Variable view names none."""
import pytest
from tests.operation_request_fixtures import tool_definition
from tests.test_v192_agent_prefetch_completed_head import NODE, OWNER, discover, setup_read
from workbench.agent.context_tools_support.registration import inspected_address, with_inspected_address
from workbench.agent.context_tools_support.tool_specs import chain_tool_specs
from workbench.agent.tools import ADDRESS_READERS, ToolContext, validation_details
from types import SimpleNamespace
from workbench.agent.operations import OperationRegistry
from workbench.agent.orchestration_tools import OrchestrationTools
from workbench.agent.tools import _TOOL_NOTES


PINS = {"active_head_run_id": "run-a", "context_version": "node-operation-context/v1",
        "context_fingerprint": "nocv1:1", "owner_resolution": "active_head_contains_node"}


def test_no_chain_read_requires_the_head():
    specs = chain_tool_specs(top_level_operation_ids=[])
    reads = [spec for spec in specs.values() if spec.get("side_effect", "none") == "none"
             and "active_head_run_id" in spec["input_schema"].get("properties", {})]
    assert len(reads) >= 12
    for spec in reads:
        assert "active_head_run_id" not in spec["input_schema"].get("required", ())


@pytest.mark.parametrize("tool", ["inspect_data_schema", "inspect_node_context", "inspect_completed_operations"])
def test_a_read_without_the_head_equals_the_read_with_it_and_carries_the_address(tmp_path, tool):
    registry, _ = setup_read(tmp_path)
    implicit = discover(registry, {"run_id": OWNER, "node_id": NODE}, tool=tool)
    explicit = discover(registry, {"run_id": OWNER, "node_id": NODE, "active_head_run_id": OWNER}, tool=tool)
    assert implicit.ok and explicit.ok
    assert {k: v for k, v in implicit.output.items() if k != "workbench_notes"} == explicit.output
    address = implicit.output.get("inspected_address")
    if tool != "inspect_completed_operations":
        assert address["target"] == {"run_id": OWNER, "node_ref": NODE}
        assert address["preconditions"] == {key: implicit.output[key] for key in PINS}


def test_a_session_without_a_managed_chain_must_still_name_the_head(tmp_path):
    registry, _ = setup_read(tmp_path, create_chain=False)
    result = discover(registry, {"owner_run_id": OWNER, "op_node_id": NODE}, tool="inspect_data_schema")
    assert not result.ok


def test_the_address_needs_every_pin_and_never_replaces_one():
    output = {"owner_run_id": "run-a", "op_node_id": NODE, **PINS}
    assert inspected_address(output) == {"target": {"run_id": "run-a", "node_ref": NODE}, "preconditions": PINS}
    for key in ("owner_run_id", "op_node_id", *PINS):
        assert inspected_address({**output, key: ""}) is None
    assert inspected_address({**output, "inspected_address": {}}) is None
    assert inspected_address(["not", "a", "dict"]) is None


def test_only_synchronous_reads_are_addressed():
    output = {"owner_run_id": "run-a", "op_node_id": NODE, **PINS}
    read = tool_definition("read", "none", {"type": "object"}, lambda arguments, context: dict(output))
    write = tool_definition("write", "proposal", {"type": "object"}, lambda arguments, context: dict(output))
    assert "inspected_address" in with_inspected_address(read).handler({}, ToolContext(session_id="chain-session"))
    assert with_inspected_address(write) is write


SCHEMA = {"type": "object", "required": ["operation_id", "target", "preconditions", "changes"],
          "properties": {"operation_id": {"type": "string"},
                         "target": {"type": "object", "required": ["run_id", "node_ref"],
                                    "properties": {"run_id": {"type": "string"}, "node_ref": {"type": "string"}}},
                         "preconditions": {"type": "object", "required": sorted(PINS),
                                           "properties": {key: {"type": "string"} for key in PINS}},
                         "changes": {"type": "object", "required": ["column"],
                                     "properties": {"column": {"type": "string"}}}}}


@pytest.mark.parametrize("arguments", [
    {"operation_id": "x", "target": {"run_id": "r", "node_ref": "n"}, "changes": {"column": "c"}},
    {"operation_id": "x", "target": {"run_id": "r"}, "preconditions": PINS, "changes": {"column": "c"}},
    {"operation_id": "x", "target": {"run_id": "r", "node_ref": "n"}, "preconditions": {"context_version": "v"},
     "changes": {"column": "c"}},
])
def test_a_missing_address_field_points_to_inspected_address_of_an_offered_read(arguments):
    hints = [detail.get("retry_hint") for detail in validation_details(SCHEMA, arguments, address_readers=ADDRESS_READERS)]
    assert sum("inspected_address" in str(hint) for hint in hints) == 1
    [hint] = [hint for hint in hints if hint]
    assert "inspect_node_context or inspect_data_schema" in hint
    only_schema = validation_details(SCHEMA, arguments, address_readers=("inspect_data_schema",))
    assert any("from your latest inspect_data_schema result" in str(d.get("retry_hint")) for d in only_schema)
    assert not any("inspected_address" in str(d.get("retry_hint")) for d in validation_details(SCHEMA, arguments))


def test_other_missing_fields_get_no_address_hint():
    arguments = {"operation_id": "x", "target": {"run_id": "r", "node_ref": "n"}, "preconditions": PINS, "changes": {}}
    assert not any("inspected_address" in str(detail.get("retry_hint"))
                   for detail in validation_details(SCHEMA, arguments, address_readers=ADDRESS_READERS))


def test_a_missing_node_names_the_runs_single_node_of_that_kind():
    from workbench.agent.context_tools_support.node_tools import only_node_of_kind

    valid = ["model:panel_ols_1", "report:html", "stage:cleaned", "stage:raw"]
    assert "The only model node in this run is model:panel_ols_1" in only_node_of_kind("model:ols_1", valid)
    assert only_node_of_kind("stage:missing", valid) == ""
    assert only_node_of_kind("model:panel_ols_1", valid) == ""
    assert only_node_of_kind("var:x", valid) == ""


@pytest.fixture(scope="module")
def fitted_run(tmp_path_factory):
    from tests.test_agent_completion_sensitivity import _leverage_frame
    from workbench.agent.chains import ChainStore
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    root = tmp_path_factory.mktemp("metadata")
    project = create_project(root, "metadata")
    source = root / "data.csv"
    _leverage_frame().to_csv(source, index=False)
    run_id = run_workflow(project.root, [source], mode="auto", model_type="ols", y="rent", x=["density"])["run_id"]
    ChainStore(project.root / "workbench").create_root(chain_id="chain-a", run_family_id="f", active_head_run_id=run_id,
                                                       agent_session_id="s")
    return project.root, run_id


def _without_model_or_data(monkeypatch):
    """A run with neither a model nor data its saved request reproduces; a run with only data records from it."""
    from workbench.services import rerun_service

    monkeypatch.setattr(rerun_service, "editable_rerun_nodes", lambda *_: [])
    monkeypatch.setattr(rerun_service, "data_record_node", lambda *_: None)


def _resolved(root, arguments):
    notes: list[str] = []
    token = _TOOL_NOTES.set(notes)
    try:
        tools = SimpleNamespace(operation_registry=OperationRegistry(), data_operation_project_root=root)
        return OrchestrationTools._run_target_recorded(tools, arguments), notes
    finally:
        _TOOL_NOTES.reset(token)


def _edit(operation_id, run_id, node_ref):
    return {"operation_id": operation_id, "operation_version": "v1", "target": {"run_id": run_id, "node_ref": node_ref},
            "changes": {"labels": {"measurement_level": {"density": "scale"}}}}


def test_a_metadata_edit_named_on_a_data_node_is_recorded_from_the_node_the_variable_view_uses(fitted_run):
    """21 live refusals: metadata.edit on stage:cleaned was refused as a model.rerun target."""
    from workbench.services.rerun_service import run_record_node

    root, run_id = fitted_run
    resolved, notes = _resolved(root, _edit("metadata.edit", run_id, "stage:cleaned"))
    assert resolved["target"] == {"run_id": run_id, "node_ref": run_record_node(root, run_id)}
    assert resolved["target"]["node_ref"].startswith("model:") and "whole run" in notes[0]


def test_a_model_rerun_keeps_the_node_it_names(fitted_run):
    root, run_id = fitted_run
    arguments = _edit("model.rerun", run_id, "stage:cleaned")
    assert _resolved(root, arguments) == (arguments, [])


def test_the_contract_of_a_whole_run_operation_reads_on_any_node(fitted_run, monkeypatch):
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.context_tools_support.requests import InspectOperationContractRequest

    root, run_id = fitted_run
    request = InspectOperationContractRequest(request_id="r", owner_run_id=run_id, op_node_id="stage:cleaned",
                                              active_head_run_id=run_id, operation_id="metadata.edit")
    provider = NodeOperationContextProvider(root)
    contract = provider.inspect_operation_contract(request, operation_registry=OperationRegistry())["contract"]
    assert contract["applies_to"] == "the whole run" and contract["recorded_from"].startswith("model:")
    _without_model_or_data(monkeypatch)
    with pytest.raises(Exception, match="do not fit a model only to record it"):
        provider.inspect_operation_contract(request, operation_registry=OperationRegistry())


@pytest.mark.parametrize("operation_id,code", [("metadata.edit", "RUN_HAS_NO_EDITABLE_NODE: metadata.edit"),
                                                ("model.rerun", "MODEL_RERUN_TARGET_NOT_EDITABLE")])
def test_a_run_without_a_model_or_data_says_why_a_metadata_edit_cannot_be_recorded(fitted_run, monkeypatch, operation_id, code):
    from workbench.agent.operation_handlers.proposal_arguments import _require_editable_rerun_target
    from workbench.agent.tools import ToolVisibleError

    root, run_id = fitted_run
    _without_model_or_data(monkeypatch)
    with pytest.raises(ToolVisibleError, match=code):
        _require_editable_rerun_target(root / "runs" / run_id, run_id, _edit(operation_id, run_id, "stage:cleaned"))


def test_a_run_without_a_model_or_data_never_suggests_fitting_one_to_record_an_edit(fitted_run, monkeypatch):
    """Panel qr55-ask-4684a355: "Fit a model first" led the Agent to fit four models to record one level."""
    from workbench.agent.operation_handlers.proposal_arguments import _require_editable_rerun_target
    from workbench.agent.tools import ToolVisibleError

    root, run_id = fitted_run
    _without_model_or_data(monkeypatch)
    with pytest.raises(ToolVisibleError) as refused:
        _require_editable_rerun_target(root / "runs" / run_id, run_id, _edit("metadata.edit", run_id, "stage:cleaned"))
    message = str(refused.value)
    assert "Go on without the edit" in message and "Fit a model first" not in message
