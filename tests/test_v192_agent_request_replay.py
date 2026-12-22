"""V1 provider journals bind A16 request options while replaying historical defaults."""
import asyncio
from dataclasses import asdict, replace
import hashlib
import json

import pytest

from tests.test_agent_model_replay import _collect, _payloads, _record, _request
from workbench.agent.model import ModelStreamEvent
from workbench.agent.model_replay import ReplayAdapter, ReplayMismatch


def write_historical_tape(root, request):
    fields = {key: getattr(request, key) for key in ("messages", "tools", "response_schema", "model_config")}
    payloads = [
        {"kind": "header", "schema": "workbench.model-replay", "version": 1},
        {"kind": "request", "turn": 0, "request_id": request.request_id, "request": fields},
        {"kind": "event", "turn": 0, "event": asdict(ModelStreamEvent.done(request.request_id))},
        {"kind": "end", "turn": 0, "complete": True, "termination": "done", "exception": None},
    ]
    previous = None
    with (root / "provider.jsonl").open("x") as file:
        for index, payload in enumerate(payloads):
            body = {"index": index, "previous_sha256": previous, "payload": payload}
            previous = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                                separators=(",", ":")).encode()).hexdigest()
            file.write(json.dumps({**body, "sha256": previous}) + "\n")


def test_historical_request_without_projection_options_matches_only_defaults(tmp_path):
    request = _request()
    write_historical_tape(tmp_path, request)
    replay = ReplayAdapter(root=tmp_path, name="provider.jsonl")
    for changed in (replace(request, full_workflow_protocol=True),
                    replace(request, expanded_tool_schemas=frozenset({"inspect_schema"}))):
        with pytest.raises(ReplayMismatch):
            asyncio.run(_collect(replay, changed))
        assert replay.remaining == 1
    assert asyncio.run(_collect(replay, request)) == [ModelStreamEvent.done(request.request_id)]


def test_new_tapes_bind_sorted_schema_names_and_workflow_protocol(tmp_path):
    schemas = frozenset({"run_operation", "inspect_schema"})
    request = replace(_request(), expanded_tool_schemas=schemas, full_workflow_protocol=True)
    _, _, events = _record(tmp_path, request)
    stored = _payloads(tmp_path)[1]["request"]
    assert stored["expanded_tool_schemas"] == sorted(schemas)
    assert stored["full_workflow_protocol"] is True
    replay = ReplayAdapter(root=tmp_path, name="provider.jsonl")
    for changed in (replace(request, full_workflow_protocol=False),
                    replace(request, expanded_tool_schemas=frozenset({"inspect_schema"}))):
        with pytest.raises(ReplayMismatch):
            asyncio.run(_collect(replay, changed))
        assert replay.remaining == 1
    assert asyncio.run(_collect(replay, request)) == events


def test_tape_binds_reference_kind_and_value_without_changing_the_live_request(tmp_path):
    from workbench.agent.request_details import LocalOperationReference, ResultReference
    from workbench.egress import REQUEST_RESULT_REF

    ref = ResultReference("entry.digest")
    message = {"role": "tool", "content": "result", REQUEST_RESULT_REF: ref}
    request = replace(_request(), messages=[message])
    _, _, events = _record(tmp_path, request)
    assert message[REQUEST_RESULT_REF] is ref
    replay = ReplayAdapter(root=tmp_path, name="provider.jsonl")
    for other in (ResultReference("another.digest"), LocalOperationReference(ref)):
        with pytest.raises(ReplayMismatch):
            asyncio.run(_collect(replay, replace(request, messages=[{**message, REQUEST_RESULT_REF: other}])))
        assert replay.remaining == 1
    assert asyncio.run(_collect(replay, request)) == events
