"""Replaying a recorded round maps the identifiers the new run mints to the recorded ones."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agent_eval.recorder import _MintedIdMap  # noqa: E402

OLD_RUN, NEW_RUN = "20261103_091447_706280_8ed5b0f2", "20261103_121458_523867_77dec55a"
OLD_RECORD, NEW_RECORD = "oprec_" + "a" * 24, "oprec_" + "b" * 24


def _request(*contents):
    return {"messages": [{"role": "tool", "content": content} for content in contents]}


def _confirmed(call, proposal, run, record, *, status="completed", revision=1):
    pin = {"proposal_id": proposal, "fingerprint": "f" * 64, "revision": 1}

    def state(**data):
        return {"role": "system", "name": "workbench", "content": json.dumps({**pin, **data})}

    return [
        {"role": "assistant", "tool_calls": [{"id": call, "function": {"name": "run_operation"}}]},
        {"role": "tool", "tool_call_id": call, "content": "{}"},
        state(record_type="revision"), {"role": "assistant", "content": "Pending"},
        state(record_type="confirmation", revision=revision),
        {"role": "system", "name": "workbench_operation_result", "content":
            f"The person confirmed proposal {proposal} (op), and the Workbench executed it: status {status}. "
            f"{run} {record}"},
    ]


def test_shifted_results_match_the_confirmed_call_without_borrowing_another_record():
    old = {"messages": _confirmed("fit", "before", OLD_RUN, OLD_RECORD)}
    new = _confirmed("fit", "after", NEW_RUN, NEW_RECORD)
    ids = _MintedIdMap()
    ids.learn(old, {"messages": [{"role": "assistant", "content": "Earlier stop"}, *new]})
    assert ids.old_to_new == {OLD_RUN: NEW_RUN, OLD_RECORD: NEW_RECORD}, "Match by confirmed call after history changes"
    for wrong in (new + new, [*new, new[-1]], _confirmed("other", "after", NEW_RUN, NEW_RECORD),
                  _confirmed("fit", "after", NEW_RUN, NEW_RECORD, status="failed"),
                  _confirmed("fit", "after", NEW_RUN, NEW_RECORD, revision=2),
                  [{"role": "assistant", "tool_calls": [{"id": "fit"}]}, *new[1:]],
                  [*new[:-1], dict(new[-1], role="user")]):
        ids = _MintedIdMap()
        ids.learn(old, {"messages": wrong})
        assert not ids.old_to_new, "Do not infer output identity from position or an ambiguous confirmation"


def test_identifiers_are_paired_by_kind_and_order_and_rewritten_in_the_recorded_reply():
    ids = _MintedIdMap()
    ids.learn(_request(f"head {OLD_RUN}", f"record {OLD_RECORD} of {OLD_RUN}"),
              _request(f"head {NEW_RUN}", f"record {NEW_RECORD} of {NEW_RUN}"))
    reply = f'{{"active_head_run_id": "{OLD_RUN}", "operation_record_id": "{OLD_RECORD}"}}'
    assert ids.rewrite(reply) == f'{{"active_head_run_id": "{NEW_RUN}", "operation_record_id": "{NEW_RECORD}"}}'


def test_a_kind_whose_counts_differ_in_a_message_is_not_paired_there_but_other_kinds_are():
    ids = _MintedIdMap()
    ids.learn(_request(f"{OLD_RUN} {OLD_RECORD} and {'oprec_' + 'c' * 24}"),
              _request(f"{NEW_RUN} {NEW_RECORD}"))
    assert ids.old_to_new == {OLD_RUN: NEW_RUN}


def test_ids_of_different_prefixes_are_never_paired_when_a_receipt_reorders_them():
    """2213d3ea replay: a receipt moved the record id after the artifacts, and the k-th artifact id was paired
    with a record id, so the recorded reply read a record id as an artifact."""
    old_artifact, new_artifact = "statistical_exploration_" + "1" * 24, "statistical_exploration_" + "2" * 24
    ids = _MintedIdMap()
    ids.learn(_request(f"read_with {OLD_RECORD}; artifact {old_artifact}"),
              _request(f"artifact {new_artifact}; record {NEW_RECORD}"))
    assert ids.rewrite(f"{old_artifact} {OLD_RECORD}") == f"{new_artifact} {NEW_RECORD}"


def test_ids_already_paired_are_set_aside_before_counting():
    """A receipt that no longer repeats the head run still pairs the branch run it lists (qrdata 312 replay)."""
    old_branch, new_branch = "20261103_091500_000001_aaaaaaaa", "20261103_121500_000002_bbbbbbbb"
    ids = _MintedIdMap()
    ids.learn(_request(f"head {OLD_RUN}"), _request(f"head {NEW_RUN}"))
    ids.learn(_request(f"read_with {OLD_RUN}; branch {old_branch}"), _request(f"branch {new_branch}"))
    assert ids.rewrite(old_branch) == new_branch


def test_workflow_artifacts_require_same_operation_and_step_even_if_reordered():
    old = "workflow_capability_example_" + "1" * 16 + "_"
    new = "workflow_capability_example_" + "2" * 16 + "_"
    a, b = "a" * 24, "b" * 24
    ids = _MintedIdMap()
    ids.learn(_request(f"{old}{a} {old}{b}"), _request(f"{new}{b} {new}{a}"))
    assert ids.rewrite(f"{old}{a} {old}{b}") == f"{new}{a} {new}{b}"
    ids = _MintedIdMap()
    ids.learn(_request(old + a, old + b), _request(new + b, new.replace("example", "other") + b))
    assert not ids.old_to_new


def test_ambiguous_or_user_supplied_workflow_ids_stay_unmapped():
    def artifact(workflow):
        return "workflow_p7_example_" + workflow * 16 + "_" + "e" * 24

    ids = _MintedIdMap()
    ids.learn(_request(f"{artifact('1')} {artifact('2')}"), _request(f"{artifact('3')} {artifact('4')}"))
    ids.learn({"messages": [{"role": "user", "content": artifact("1")}]},
              {"messages": [{"role": "user", "content": artifact("3")}]})
    assert ids.rewrite(artifact("1")) == artifact("1")


def test_shifted_receipts_bind_only_one_workflow_and_matching_producers():
    def artifact(workflow):
        return "workflow_capability_example_" + workflow * 16 + "_" + "a" * 24

    def receipt(workflow, name="workbench_operation_result"):
        return {"role": "system", "name": name, "content": artifact(workflow)}

    context = {"role": "system", "name": "workbench_context", "content": artifact("f")}
    recorded = {"messages": [receipt("1"), receipt("1")]}
    ids = _MintedIdMap()
    ids.learn(recorded, {"messages": [context, receipt("2")]})
    assert ids.rewrite(artifact("1")) == artifact("2")
    for candidates in ([receipt("2"), receipt("3")], [receipt("2", "workbench")],
                       [receipt("2", "workbench_context")], [{"role": "assistant", "content": artifact("2")}]):
        ids = _MintedIdMap()
        ids.learn(recorded, {"messages": candidates})
        assert ids.rewrite(artifact("1")) == artifact("1")


def test_an_answered_result_shortened_differently_does_not_shift_the_pairing():
    def artifact(workflow, step="a"):
        return "workflow_capability_example_" + workflow * 16 + "_" + step * 24

    def answered(*ids):
        return json.dumps({"result_ref": "r", "detail": "inspect_request_details(references=[result_ref])",
                           "output": {"workflow_artifacts": list(ids)}}, separators=(",", ":"))

    ids = _MintedIdMap()
    ids.learn(_request(artifact("1")), _request(artifact("2")))
    ids.learn(_request(answered(), artifact("3", "b")),
              _request(answered(artifact("2"), NEW_RECORD), artifact("4", "b")))
    assert ids.rewrite(artifact("3", "b")) == artifact("4", "b")
    assert ids.rewrite(artifact("1")) == artifact("2")
    ids = _MintedIdMap()
    ids.learn(_request(answered(artifact("1"))), _request(answered(artifact("2"))))
    assert not ids.old_to_new, "A shortened result is never the first place an id is paired"
