"""A result_ref split into operation_record_id and artifact_id is refused with the one read that opens it.

panel qr55-ask-bcb13c27-20261209: 30 of 43 OPERATION_RESULT_NOT_IN_SCOPE refusals, over 28 tasks, sent the two
halves of a result_ref ("<entry id>.<digest>") to inspect_operation_artifact. The refusal named
inspect_completed_operations, which lists no such record, so the model guessed again.
"""
import json
import uuid

import pytest

from tests.test_agent_operation_artifact_bindings import _completed_branch, _inspect
from workbench.agent.context_tools_support.requests import InspectOperationArtifactRequest
from workbench.agent.context_tools_support.workflow_results import reader_for_requested_id
from workbench.agent.request_details import result_reference
from workbench.agent.tools import ToolVisibleError


def _split(reference):
    entry_id, _, digest = reference.partition(".")
    return entry_id, digest


def _read(record_id, artifact_id):
    return InspectOperationArtifactRequest(
        request_id="read", owner_run_id="run-a", op_node_id="model:ols_1",
        active_head_run_id="run-a", operation_record_id=record_id, artifact_id=artifact_id,
    )


def test_the_refusal_names_the_whole_reference_the_halves_came_from(tmp_path):
    root, _, _ = _completed_branch(tmp_path)
    reference = result_reference(str(root), "chain-session", uuid.uuid4().hex, "inspect_data_schema", "{}")
    with pytest.raises(ToolVisibleError, match="OPERATION_RESULT_NOT_IN_SCOPE") as error:
        _inspect(root, _read(*_split(reference)))
    assert f"inspect_request_details(references=[{json.dumps(reference)}])" in str(error.value)
    assert "inspect_completed_operations" not in str(error.value)


def test_an_entry_shaped_id_without_a_digest_keeps_the_record_reader():
    """Only both halves together name one reference; half of one could be any other id."""
    hint = reader_for_requested_id(uuid.uuid4().hex, "run-child:artifact")
    assert "inspect_completed_operations" in hint and "inspect_request_details" not in hint


@pytest.mark.parametrize("requested,reader", [
    ("oprec_" + "a" * 24, "inspect_completed_operations"),
    ("20261209_062116_315737_7953abda", "read_reports"),
    ("stage:cleaned", "inspect_result_summary"),
    ("A" * 32, "inspect_completed_operations"),
])
def test_other_id_shapes_keep_their_reader(requested, reader):
    hint = reader_for_requested_id(requested, "f" * 64)
    assert reader in hint and "inspect_request_details" not in hint


def test_a_real_record_is_still_read(tmp_path):
    root, record, artifact_id = _completed_branch(tmp_path)
    assert _inspect(root, _read(record.record_id, f"run-child:{artifact_id}"))
