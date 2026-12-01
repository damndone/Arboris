from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from workbench.agent.proposals import ProposalAdmissionConflict, ProposalInvocation, ProposalStore


def request():
    return dict(session_id="s", chain_id="c", operation_id="operation.multi_step",
                target={"run_id": "r", "node_ref": "cleaned"},
                preconditions={"active_head_run_id": "r", "source_artifact_fingerprint": "source"},
                changes={"steps": [{"step_id": "fit", "operation_id": "model.genesis",
                                    "spec": {"model_family": "ols", "covariance": "robust", "predictors": ["x"]}}]},
                expected_effect=["fit"], evidence_refs=[], risks=[])


def test_distinct_invocations_share_a_fit_across_commands_and_process_local_stores(tmp_path):
    def submit(index):
        return ProposalStore(tmp_path).create_prepared(invocation=ProposalInvocation(str(index), 1, str(index)),
                                                      command_id=str(index), fit_scope="same policy", **request())
    with ThreadPoolExecutor(4) as workers:
        proposals = list(workers.map(submit, range(4)))
    assert len({p.proposal_id for p in proposals}) == 1
    store = ProposalStore(tmp_path)
    first = proposals[0]
    assert store.create(**request(), command_id="queued", fit_scope="same policy") == first
    reworded = {**request(), "expected_effect": ["estimate the same association"]}
    variant = store.create_prepared(**reworded, invocation=ProposalInvocation("reword", 1, "x"), fit_scope="same policy")
    assert variant == first
    assert store.create_prepared(**reworded, invocation=ProposalInvocation("reword", 1, "x"), fit_scope="same policy") == first
    assert all(submit(i) == first for i in range(4))
    assert len(list(store.proposals_dir.glob("*.jsonl"))) == 1
    assert len(list((store.proposals_dir / "prepared").glob("*.jsonl"))) == 5
    for changes in ({"session_id": "other"}, {"chain_id": "other"}, {"target": {"run_id": "other"}},
                    {"preconditions": {"source_artifact_fingerprint": "new"}}, {"fit_scope": "changed rules"}, {"risks": ["new warning"]}):
        assert store.create(**{**request(), "fit_scope": "same policy", **changes}) != first
    for spec in ({"model_family": "iv_2sls"}, {"covariance": "unadjusted"}, {"predictors": ["z"]}):
        changed = request()
        changed["changes"]["steps"][0]["spec"].update(spec)
        assert store.create(**changed, fit_scope="same policy") != first
    compound = request()
    compound["changes"]["steps"].append({"operation_id": "report.compose"})
    assert store.create(**compound) != store.create(**compound)
    store.decline(first.proposal_id, actor_type="user")
    assert store.create(**request(), fit_scope="same policy") != first


def test_unindexed_legacy_prepared_invocation_recovers_only_its_original_request(tmp_path):
    store = ProposalStore(tmp_path)
    invocation = ProposalInvocation("legacy", 1, "call")
    args = {**request(), "proposal_id": "proposal_old", "command_id": "old"}
    old = store.create_prepared(**args, invocation=invocation)
    assert store.create_prepared(**args, invocation=invocation, fit_scope="current") == old
    changed = deepcopy(args)
    changed["changes"]["steps"][0]["spec"]["covariance"] = "unadjusted"
    with pytest.raises(ProposalAdmissionConflict):
        store.create_prepared(**changed, invocation=invocation, fit_scope="current")


def test_recover_interrupted_preparation_after_another_invocation_commits_the_fit(tmp_path, monkeypatch):
    from workbench.agent import proposals
    store = ProposalStore(tmp_path)
    real_append = proposals.append_jsonl_atomic
    def stop_after_prepared(path, row):
        if path.parent == store.proposals_dir:
            raise RuntimeError("interrupted")
        real_append(path, row)
    first = dict(invocation=ProposalInvocation("first", 1, "first"), command_id="original", **request())
    with monkeypatch.context() as patch:
        patch.setattr(proposals, "append_jsonl_atomic", stop_after_prepared)
        with pytest.raises(RuntimeError, match="interrupted"):
            store.create_prepared(**first)
    other = store.create_prepared(invocation=ProposalInvocation("second", 1, "second"), command_id="queued",
                                  **{**request(), "expected_effect": ["same fit"]})
    assert store.create_prepared(**first) == other
    assert len(list(store.proposals_dir.glob("*.jsonl"))) == 1
