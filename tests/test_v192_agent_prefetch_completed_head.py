"""Replay a discovery call missing only the chain head through the registered read tool."""
import asyncio

import pytest

from tests.test_agent_context_tools import _make_orchestrator, _write_project_run
from workbench.agent.chains import ChainStore
from workbench.agent.context_tools import NodeOperationContextProvider


OWNER = "run-a"
NODE = "model:ols_1"


def discover(registry, arguments, *, session="chain-session", tool="inspect_completed_operations"):
    return asyncio.run(registry.execute({"tool_call_id": "read", "tool_id": tool, "arguments": arguments},
                                        session_id=session))


def setup_read(root, *, create_chain=True, chain_session="chain-session"):
    _write_project_run(root)
    orchestrator = _make_orchestrator(root, context_provider=NodeOperationContextProvider(root))
    store = ChainStore(root / "workbench")
    if create_chain:
        store.create_root(chain_id="chain-a", run_family_id="family-a", active_head_run_id=OWNER,
                          agent_session_id=chain_session)
    return orchestrator.tool_registry("chain-a"), store


def test_discovery_uses_the_current_durable_head_once(tmp_path):
    registry, _ = setup_read(tmp_path)
    arguments = {"run_id": OWNER, "node_id": NODE}
    implicit = discover(registry, arguments)
    explicit = discover(registry, {**arguments, "active_head_run_id": OWNER})
    assert implicit.ok and explicit.ok
    assert {k: v for k, v in implicit.output.items() if k != "workbench_notes"} == explicit.output
    assert implicit.output["active_head_run_id"] == OWNER and implicit.output["completed_operations"] == []
    assert any("active_head_run_id" in note for note in implicit.output["workbench_notes"])
    assert "active_head_run_id" not in arguments


@pytest.mark.parametrize(("create_chain", "chain_session"), [(False, "chain-session"), (True, "other")])
def test_missing_or_differently_owned_chain_leaves_head_unbound(tmp_path, create_chain, chain_session):
    registry, _ = setup_read(tmp_path, create_chain=create_chain, chain_session=chain_session)
    assert not discover(registry, {"owner_run_id": OWNER, "op_node_id": NODE}).ok


@pytest.mark.parametrize("arguments", [
    {"owner_run_id": "other-run", "op_node_id": NODE},
    {"owner_run_id": OWNER},
    {"op_node_id": NODE},
    {"owner_run_id": OWNER, "op_node_id": "model:missing"},
])
def test_discovery_preserves_explicit_values_and_validates_the_node(tmp_path, arguments):
    registry, _ = setup_read(tmp_path)
    assert not discover(registry, arguments).ok


@pytest.mark.parametrize("head", ["wrong", ""])
def test_a_wrong_head_on_a_read_of_this_conversations_run_reads_it_under_the_head(tmp_path, head):
    """Audit R1 (2026-12-10): a read refused for its head although the run read is the conversation's own."""
    registry, _ = setup_read(tmp_path)
    result = discover(registry, {"owner_run_id": OWNER, "op_node_id": NODE, "active_head_run_id": head})
    assert result.ok and result.output["active_head_run_id"] == OWNER
    assert any("not this conversation's head" in note for note in result.output["workbench_notes"])


def test_current_head_serves_every_read_but_no_write(tmp_path):
    registry, _ = setup_read(tmp_path)
    arguments = {"owner_run_id": OWNER, "op_node_id": NODE}
    assert not discover(registry, arguments, session="main-session").ok
    schema = discover(registry, arguments, tool="inspect_data_schema")
    assert schema.ok and schema.output["active_head_run_id"] == OWNER
    assert not discover(registry, {"operation_id": "model.rerun", "target": {"run_id": OWNER, "node_ref": NODE},
                                   "changes": {"model_type": "ols"}}, tool="run_operation").ok


def test_discovery_rechecks_head_when_a_registered_chain_advances(tmp_path):
    registry, store = setup_read(tmp_path)
    _write_project_run(tmp_path, run_id="run-b")
    store.activate("chain-a", active_head_run_id="run-b")
    implicit = discover(registry, {"run_id": OWNER, "node_id": NODE})
    explicit = discover(registry, {"run_id": OWNER, "node_id": NODE, "active_head_run_id": "run-b"})
    assert implicit.ok and explicit.ok and implicit.output["active_head_run_id"] == "run-b"
    assert {k: v for k, v in implicit.output.items() if k != "workbench_notes"} == explicit.output
    assert not discover(registry, {"owner_run_id": OWNER, "op_node_id": NODE, "active_head_run_id": OWNER}).ok
    assert discover(registry, {"owner_run_id": "run-b", "op_node_id": NODE}).ok


def test_a_main_session_cannot_supply_a_managed_chain_default(tmp_path):
    from workbench.agent.tools import ToolRegistry

    setup_read(tmp_path, chain_session="main-session")
    scoped = ToolRegistry()
    for definition in NodeOperationContextProvider(tmp_path).tool_definitions(chain_id="chain-a", session_id="main-session"):
        scoped.register(definition)
    assert not discover(scoped, {"owner_run_id": OWNER, "op_node_id": NODE}, session="main-session").ok
