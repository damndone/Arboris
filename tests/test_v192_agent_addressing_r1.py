"""Audit R1 (2026-12-10): reading a result needs one vocabulary and no head the read does not use."""
import asyncio
import json

import pytest

from tests.test_agent_context_tools import _make_orchestrator, _write_project_run
from workbench.agent import tools as tools_module
from workbench.agent.chains import ChainStore
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.context_tools_support.tool_specs import chain_tool_specs, global_tool_specs

HEAD = "run-a"
NODE = "model:ols_1"


def _setup(root):
    _write_project_run(root)
    provider = NodeOperationContextProvider(root)
    orchestrator = _make_orchestrator(root, context_provider=provider)
    ChainStore(root / "workbench").create_root(chain_id="chain-a", run_family_id="family-a",
                                               active_head_run_id=HEAD, agent_session_id="chain-session")
    return provider, orchestrator.tool_registry("chain-a")


def _call(registry, tool, arguments, session="chain-session"):
    return asyncio.run(registry.execute({"tool_call_id": "call", "tool_id": tool, "arguments": arguments},
                                        session_id=session))


def _record(root, record_id, *, chain_id="chain-a", session="chain-session", child_run=None, **fields):
    """An operation record of a conversation whose execution opened ``child_run`` (a fork's child run)."""
    state = {"record_type": "state", "record_id": record_id, "operation_id": "metadata.edit",
             "operation_version": "v1", "proposal_id": "p", "proposal_revision": 1, "proposal_fingerprint": "f",
             "agent_session_id": session, "chain_id": chain_id, "target": {"run_id": HEAD, "node_ref": NODE},
             "actor_type": "agent", "status": "failed", "created_at": "2026-12-10T00:00:00+00:00",
             "updated_at": "2026-12-10T00:00:00+00:00",
             "execution": {"bindings": {"child_run_id": child_run}} if child_run else {}, **fields}
    folder = root / "workbench" / "operation-records"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{record_id}.jsonl").write_text(json.dumps(state) + "\n", encoding="utf-8")


def test_every_node_read_publishes_run_id_and_node_id(tmp_path):
    """Audit R1: 13 node tools published owner_run_id/op_node_id beside tools publishing run_id/node_id."""
    provider, registry = _setup(tmp_path)
    published = {d["tool_id"]: d["input_schema"] for d in registry.descriptors()}
    old_names = {tool for tool, schema in published.items()
                 if {"owner_run_id", "op_node_id"} & set(schema.get("properties") or {})}
    assert old_names == set()
    for tool in ("inspect_data_schema", "inspect_result_summary", "inspect_node_context", "inspect_diagnostics"):
        assert {"run_id", "node_id"} <= set(published[tool]["required"])
    assert "run_id" in published["inspect_operation_artifact"]["properties"]


def test_no_tool_spec_declares_an_old_coordinate_name_at_its_source():
    """The specs themselves carry run_id and node_id, so every reader of them (the manual, exports) agrees."""
    specs = {**chain_tool_specs(top_level_operation_ids=[]), **global_tool_specs()}
    old = {tool_id for tool_id, spec in specs.items()
           if {"owner_run_id", "op_node_id"} & set((spec.get("input_schema") or {}).get("properties") or {})}
    assert old == set()


@pytest.mark.parametrize("arguments", [
    {"run_id": HEAD, "node_id": NODE},
    {"owner_run_id": HEAD, "op_node_id": NODE},
])
def test_both_vocabularies_read_the_same_node(tmp_path, arguments):
    """Recorded calls with the old names still run; the note names the published one."""
    _, registry = _setup(tmp_path)
    result = _call(registry, "inspect_node_context", arguments)
    assert result.ok and result.output["owner_run_id"] == HEAD and result.output["op_node_id"] == NODE
    renamed = [note for note in result.output["workbench_notes"] if "names this coordinate" in note]
    assert len(renamed) == (2 if "owner_run_id" in arguments else 0)


def test_a_wrong_head_on_a_read_of_a_fork_child_run_reads_it_under_the_head(tmp_path):
    """Panel qr55-ask-4684a355, qrdata 008: four reads of a metadata edit's child run refused ACTIVE_HEAD_MISMATCH.

    The child run has no dataset_source back to the head; it is the conversation's own because an operation
    record of this chain and session names it.
    """
    provider, registry = _setup(tmp_path)
    _write_project_run(tmp_path, run_id="run-child")
    _record(tmp_path, "oprec_child", child_run="run-child")
    result = _call(registry, "inspect_result_summary",
                   {"run_id": "run-child", "node_id": NODE, "active_head_run_id": "run-child"})
    assert result.ok, result
    assert result.output["active_head_run_id"] == HEAD
    assert any("not this conversation's head" in note for note in result.output["workbench_notes"])


