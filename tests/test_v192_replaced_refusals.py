"""A planning call that was refused is not listed as undone once another tool saved that plan."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from workbench.agent.completion import asks_for_saved_plan
from workbench.agent.operation_states import undone_operations

NOTEBOOK = ("plan_analysis", {"ok": False, "error": "NOTEBOOK_NOT_FOUND: no notebook nb_1 in this project."})
SAVED = ("update_plan", {"ok": True, "output": {"saved": True}})
UNSAVED = ("update_plan", {"ok": True, "output": {"saved": False, "error": "Missing steps."}})
READ = ("inspect_data_schema", {"ok": True, "output": {"columns": ["dose"]}})
STEP = ("run_operation", {"ok": False, "error": "REFUSED"})
ASKED = "Save this regression as a plan."


def _listed(request, *receipts):
    entries = [{"role": "user", "content": request}]
    for index, (tool, result) in enumerate(receipts):
        call = {"tool_call_id": f"c{index}", "tool_id": tool, "arguments": {}}
        entries += [{"role": "assistant", "stop_reason": "tool_calls", "command_id": "now", "tool_calls": [call]},
                    {"role": "tool", "name": tool, "tool_call_id": f"c{index}", "content": json.dumps(result)}]
    branch = [SimpleNamespace(entry_type="message", session_id="s", entry_id=str(i), payload=item) for i, item in enumerate(entries)]
    repository = SimpleNamespace(get_branch=lambda session, payload_entry_types=None: branch,
                                 get_entry=lambda ref: branch[int(ref.entry_id)])
    undone = undone_operations(repository, "s", "now", lambda name: name != "inspect_data_schema", asks_for_saved_plan)
    return [(item["tool_id"], item["state"]) for item in undone]


def test_a_plan_saved_by_the_other_tool_replaces_the_refused_call():
    assert _listed(ASKED, NOTEBOOK, READ, SAVED) == []


@pytest.mark.parametrize("request_text,receipts,listed", [
    (ASKED, (NOTEBOOK,), ["plan_analysis", "update_plan"]),
    (ASKED, (NOTEBOOK, READ), ["plan_analysis", "update_plan"]),
    (ASKED, (NOTEBOOK, UNSAVED), ["plan_analysis", "update_plan"]),
    (ASKED, (SAVED, NOTEBOOK), ["plan_analysis"]),
    (ASKED, (STEP, SAVED), ["run_operation"]),
    ("Plan this in my dose Notebook.", (NOTEBOOK, SAVED), ["plan_analysis"]),
    ("在笔记本里做个计划。", (NOTEBOOK, SAVED), ["plan_analysis"]),
])
def test_what_no_later_work_made_good_is_still_listed(request_text, receipts, listed):
    assert [tool for tool, _ in _listed(request_text, *receipts)] == listed
