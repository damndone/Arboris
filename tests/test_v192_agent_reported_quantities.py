"""Totals, intervals and tests come from the operation that reports them, and a refusal no column choice repairs comes first.

Panel 80dc0464 against v1.9.1: qrdata 054 rebuilt a total as n * mean (8 -> 17 answered calls), 110 rebuilt a
paired interval with a remembered critical value (3 -> 10), and 116 and 171 sent sixty binary columns to
causal_direction, refused for their count before the binary refusal that settles the question (3 -> 9, 4 -> 9).
"""
import pandas as pd
import pytest

from workbench.agent.analysis_integrity import ANALYSIS_INTEGRITY_RULES
from workbench.statistical_test_causal_direction import MAX_COLUMNS, check_columns
from workbench.statistical_tests import StatisticalTestContractError


def test_the_protocol_the_model_reads_takes_intervals_from_test_evidence():
    assert "interval and test from test.evidence, not from calculate" in ANALYSIS_INTEGRITY_RULES


def test_too_many_binary_columns_are_refused_as_binary_first():
    frame = pd.DataFrame({f"c{i}": [0, 1] * 5 for i in range(MAX_COLUMNS + 40)})
    with pytest.raises(StatisticalTestContractError) as refused:
        check_columns(frame, list(frame.columns))
    message = str(refused.value)
    assert "binary (two distinct values): c0, c1, c2, c3, c4, c5, c6, c7 and 52 more" in message
    assert "test.chi_square" in message


def test_too_many_continuous_columns_are_still_refused_for_their_count():
    frame = pd.DataFrame({f"c{i}": [float(j * j + i * j) for j in range(10)] for i in range(MAX_COLUMNS + 1)})
    with pytest.raises(StatisticalTestContractError, match=f"takes 2 to {MAX_COLUMNS}"):
        check_columns(frame, list(frame.columns))


def _proposals(monkeypatch, tmp_path, frame):
    import workbench.statistical_exploration as exploration
    from workbench.agent.orchestration_proposals import OrchestrationProposals

    proposals = OrchestrationProposals.__new__(OrchestrationProposals)
    proposals.context_provider = type("Provider", (), {"project_root": tmp_path})()
    proposals.repository = type("Repository", (), {"root": tmp_path / "workbench"})()
    monkeypatch.setattr(exploration, "resolve_statistical_source",
                        lambda *a, **k: ({"source_sha256": "sha"}, frame))
    return proposals


def _causal(columns):
    return {"target": {"run_id": "run", "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"},
            "changes": {"steps": [{"step_id": "causal", "operation_id": "test.causal_direction", "spec": {
                "input_mode": "frame", "column_bindings": {"columns": columns}, "options": {}}}]}}


def test_a_missing_column_refusal_carries_the_refusal_of_the_columns_that_exist(monkeypatch, tmp_path):
    from workbench.contracts.common.errors import OperationValidationError

    frame = pd.DataFrame({"pain": [0, 1] * 20, "radiculopathy": [1, 0] * 20, "age": [float(i) for i in range(40)]})
    proposals = _proposals(monkeypatch, tmp_path, frame)
    with pytest.raises(OperationValidationError) as refused:
        proposals._preflight_workflow_columns(_causal(["pain", "radiculopathy", "invented_name"]))
    message = str(refused.value)
    assert "missing column(s): invented_name" in message
    assert "Also, with the columns that exist, step causal is refused too" in message
    assert "binary (two distinct values): pain, radiculopathy" in message


def test_a_missing_column_refusal_stays_alone_when_the_existing_columns_pass(monkeypatch, tmp_path):
    import numpy as np
    from workbench.contracts.common.errors import OperationValidationError

    rng = np.random.default_rng(0)
    frame = pd.DataFrame({"x": rng.uniform(size=60), "y": rng.uniform(size=60)})
    proposals = _proposals(monkeypatch, tmp_path, frame)
    with pytest.raises(OperationValidationError) as refused:
        proposals._preflight_workflow_columns(_causal(["x", "y", "invented_name"]))
    assert "Also" not in str(refused.value)


def test_a_constant_column_is_refused_as_constant_not_as_binary():
    """Exploratory c0bbbd57, qrdata 116: a column that is 0 in every row was refused as "binary or constant", and the
    reply took a direction from the mechanism; the run that read the summary saw no variation and answered from it."""
    frame = pd.DataFrame({"pain": [0, 1] * 20, "radiculopathy": [0] * 40})
    with pytest.raises(StatisticalTestContractError) as refused:
        check_columns(frame, ["pain", "radiculopathy"])
    message = str(refused.value)
    assert "constant (one value in every row): radiculopathy" in message
    assert "cannot show it causing or being caused by any variable" in message
    assert "binary (two distinct values): pain" in message and "binary (two distinct values): radiculopathy" not in message