@pytest.mark.parametrize("chain_id,session", [("chain-b", "chain-session"), ("chain-a", "other-session")])
def test_a_run_another_conversation_produced_is_still_refused_under_a_wrong_head(tmp_path, chain_id, session):
    _, registry = _setup(tmp_path)
    _write_project_run(tmp_path, run_id="run-child")
    _record(tmp_path, "oprec_child", chain_id=chain_id, session=session, child_run="run-child")
    result = _call(registry, "inspect_result_summary",
                   {"run_id": "run-child", "node_id": NODE, "active_head_run_id": "run-child"})
    assert not result.ok and result.error_details[0]["message"].startswith("ACTIVE_HEAD_MISMATCH")


def test_a_run_derived_from_a_produced_run_is_in_scope(tmp_path):
    provider, _ = _setup(tmp_path)
    for run in ("run-child", "run-grandchild"):
        (tmp_path / "runs" / run).mkdir(parents=True)
    (tmp_path / "runs" / "run-grandchild" / "run_manifest.json").write_text(
        json.dumps({"dataset_source": {"source_run_id": "run-child"}}), encoding="utf-8")
    assert not provider._in_read_scope("run-grandchild", HEAD, chain_id="chain-a", session_id="chain-session")
    _record(tmp_path, "oprec_child", child_run="run-child")
    assert provider._in_read_scope("run-grandchild", HEAD, chain_id="chain-a", session_id="chain-session")


def test_a_model_branch_a_record_produced_is_in_scope_and_a_run_only_proposed_is_not(tmp_path):
    """Audit R1: model branches of a multi-step run open new runs; a run named only in changes is not produced."""
    provider, _ = _setup(tmp_path)
    for run in ("run-branch", "run-named"):
        (tmp_path / "runs" / run).mkdir(parents=True)
    _record(tmp_path, "oprec_branch",
            outputs={"workflow_state": {"steps": {"fit": {"model_branches": [{"run_id": "run-branch"}]}}}},
            changes={"steps": [{"spec": {"source": {"run_id": "run-named"}}}]})
    scope = dict(chain_id="chain-a", session_id="chain-session")
    assert provider._in_read_scope("run-branch", HEAD, **scope)
    assert not provider._in_read_scope("run-named", HEAD, **scope)


def test_a_mutation_keeps_its_exact_head_precondition_and_says_why(tmp_path):
    """Only reads take the conversation's head: a proposal with a wrong precondition head is still refused.

    R1 lane report: that refusal used to come back as a bare ValueError with no reason; it now names the head.
    """
    _, registry = _setup(tmp_path)
    _write_project_run(tmp_path, run_id="run-child")
    _record(tmp_path, "oprec_child", child_run="run-child")
    result = _call(registry, "run_operation", {
        "operation_id": "model.rerun", "operation_version": "v1",
        "target": {"run_id": "run-child", "node_ref": NODE},
        "preconditions": {"active_head_run_id": "run-child"}, "changes": {"model_type": "ols"},
        "evidence_refs": ["x"], "expected_effect": ["x"], "risks": ["x"]})
    assert not result.ok
    message = " ".join(str(item.get("message")) for item in result.error_details or ())
    assert "ACTIVE_HEAD_MISMATCH" in message and "expected" in message


def _rows_registry(tmp_path, monkeypatch, rows):
    from workbench.services import dataset_view

    def page(project_root, run_id, node_id, *, offset=0, limit=100, **_):
        chosen = rows[offset:offset + limit]
        return {"columns": list(rows[0]), "total_rows": len(rows), "offset": offset,
                "row_numbers": list(range(offset + 1, offset + len(chosen) + 1)), "rows": chosen}

    monkeypatch.setattr(dataset_view, "dataset_page", page)
    provider, _ = _setup(tmp_path)
    registry = tools_module.ToolRegistry()
    registry.register(provider.show_dataset_rows_tool(session_id="chain-session", scope_requirements=()))
    return registry


def test_show_dataset_rows_reads_up_to_two_hundred_rows(tmp_path, monkeypatch):
    """User request 2026-12-10: 50 rows a call was too few; 35 live refusals asked for more."""
    registry = _rows_registry(tmp_path, monkeypatch, [{"x": index} for index in range(500)])
    result = _call(registry, "show_dataset_rows", {"run_id": HEAD, "node_id": "stage:raw", "limit": 200})
    assert result.ok and len(result.output["rows"]) == 200 and "rows_omitted" not in result.output
    assert result.output["egress_summary"].startswith("Rows 1-200 of 500")
    clamped = _call(registry, "show_dataset_rows", {"run_id": HEAD, "node_id": "stage:raw", "limit": 300})
    assert len(clamped.output["rows"]) == 200 and "read 200" in clamped.output["workbench_notes"][0]


