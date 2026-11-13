"""Only regularly used steps carry their field signature in every request.

2026-11-13: the step vocabulary was 68 KB of each request, and 94 of its 136 signatures belonged to
steps written fewer than three times in 843 recorded tasks. Those steps stay listed by name and
summary with "Required:", the form free-text steps already use, and the Agent reads their contract
in one call before writing them.
"""
from __future__ import annotations

import re

from workbench.agent.protocol import INLINE_SIGNATURE_STEP_IDS, REFERENCE_STEP_IDS, step_vocabulary_lines
from workbench.agent.workflow_contracts import workflow_step_vocabulary

STEP_LINE = re.compile(r"^  - ([a-z_]+(?:\.[a-z_0-9]+)+) -> ")


def _lines():
    return {match.group(1): line for line in step_vocabulary_lines().split("\n") if (match := STEP_LINE.match(line))}


def test_every_step_is_still_listed_by_name():
    assert set(_lines()) == set(workflow_step_vocabulary()["step_operations"])


def test_inline_ids_are_registered_steps_and_show_their_fields():
    lines = _lines()
    assert INLINE_SIGNATURE_STEP_IDS <= set(lines)
    assert all(" Fields: " in lines[step] for step in INLINE_SIGNATURE_STEP_IDS)


def test_other_steps_name_their_required_fields_and_no_signature():
    lines = _lines()
    others = set(lines) - INLINE_SIGNATURE_STEP_IDS
    assert others and all(" Required: " in lines[step] and " Fields: " not in lines[step] for step in others)
    assert set(REFERENCE_STEP_IDS) <= others  # their full specification rides below instead


def test_the_agent_is_told_how_to_write_a_step_without_a_signature():
    text = step_vocabulary_lines()
    assert "A step shown with Required but absent from the Step reference: read its contract first" in text
    assert "inspect_operation_contract(step_operation_ids=[...])" in text
    assert "Steps in the Step reference already have their full contract below; do not inspect them again" in text


def test_the_vocabulary_stays_within_its_size():
    assert len(step_vocabulary_lines()) < 56_000  # was 67,880 with every signature inline


def test_source_capability_list_is_exactly_recoverable_from_the_index_and_exceptions():
    vocabulary = workflow_step_vocabulary()
    text = step_vocabulary_lines()
    prefix = "      Every step in the index may declare a source EXCEPT: "
    line = next(line for line in text.splitlines() if line.startswith(prefix))
    excluded = set(line[len(prefix):].removesuffix(".").split(", "))
    assert set(_lines()) - excluded == set(vocabulary["source"]["declarable_by"])
    assert excluded <= set(_lines())
    assert len(line) < 500  # old positive list repeated 143 step ids, 3,382 characters