@pytest.mark.parametrize(("missing", "visible", "hint"), [
    (["residual_hf", "residual_cp"], {"residual_rh", "residual_slp", "residual_heat_flux"}, ""),
    (["pstat1"], {"pstat3", "pakt"}, ""),
    (["residual_cloudcover"], {"residual_cloud_cover", "residual_rh"}, "residual_cloudcover -> residual_cloud_cover"),
    (["plcg2"], {"plcg", "pmek"}, "plcg2 -> plcg"),
])
def test_a_near_name_must_agree_past_the_shared_prefix(missing, visible, hint):
    """Panel 80dc0464, qrdata 222: residual_hf -> residual_rh and residual_cp -> residual_slp named other variables."""
    from workbench.agent.workflow_contract_parts.graph import _near_hint

    found = _near_hint(missing, visible)
    assert (hint in found) if hint else found == ""


def test_the_upstream_table_refusal_spells_out_how_to_chain_without_naming_steps():
    """Panel 80dc0464: 355, 380 and 390 derived columns in parallel and depended on all of them; 355 was refused twice.

    The refusal does not pick a table or echo step names (tests/test_v192_agent_refusal_source.py)."""
    from workbench.agent.contract_help import workflow_input_detail

    steps = [{"step_id": "total", "operation_id": "data.feature_recipe", "spec": {}},
             {"step_id": "other", "operation_id": "data.feature_recipe", "spec": {}},
             {"step_id": "summary", "operation_id": "statistical.explore", "spec": {}, "depends_on": ["total", "other"]}]
    message = ("workflow step summary does not declare a source, so it reads the original table; "
               "its dependencies produce tables it does not read")
    detail = workflow_input_detail(message, {"operation_id": "operation.multi_step", "changes": {"steps": steps}})
    assert ("each add columns to the same rows, chain them: each later one's spec.source names the step before it, "
            "and this step's source names the last.") in detail["message"]
    assert "total" not in detail["message"] and "other" not in detail["message"].replace("another", "")


@pytest.mark.parametrize(("calls", "closed"), [(["a", "b", "a", "b", "a", "b", "a"], True), (["a", "b", "a", "c", "a", "d"], False)])
def test_three_replayed_inspections_in_a_row_close_the_turn(tmp_path, calls, closed):
    """explore-refusals-20261211, qrdata 355: two already-answered reads alternated for eight steps."""
    import asyncio
    import json

    from tests.test_agent_harness_foundation import SequencedToolCallAdapter
    from workbench.agent.core import AgentCore
    from workbench.agent.events import AgentEventStream
    from workbench.agent.session import JsonlSessionRepository
    from workbench.agent.tools import ToolDefinition, ToolRegistry

    async def scenario():
        repository = JsonlSessionRepository(tmp_path / "workbench")
        repository.create_session("session-a", chain_id="chain-a", role="chain")
        events = AgentEventStream(tmp_path / "workbench")
        tools = ToolRegistry()

        async def inspect(arguments, _context):
            return {"node_ref": arguments["node_ref"], "status": "ready"}

        tools.register(ToolDefinition(
            tool_id="inspect_node_context", version="v1", side_effect="none", handler=inspect,
            input_schema={"type": "object", "required": ["node_ref"], "properties": {"node_ref": {"type": "string"}}}))
        adapter = SequencedToolCallAdapter(calls)
        agent = AgentCore(repository, events, adapter, session_id="session-a", tools=tools.descriptors(), tool_runtime=tools)
        await agent.prompt("Inspect", budget={"max_steps": len(calls) + 1})
        reasons = [event.payload.get("reason") for event in events.replay("session-a") if event.event_type == "loop_guard"]
        assert ("proposals_closed" in reasons) is closed
        if closed:
            returned = [json.loads(entry.payload["content"]) for entry in repository.get_branch("session-a")
                        if entry.entry_type == "message" and entry.payload.get("role") == "tool"]
            assert returned[-1]["error"] == "proposals_closed"
    asyncio.run(scenario())


def test_focus_and_other_incompatible_roles_are_identified_in_one_refusal():
    from workbench.statistical_test_causal_direction import check_frame

    frame = pd.DataFrame({**{f"flat{i}": [1., 1.] for i in range(10)},
                          "missing": [float("nan")] * 2, "flag": [0, 1], "name": ["a", "b"]})
    with pytest.raises(StatisticalTestContractError) as refused:
        check_frame(frame, {"focus": ["flat9", "flag"]})
    message = str(refused.value)
    assert "Incompatible focus: flat9, flag" in message
    assert "no observed values: missing" in message and "not numeric: name" in message
    assert "flat8, flat9" in message and "binary (two distinct values): flag" in message
    assert "Keep the requested scope intact" in message


def test_causal_advice_uses_the_published_workflow_paths_and_exact_pair_shape():
    from workbench.agent.protocol import MAIN_AGENT_PROTOCOL, chain_agent_protocol
    from workbench.agent.operations import OperationRegistry
    from workbench.agent.workflow_contract_parts.signature import published_step_signature

    signature = published_step_signature("test.causal_direction")
    assert "column_bindings: {columns: [string] (2+)}" in signature
    assert "focus?: [string] (2)" in signature
    protocol = chain_agent_protocol(OperationRegistry())
    assert "Fields: " + signature in protocol
    for text in (MAIN_AGENT_PROTOCOL, protocol):
        assert "in column_bindings.columns and the pair in options.focus" in text
        assert "as analysis_columns and the pair as focus" not in text
