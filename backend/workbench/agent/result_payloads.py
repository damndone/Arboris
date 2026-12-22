"""The structured results a conversation carries, for answer checks that need more than numbers.

Results reach the model as tool output (JSON), as confirmation outcomes (JSON), or inside an
outcome message after its "Results (...): " line. The Agent's own replies are never evidence.
"""
from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

def payloads(messages: Sequence[Mapping[str, Any]]) -> Iterator[Any]:
    """Every structured result given to the model, in order."""
    from ..egress import OutcomeText, legacy_fit_section
    from .operation_outcome import OUTCOME_NAME

    for message in messages:
        if message.get("role") not in {"system", "tool"}:
            continue
        content = message.get("content")
        if isinstance(content, (dict, list)):
            yield content
            continue
        if not isinstance(content, str):
            continue
        if message.get("role") == "system" and message.get("name") == OUTCOME_NAME:
            if isinstance(content, OutcomeText):
                if content.status != "completed" or not content.section:
                    continue
                content = content.section.body
            elif section := legacy_fit_section(content):
                content = section.body
        if content.startswith(("{", "[")):
            try:
                yield json.loads(content)
            except (ValueError, RecursionError):
                continue


def numeric_sources(messages):
    """Use publication checks for both live and restored receipts before indexing their numbers."""
    from ..egress import OutcomeText
    from ..services.model_evidence import conflicting_model_sources
    from ..services.operation_presentation import checked_workflow_step, workflow_receipt_owner
    from .operation_outcome import OUTCOME_NAME

    for message in messages:
        content = message.get("content")
        if isinstance(content, OutcomeText) and content.status != "completed":
            continue
        packet = next(payloads((message,)), None)
        workflow = message.get("role") == "system" and message.get("name") == OUTCOME_NAME
        if workflow and packet is None:
            continue
        if isinstance(packet, Mapping) and packet.get("ok", True) is not True:
            continue
        output = packet.get("output", packet) if isinstance(packet, Mapping) else packet
        owner = getattr(content, "record_id", None)
        steps = output if workflow else None
        if isinstance(output, Mapping):
            if (output.get("executed", True) is not True or output.get("status") in (
                    "failed", "blocked", "denied", "cancelled", "unverified", "awaiting_confirmation")
                    or conflicting_model_sources(output)):
                continue
            if workflow or message.get("name") == "run_operation" or "operation_record_id" in output:
                record = workflow_receipt_owner(output)
                if record == "" or owner and record and owner != record:
                    continue
                owner = owner or record
                steps = output.get("results")
                if conflicting_model_sources(output.get("model_estimates"), output.get("model_branches")):
                    continue
        if isinstance(steps, list) and any(
                isinstance(step, Mapping) and checked_workflow_step(step, owner) is not step for step in steps):
            continue
        yield message, packet