def test_rows_that_do_not_fit_are_counted_and_the_summary_names_only_the_rows_shown(tmp_path, monkeypatch):
    """A table cut by the generic budget would have claimed rows it no longer held."""
    registry = _rows_registry(tmp_path, monkeypatch, [{"text": "w" * 1000} for _ in range(200)])
    result = _call(registry, "show_dataset_rows", {"run_id": HEAD, "node_id": "stage:raw", "limit": 200})
    shown = len(result.output["rows"])
    assert result.ok and 1 <= shown < 200 and len(result.output["row_numbers"]) == shown
    assert result.output["rows_omitted"] == 200 - shown
    assert result.output["read_omitted_rows_with"]["arguments"]["offset"] == shown
    assert result.output["egress_summary"].startswith(f"Rows 1-{shown} of 200")
    assert result.output.get("status") != "partial"


def test_one_row_wider_than_the_room_is_still_shown():
    from workbench.agent.context_tools_support.registration import rows_that_fit

    assert rows_that_fit([{"a": "x" * 100}, {"a": "y"}], 10) == 1
    assert rows_that_fit([], 10) == 0


@pytest.mark.parametrize("text,expected", [
    ('{"steps": [{"filters": [{"op": "in", "value": ["a", "b"]]}}]}',
     {"steps": [{"filters": [{"op": "in", "value": ["a", "b"]}]}]}),
    ('{"a": [{"b": [1]] }}', {"a": [{"b": [1]}]}),
    ('[{"t": "x"]}', [{"t": "x"}]),
])
def test_two_swapped_closers_are_swapped_back_when_that_alone_parses(text, expected):
    """Panel qr55-ask-4684a355 (qrdata 352, leverage.open, quantile.open): `["a", "b"]]}` for `["a", "b"]}]`."""
    assert tools_module._strict_json(tools_module._swap_transposed_closers(text)) == expected


@pytest.mark.parametrize("text", [
    '{"a": 1}',
    '{"a": [{"b": 1]]}',
    '{"a": "]]}", "b": [{"c": 1]]}',
    '{"a": [{"b": 1, "b": 2]}}',
    '{"a": 1]',
])
def test_a_swap_that_does_not_make_the_text_parse_is_not_made(text):
    """No partner closer, a defect besides the swap and the final closers, or a value with two meanings: refused."""
    assert tools_module._swap_transposed_closers(text) is None


def test_a_swapped_field_is_decoded_with_a_note_and_a_broken_one_is_left_for_validation():
    from types import SimpleNamespace

    definition = SimpleNamespace(tool_id="t", input_schema={"properties": {"changes": {"type": "object"}}})
    notes: list[str] = []
    token = tools_module._TOOL_NOTES.set(notes)
    try:
        decoded = tools_module._decode_encoded_fields(definition, {"changes": '{"a": [{"b": [1]]}}'})
        kept = tools_module._decode_encoded_fields(definition, {"changes": '{"a": [{"b": 1]]}'})
    finally:
        tools_module._TOOL_NOTES.reset(token)
    assert decoded == {"changes": {"a": [{"b": [1]}]}} and "swapped order" in notes[0]
    assert kept == {"changes": '{"a": [{"b": 1]]}'} and len(notes) == 1


@pytest.mark.parametrize("text,expected", [
    ('{"steps": [{"value": ["a"]]}', {"steps": [{"value": ["a"]}]}),
    ('{"a": [{"b": [1]]}', {"a": [{"b": [1]}]}),
    ('{"steps": [{"spec": {"filters": [{"op": "in", "value": ["x", "y"]]}, "source": {"from_step": "s"}}, '
     '"step_id": "f"}]', {"steps": [{"spec": {"filters": [{"op": "in", "value": ["x", "y"]}],
                                              "source": {"from_step": "s"}}, "step_id": "f"}]}),
])
def test_swapped_closers_in_a_text_cut_only_at_its_end_are_swapped_back_and_closed(text, expected):
    """Panel qr55-ask-4684a355 (381): three of four refused texts were swapped and lacked only their final closers.

    Both repairs were approved (2026-12-10, "五个根因全都要修"); together they still need the whole text to parse
    with one meaning after the one swap and the final closers, and nothing else is changed.
    """
    assert tools_module._strict_json(tools_module._swap_transposed_closers(text)) == expected



def test_a_refused_node_read_names_the_published_coordinate(tmp_path):
    """R6: refusals taught op_node_id after the tools had published node_id."""
    _, registry = _setup(tmp_path)
    result = _call(registry, "inspect_node_context", {"run_id": HEAD, "node_id": "model:missing"})
    message = result.error_details[0]["message"]
    assert not result.ok and "exactly as node_id" in message and "op_node_id" not in message
