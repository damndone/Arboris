"""Agent-visible export help distinguishes a proposal from a completed download."""

import pytest

from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.request_projection import request_tools


@pytest.mark.parametrize("tool_id", ["export_dataset", "export_analysis_script"])
@pytest.mark.parametrize("expanded", [False, True], ids=["compact", "full"])
def test_export_help_identifies_pending_confirmation_in_both_modes(tmp_path, tool_id, expanded):
    definitions = NodeOperationContextProvider(tmp_path).tool_definitions(chain_id="chain", session_id="session")
    descriptor = next(tool.descriptor() for tool in definitions if tool.tool_id == tool_id)
    [projected] = request_tools([descriptor], {tool_id} if expanded else set())
    description = projected["description"]
    for term in ("requires_confirmation", "Ask", "Auto", "after confirmation"):
        assert term in description
