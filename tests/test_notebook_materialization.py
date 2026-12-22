"""Append-only evidence, recommendation, and materialization state."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.operation_request_fixtures import write_fixture, node_target, node_conditions
from workbench.agent.notebook import NotebookService, OptionDraft, TypedProposal
from workbench.agent.context_compiler import (
    freshness_dependency_fingerprint,
    generation_context_hash,
)
from workbench.agent.notebook.errors import (
    NotebookOptionError,
    OptionMaterializationFailed,
    OptionLifecycleTransitionInvalid,
    OptionValidationFailed,
)
from workbench.agent.notebook.materialization import NotebookOptionMaterializer
from workbench.agent.notebook.store import StoredRevision
from workbench.contracts.agent.notebook_option import (
    EvidenceRef,
    ExpectedArtifact,
    NotebookOptionRevision,
    OptionMaterialization,
    RecommendationDecision,
)
from workbench.lineage.upload_store import store_upload_bytes
from workbench.lineage.node_write_validation import (
    NodeWriteOperationRequestV1,
    compute_context_fingerprint,
)
from workbench.graph_model import Graph, Node, NodeKind, Stage
from workbench.graph_store import GraphStore
from workbench.lineage.run_family import bind_run_to_family
from workbench.model_options import bind_new_model_options

from tests.test_notebook_support import make_profile_pack, make_dataset_projection
from tests.test_notebook_support import make_project, make_run, model_rerun_proposal


_CONTRACT_FIXTURES = Path(__file__).parent / "fixtures" / "contracts" / "v181"


def _required(artifact_id, artifact_type):
    return ExpectedArtifact(artifact_id=artifact_id, artifact_type=artifact_type, required=True, count=1)


def _profile(upload_sha):
    return EvidenceRef(evidence_id="evidence:profile", result_hash="sha256:profile-result",
                       source_refs=(f"dataset_profile:{upload_sha}",))


def _preconditions(context, owner):
    return {"context_version": "notebook-planning-context/v1", "context_fingerprint": context.context_id,
            "owner_resolution": owner}


def _materialize(service, notebook, revision):
    return service.materialize_option(notebook.notebook_id, revision.option_id,
                                      context=service.compile_context(notebook.notebook_id))


def _recommend(context, recommendation_id, batch_id, evidence_hash, option_id, evidence_id):
    return RecommendationDecision(
        recommendation_decision_id=recommendation_id,
        batch_id=batch_id,
        generation_context_hash=generation_context_hash(context),
        freshness_dependency_fingerprint=freshness_dependency_fingerprint(context),
        evidence_pack_hashes=(evidence_hash,),
        comparison_protocol_refs=(),
        candidate_option_ids=(option_id,),
        outcome="recommended",
        recommended_option_id=option_id,
        reason_refs=(evidence_id,),
    )


def _contract_fixture(name: str) -> dict[str, object]:
    return json.loads((_CONTRACT_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _decision() -> RecommendationDecision:
    return RecommendationDecision.from_dict(_contract_fixture("recommendation_decision_v1"))


def _materialization(name: str) -> OptionMaterialization:
    return OptionMaterialization.from_dict(_contract_fixture(name))


def _legacy_option(service: NotebookService, notebook_id: str):
    return service.propose_batch(
        notebook_id,
        context=service.compile_context(notebook_id),
        drafts=[
            OptionDraft(
                rank=1,
                rationale="legacy option",
                proposal=TypedProposal.from_dict(model_rerun_proposal("proposal_legacy")),
                expected_artifacts=(
                    _required("ts.parameters", "time_series_json"),
                ),
                option_id="opt_legacy",
            )
        ],
    )[0]


def _option(service: NotebookService, notebook_id: str, *, option_id: str):
    return service.propose_batch(
        notebook_id,
        context=service.compile_context(notebook_id),
        drafts=[
            OptionDraft(
                rank=1,
                rationale="option for materialization state",
                proposal=TypedProposal.from_dict(model_rerun_proposal("proposal_001")),
                expected_artifacts=(
                    _required("ts.parameters", "time_series_json"),
                ),
                option_id=option_id,
            )
        ],
    )[0]


def _v11_option(
    service: NotebookService,
    notebook_id: str,
    *,
    option_id: str,
    lifecycle_status: str = "selected",
    proposal: TypedProposal | None = None,
) -> NotebookOptionRevision:
    """Persist one genuine v1.1 option packet for materialization-boundary tests."""

    notebook = service.get_notebook(notebook_id)
    context = service.compile_context(notebook_id)
    proposal = proposal or TypedProposal.from_dict(model_rerun_proposal(f"proposal_{option_id}"))
    payload = _contract_fixture("notebook_option_revision_v11")
    payload.update(
        {
            "option_id": option_id,
            "option_revision": 1,
            "notebook_id": notebook_id,
            "run_family_id": notebook.run_family_id,
            "generation_context_id": context.context_id,
            "generation_context_hash": generation_context_hash(context),
            "freshness_dependency_fingerprint": freshness_dependency_fingerprint(context),
            "typed_proposal_id": proposal.proposal_id,
            "typed_proposal_revision": proposal.proposal_revision,
            "lifecycle_status": lifecycle_status,
            "batch_id": f"batch_{option_id}",
            "supersedes_option_revision": None,
        }
    )
    revision = NotebookOptionRevision.from_dict(payload)
    service.store.append_option_record(
        notebook_id,
        option_id,
        {
            "record_type": "option",
            "option_id": option_id,
            "notebook_id": notebook_id,
            "batch_id": revision.batch_id,
            "rank": revision.rank,
            "created_at": revision.created_at,
        },
    )
    service._append_revision(
        notebook_id,
        StoredRevision(
            revision=revision,
            proposal=proposal,
            canonical_proposal_hash=proposal.canonical_hash(),
        ),
        context=None,
    )
    service._append_lifecycle(
        notebook_id,
        option_id,
        from_status=None,
        to_status=lifecycle_status,
        revision=revision.option_revision,
        actor="test",
        reason="v11_fixture",
    )
    return revision


def _bound_materialization(
    service: NotebookService,
    notebook_id: str,
    revision: NotebookOptionRevision,
    *,
    materialization_id: str,
    name: str = "option_materialization_genesis_v1",
) -> OptionMaterialization:
    notebook = service.get_notebook(notebook_id)
    return replace(
        _materialization(name),
        materialization_id=materialization_id,
        option_id=revision.option_id,
        option_revision=revision.option_revision,
        proposal_id=revision.typed_proposal_id,
        proposal_revision=revision.typed_proposal_revision,
        freshness_dependency_fingerprint=revision.freshness_dependency_fingerprint,
        generation_context_id=revision.generation_context_id,
        run_family_id=notebook.run_family_id,
    )


def _new_notebook(tmp_path, title):
    service = NotebookService(make_project(tmp_path))
    return service, service.create_notebook(title=title, created_by="ui")


def test_evidence_pack_is_append_only_idempotent_and_rejects_raw_paths(tmp_path: Path) -> None:
    service, notebook = _new_notebook(tmp_path, "State")
    store = service.store
    evidence = {
        "evidence_pack_hash": "sha256:evidence",
        "source_refs": ["dataset:upload"],
        "records": [{"inspection_id": "profile.v1", "result_hash": "sha256:result"}],
    }

    assert callable(getattr(store, "append_evidence_pack", None))
    store.append_evidence_pack(notebook.notebook_id, evidence)
    store.append_evidence_pack(notebook.notebook_id, dict(evidence))

    assert store.read_evidence_pack(notebook.notebook_id, "sha256:evidence") == evidence
    with pytest.raises(ValueError, match="conflicting"):
        store.append_evidence_pack(
            notebook.notebook_id, {**evidence, "records": [{"inspection_id": "changed"}]}
        )
    with pytest.raises(ValueError, match="raw path"):
        store.append_evidence_pack(
            notebook.notebook_id,
            {"evidence_pack_hash": "sha256:raw-path", "raw_path": "/tmp/evidence.json"},
        )
    with pytest.raises(ValueError, match="raw bytes"):
        store.append_evidence_pack(
            notebook.notebook_id,
            {"evidence_pack_hash": "sha256:raw-bytes", "payload": b"not-json"},
        )


def test_decision_is_append_only_idempotent_and_rejects_conflicts(tmp_path: Path) -> None:
    service, notebook = _new_notebook(tmp_path, "Decision")
    decision = _decision()

    assert callable(getattr(service.store, "append_decision", None))
    service.store.append_decision(notebook.notebook_id, decision)
    service.store.append_decision(notebook.notebook_id, decision)

    assert service.store.read_decision(notebook.notebook_id, decision.batch_id) == decision
    with pytest.raises(ValueError, match="conflicting"):
        service.store.append_decision(
            notebook.notebook_id, replace(decision, reason_refs=("reason:changed",))
        )


def test_repeating_identical_v11_batch_is_idempotent(tmp_path: Path) -> None:
    """A remount/retry must not write the same option revision twice."""

    service, notebook = _new_notebook(tmp_path, "Retry")
    context = service.compile_context(notebook.notebook_id)
    option_id = "opt_retry"
    decision = RecommendationDecision(
        recommendation_decision_id="rec_retry",
        batch_id="batch_retry",
        generation_context_hash=generation_context_hash(context),
        freshness_dependency_fingerprint=freshness_dependency_fingerprint(context),
        evidence_pack_hashes=(),
        comparison_protocol_refs=(),
        candidate_option_ids=(option_id,),
        outcome="recommended",
        recommended_option_id=option_id,
        reason_refs=(),
    )
    draft = OptionDraft(
        rank=1,
        rationale="verified retry option",
        proposal=TypedProposal.from_dict(model_rerun_proposal("proposal_retry")),
        expected_artifacts=(
            _required("ts.parameters", "time_series_json"),
        ),
        option_id=option_id,
        recommendation_decision_id=decision.recommendation_decision_id,
        recommendation_status=decision.outcome,
    )

    first = service.propose_batch(
        notebook.notebook_id,
        context=context,
        drafts=[draft],
        recommendation_decision=decision,
    )
    second = service.propose_batch(
        notebook.notebook_id,
        context=context,
        drafts=[draft],
        recommendation_decision=decision,
    )

    assert second == first
    assert service.store.read_option(notebook.notebook_id, option_id).revisions == (
        first[0],
    )


def test_selected_v11_materialization_records_cover_genesis_and_rerun_child_identities(
    tmp_path: Path,
) -> None:
    service, notebook = _new_notebook(tmp_path, "Materialization")
    genesis_option = _v11_option(
        service, notebook.notebook_id, option_id="opt_genesis"
    )
    rerun_option = _v11_option(
        service, notebook.notebook_id, option_id="opt_rerun"
    )
    genesis = _bound_materialization(
        service,
        notebook.notebook_id,
        genesis_option,
        materialization_id="materialization_genesis",
    )
    rerun_child = _bound_materialization(
        service,
        notebook.notebook_id,
        rerun_option,
        materialization_id="materialization_rerun_child",
        name="option_materialization_v1",
    )

    assert callable(getattr(service.store, "append_materialization", None))
    for record in (genesis, rerun_child):
        service.store.append_materialization(notebook.notebook_id, record)
        service.store.append_materialization(notebook.notebook_id, record)

    assert service.store.read_materialization(
        notebook.notebook_id, genesis_option.option_id, genesis_option.option_revision
    ) == genesis
    assert service.store.read_materialization(
        notebook.notebook_id, rerun_option.option_id, rerun_option.option_revision
    ) == rerun_child
    with pytest.raises(ValueError, match="conflicting"):
        service.store.append_materialization(
            notebook.notebook_id,
            replace(genesis, draft_id="draft_002", draft_hash="sha256:draft-2"),
        )


def test_read_rejects_malformed_or_conflicting_persisted_state(tmp_path: Path) -> None:
    service, notebook = _new_notebook(tmp_path, "Malformed")
    project = service.project_root
    decision = _decision()
    service.store.append_decision(notebook.notebook_id, decision)
    notebook_log = project / "notebooks" / notebook.notebook_id / "notebook.jsonl"
    notebook_log.write_text(
        notebook_log.read_text(encoding="utf-8")
        + json.dumps({"record_type": "recommendation_decision", "decision": {"batch_id": "bad"}})
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        service.store.read_decision(notebook.notebook_id, decision.batch_id)


def test_legacy_option_is_rejected_before_any_materialization_record(tmp_path: Path) -> None:
    service, notebook = _new_notebook(tmp_path, "Legacy")
    legacy = _legacy_option(service, notebook.notebook_id)

    assert callable(getattr(service, "assert_materializable", None))
    with pytest.raises(NotebookOptionError) as excinfo:
        service.assert_materializable(notebook.notebook_id, legacy.option_id)

    assert getattr(excinfo.value, "code", None) == "OPTION_LEGACY_UNVERIFIED"
    assert service.store.read_materialization(
        notebook.notebook_id, legacy.option_id, legacy.option_revision
    ) is None


def test_direct_storage_append_rejects_a_legacy_option(tmp_path: Path) -> None:
    service, notebook = _new_notebook(tmp_path, "Legacy")
    legacy = _legacy_option(service, notebook.notebook_id)
    materialization = _bound_materialization(
        service,
        notebook.notebook_id,
        legacy,
        materialization_id="materialization_legacy",
    )

    with pytest.raises(NotebookOptionError) as excinfo:
        service.store.append_materialization(notebook.notebook_id, materialization)

    assert excinfo.value.code == "OPTION_LEGACY_UNVERIFIED"
    assert service.store.read_materialization(
        notebook.notebook_id, legacy.option_id, legacy.option_revision
    ) is None


def test_v11_option_cannot_confirm_without_a_bound_materialization_record(tmp_path: Path) -> None:
    service, notebook = _new_notebook(tmp_path, "Direct confirm")
    revision = _v11_option(service, notebook.notebook_id, option_id="opt_direct")

    with pytest.raises(NotebookOptionError) as excinfo:
        service.confirm(
            notebook.notebook_id,
            revision.option_id,
            option_revision=revision.option_revision,
            proposal_id=revision.typed_proposal_id,
            proposal_revision=revision.typed_proposal_revision,
            context=service.compile_context(notebook.notebook_id),
        )

    assert excinfo.value.code == "OPTION_MATERIALIZATION_REQUIRED"
    view = service.option_view(notebook.notebook_id, revision.option_id)
    assert view.lifecycle_status == "selected"
    assert view.last_execution is None
    assert service.store.read_materialization(
        notebook.notebook_id, revision.option_id, revision.option_revision
    ) is None


def test_server_composed_workflow_can_enter_prepared_state_without_a_fake_draft(
    tmp_path: Path,
) -> None:
    """A multi-branch workflow needs lifecycle evidence, not a fake Draft."""

    service, notebook = _new_notebook(tmp_path, "Composed workflow")
    proposal = TypedProposal(
        proposal_id="proposal_workflow",
        operation_id="operation.multi_step",
        target={"run_id": "source-run", "node_ref": "stage:raw", "artifact_id": "raw.csv"},
        preconditions=node_conditions(
            "notebook-workflow-source/v1", "nbsrc1:test", "source-run", "dataset_projection_source",
        ),
        changes={"steps": []},
    )
    revision = _v11_option(
        service,
        notebook.notebook_id,
        option_id="opt_workflow",
        proposal=proposal,
    )

    service._transition(
        notebook.notebook_id,
        service.option_view(notebook.notebook_id, revision.option_id),
        to_status="materialized",
        actor="system",
        reason="workflow_execution_prepared",
        server_workflow_prepared=True,
    )

    assert service.option_view(notebook.notebook_id, revision.option_id).lifecycle_status == "materialized"
    assert service.store.read_materialization(
        notebook.notebook_id, revision.option_id, revision.option_revision
    ) is None


def test_v11_completion_requires_bound_materialization_record_and_execution_state(
    tmp_path: Path,
) -> None:
    service, notebook = _new_notebook(tmp_path, "Direct completion")
    revision = _v11_option(service, notebook.notebook_id, option_id="opt_complete")

    with pytest.raises(NotebookOptionError) as excinfo:
        service.complete_execution(
            notebook.notebook_id,
            revision.option_id,
            execution_status="failed",
        )

    assert excinfo.value.code == "OPTION_MATERIALIZATION_REQUIRED"
    assert service.option_view(notebook.notebook_id, revision.option_id).lifecycle_status == (
        "selected"
    )


def test_materialized_option_can_reconcile_a_successful_draft_run(
    tmp_path: Path,
) -> None:
    """Graph execution starts after materialization, then commits the same option."""

    service, notebook = _new_notebook(tmp_path, "Draft reconciliation")
    project = service.project_root
    revision = _v11_option(service, notebook.notebook_id, option_id="opt_draft_run")
    materialization = _bound_materialization(
        service,
        notebook.notebook_id,
        revision,
        materialization_id="mat_draft_run",
    )
    service.store.append_materialization(notebook.notebook_id, materialization)
    service._transition(
        notebook.notebook_id,
        service.option_view(notebook.notebook_id, revision.option_id),
        to_status="materialized",
        actor="agent",
        reason="draft_materialized",
    )

    run = make_run(project, "run_draft_reconciled")
    bind_run_to_family(run, run_family_id=notebook.run_family_id, bound_by="test")

    outcome = service.complete_execution(
        notebook.notebook_id,
        revision.option_id,
        execution_status="succeeded",
        run_id="run_draft_reconciled",
        produced_artifacts=[
            {
                "artifact_id": "ets_1",
                "artifact_type": "model_result",
                "count": 1,
                "step": "estimation",
            }
        ],
    )

    assert outcome.lifecycle_status == "executed"
    assert outcome.active_head_advanced is True
    assert service.get_notebook(notebook.notebook_id).active_head_run_id == (
        "run_draft_reconciled"
    )
    assert [entry["to_status"] for entry in service.option_view(
        notebook.notebook_id, revision.option_id
    ).lifecycle_history] == ["selected", "materialized", "executing", "executed"]


def test_legacy_confirmation_remains_legacy_without_a_materialized_lie(
    tmp_path: Path,
) -> None:
    service, notebook = _new_notebook(tmp_path, "Legacy confirm")
    legacy = _legacy_option(service, notebook.notebook_id)

    execution = service.confirm(
        notebook.notebook_id,
        legacy.option_id,
        option_revision=legacy.option_revision,
        proposal_id=legacy.typed_proposal_id,
        proposal_revision=legacy.typed_proposal_revision,
        context=service.compile_context(notebook.notebook_id),
    )

    view = service.option_view(notebook.notebook_id, legacy.option_id)
    assert execution.contract_version == "1.0"
    assert view.lifecycle_status == "executing"
    assert {entry["to_status"] for entry in view.lifecycle_history} == {
        "proposed",
        "selected",
        "executing",
    }
    assert service.store.read_materialization(
        notebook.notebook_id, legacy.option_id, legacy.option_revision
    ) is None


@pytest.mark.parametrize(
    ("label", "change"),
    [
        ("option", lambda record: replace(record, option_id="opt_missing")),
        ("revision", lambda record: replace(record, option_revision=2)),
        ("family", lambda record: replace(record, run_family_id="run-family:other")),
        ("proposal", lambda record: replace(record, proposal_id="proposal_other")),
        ("proposal revision", lambda record: replace(record, proposal_revision=2)),
        (
            "freshness",
            lambda record: replace(record, freshness_dependency_fingerprint="fresh1:other"),
        ),
        ("generation context", lambda record: replace(record, generation_context_id="ctx_other")),
    ],
)
def test_materialization_rejects_mismatched_current_option_pins(
    tmp_path: Path, label: str, change
) -> None:
    service, notebook = _new_notebook(tmp_path, "Pins")
    revision = _v11_option(service, notebook.notebook_id, option_id="opt_pins")
    materialization = _bound_materialization(
        service,
        notebook.notebook_id,
        revision,
        materialization_id=f"materialization_{label.replace(' ', '_')}",
    )

    with pytest.raises((NotebookOptionError, ValueError)):
        service.store.append_materialization(
            notebook.notebook_id, change(materialization)
        )


def test_materialization_rejects_a_v11_option_that_is_not_selected(tmp_path: Path) -> None:
    service, notebook = _new_notebook(tmp_path, "State")
    revision = _v11_option(
        service, notebook.notebook_id, option_id="opt_proposed", lifecycle_status="proposed"
    )
    materialization = _bound_materialization(
        service,
        notebook.notebook_id,
        revision,
        materialization_id="materialization_proposed",
    )

    with pytest.raises(ValueError, match="selected"):
        service.store.append_materialization(notebook.notebook_id, materialization)


def test_materialized_lifecycle_edges_are_allowed_and_terminal_states_refuse_exit(
    tmp_path: Path,
) -> None:
    """Task 2 gates on a bound record only; Task 7 verifies PipelineDraft provenance."""
    service, notebook = _new_notebook(tmp_path, "Lifecycle")
    option = _v11_option(service, notebook.notebook_id, option_id="opt_lifecycle")

    def transition(to_status: str) -> None:
        service._transition(
            notebook.notebook_id,
            service.option_view(notebook.notebook_id, option.option_id),
            to_status=to_status,
            actor="system",
            reason="test",
        )

    with pytest.raises(OptionLifecycleTransitionInvalid):
        transition("executing")
    with pytest.raises(NotebookOptionError) as excinfo:
        transition("materialized")
    assert excinfo.value.code == "OPTION_MATERIALIZATION_REQUIRED"

    service.store.append_materialization(
        notebook.notebook_id,
        _bound_materialization(
            service,
            notebook.notebook_id,
            option,
            materialization_id="materialization_lifecycle",
        ),
    )
    transition("materialized")
    transition("selected")
    transition("materialized")
    transition("executing")
    with pytest.raises(OptionLifecycleTransitionInvalid):
        transition("selected")
    transition("materialized")
    transition("archived")

    with pytest.raises(OptionLifecycleTransitionInvalid):
        transition("selected")


def _select_dataset_option(service, notebook, digest, name, *, option_id, columns, changes, artifact, rationale, claim):
    key = notebook.notebook_id
    service.compile_context(key)
    pack = make_profile_pack(digest, [{"name": column} for column in columns])
    service.store.append_evidence_pack(key, pack)
    context = service.compile_context(key)
    proposal = TypedProposal(
        proposal_id=f"prop_{name}", operation_id="model.genesis", target={"dataset_source_id": digest},
        preconditions=_preconditions(context, "dataset_projection"), changes=changes,
    )
    decision = _recommend(context, f"rec_{name}", f"batch_{name}", "sha256:profile-pack", option_id, "evidence:profile")
    draft = OptionDraft(
        rank=1, rationale=rationale, proposal=proposal, expected_artifacts=(_required(artifact, "model_result"),),
        capability_id=changes["model_params"]["model_type"], option_id=option_id, evidence_refs=(_profile(digest),),
        comparative_claims=(claim,), recommendation_decision_id=decision.recommendation_decision_id,
        recommendation_status=decision.outcome,
    )
    revision, = service.propose_batch(key, context=context, drafts=[draft], recommendation_decision=decision)
    service.record_decision(key, revision.option_id, decision="selected", actor="ui")
    return revision, context


def test_selected_dataset_option_materializes_one_genesis_draft_idempotently(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(
        project,
        b"outcome,predictor\n1,2\n2,3\n",
        filename="data.csv",
    )
    notebook = make_dataset_projection(service, upload_sha, "data.csv")
    revision, _ = _select_dataset_option(
        service, notebook, upload_sha, "genesis", option_id="opt_genesis_real", columns=("outcome", "predictor"),
        changes={"model_params": {"model_type": "ols", "y": "outcome", "x": ["predictor"], "covariance": "robust"}},
        artifact="ols_1", rationale="The verified dataset columns support the selected model path.",
        claim="evidence:profile supports the model path",
    )

    first = _materialize(service, notebook, revision)
    second = _materialize(service, notebook, revision)

    assert first.materialization.materialization_id == second.materialization.materialization_id
    assert first.materialization.draft_execution_mode == "genesis"
    assert first.draft.draft["created_from"]["source_type"] == "genesis"
    assert first.draft.draft["created_from"]["source_input_fingerprint"] == upload_sha
    assert first.draft.draft["notebook_provenance"]["option_id"] == revision.option_id
    assert first.draft.draft["graph"]["nodes"][2]["params"]["model_type"] == "ols"
    assert first.draft.draft["graph"]["nodes"][2]["params"]["covariance"] == "robust"
    assert service.option_view(notebook.notebook_id, revision.option_id).lifecycle_status == "materialized"


def test_dataset_materialization_builds_a_native_iv_draft_from_evidence_backed_columns(
    tmp_path: Path,
) -> None:
    """IV input lists are family fields, not unknown OLS-shaped parameters."""

    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(
        project,
        b"outcome,endogenous,instrument\n1.0,0.2,0.1\n2.0,0.4,0.3\n",
        filename="iv.csv",
    )
    notebook = make_dataset_projection(service, upload_sha, "iv.csv")

    draft = NotebookOptionMaterializer(service)._materialize_dataset(
        notebook,
        {
            "operation_id": "model.genesis",
            "target": {"dataset_source_id": upload_sha},
            "changes": {
                "model_params": {
                    "model_type": "iv_2sls",
                    "y": "outcome",
                    "x": [],
                    "iv_endog": ["endogenous"],
                    "iv_instruments": ["instrument"],
                }
            },
        },
        {"option_id": "opt_iv", "option_revision": "1"},
    )

    model = next(node for node in draft.draft["graph"]["nodes"] if node["node_type"] == "model")
    assert model["params"] == {
        "model_type": "iv_2sls",
        "y": "outcome",
        "x": [],
        "iv_endog": ["endogenous"],
        "iv_instruments": ["instrument"],
        "covariance": "unadjusted",
    }


def test_dataset_materialization_carries_multiple_imputation_as_the_run_request(
    tmp_path: Path,
) -> None:
    """v1.8.10 step 5: planning validated `multiple_imputations`; materialization
    must admit the same field and turn it into the run's imputation request,
    not refuse it as an unknown model parameter (found in browser acceptance)."""

    import json

    from workbench.agent.notebook.materialization import OptionMaterializationFailed

    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(
        project, b"y,x1,x2\n1.0,0.2,\n2.0,,0.3\n3.0,0.5,0.1\n", filename="mi.csv",
    )
    notebook = make_dataset_projection(service, upload_sha, "mi.csv")

    def materialize(model_type: str):
        return NotebookOptionMaterializer(service)._materialize_dataset(
            notebook,
            {
                "operation_id": "model.genesis",
                "target": {"dataset_source_id": upload_sha},
                "changes": {"model_params": {
                    "model_type": model_type, "y": "y", "x": ["x1", "x2"], "multiple_imputations": 5,
                }},
            },
            {"option_id": f"opt_mi_{model_type}", "option_revision": "1"},
        )

    draft = materialize("ols")
    model = next(node for node in draft.draft["graph"]["nodes"] if node["node_type"] == "model")
    assert "multiple_imputations" not in model["params"]
    assert json.loads(model["params"]["imputation"]) == {"method": "mice", "m": 5}
    with pytest.raises(OptionMaterializationFailed, match="not offered for probit"):
        materialize("probit")


def test_dataset_materialization_carries_by_group_as_the_run_request(tmp_path: Path) -> None:
    """v1.8.10 step 7, found in browser acceptance: the Genesis draft schema
    refused the by_group request planning had accepted (NON_EDITABLE_PARAM)."""

    import json

    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(
        project, b"y,x1,region\n1.0,0.2,a\n2.0,0.4,b\n3.0,0.5,a\n", filename="bg.csv",
    )
    notebook = make_dataset_projection(service, upload_sha, "bg.csv")
    draft = NotebookOptionMaterializer(service)._materialize_dataset(
        notebook,
        {"operation_id": "model.genesis", "target": {"dataset_source_id": upload_sha},
         "changes": {"model_params": {"model_type": "ols", "y": "y", "x": ["x1"], "by_group": "region"}}},
        {"option_id": "opt_bg", "option_revision": "1"},
    )
    model = next(node for node in draft.draft["graph"]["nodes"] if node["node_type"] == "model")
    assert json.loads(model["params"]["by_group"]) == {"column": "region"}


def test_dataset_materialization_builds_a_native_did_draft_with_its_treatment_mode(
    tmp_path: Path,
) -> None:
    """DID mode is metadata while timing fields remain evidence-backed columns."""

    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(
        project,
        b"outcome,unit,period,first_treat\n1.0,a,1,0\n2.0,a,2,2\n",
        filename="did.csv",
    )
    notebook = make_dataset_projection(service, upload_sha, "did.csv")

    draft = NotebookOptionMaterializer(service)._materialize_dataset(
        notebook,
        {
            "operation_id": "model.genesis",
            "target": {"dataset_source_id": upload_sha},
            "changes": {
                "model_params": {
                    "model_type": "did",
                    "y": "outcome",
                    "x": [],
                    "entity_col": "unit",
                    "time_col": "period",
                    "did_mode": "cohort",
                    "did_cohort_col": "first_treat",
                }
            },
        },
        {"option_id": "opt_did", "option_revision": "1"},
    )

    model = next(node for node in draft.draft["graph"]["nodes"] if node["node_type"] == "model")
    assert model["params"] == {
        "model_type": "did",
        "y": "outcome",
        "x": [],
        "entity_col": "unit",
        "time_col": "period",
        "did_mode": "cohort",
        # v1.8.11: DID clusters by unit unless another covariance is chosen.
        "covariance": "clustered",
        "model_options": {"covariance": "clustered"},
        "did_cohort_col": "first_treat",
    }


def test_univariate_genesis_option_materializes_without_x_regressors(
    tmp_path: Path,
) -> None:
    """A univariate model (ETS) declares no x regressors and must materialize
    a genesis draft without one; the mandatory-x rule is keyed to the target
    capability, not to a hardcoded model_type. Notebook is model-agnostic."""
    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(
        project,
        b"when,value\n"
        b"2020-01-01,1\n2020-01-02,2\n2020-01-03,3\n2020-01-04,4\n"
        b"2020-01-05,5\n2020-01-06,6\n2020-01-07,7\n2020-01-08,8\n"
        b"2020-01-09,9\n2020-01-10,10\n",
        filename="series.csv",
    )
    notebook = make_dataset_projection(service, upload_sha, "series.csv")
    revision, context = _select_dataset_option(
        service, notebook, upload_sha, "ets_genesis", option_id="opt_ets_genesis", columns=("when", "value"),
        changes={"model_params": {"model_type": "time_series.ets", "model_options": {
            "time_column": "when", "value_column": "value", "error": "add", "trend": None,
            "seasonal": None, "damped_trend": False,
        }}}, artifact="ets_1", rationale="The verified evenly spaced series supports a univariate ETS fit.",
        claim="evidence:profile supports the univariate fit",
    )

    result = service.materialize_option(
        notebook.notebook_id,
        revision.option_id,
        context=context,
    )

    assert result.materialization.draft_execution_mode == "genesis"
    assert result.draft.draft["created_from"]["source_type"] == "genesis"
    model_node = result.draft.draft["graph"]["nodes"][2]
    assert model_node["params"]["model_type"] == "time_series.ets"
    assert model_node["model_family"] == "time_series"
    assert "y" not in model_node["params"]
    assert "x" not in model_node["params"]
    assert (
        service.option_view(notebook.notebook_id, revision.option_id).lifecycle_status
        == "materialized"
    )


def test_dataset_recipe_preflight_blocks_invalid_ets_before_draft_write(
    tmp_path: Path,
) -> None:
    """Schema evidence alone must not allow a known-invalid series to become a Draft."""

    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(
        project,
        b"when,value\n"
        b"2020-01-01,1\n"
        b"2020-01-02,2\n"
        b"2020-01-02,3\n"
        b"2020-01-03,4\n"
        b"2020-01-04,5\n"
        b"2020-01-05,6\n"
        b"2020-01-06,7\n"
        b"2020-01-07,8\n"
        b"2020-01-08,9\n"
        b"2020-01-09,10\n",
        filename="duplicate-series.csv",
    )
    notebook = make_dataset_projection(service, upload_sha, "duplicate-series.csv")
    proposal = {
        "operation_id": "model.genesis",
        "target": {"dataset_source_id": upload_sha},
        "changes": {
            "model_params": {
                "model_type": "time_series.ets",
                "model_options": {
                    "time_column": "when",
                    "value_column": "value",
                    "time_index_semantics": "regular_calendar",
                    "error": "add",
                    "trend": None,
                    "seasonal": None,
                    "damped_trend": False,
                },
            }
        },
    }

    with pytest.raises(
        OptionMaterializationFailed,
        match="RECIPE_INPUT_PREFLIGHT_FAILED.*ETS_DUPLICATE_TIMESTAMP",
    ):
        NotebookOptionMaterializer(service)._materialize_dataset(
            notebook,
            proposal,
            {"option_id": "opt_duplicate_ets", "option_revision": "1"},
        )

    assert not (project / "pipeline_drafts").exists()


def test_dataset_recipe_preflight_rejects_invalid_ets_before_option_revision(
    tmp_path: Path, monkeypatch,
) -> None:
    """Planner admission must use the same owner preflight as materialization."""

    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(
        project,
        b"time,value\n"
        b"2020-01-01,1\n2020-01-02,2\n2020-01-03,3\n"
        b"2020-01-04,4\n2020-01-05,5\n2020-01-06,6\n",
        filename="short-series.csv",
    )
    notebook = make_dataset_projection(service, upload_sha, "short-series.csv")
    context = service.compile_context(notebook.notebook_id)
    proposal = TypedProposal(
        proposal_id="prop_short_ets",
        operation_id="model.genesis",
        target={"dataset_source_id": upload_sha},
        preconditions=_preconditions(context, "dataset_projection"),
        changes={
            "model_params": {
                "model_type": "time_series.ets",
                "model_options": {
                    "time_column": "time",
                    "value_column": "value",
                    "time_index_semantics": "regular_calendar",
                    "error": "add",
                    "trend": None,
                    "seasonal": None,
                    "damped_trend": False,
                },
            }
        },
    )

    from workbench.contracts.workflow.recipes import recipe_contract_for_model_type

    contract = type(recipe_contract_for_model_type("time_series.ets"))
    original = contract.bind_server_owned_options
    bindings = []

    def bound(recipe, value, *, source_reference):
        bindings.append(source_reference)
        return original(recipe, value, source_reference=source_reference)

    monkeypatch.setattr(contract, "bind_server_owned_options", bound)
    with pytest.raises(
        OptionValidationFailed,
        match="RECIPE_INPUT_PREFLIGHT_FAILED.*ETS_INSUFFICIENT_OBSERVATIONS",
    ):
        service.propose_batch(
            notebook.notebook_id,
            context=context,
            drafts=[
                OptionDraft(
                    rank=1,
                    rationale="The series is too short for a reliable forecast.",
                    proposal=proposal,
                    expected_artifacts=(
                        _required("ets_1", "model_result"),
                    ),
                    capability_id="time_series.ets",
                    option_id="opt_short_ets",
                )
            ],
        )

    assert service.store.option_ids(notebook.notebook_id) == []
    assert not (project / "pipeline_drafts").exists()
    assert bindings == [f"upload:{upload_sha}"], "Share bound options with the source preflight"


def test_dataset_recipe_preflight_blocks_ineligible_arma_transform_before_draft_write(
    tmp_path: Path,
) -> None:
    """The Pack remains the sole authority for ARMA/GARCH transform eligibility."""

    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(
        project,
        b"when,value\n"
        b"2020-01-01,1\n2020-01-02,0\n2020-01-03,2\n2020-01-04,3\n",
        filename="ineligible-transform.csv",
    )
    notebook = make_dataset_projection(service, upload_sha, "ineligible-transform.csv")
    proposal = {
        "operation_id": "model.genesis",
        "target": {"dataset_source_id": upload_sha},
        "changes": {
            "model_params": {
                "model_type": "time_series.arma_garch",
                "model_options": {
                    "time_column": "when",
                    "value_column": "value",
                    "time_index_semantics": "observation_order",
                    "transform": "log_return_pct",
                    "transform_confirmed": True,
                    "analysis_goal": "balanced",
                    "selection_mode": "auto",
                    "arma": {"p": None, "q": None, "constant_mode": "auto"},
                    "variance": {
                        "model": "auto",
                        "arch_p": None,
                        "garch_p": None,
                        "garch_q": None,
                    },
                    "estimation_strategy": "auto",
                    "innovation_distribution": "normal",
                    "missing_value_policy": "drop_missing_confirmed",
                    "validation": {"validation_n": 20, "refit_every": 1},
                    "random_seed": 1,
                },
            }
        },
    }

    with pytest.raises(
        OptionMaterializationFailed,
        match="RECIPE_INPUT_PREFLIGHT_FAILED.*LOG_REQUIRES_POSITIVE_VALUES",
    ):
        NotebookOptionMaterializer(service)._materialize_dataset(
            notebook,
            proposal,
            {"option_id": "opt_ineligible_arma", "option_revision": "1"},
        )

    assert not (project / "pipeline_drafts").exists()


def _rerun_source(tmp_path, run_id, data, form, node_id, label, node_hash, request_id):
    project = make_project(tmp_path)
    service = NotebookService(project)
    root = make_run(project, run_id)
    digest = store_upload_bytes(project, data, filename="data.csv")
    write_fixture(root / "run_inputs.json", {
        "run_input_schema_version": 1, "upload": {"sha256": digest}, "form": form,
    }, encoding="utf-8")
    write_fixture(root / "run_manifest.json", {
        "run_id": run_id, "mode": "manual", "status": "completed", "model_routing": {
            "requested_model_type": form["model_type"], "effective_model_type": form["model_type"],
        },
    }, encoding="utf-8")
    node = Node(id=node_id, kind=NodeKind.MODEL, display_label=label, created_at="2026-07-23T00:00:00+00:00",
                parent_stage_id=None, branch_id="main", stage=Stage.MODEL)
    GraphStore(project / "runs").write(Graph(
        schema_version=3, run_id=run_id, nodes={node_id: node}, edges={}, branches={},
    ))
    write_fixture(root / "node_index.json", {node_id: {"node_hash": node_hash, "cas_ref": {}}}, encoding="utf-8")
    notebook = service.ensure_default_projection(from_run_id=run_id, created_by="ui")
    request = NodeWriteOperationRequestV1(
        request_id=request_id, operation="rerun", context_version="node-operation-context/v1",
        context_fingerprint="pending", owner_run_id=run_id, op_node_id=node_id, node_hash=node_hash,
        forest_node_key=f"{node_hash}::{node_id}", owner_resolution="single_candidate", active_head_run_id=run_id,
    )
    return service, notebook, compute_context_fingerprint(project / "runs", request)


@pytest.mark.parametrize(
    "model_options",
    [
        pytest.param(
            {
                "time_column": "when",
                "value_column": "value",
                "error": "add",
                "trend": None,
                "seasonal": None,
                "damped_trend": False,
            },
            id="non-empty-options",
        ),
        pytest.param({}, id="retain-current-path"),
    ],
)
def test_selected_run_option_materializes_one_pinned_rerun_child_draft(
    tmp_path: Path, model_options: dict[str, object]
) -> None:
    node_hash = "a" * 64
    service, notebook, source_context_fingerprint = _rerun_source(
        tmp_path, "run_active", b"when,value\n2020-01-01,1\n",
        {"model_type": "time_series.ets", "model_options": {
            "time_column": "when", "value_column": "value", "error": "add", "trend": "add",
            "seasonal": None, "damped_trend": False,
        }}, "model:ets_1", "ETS", node_hash, "materialization-test",
    )
    context = service.compile_context(notebook.notebook_id)
    pack = {
        "schema_version": "data-evidence-pack/v1",
        "source_id": "run:run_active",
        "records": [
            {
                "evidence_id": "evidence:time",
                "inspection_id": "time_index.v1",
                "source_refs": ["time_index:run_active"],
                "protocol_version": "time-index/v1",
                "status": "completed",
                "observations": {"candidate_column": "when"},
                "metrics": {},
                "warnings": [],
                "omissions": [],
                "failure_code": None,
                "result_hash": "sha256:time-result",
            }
        ],
        "pack_omissions": [],
        "content_hash": "sha256:time-pack",
        "evidence_pack_hash": "sha256:time-pack",
    }
    service.store.append_evidence_pack(notebook.notebook_id, pack)
    context = service.compile_context(notebook.notebook_id)
    proposal = TypedProposal(
        proposal_id="prop_rerun",
        operation_id="model.rerun",
        target=node_target("run_active", "model:ets_1", node_hash, f"{node_hash}::model:ets_1"),
        preconditions=node_conditions(
            "node-operation-context/v1", source_context_fingerprint, "run_active", "single_candidate",
        ),
        changes={
            "model_options": model_options,
        },
    )
    decision = _recommend(context, "rec_rerun", "batch_rerun", "sha256:time-pack", "opt_rerun_real", "evidence:time")
    (revision,) = service.propose_batch(
        notebook.notebook_id,
        context=context,
        drafts=[
            OptionDraft(
                rank=1,
                rationale="The active run has a valid time index.",
                proposal=proposal,
                expected_artifacts=(
                    _required("ets_1", "model_result"),
                ),
                capability_id="time_series.ets",
                option_id="opt_rerun_real",
                evidence_refs=(
                    EvidenceRef(
                        evidence_id="evidence:time",
                        result_hash="sha256:time-result",
                        source_refs=("time_index:run_active",),
                    ),
                ),
                comparative_claims=("evidence:time supports the rerun path",),
                recommendation_decision_id=decision.recommendation_decision_id,
                recommendation_status=decision.outcome,
            )
        ],
        recommendation_decision=decision,
    )
    service.record_decision(notebook.notebook_id, revision.option_id, decision="selected", actor="ui")

    result = _materialize(service, notebook, revision)

    assert result.materialization.draft_execution_mode == "rerun_child"
    assert result.draft.draft["created_from"]["source_run_id"] == "run_active"
    assert result.draft.draft["created_from"]["source_model_node_id"] == "model:ets_1"
    assert result.draft.draft["notebook_provenance"]["option_id"] == revision.option_id
    if model_options:
        assert result.draft.draft["graph"]["nodes"][1]["params"]["model_options"]["trend"] is None


def test_genesis_recipe_rejects_an_unconfirmed_arma_transform_before_draft_write(
    tmp_path: Path,
) -> None:
    """Recipe admission must retain the pack's execution-confirmation gate."""

    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(
        project,
        b"when,value\n"
        b"2020-01-01,1\n2020-01-02,2\n2020-01-03,3\n2020-01-04,4\n"
        b"2020-01-05,5\n2020-01-06,6\n2020-01-07,7\n2020-01-08,8\n"
        b"2020-01-09,9\n2020-01-10,10\n",
        filename="series.csv",
    )
    notebook = make_dataset_projection(service, upload_sha, "series.csv")
    proposal = {
        "operation_id": "model.genesis",
        "target": {"dataset_source_id": upload_sha},
        "changes": {
            "model_params": {
                "model_type": "time_series.arma_garch",
                "model_options": {
                    "time_column": "when",
                    "value_column": "value",
                    "time_index_semantics": "observation_order",
                    "transform": "log_return_pct",
                    "transform_confirmed": False,
                    "analysis_goal": "balanced",
                    "selection_mode": "auto",
                    "arma": {
                        "p": None,
                        "q": None,
                        "constant_mode": "auto",
                        "auto_max_p": 3,
                        "auto_max_q": 3,
                        "auto_max_total_order": 4,
                    },
                    "variance": {
                        "model": "auto",
                        "arch_p": None,
                        "garch_p": None,
                        "garch_q": None,
                        "auto_arch_max_p": 10,
                        "include_garch_1_1": True,
                    },
                    "estimation_strategy": "auto",
                    "innovation_distribution": "normal",
                    "missing_value_policy": "drop_missing_confirmed",
                    "validation": {"validation_n": 20, "refit_every": 1},
                    "random_seed": 1,
                },
            }
        },
    }

    with pytest.raises(
        OptionMaterializationFailed,
        match="genesis model_options failed validation",
    ) as caught:
        NotebookOptionMaterializer(service)._materialize_dataset(
            notebook,
            proposal,
            {"option_id": "opt_unconfirmed", "option_revision": "1"},
        )

    # ``bind_new_model_options`` deliberately presents one owner-neutral
    # validation code at this boundary; the Recipe must be blocked without
    # leaking a pack-specific parsing implementation into the Notebook API.
    assert caught.value.details["reason"] == "MODEL_OPTIONS_INVALID_VALUE"
    assert not (project / "pipeline_drafts").exists()

    confirmed_options = dict(proposal["changes"]["model_params"]["model_options"])
    confirmed_options["transform_confirmed"] = True
    confirmed_proposal = {
        **proposal,
        "changes": {
            "model_params": {
                "model_type": "time_series.arma_garch",
                "model_options": confirmed_options,
            }
        },
    }
    draft = NotebookOptionMaterializer(service)._materialize_dataset(
        notebook,
        confirmed_proposal,
        {"option_id": "opt_confirmed", "option_revision": "1"},
    )

    model = next(node for node in draft.draft["graph"]["nodes"] if node["node_id"] == "model_1")
    assert model["model_family"] == "time_series"
    assert model["params"]["model_type"] == "time_series.arma_garch"
    assert model["params"]["model_options"]["dataset_ref"] == f"upload:{upload_sha}"
    assert model["params"]["model_options"]["transform_confirmed"] is True


