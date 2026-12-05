"""Every compact request carries each workflow step's fields (2026-12-05, user approved).

Since bd40cba0 the compact protocol kept only step names and expected the Agent to fetch the fields on demand. In the
dev18-ask panel the Agent never fetched them (49 detail reads, none with protocol=true), its first run_operation was
refused in 18 of 18 tasks (5 of 18 on v1.9.1, which sent the fields), and 9 tasks spent all 60 requests correcting
field names. The fields come from the single vocabulary source, so a new step operation appears without a hand edit.
"""
from workbench.agent.operations import OperationRegistry
from workbench.agent.protocol import chain_agent_protocol
from workbench.agent.request_projection import STEP_FIELDS_HEADING, compact_protocol
from workbench.agent.workflow_contracts import workflow_step_vocabulary


def test_the_compact_protocol_states_every_steps_fields_and_stays_shorter():
    full = chain_agent_protocol(OperationRegistry())
    compact = compact_protocol(full)
    assert len(compact) < len(full)
    fields = compact.split(STEP_FIELDS_HEADING, 1)[1]
    lines = {line.strip()[2:].split(" -> ", 1)[0]: line for line in fields.splitlines() if " -> " in line}
    assert set(workflow_step_vocabulary()["step_operations"]) <= set(lines)
    for line in lines.values():
        assert "Required:" in line or "Fields:" in line or line.rstrip().endswith(".")


def test_the_family_options_the_agent_guessed_are_in_the_compact_protocol():
    compact = compact_protocol(chain_agent_protocol(OperationRegistry()))
    options = next(line for line in compact.splitlines() if "model_options by model_family" in line)
    assert "linear_mixed_effects: subject_id, time, group" in options
    assert "diagnostics.vif -> " in compact and "column_bindings: {design:" in compact
