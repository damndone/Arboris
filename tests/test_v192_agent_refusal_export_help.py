"""Agent-visible export help distinguishes a proposal from a completed download."""

import pytest

from workbench.agent.context_tools import NodeOperationContextProvider


@pytest.mark.parametrize("tool_id", ["export_dataset", "export_analysis_script"])
def test_export_help_identifies_pending_confirmation(tmp_path, tool_id):
    """The full declaration is what the model reads since bb262be3; the compact projection was removed 2026-12-11."""
    definitions = NodeOperationContextProvider(tmp_path).tool_definitions(chain_id="chain", session_id="session")
    descriptor = next(tool.descriptor() for tool in definitions if tool.tool_id == tool_id)
    description = descriptor["description"]
    for term in ("requires_confirmation", "Ask", "Auto", "after confirmation"):
        assert term in description