def test_invalid_model_options_are_rejected_before_option_persistence(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    service = NotebookService(project)
    run_root = make_run(project, "run_arma")
    source_options = {
        "dataset_ref": "upload:vix.csv",
        "time_column": "date",
        "value_column": "value",
        "time_index_semantics": "business_or_trading_observations",
        "transform": "log_return_pct",
        "transform_confirmed": True,
        "analysis_goal": "balanced",
        "selection_mode": "auto",
        "arma": {
            "p": None,
            "q": None,
            "constant_mode": "auto",
            "auto_max_p": 3,
            "auto_max_q": 3,
            "auto_max_total_order": 4,
        },
        "variance": {
            "model": "auto",
            "arch_p": None,
            "garch_p": None,
            "garch_q": None,
            "auto_arch_max_p": 10,
            "include_garch_1_1": True,
        },
        "estimation_strategy": "auto",
        "innovation_distribution": "normal",
        "missing_value_policy": "drop_missing_confirmed",
        "validation": {"validation_n": 20, "refit_every": 1},
        "random_seed": 1,
    }
    bound = bind_new_model_options("time_series.arma_garch", source_options)
    write_fixture(run_root / "run_inputs.json", {
        "run_input_schema_version": 1,
        "form": {
            "model_type": "time_series.arma_garch",
            "model_options": bound.payload,
            "model_options_binding": bound.binding.to_dict(),
        },
    }, encoding="utf-8")
    notebook = service.create_notebook(title="Contract", created_by="test")
    proposal = TypedProposal.from_dict(
        {
            "proposal_id": "prop_bad_arma_aliases",
            "proposal_revision": 1,
            "operation_id": "model.rerun",
            "operation_version": "v1",
            "target": node_target("run_arma", "model:arma", "a" * 64, "a" * 64 + "::model:arma"),
            "preconditions": node_conditions(
                "node-operation-context/v1", "nocv1:test", "run_arma", "single_candidate",
            ),
            "changes": {
                "model_options": {
                    "ar": 2,
                    "ma": 1,
                    "dist": "normal",
                    "volatility_model": "EGARCH",
                }
            },
        }
    )

    with pytest.raises(OptionValidationFailed, match="MODEL_OPTIONS_INVALID_VALUE"):
        service.propose_batch(
            notebook.notebook_id,
            context=service.compile_context(notebook.notebook_id),
            drafts=[
                OptionDraft(
                    rank=1,
                    rationale="invalid target contract",
                    proposal=proposal,
                    expected_artifacts=(
                        ExpectedArtifact(
                            artifact_id="ts.artifact_manifest",
                            artifact_type="time_series_manifest",
                            required=True,
                        ),
                    ),
                    capability_id="time_series.arma_garch",
                    option_id="opt_bad_arma_aliases",
                )
            ],
        )

    assert service.store.option_ids(notebook.notebook_id) == []


def test_ols_run_model_options_are_editable_before_draft_creation(
    tmp_path: Path,
) -> None:
    """OLS now owns the generic envelope and materializes a bound Draft patch."""

    node_hash = "b" * 64
    service, notebook, source_context_fingerprint = _rerun_source(
        tmp_path, "run_ols", b"y,x\n1,2\n3,4\n",
        {"model_type": "ols", "y": "y", "x": "x", "covariance": "robust", "model_options": {}},
        "model:ols_1", "OLS", node_hash, "materialization-non-editable-options",
    )
    proposal = TypedProposal(
        proposal_id="prop_ols_unsupported_options",
        operation_id="model.rerun",
        target=node_target("run_ols", "model:ols_1", node_hash, f"{node_hash}::model:ols_1"),
        preconditions=node_conditions(
            "node-operation-context/v1", source_context_fingerprint, "run_ols", "single_candidate",
        ),
        changes={"model_options": {"covariance": "clustered"}},
    )

    result = NotebookOptionMaterializer(service)._materialize_run(
        notebook,
        proposal.to_dict(),
        {
            "notebook_id": notebook.notebook_id,
            "option_id": "opt_ols_options",
            "option_revision": "1",
        },
    )

    model = next(node for node in result.draft["graph"]["nodes"] if node["node_type"] == "model")
    assert model["params"]["model_options"] == {"covariance": "clustered"}
    assert service.project_root.joinpath("data", "pipeline_drafts").exists()


def test_ols_genesis_covariance_model_options_are_materialized_as_covariance(
    tmp_path: Path,
) -> None:
    """Provider-era nested covariance is normalized before an OLS Draft is persisted."""
    project = make_project(tmp_path)
    service = NotebookService(project)
    upload_sha = store_upload_bytes(project, b"outcome,age\n1,20\n2,30\n", filename="data.csv")
    notebook = make_dataset_projection(service, upload_sha, "data.csv")
    revision, _ = _select_dataset_option(
        service, notebook, upload_sha, "ols_nested_covariance", option_id="opt_ols_nested_covariance",
        columns=("outcome", "age"),
        changes={"model_params": {"model_type": "ols", "y": "outcome", "x": ["age"]},
                 "model_options": {"covariance": "robust"}},
        artifact="ols_1", rationale="The verified columns support OLS.", claim="evidence:profile supports OLS",
    )
    result = NotebookOptionMaterializer(service).materialize(
        notebook.notebook_id,
        revision.option_id,
        context=service.compile_context(notebook.notebook_id),
        materialization_id="mat_ols_nested_covariance",
        draft_id="draft_ols_nested_covariance",
    )
    assert result.materialization.materialization_id == "mat_ols_nested_covariance"
    assert result.draft.draft["draft_id"] == "draft_ols_nested_covariance"
    model = next(node for node in result.draft.draft["graph"]["nodes"] if node["node_id"] == "model_1")
    assert model["params"]["covariance"] == "robust"
    assert model["params"]["model_options"] == {"covariance": "robust"}
