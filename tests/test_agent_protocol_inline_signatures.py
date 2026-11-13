"""The complete operation index stays visible; field contracts load on demand."""
from __future__ import annotations

import copy
import hashlib
import re

from workbench.agent.protocol import CHAIN_AGENT_PROTOCOL, MAIN_AGENT_PROTOCOL, step_vocabulary_lines
from workbench.agent.workflow_contracts import workflow_step_vocabulary

STEP_LINE = re.compile(r"^  - ([a-z_]+(?:\.[a-z_0-9]+)+) -> ")


def _lines():
    return {match.group(1): line for line in step_vocabulary_lines().split("\n") if (match := STEP_LINE.match(line))}


def _index_required(text):
    prefix = "  - Index shorthand only: steps without a Required suffix require these field names: "
    default_line = next(line for line in text.splitlines() if line.startswith(prefix))
    default_fields = default_line[len(prefix):].split(".", 1)[0]
    result = {}
    for line in text.splitlines():
        if match := STEP_LINE.match(line):
            fields = line.rsplit(" Required: ", 1)[1].removesuffix(".") if " Required: " in line else default_fields
            result[match.group(1)] = [] if fields == "none" else fields.split(", ")
    return result


def test_every_step_is_still_listed_by_name():
    assert set(_lines()) == set(workflow_step_vocabulary()["step_operations"])


def test_every_index_entry_uses_the_authoritative_summary_and_required_names():
    lines = _lines()
    vocabulary = workflow_step_vocabulary()["step_operations"]
    assert _index_required(step_vocabulary_lines()) == {
        operation_id: spec["required"] for operation_id, spec in vocabulary.items()}
    for operation_id, spec in vocabulary.items():
        summary = lines[operation_id].split(" -> ", 1)[1].rsplit(" Required: ", 1)[0]
        assert summary == spec["summary"]
    assert sum(" Required: " in line for line in lines.values()) == 30
    assert " Fields: " not in step_vocabulary_lines()
    assert not any(re.match(r"^      [\w.]+: \{", line) for line in step_vocabulary_lines().splitlines())


def test_index_shorthand_is_not_a_parameter_default_or_a_complete_contract():
    text = step_vocabulary_lines()
    assert "This is not a tool parameter default" in text
    assert "does not replace the complete contract lookup" in text
    assert len(text.encode()) < 25_000


def test_index_required_shorthand_follows_changed_declarations_and_empty_exceptions(monkeypatch):
    from workbench.agent import workflow_contracts

    vocabulary = copy.deepcopy(workflow_step_vocabulary())
    entries = vocabulary["step_operations"]
    common = [entry for entry in entries.values() if entry["required"] == ["input_mode", "column_bindings", "options"]]
    for entry in common:
        entry["required"] = ["future_required_field"]
    common[0]["required"] = []
    monkeypatch.setattr(workflow_contracts, "workflow_step_vocabulary", lambda: vocabulary)

    assert _index_required(step_vocabulary_lines()) == {
        operation_id: entry["required"] for operation_id, entry in entries.items()}


def test_the_agent_is_told_how_to_write_a_step_without_a_signature():
    text = step_vocabulary_lines()
    assert "Required lists field names, not their complete contract" in text
    assert "inspect_operation_contract(step_operation_ids=[...])" in text
    assert "missing contracts in one call" in text


def test_the_vocabulary_stays_within_its_size():
    assert len(step_vocabulary_lines().encode()) < 34_000


def test_lazy_contract_discovery_keeps_all_other_policy_text_byte_identical():
    # Frozen 0c513596 policy text, excluding only the two contract-discovery lines.
    lines = [line for line in CHAIN_AGENT_PROTOCOL.splitlines() if line != "{step_vocabulary}"
             and not line.startswith("- Compose that workflow yourself")
             and not line.startswith("- For operation.multi_step,")]
    assert hashlib.sha256("\n".join(lines).encode()).hexdigest() == "7874c577457c04bf328f107454c8953c1fb0340340bd829f80a55f6ad7199be5"
    assert hashlib.sha256(MAIN_AGENT_PROTOCOL.encode()).hexdigest() == "2e6395376d3cb22ddf0d6f5fc427d892eaba85eb5dbec482527a54b7d221a667"
    assert "Each step is {step_id, operation_id, spec, depends_on}. Field names are exact and unknown fields are rejected." in CHAIN_AGENT_PROTOCOL


def test_source_capability_list_is_exactly_recoverable_from_the_index_and_exceptions():
    vocabulary = workflow_step_vocabulary()
    text = step_vocabulary_lines()
    prefix = "      Every step in the index may declare a source EXCEPT: "
    line = next(line for line in text.splitlines() if line.startswith(prefix))
    excluded = set(line[len(prefix):].removesuffix(".").split(", "))
    assert set(_lines()) - excluded == set(vocabulary["source"]["declarable_by"])
    assert excluded <= set(_lines())
    assert len(line) < 500  # old positive list repeated 143 step ids, 3,382 characters
