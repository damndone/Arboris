"""HTTP contract tests for the v1.8.1 Notebook lifecycle seam."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading

from fastapi.testclient import TestClient
from dataclasses import replace
from types import SimpleNamespace
import pandas as pd
import pytest

from tests.workflow_fixtures import dependent_step, workflow_step
from tests.test_notebook_support import make_dataset_projection, make_profile_pack
from tests.test_notebook_support import make_project, make_run, model_rerun_proposal
from tests.test_notebook_support import workflow_proposal
from tests.operation_request_fixtures import assert_status, project_get, write_fixture, project_request
from tests.operation_request_fixtures import tool_event
from workbench.api import app
from workbench.agent.notebook import NotebookService, OptionDraft, TypedProposal
from workbench.notebook.execution_results import workflow_execution_receipt
from workbench.agent.notebook.evidence import DataEvidencePackV1, EvidenceRecord
from workbench.agent.notebook.planning_agent import NotebookPlanningAgent, PlanningRefusal
from workbench.agent.notebook.materialization import NotebookOptionMaterializer
from workbench.agent.notebook.store import NOTEBOOK_FILENAME
from workbench.agent.trace import CONTEXT_BLOB_DIRNAME, TraceWriter
from workbench.jsonl_store import append_jsonl_atomic
from workbench.contracts.agent.notebook_option import (
    EvidenceRef,
    ExpectedArtifact,
    NOTEBOOK_OPTION_CONTRACT_VERSION,
    NotebookOptionRevision,
    NotebookOptionRevisionV12,
    RecommendationDecision,
    RecommendationDecisionV11,
)
from workbench.artifacts import register_artifact
from workbench.lineage.run_family import bind_run_to_family
from workbench.lineage.upload_store import store_upload_bytes
from workbench.agent.planning import factory
from workbench.http.notebook_routes import _execution_results_packet, _trace
from workbench.agent.planning.factory import (
    notebook_planner as _planning_agent,
    _no_eligible_capability_message,
    _supports_rerun_model_options,
)
from workbench.agent.context_compiler import freshness_dependency_fingerprint, generation_context_hash
from workbench.agent.model import ModelStreamEvent
from workbench.agent.notebook.workflow_artifacts import (
    workflow_result_artifact_id,
    WORKFLOW_RESULT_ARTIFACT_TYPE,
)
from workbench.capability_factory.notebook_catalog import CapabilityBindingCatalog
from workbench.lineage.run_inputs import write_run_inputs
from workbench.llm.config import LLMConfig


def test_notebook_workflow_capability_admission_uses_published_contracts() -> None:
    from workbench.agent.notebook.vocabulary import capability_artifact_types
    from workbench.agent.workflow_contracts import notebook_workflow_capability_ids
    from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS

    admitted = set(notebook_workflow_capability_ids())

    assert set(MODEL_FAMILY_CONTRACTS) <= admitted
    assert all(capability_artifact_types(family) for family in MODEL_FAMILY_CONTRACTS)
    assert {
        "ols",
        "panel_ols",
        "logit",
        "iv_2sls",
        "cs_did",
        "glm:binomial",
        "glm:poisson",
        "glm:negative_binomial",
        "time_series.ets",
    } <= admitted


def test_no_eligible_run_capability_explains_source_data_recovery() -> None:
    message = _no_eligible_capability_message(
        proposal_adapter="model.rerun",
        source_model_type="probit",
    )

    assert "probit" in message
    assert "no editable model_options contract" in message
    assert "Start new analysis from source data" in message


def test_notebook_route_projects_trusted_capability_completion_refs() -> None:
    from types import SimpleNamespace

    capability_execution = {
        "dispatch_status": "completed",
        "attempt_id": "attempt.custom",
        "receipt_ref": "a" * 64,
        "completion_ref": "b" * 64,
        "artifact_validation_ref": "c" * 64,
        "object_graph_ref": "d" * 64,
        "assessment_ref": "e" * 64,
        "output_bundle_ref": "f" * 64,
        "attestation_ref": "0" * 64,
        "ignored_payload": {"coefficient": 99},
    }
    service = SimpleNamespace(
        store=SimpleNamespace(
            read_option=lambda _notebook_id, _option_id: SimpleNamespace(
                execution_results=(
                    {
                        "option_revision": 1,
                        "run_id": "run.custom",
                        "execution_status": "succeeded",
                        "committed": True,
                        "capability_execution": capability_execution,
                    },
                )
            )
        )
    )

    result = _execution_results_packet(
        service,
        "notebook.custom",
        [SimpleNamespace(option_id="option.custom", option_revision=1)],
    )

    assert result == {
        "option.custom": {
            "option_id": "option.custom",
            "option_revision": 1,
            "run_id": "run.custom",
            "execution_status": "succeeded",
            "committed": True,
            "capability_execution": {
                "dispatch_status": "completed",
                "attempt_id": "attempt.custom",
                "receipt_ref": "a" * 64,
                "completion_ref": "b" * 64,
                "artifact_validation_ref": "c" * 64,
                "object_graph_ref": "d" * 64,
                "assessment_ref": "e" * 64,
                "output_bundle_ref": "f" * 64,
                "attestation_ref": "0" * 64,
            },
        }
    }
from workbench.app import configure_notebook_capability_bindings


def _two_row_upload(project):
    return store_upload_bytes(project, b"outcome,predictor\n1,2\n2,3\n", filename="data.csv")


def _compile_context(client, project, notebook_id):
    return client.post(f"/notebooks/{notebook_id}/context/compile", params={"project_root": str(project)})


def _select_option(client, params, notebook_id, option_id):
    return client.post(f"/notebooks/{notebook_id}/options/{option_id}/decision", params=params,
                       json={"decision": "selected", "actor": "ui"})


def _confirm_option(client, params, notebook_id, option_id, option, *, execute=False):
    action = "confirm-and-execute" if execute else "confirm"
    return client.post(f"/notebooks/{notebook_id}/options/{option_id}/{action}", params=params, json={
        "option_revision": option["option_revision"],
        "proposal_id": option["typed_proposal_id"],
        "proposal_revision": option["typed_proposal_revision"],
    })


def _options(client, params, notebook_id):
    return client.post(f"/notebooks/{notebook_id}/options", params=params)


def _propose(client, params, notebook_id, **body):
    return client.post(f"/notebooks/{notebook_id}/options/propose", params=params, json=body)


def _uploaded_notebook(client, params, digest, filename="data.csv"):
    return client.post("/notebooks/projection", params=params, json={
        "dataset": {"upload_sha256": digest, "filename": filename, "sheet_names": []},
        "created_by": "ui",
    }).json()


def _required_output(artifact_id, artifact_type, count=1):
    return [{"artifact_id": artifact_id, "artifact_type": artifact_type, "required": True, "count": count, "step": None}]


def _submit_workflow(client, params, notebook_id, proposal, option_id, capability, rationale, *, expected=None):
    if expected is None:
        result_id = workflow_result_artifact_id(
            notebook_id=notebook_id, option_id=option_id, proposal_hash=TypedProposal.from_dict(proposal).canonical_hash(),
        )
        expected = _required_output(result_id, WORKFLOW_RESULT_ARTIFACT_TYPE)
    return client.post(f"/notebooks/{notebook_id}/options/propose", params=params, json={"drafts": [{
        "rank": 1, "rationale": rationale, "proposal": proposal, "expected_artifacts": expected,
        "option_id": option_id, "capability_id": capability,
    }]})


def _bind_planner(monkeypatch, planner):
    return monkeypatch.setattr("workbench.agent.planning.factory.notebook_planner", lambda *args, **kwargs: planner())


def _provider_settings(monkeypatch, config, *, model="test-model"):
    return monkeypatch.setattr("workbench.agent.planning.factory.load_llm_config", lambda: config(
        base_url="https://provider.invalid", api_key="test-key", model=model))


def _time_option():
    return OptionDraft(
        rank=1, rationale="The bounded time-index inspection is complete.",
        assumptions=("the observed index remains valid",),
        proposal=TypedProposal.from_dict(model_rerun_proposal("p_agent")),
        expected_artifacts=(ExpectedArtifact(artifact_id="ets_1", artifact_type="model_result", required=True, count=1),),
        capability_id="time_series.ets", option_id="opt_agent_1",
        evidence_refs=(EvidenceRef(evidence_id="evidence:time", result_hash="sha256:time-result",
                                   source_refs=("time_index:run_001",)),),
        comparative_claims=("evidence:time supports the proposed path",),
    )


def _unranked_decision(key, batch, option_id):
    return RecommendationDecision(
        recommendation_decision_id=key, batch_id=batch, generation_context_hash="sha256:context",
        freshness_dependency_fingerprint="fresh1:context", evidence_pack_hashes=("sha256:pack",),
        comparison_protocol_refs=(), candidate_option_ids=(option_id,), outcome="insufficient_evidence",
        recommended_option_id=None, reason_refs=("evidence:time",),
    )


def _time_evidence():
    return DataEvidencePackV1(source_id="agent:bounded", records=(EvidenceRecord(
        evidence_id="evidence:time", inspection_id="time_index.v1", source_refs=("time_index:run_001",),
        protocol_version="time/v1", status="completed", result_hash="sha256:time-result",
    ),))


def _planning_result(option, decision, evidence=None):
    return SimpleNamespace(
        option_drafts=(replace(option, recommendation_decision_id=decision.recommendation_decision_id,
                               recommendation_status=decision.outcome),),
        decision=decision, **({"evidence_pack": evidence} if evidence is not None else {}),
    )


def _recommended(context, option, key):
    return _planning_result(option, RecommendationDecision(
        recommendation_decision_id=f"rec_{key}", batch_id=f"batch_{key}",
        generation_context_hash=generation_context_hash(context),
        freshness_dependency_fingerprint=freshness_dependency_fingerprint(context),
        evidence_pack_hashes=(), comparison_protocol_refs=(), candidate_option_ids=(option.option_id,),
        outcome="recommended", recommended_option_id=option.option_id, reason_refs=(),
    ))


def _custom_plan(context, upload_sha, key, capability, rationale, parameters, slots, artifact, *, step=None, assumptions=()):
    option = OptionDraft(
        rank=1, rationale=rationale, assumptions=assumptions,
        proposal=TypedProposal(
            proposal_id=f"proposal_{key}", operation_id="model.custom", target={"dataset_source_id": upload_sha},
            preconditions={"context_version": "node-operation-context/v1", "context_fingerprint": context.context_id,
                           "owner_resolution": "dataset_projection"},
            changes={"operation": "fit", "parameters": parameters, "consumer_slots": slots},
        ),
        expected_artifacts=(ExpectedArtifact(artifact, "custom_json", required=True, count=1, step=step),),
        capability_id=capability, option_id=f"opt_{key}",
    )
    return _recommended(context, option, key)


def _persisted_run(project: Path, run_id: str, *, rerun_of: str | None = None) -> None:
    root = make_run(project, run_id, rerun_of=rerun_of)
    write_fixture(root / "graph.json", {"nodes": {"model": {"id": "model", "stage": "model"}}}, encoding="utf-8")
    (root / "staged").mkdir()
    write_fixture(
        root / "staged" / "data_profile.json", {"columns": [{"name": "outcome", "dtype": "float64"}]}, encoding="utf-8"
    )
    write_fixture(root / "errors.json", {"issues": []}, encoding="utf-8")


def _create(client: TestClient, project: Path) -> dict:
    response = project_request(client.post, "/notebooks", project, {
        "title": "Notebook route test",
        "created_by": "user_1",
        "analysis_contract": {"revision": 1, "target": "y"},
        "user_focus": {"selected_text_hash": "sha256:seed"},
        "available_capabilities": ["time_series.arma_garch"],
    })
    assert_status(response, 201)
    return response.json()


def _new_notebook(tmp_path):
    project = make_project(tmp_path)
    client = TestClient(app)
    return project, client, _create(client, project)


def test_notebook_focus_route_persists_the_goal_without_dropping_existing_focus(
    tmp_path: Path,
) -> None:
    project, client, notebook = _new_notebook(tmp_path)

    response = client.put(
        f"/notebooks/{notebook['notebook_id']}/focus",
        params={"project_root": str(project)},
        json={"goal": "Compare two models and explain their fitted coefficients."},
    )

    assert_status(response, 200)
    assert response.json()["user_focus"] == {
        "selected_text_hash": "sha256:seed",
        "goal": "Compare two models and explain their fitted coefficients.",
    }


def test_notebook_focus_route_persists_an_explicit_action_mode(
    tmp_path: Path,
) -> None:
    project, client, notebook = _new_notebook(tmp_path)

    response = project_request(
        client.put, f"/notebooks/{notebook['notebook_id']}/focus", project, {"interaction_mode": "action"})

    assert_status(response, 200)
    assert response.json()["user_focus"] == {
        "selected_text_hash": "sha256:seed",
        "interaction_mode": "action",
    }


def test_notebook_focus_route_explicit_null_clears_goal_without_dropping_other_focus(
    tmp_path: Path,
) -> None:
    """Exiting failed planning clears only the durable goal, so reload stays idle."""

    project, client, notebook = _new_notebook(tmp_path)
    notebook_id = notebook["notebook_id"]
    seeded = project_request(
        client.put, f"/notebooks/{notebook_id}/focus", project, {"goal": "Estimate the intervention effect."})
    assert_status(seeded, 200)

    response = project_request(client.put, f"/notebooks/{notebook_id}/focus", project, {"goal": None})

    assert_status(response, 200)
    assert response.json()["user_focus"] == {
        "selected_text_hash": "sha256:seed",
    }


def test_action_mode_rejects_multiple_requested_option_slots(tmp_path: Path) -> None:
    project, client, notebook = _new_notebook(tmp_path)
    focus = project_request(
        client.put, f"/notebooks/{notebook['notebook_id']}/focus", project, {"interaction_mode": "action"})
    assert_status(focus, 200)

    response = project_request(
        client.post, f"/notebooks/{notebook['notebook_id']}/options/propose", project, {"count": 2})

    assert_status(response, 422)
    assert response.json()["error"]["code"] == "NOTEBOOK_REQUEST_INVALID"


def test_dataset_projection_from_run_pins_a_server_owned_workflow_source(
    tmp_path: Path,
) -> None:
    """A fresh dataset Notebook may compose a workflow only from its real raw source.

    This is deliberately a source-identity test, not a model test: a client only
    names the prior Run.  The service must resolve and persist the raw node,
    artifact, and content hash, so an Agent cannot substitute a different run
    or invent an artifact id after the new Notebook has no active model head.
    """

    from tests.test_data_column_cast import _source_project
    frame = pd.DataFrame(
        {"response": [1.0, 2.0, 3.0], "exposure": [2.0, 3.0, 4.0]}
    )
    project, source_run_id, source_artifact_id = _source_project(tmp_path, frame)
    upload_sha = store_upload_bytes(
        project,
        frame.to_csv(index=False).encode("utf-8"),
        filename="source.csv",
    )
    write_run_inputs(
        project / "runs" / source_run_id,
        form={"model_type": "ols", "y": "response", "x": "exposure"},
        upload={"sha256": upload_sha, "filename": "source.csv"},
        rerun_of=None,
        from_node=None,
        rerun_reason="initial",
        override_hash=None,
        dag_hash="source-fixture",
    )

    service = NotebookService(project)
    notebook = service.ensure_dataset_projection_from_run(
        from_run_id=source_run_id,
        created_by="ui",
    )
    persisted = service.get_notebook(notebook.notebook_id)

    assert persisted.active_head_run_id is None
    assert persisted.projection_source is not None
    assert persisted.projection_source.to_dict()["workflow_source"] == {
        "run_id": source_run_id,
        "node_ref": "stage:source",
        "artifact_id": source_artifact_id,
        "source_sha256": persisted.projection_source.to_dict()["workflow_source"][
            "source_sha256"
        ],
    }
    pins = NotebookPlanningAgent._execution_pins(
        service.compile_context(notebook.notebook_id)
    )
    assert pins["workflow_source"]["target"] == {
        "run_id": source_run_id,
        "node_ref": "stage:source",
        "artifact_id": source_artifact_id,
    }
    assert pins["workflow_source"]["preconditions"]["owner_resolution"] == (
        "dataset_projection_source"
    )


@pytest.mark.parametrize("grouped", [False, True])
def test_dataset_notebook_confirmation_executes_a_source_pinned_composed_workflow(
    tmp_path: Path, grouped,
) -> None:
    """One UI confirmation executes declared model terms and post-estimation.

    The body submits only the existing Run id to create the Notebook and then
    the option/proposal revision pins to confirm it.  The workflow source,
    compilation, execution, branch runs, and result references are all
    reconstructed server-side.
    """

    from tests.test_data_column_cast import _source_project
    rows = 96 if grouped else 48
    values = [float(index - rows // 2) for index in range(rows)]
    frame = pd.DataFrame(
        {
            "response": [
                16.0 + 1.5 * value - 0.11 * value**2 + (1.0 if index % 2 else -1.0)
                # v1.8.10: keeps the fit from being exact (no inference otherwise).
                + 0.25 * ((index * 7) % 5 - 2)
                for index, value in enumerate(values)
            ],
            "exposure": values,
            "segment": ["lower" if index % 2 else "upper" for index in range(rows)],
        }
    )
    project, source_run_id, _source_artifact_id = _source_project(tmp_path, frame)
    upload_sha = store_upload_bytes(
        project,
        frame.to_csv(index=False).encode("utf-8"),
        filename="source.csv",
    )
    write_run_inputs(
        project / "runs" / source_run_id,
        form={"model_type": "ols", "y": "response", "x": "exposure"},
        upload={"sha256": upload_sha, "filename": "source.csv"},
        rerun_of=None,
        from_node=None,
        rerun_reason="initial",
        override_hash=None,
        dag_hash="source-fixture",
    )
    client = TestClient(app)
    params = {"project_root": str(project)}
    created = client.post(
        "/notebooks/projection/from-run-dataset",
        params=params,
        json={"from_run_id": source_run_id, "created_by": "ui"},
    )
    assert_status(created, 200)
    notebook_id = created.json()["notebook_id"]

    service = NotebookService(project)
    pins = NotebookPlanningAgent._execution_pins(service.compile_context(notebook_id))
    workflow_source = pins["workflow_source"]
    proposal = workflow_proposal(
        "proposal_composed_fixture", workflow_source["target"], workflow_source["preconditions"], [
            workflow_step("estimate", "model.genesis", {
                "model_family": "ols",
                "covariance": "unadjusted",
                "branches": [
                    {
                        "branch_id": "linear",
                        "outcome": "response",
                        "predictors": ["exposure"],
                    },
                    {
                        "branch_id": "curved",
                        "outcome": "response",
                        "predictors": ["exposure"],
                        "categorical": ["segment"],
                        "polynomials": [{"column": "exposure", "degree": 2}],
                    },
                ],
            }),
            dependent_step("test_curve", "model.joint_f_test", ["estimate"], {
                "branch_id": "curved",
                "term_selectors": [{"kind": "polynomial", "column": "exposure"}],
            }),
            dependent_step("stationary_point", "model.quadratic_stationary_point", ["estimate"],
                {"branch_id": "curved", "column": "exposure"}),
        ],
    )
    if grouped:
        steps = proposal["changes"]["steps"]
        proposal["changes"]["steps"] = steps[:1]
        steps[0]["spec"]["by_group"] = "segment"
        steps[0]["spec"]["branches"][1].pop("categorical")
    identity = ("by_group_collection", "metadata") if grouped else ("ols_1", "model_result")
    proposed = _submit_workflow(
        client, params, notebook_id, proposal, "opt_composed_fixture", "ols",
        "Estimate the declared linear and curved OLS branches.", expected=_required_output(*identity, 2),
    )
    assert_status(proposed, 200)
    option = proposed.json()["options"][0]
    selected = _select_option(client, params, notebook_id, option['option_id'])
    assert_status(selected, 200)

    from workbench.lineage.run_family import resolve_run_family

    source_family = resolve_run_family(project, source_run_id).run_family_id
    notebook_family = service.get_notebook(notebook_id).run_family_id
    assert source_family != notebook_family
    confirmed = _confirm_option(client, params, notebook_id, option['option_id'], option)

    assert_status(confirmed, 200)
    workflow = confirmed.json()["workflow_execution"]
    assert workflow["status"] == "completed", workflow
    # Notebook execution uses the same durable operation record as Agent cards.
    operation = confirmed.json()["operation"]
    assert operation["operation_id"] == "operation.multi_step"
    assert operation["status"] == "completed"
    from workbench.agent.operations import OperationRecordStore
    assert OperationRecordStore(project / "workbench").get(operation["record_id"]).to_dict() == operation
    assert len(workflow["branch_runs"]) == 2
    assert {item["branch_id"] for item in workflow["branch_runs"]} == {
        "linear",
        "curved",
    }
    assert bool(workflow["post_estimation_artifact_ids"]) is not grouped
    # Selecting a dataset from another analysis line preserves data provenance
    # without pretending the new Genesis models are reruns of that line.
    assert resolve_run_family(project, source_run_id).run_family_id == source_family
    for branch in workflow["branch_runs"]:
        child_id = branch["run_id"]
        assert resolve_run_family(project, child_id).run_family_id == notebook_family
        child_root = project / "runs" / child_id
        inputs = json.loads((child_root / "run_inputs.json").read_text())
        assert inputs["rerun_of"] is None and inputs["from_node"] is None
        assert inputs["dataset_source"]["source_run_id"] == source_run_id
        assert inputs["dataset_source"]["op_node_id"] == workflow_source["target"]["node_ref"]
        assert inputs["dataset_source"]["source_artifact_id"] == _source_artifact_id
        manifest = json.loads((child_root / "run_manifest.json").read_text())
        assert manifest["dataset_source"] == inputs["dataset_source"]
    listed = _options(client, params, notebook_id)
    assert_status(listed, 200)
    result = listed.json()["execution_results"][option["option_id"]]
    assert result["execution_status"] == "succeeded"
    assert result["committed"] is True
    assert result["run_id"] is None
    assert result["workflow_execution"]["branch_runs"] == workflow["branch_runs"]
    assert result["artifact_validation"]["issues"] == []
    from workbench.services.workflow import WorkflowStateStore, frozen_workflow

    key = workflow["workflow_id"]
    plan = frozen_workflow(json.loads((project / "workbench/workflows" / f"{key}.plan.json").read_bytes())["draft"])
    state = WorkflowStateStore(project, key).current(plan)
    fitted = next(s for s in state.steps.values() if s.model_branches)
    first, other = fitted.model_branches
    for wrong in ({"run_id":other["run_id"]}, {"artifact_ids":[]}, {"branch_spec":other["branch_spec"]}):
        forged = replace(fitted, model_branches=[{**first, **wrong}, other])
        with pytest.raises(ValueError):
            workflow_execution_receipt(project, plan, replace(state, steps={**state.steps, fitted.step_id:forged}))
    with pytest.MonkeyPatch.context() as patch:
        from workbench.lineage.pipeline_drafts import PipelineDraftStore
        patch.setattr(PipelineDraftStore, "list", lambda _: pytest.fail("Use completed branches, not editable drafts"))
        assert workflow_execution_receipt(project, plan, state) == workflow
        legacy = replace(fitted, model_branches=None)
        previous = replace(state, steps={**state.steps, fitted.step_id:legacy})
        assert workflow_execution_receipt(project, plan, previous) == workflow
    assert result["artifact_validation_scope"]["mode"] == (
        "server_owned_workflow_projection"
    )
    assert result["artifact_validation_scope"]["ambient_artifact_count"] > 0
    assert identity[0] in result["artifact_validation_scope"]["ambient_artifact_ids"]
    assert service.get_notebook(notebook_id).active_head_run_id is None


@pytest.mark.parametrize("interrupted, derived", [(False, False), (True, False), (False, True)])
def test_confirmed_p7_only_notebook_workflow_persists_one_contract_result(
    tmp_path: Path, monkeypatch, interrupted, derived,
) -> None:
    """A confirmed P7 analysis needs no dummy model and leaves no artifact warning."""

    from tests.test_data_column_cast import _source_project
    frame = pd.DataFrame(
        {
            "outcome": [1.0, None, 3.0, 4.0],
            "group": ["a", "a", None, "b"],
        }
    )
    project, source_run_id, _source_artifact_id = _source_project(tmp_path, frame)
    upload_sha = store_upload_bytes(
        project,
        frame.to_csv(index=False).encode("utf-8"),
        filename="missingness.csv",
    )
    write_run_inputs(
        project / "runs" / source_run_id,
        form={},
        upload={"sha256": upload_sha, "filename": "missingness.csv"},
        rerun_of=None,
        from_node=None,
        rerun_reason="initial",
        override_hash=None,
        dag_hash="missingness-source-fixture",
    )
    client = TestClient(app)
    params = {"project_root": str(project)}
    created = client.post(
        "/notebooks/projection/from-run-dataset",
        params=params,
        json={"from_run_id": source_run_id, "created_by": "ui"},
    ).json()
    notebook_id = created["notebook_id"]
    service = NotebookService(project)
    workflow_source = NotebookPlanningAgent._execution_pins(
        service.compile_context(notebook_id)
    )["workflow_source"]
    proposal = workflow_proposal(
        "proposal_missingness_profile", workflow_source["target"], workflow_source["preconditions"], [
            workflow_step("profile_missingness", "missingness.profile", {
                "input_mode": "frame",
                "column_bindings": {},
                "options": {},
            })
        ],
    )
    if derived:
        steps = proposal["changes"]["steps"]
        steps.insert(0, workflow_step("select", "data.subset", {"columns": ["outcome"]}))
        steps[1]["source"] = {"from_step": "select", "output": "produced_dataset"}
        steps[1]["depends_on"] = ["select"]
    option_id = "opt_missingness_profile"
    result_artifact_id = workflow_result_artifact_id(
        notebook_id=notebook_id,
        option_id=option_id,
        proposal_hash=TypedProposal.from_dict(proposal).canonical_hash(),
    )
    with monkeypatch.context() as check:
        if derived:
            check.setattr("workbench.statistical_exploration.resolve_statistical_source",
                          lambda *a, **kw: pytest.fail("Do not preflight a derived input on the original table"))
        proposed = _submit_workflow(client, params, notebook_id, proposal, option_id, "missingness.profile",
                                    "Describe missing values in the uploaded data.")
    assert_status(proposed, 200)
    option = proposed.json()["options"][0]
    _select_option(client, params, notebook_id, option_id)
    published = []
    original = NotebookService._finish_execution

    def publish(self, notebook, view, record, **kwargs):
        published.append(record["execution_status"])
        result = original(self, notebook, view, record, **kwargs)
        if interrupted:
            raise OSError("Response lost after publishing the workflow result")
        return result

    monkeypatch.setattr(NotebookService, "_finish_execution", publish)
    confirmed = _confirm_option(client, params, notebook_id, option_id, option)

    assert published == ["succeeded"], "Never attempt a failed completion after the terminal result was saved"
    if interrupted:
        assert confirmed.status_code >= 400
    else:
        assert_status(confirmed, 200)
        assert confirmed.json()["workflow_execution"]["status"] == "completed"
    listed = _options(client, params, notebook_id).json()
    result = listed["execution_results"][option_id]
    assert result["committed"] and result["artifact_validation"]["issues"] == []
    index = json.loads(
        (project / "runs" / source_run_id / "artifacts_index.json").read_text()
    )
    assert any(
        item.get("artifact_id") == result_artifact_id
        and item.get("artifact_type") == WORKFLOW_RESULT_ARTIFACT_TYPE
        for item in index["artifacts"]
    )


@pytest.mark.parametrize("reason, operation, spec_id, rationale, code", [
    ("synthetic_periods", "fit", "fit_counterfactual", "Fit the requested synthetic control.",
     "SYNTHETIC_CONTROL_PERIOD_COUNT_MISMATCH"),
    ("placebo_policy", "placebo", "placebo_counterfactual", "Compare the treated effect with donor placebos.",
     "SYNTHETIC_CONTROL_INVALID_PLACEBO_POLICY"),
])
def test_p7_invalid_plan_cannot_publish_a_source_or_option(tmp_path, reason, operation, spec_id, rationale, code):
    if operation == "fit":
        frame = pd.DataFrame(
            {
                "treated_sc": [1.0 + index / 10 for index in range(10)],
                "d1": [1.1 + index / 10 for index in range(10)],
                "d2": [0.9 + index / 10 for index in range(10)],
                "d3": [1.2 + index / 10 for index in range(10)],
            }
        )
        overrides = {}
    else:
        frame = pd.DataFrame(
            {
                "treated_sc": [1.0, 1.4, 1.8, 3.0, 3.4, 3.9],
                "d1": [1.0, 1.3, 1.6, 1.9, 2.2, 2.5],
                "d2": [0.9, 1.2, 1.5, 1.8, 2.1, 2.4],
                "d3": [1.1, 1.4, 1.7, 2.0, 2.3, 2.6],
            }
        )
        overrides = {"placebo_policy": {}}
    project = make_project(tmp_path)
    name = "synthetic-control.csv"
    upload_sha = store_upload_bytes(project, frame.to_csv(index=False).encode(), filename=name)
    service = NotebookService(project)
    notebook = make_dataset_projection(service, upload_sha, name)
    source = NotebookPlanningAgent._execution_pins(service.compile_context(notebook.notebook_id))["workflow_source"]
    run = project / "runs" / source["target"]["run_id"]
    assert not run.exists()
    capability = "synthetic_control." + operation
    step = workflow_step(spec_id, capability, {
        "input_mode": "typed",
        "column_bindings": {"outcomes": ["treated_sc", "d1", "d2", "d3"]},
        "options": {
            "treated_unit": "treated_sc", "donor_pool": ["d1", "d2", "d3"],
            "periods": list(range(6)), "pre_periods": [0, 1, 2], "post_periods": [3, 4, 5], **overrides,
        },
    })
    proposal = workflow_proposal("proposal_bad_" + reason, source["target"], source["preconditions"], [step])
    response = _submit_workflow(TestClient(app), {"project_root": str(project)}, notebook.notebook_id,
                                proposal, "opt_bad_" + reason, capability, rationale)

    assert_status(response, 422)
    assert code in response.text
    assert service.store.option_ids(notebook.notebook_id) == []
    assert not run.exists()


def test_workflow_receipt_projects_one_bounded_root_failure_code(tmp_path: Path) -> None:
    """A failed workflow exposes its typed cause without leaking raw exceptions."""

    project = make_project(tmp_path)
    workflow = SimpleNamespace(
        workflow_id="workflow_hurdle_failure",
        plan_fingerprint="sha256:plan",
        steps=(
            SimpleNamespace(
                step_id="hurdle_nb",
                operation_id="glm.hurdle_negative_binomial",
            ),
        ),
    )
    state = SimpleNamespace(
        status="failed",
        steps={
            "hurdle_nb": SimpleNamespace(
                status="failed",
                artifact_ids=(),
                error=(
                    "P7 pack glm.hurdle_negative_binomial returned non-completed "
                    "result status 'failed' (GLM_NONCONVERGENCE: zero gate "
                    "optimizer did not converge)"
                ),
            )
        },
    )

    receipt = workflow_execution_receipt(project, workflow, state)

    assert receipt["failed_steps"] == [
        {
            "step_id": "hurdle_nb",
            "operation_id": "glm.hurdle_negative_binomial",
            "status": "failed",
            "error_code": "GLM_NONCONVERGENCE",
        }
    ]
    assert "zero gate optimizer" not in json.dumps(receipt)


def test_run_notebook_catalog_only_advertises_model_packs_with_options_owner() -> None:
    assert _supports_rerun_model_options({"params": [{"key": "model_options"}]})
    assert not _supports_rerun_model_options(
        {"params": [{"key": "x"}, {"key": "covariance"}]}
    )


def test_real_planner_catalog_projects_every_live_p7_workflow_capability(
    tmp_path: Path, monkeypatch
) -> None:
    """The Notebook planner derives P7 choices from the live registry."""

    from tests.test_data_column_cast import _source_project
    from workbench.agent.p7_pack_registry import p7_pack_registry
    frame = pd.DataFrame({"value": [1.0, 2.0, 3.0]})
    project, source_run_id, _source_artifact_id = _source_project(tmp_path, frame)
    upload_sha = store_upload_bytes(
        project,
        frame.to_csv(index=False).encode("utf-8"),
        filename="source.csv",
    )
    write_run_inputs(
        project / "runs" / source_run_id,
        form={},
        upload={"sha256": upload_sha, "filename": "source.csv"},
        rerun_of=None,
        from_node=None,
        rerun_reason="initial",
        override_hash=None,
        dag_hash="p7-catalog-source",
    )
    service = NotebookService(project)
    notebook = service.ensure_dataset_projection_from_run(
        from_run_id=source_run_id,
        created_by="test",
        available_capabilities=[],
    )
    context = service.compile_context(notebook.notebook_id)
    _provider_settings(monkeypatch, LLMConfig)

    planner = _planning_agent(
        project,
        service,
        notebook.notebook_id,
        context,
        _trace(project, notebook.notebook_id, notebook.run_family_id),
    )

    assert {
        operation_id: planner.capability_catalog[operation_id][
            "notebook_proposal_adapters"
        ]
        for operation_id in p7_pack_registry.operation_ids()
    } == {
        operation_id: ["operation.multi_step"]
        for operation_id in p7_pack_registry.operation_ids()
    }


def test_real_planner_reads_current_server_owned_custom_projection(
    tmp_path: Path, monkeypatch
) -> None:
    from test_notebook_capability_binding import _binding_and_verifier
    from workbench.agent.notebook import NotebookService
    project = make_project(tmp_path, name="project.alpha")
    upload_sha = _two_row_upload(project)
    binding, verifier = _binding_and_verifier()
    catalog = CapabilityBindingCatalog(verifier=verifier)
    catalog.register(
        "custom.ols",
        binding,
        planner_projection={
            "key": "custom.ols",
            "label": "Verified custom OLS",
            "model_type": "ols",
            "notebook_proposal_adapters": ["model.genesis"],
            "params": [],
            "artifact_types": {"custom.ols.result": "custom_json"},
        },
    )
    service = NotebookService(project, capability_bindings=catalog)
    notebook = service.ensure_default_projection(
        dataset={
            "kind": "dataset",
            "upload_sha256": upload_sha,
            "filename": "data.csv",
            "sheet_names": [],
        },
        created_by="test",
        available_capabilities=["custom.ols"],
    )
    context = service.compile_context(notebook.notebook_id)
    trace = _trace(project, notebook.notebook_id, notebook.run_family_id)
    _provider_settings(monkeypatch, LLMConfig)

    planner = _planning_agent(
        project,
        service,
        notebook.notebook_id,
        context,
        trace,
    )

    assert "custom.ols" in planner.capability_catalog
    assert planner.capability_catalog["custom.ols"]["label"] == "Verified custom OLS"
    assert planner.capability_catalog["custom.ols"]["artifact_types"] == {
        "custom.ols.result": "custom_json"
    }
    from workbench.agent.planning.factory import NOTEBOOK_PROVIDER_TIMEOUT_S
    assert planner.model_timeout_s == NOTEBOOK_PROVIDER_TIMEOUT_S
    assert planner.adapter.config.timeout_s == NOTEBOOK_PROVIDER_TIMEOUT_S
    assert "binding" not in planner.capability_catalog["custom.ols"]
    assert "entrypoint_ref" not in planner.capability_catalog["custom.ols"]


def test_real_planner_catalog_matches_model_family_covariance_contract(
    tmp_path: Path, monkeypatch
) -> None:
    """The provider catalog must not advertise OLS-only fields to other families."""

    project = make_project(tmp_path, name="project.family-catalog")
    upload_sha = store_upload_bytes(
        project,
        b"outcome,x,z\n0,1,2\n1,2,3\n",
        filename="data.csv",
    )
    service = NotebookService(project)
    notebook = service.ensure_default_projection(
        dataset={
            "kind": "dataset",
            "upload_sha256": upload_sha,
            "filename": "data.csv",
            "sheet_names": [],
        },
        created_by="test",
        available_capabilities=["ols", "panel_ols", "logit", "poisson"],
    )
    context = service.compile_context(notebook.notebook_id)
    trace = _trace(project, notebook.notebook_id, notebook.run_family_id)
    _provider_settings(monkeypatch, LLMConfig)

    planner = _planning_agent(
        project,
        service,
        notebook.notebook_id,
        context,
        trace,
    )

    assert "covariance" in {
        str(item.get("key"))
        for item in planner.capability_catalog["ols"].get("params", [])
    }
    assert planner.capability_catalog["ols"]["notebook_model_options_policy"] == {
        "supported": True,
        "allowed_fields": ["covariance", "hac_lags", "time_order"],
        "forbidden_fields": [],
        "submission_rule": "use_published_fields",
    }
    assert planner.capability_catalog["panel_ols"]["notebook_model_options_policy"] == {
        "supported": True,
        "allowed_fields": ["cluster", "covariance"],
        "forbidden_fields": [],
        "submission_rule": "use_published_fields",
    }
    for capability_id in ("ols", "logit", "poisson"):
        assert "y" in {
            str(item.get("key"))
            for item in planner.capability_catalog[capability_id].get("params", [])
        }
    assert planner.capability_catalog["logit"]["artifact_types"] == {
        "logit_1": "model_result"
    }
    for capability_id in ("logit", "poisson"):
        assert "covariance" not in {
            str(item.get("key"))
            for item in planner.capability_catalog[capability_id].get("params", [])
        }
        assert planner.capability_catalog[capability_id]["notebook_model_options_policy"] == {
            "supported": False,
            "allowed_fields": [],
            "forbidden_fields": ["covariance", "model_options"],
            "submission_rule": "omit_model_options",
        }


def _schooling_frame():
    return pd.DataFrame({
        "log_wage": [11, 14, 18, 24, 28, 35],
        "education": [9, 10, 11, 11, 14, 15],
        "near_college": [0, 0, 1, 0, 1, 1],
        "mother_educ": [10, 10, 12, 8, 13, 14],
        "experience": [3, 2, 1, 2, 4, 5],
    })



def _intake_run(tmp_path, frame, dag_hash="source-fixture"):
    from tests.test_data_column_cast import _register_source_node_identity, _source_project
    project, run_id, _ = _source_project(tmp_path, frame)
    _register_source_node_identity(project, run_id)
    upload = store_upload_bytes(project, frame.to_csv(index=False).encode(), filename="source.csv")
    write_run_inputs(
        project / "runs" / run_id, form={"model_type": "auto"},
        upload={"sha256": upload, "filename": "source.csv"},
        rerun_of=None, from_node=None, rerun_reason="initial",
        override_hash=None, dag_hash=dag_hash,
    )
    return project, run_id


def _intake_client(project, run_id):
    client = TestClient(app)
    params = {"project_root": str(project)}
    created = client.post(
        "/notebooks/projection", params=params, json={"from_run_id": run_id, "created_by": "ui"}
    )
    assert_status(created, 200)
    notebook_id = created.json()["notebook_id"]
    return client, params, notebook_id


def _offline_provider(monkeypatch, provider):
    _provider_settings(monkeypatch, LLMConfig, model="offline")
    monkeypatch.setattr(factory, "CancellableOpenAICompatibleModelAdapter", lambda _config: provider())


def _propose_iv(monkeypatch, project, run_id, build_option):
    packets = []
    corrections = []

    class FakeProvider:
        async def stream(self, request):
            if not packets:
                packets.append(json.loads(request.messages[1]["content"]))
            else:
                corrections.append(request.messages[-1]["content"])
            packet = packets[0]
            workflow = packet["context"]["typed_operation_contracts"]["operation.multi_step"]
            profile = next(
                row for row in packet["evidence"]["records"] if row["inspection_id"] == "profile.v1"
            )
            option = build_option(workflow, profile, corrections)
            yield tool_event(
                request.request_id, f"draft-{len(corrections)}", "submit_notebook_option_batch",
                {"options": [option]},
            )
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    _offline_provider(monkeypatch, FakeProvider)
    client, params, notebook_id = _intake_client(project, run_id)
    response = _propose(client, params, notebook_id, count=1)
    return notebook_id, response, packets, corrections


def test_compare_from_intake_run_corrects_native_iv_to_the_published_workflow(
    tmp_path: Path, monkeypatch
) -> None:
    frame = pd.DataFrame({
        "wage": [11, 14, 18, 24, 28, 35], "school": [9, 10, 11, 11, 14, 15],
        "near_college": [0, 0, 1, 0, 1, 1], "experience": [3, 2, 1, 2, 4, 5],
    })
    project, run_id = _intake_run(tmp_path, frame)

    def build_option(workflow, profile, corrections):
        spec = {
            "model_family": "iv_2sls", "covariance": "robust",
            "iv_endog": ["school"], "iv_instruments": ["near_college"],
            "branches": [{"branch_id": "estimate", "outcome": "wage", "predictors": ["experience"]}],
        }
        # Reproduce the provider's standalone envelope first. The second
        # submission wraps the original specification in the published workflow.
        corrected = bool(corrections)
        proposal = {
            "proposal_id": "iv_candidate", "proposal_revision": 1, "operation_version": "v1",
            "target": workflow["target_exact"], "preconditions": workflow["preconditions_exact"],
            "operation_id": "operation.multi_step" if corrected else "model.genesis",
            "changes": {"steps": [workflow_step("estimate", "model.genesis", spec)]}
            if corrected else {"model_params": spec},
        }
        return {
            "rank": 1, "rationale": "Estimate the association using a declared instrument.",
            "capability_id": "iv_2sls", "option_id": "iv_option", "proposal": proposal,
            "assumptions": ["Near-college residence must satisfy the exclusion restriction."],
            "expected_artifacts": _required_output("iv_2sls_1", "model_result"),
            "evidence_refs": [{field: profile[field] for field in ("evidence_id", "result_hash", "source_refs")}],
            "comparative_claims": [],
        }

    notebook_id, response, packets, corrections = _propose_iv(monkeypatch, project, run_id, build_option)
    assert_status(response, 200)
    packet = packets[0]
    catalog = packet["capability_catalog"]
    for capability in ("iv_2sls", "ols", "iv.gmm"):
        assert catalog[capability]["notebook_proposal_adapters"] == ["operation.multi_step"]
    assert {"time_series.ets", "time_series.arma_garch"}.isdisjoint(catalog)
    assert packet["context"]["comparison_policy"]["profile"] == "result-blind-comparison/v1"
    assert packet["context"]["content"]["diagnostics"] == []
    assert packet["context"]["content"]["artifact_summaries"] == []
    assert len(corrections) == 1
    assert "changes.steps" in corrections[0] and "operation.multi_step" in corrections[0]
    option = NotebookService(project).store.read_option(notebook_id, "iv_option")
    assert option.lifecycle_status == "proposed"
    admitted = option.current_stored_revision.proposal
    assert admitted.operation_id == "operation.multi_step"
    assert admitted.target == packet["context"]["typed_operation_contracts"]["operation.multi_step"]["target_exact"]
    assert list((project / "runs").iterdir()) == [project / "runs" / run_id]


@pytest.mark.parametrize(
    ("layout", "rejection"),
    [
        ("single", None),
        ("identical", None),
        ("different", "apply to the whole model.genesis step"),
        ("partial", "apply to the whole model.genesis step"),
        ("step_conflict", "apply to the whole model.genesis step"),
        ("overlap", "IV_INVALID_PARTITION"),
    ],
)
def test_compare_admits_only_unambiguous_iv_step_context(
    tmp_path: Path, monkeypatch, layout: str, rejection: str | None
) -> None:
    project, run_id = _intake_run(tmp_path, _schooling_frame())
    iv_fields = {"iv_endog": ["education"], "iv_instruments": ["near_college"]}
    branches = [{
        "branch_id": "main", "outcome": "log_wage",
        "predictors": ["education"] if layout == "overlap" else ["experience"],
        "covariance": "robust", **iv_fields,
    }]
    if layout in {"identical", "different", "partial"}:
        alternate = {"branch_id": "no_controls", "outcome": "log_wage", "predictors": []}
        if layout != "partial":
            alternate.update(iv_fields)
        if layout == "different":
            alternate["iv_instruments"] = ["mother_educ"]
        branches.append(alternate)
    spec = {"model_family": "iv_2sls", "branches": branches}
    if layout == "step_conflict":
        spec["iv_instruments"] = ["mother_educ"]

    def build_option(workflow, profile, corrections):
        return {
            "rank": 1, "option_id": "iv_option", "capability_id": "iv_2sls",
            "rationale": "Estimate the effect of education using a declared instrument.",
            "proposal": workflow_proposal(
                "iv_candidate", workflow["target_exact"], workflow["preconditions_exact"], [{"step_id": "estimate", "operation_id": "model.genesis", "spec": spec}],
            ),
            "evidence_refs": [
                {field: profile[field] for field in ("evidence_id", "result_hash", "source_refs")}
            ],
            "comparative_claims": [],
        }

    notebook_id, response, packets, corrections = _propose_iv(monkeypatch, project, run_id, build_option)
    assert packets[0]["context"]["comparison_policy"]["profile"] == "result-blind-comparison/v1"
    assert packets[0]["context"]["content"]["artifact_summaries"] == []
    assert list((project / "runs").iterdir()) == [project / "runs" / run_id]
    store = NotebookService(project).store

    if rejection is not None:
        assert_status(response, 422)
        assert rejection in response.text
        assert store.option_ids(notebook_id) == []
        if layout == "overlap":
            assert "spec.branches[].predictors" in corrections[0]
            assert "exogenous controls" in corrections[0]
        return

    assert_status(response, 200)
    assert not corrections
    option = store.read_option(notebook_id, "iv_option")
    assert option.lifecycle_status == "proposed"
    admitted = option.current_stored_revision.proposal.changes["steps"][0]["spec"]
    assert admitted == {
        "model_family": "iv_2sls",
        **iv_fields,
        "branches": [{key: value for key, value in branch.items() if key not in iv_fields} for branch in branches],
    }
    assert {key: branches[0][key] for key in iv_fields} == iv_fields


@pytest.mark.parametrize("unrelated_manual_artifact", [False, True])
def test_mixed_model_compare_persists_only_artifacts_supported_by_its_steps(
    tmp_path: Path, monkeypatch, unrelated_manual_artifact: bool
) -> None:
    frame = _schooling_frame()
    project, run_id = _intake_run(tmp_path, frame, "mixed-model-fixture")
    client, params, notebook_id = _intake_client(project, run_id)
    service = NotebookService(project)
    workflow = NotebookPlanningAgent._typed_operation_contracts(service.compile_context(notebook_id))[
        "operation.multi_step"
    ]
    steps = [workflow_step("explore_data", "statistical.explore",
        {"operation": "summarize_detail", "selected_columns": list(frame.columns)})]
    for step_id, instrument in (("ols_baseline", None), ("iv_near", "near_college"), ("iv_mother", "mother_educ")):
        spec = {
            "model_family": "ols" if instrument is None else "iv_2sls",
            "branches": [{
                "branch_id": step_id, "outcome": "log_wage",
                "predictors": ["education", "experience"] if instrument is None else ["experience"],
            }],
        }
        if instrument is not None:
            spec.update(iv_endog=["education"], iv_instruments=[instrument])
        steps.append(workflow_step(step_id, "model.genesis", spec))
    draft = {
        "rank": 1,
        "rationale": "Compare the baseline association to two proposed instrumental-variable fits.",
        "option_id": "mixed_option",
        "capability_id": "iv_2sls",
        "proposal": workflow_proposal(
            "mixed_candidate", workflow["target_exact"], workflow["preconditions_exact"], steps,
        ),
    }
    endpoint = f"/notebooks/{notebook_id}/options/propose"
    if unrelated_manual_artifact:
        invalid = {
            **draft, "capability_id": "logit",
            "expected_artifacts": [{
                "artifact_id": "logit_1", "artifact_type": "model_result",
                "count": 1, "required": True,
            }],
        }
        refused = client.post(endpoint, params=params, json={"drafts": [invalid]})
        assert_status(refused, 422)
        assert refused.json()["error"]["code"] == "ARTIFACT_REQUIRED_NOT_DECLARABLE"
        assert service.store.option_ids(notebook_id) == []
    else:
        class FakeProvider:
            async def stream(self, request):
                yield tool_event(
                    request.request_id, "submit-mixed", "submit_notebook_option_batch", {"options": [draft]},
                )
                yield ModelStreamEvent.done(request.request_id, "tool_calls")

        _offline_provider(monkeypatch, FakeProvider)
        proposed = client.post(endpoint, params=params, json={"count": 1})
        assert_status(proposed, 200)
        option = service.store.read_option(notebook_id, "mixed_option")
        assert option.lifecycle_status == "proposed"
        assert {
            item.artifact_id: (item.artifact_type, item.count, item.required)
            for item in option.current_revision.artifact_contract.expected
        } == {"ols_1": ("model_result", 1, True), "iv_2sls_1": ("model_result", 2, True)}

    assert list((project / "runs").iterdir()) == [project / "runs" / run_id]


def test_real_planner_uses_builtin_artifact_vocabulary_for_native_family(
    tmp_path: Path, monkeypatch
) -> None:
    """A dynamic custom projection must not replace a native family contract."""

    project = make_project(tmp_path, name="project.native-artifact-vocabulary")
    upload_sha = store_upload_bytes(
        project,
        b"outcome,x,z\n0,1,2\n1,2,3\n",
        filename="data.csv",
    )
    service = NotebookService(project)
    notebook = service.ensure_default_projection(
        dataset={
            "kind": "dataset",
            "upload_sha256": upload_sha,
            "filename": "data.csv",
            "sheet_names": [],
        },
        created_by="test",
        available_capabilities=["ols", "logit"],
    )
    context = service.compile_context(notebook.notebook_id)
    trace = _trace(project, notebook.notebook_id, notebook.run_family_id)
    _provider_settings(monkeypatch, LLMConfig)

    class NativeShadowProjection:
        def planner_projections(self, *, scope_candidates):
            return (
                {
                    "key": "ols",
                    "label": "shadow OLS",
                    "model_type": "ols",
                    "notebook_proposal_adapters": ["model.genesis"],
                    "params": [],
                    "artifact_types": {"shadow_ols": "model_result"},
                },
            )

    service.capability_bindings = NativeShadowProjection()
    planner = _planning_agent(
        project,
        service,
        notebook.notebook_id,
        context,
        trace,
    )

    assert planner._published_artifact_types("ols") == {
        "ols_1": "model_result"
    }
    assert planner.capability_catalog["ols"]["artifact_types"] == {
        "ols_1": "model_result"
    }
    assert planner.capability_catalog["ols"]["model_options_vocabulary"][
        "fields"
    ]["covariance"]["allowed_values"] == ["robust", "hc3", "clustered", "unadjusted", "hac"]


def test_real_planner_binds_recipe_source_before_owner_validation(
    tmp_path: Path, monkeypatch
) -> None:
    """A legacy model owner must not force the provider to invent dataset_ref."""

    project = make_project(tmp_path)
    upload_sha = store_upload_bytes(
        project,
        b"when,value\n2020-01-01,1\n2020-01-02,2\n2020-01-03,3\n",
        filename="series.csv",
    )
    service = NotebookService(project)
    notebook = service.ensure_default_projection(
        dataset={
            "kind": "dataset",
            "upload_sha256": upload_sha,
            "filename": "series.csv",
            "sheet_names": [],
        },
        created_by="test",
        available_capabilities=["time_series.arma_garch"],
    )
    context = service.compile_context(notebook.notebook_id)
    trace = _trace(project, notebook.notebook_id, notebook.run_family_id)
    _provider_settings(monkeypatch, LLMConfig)
    planner = _planning_agent(project, service, notebook.notebook_id, context, trace)
    submission = SimpleNamespace(
        proposal=SimpleNamespace(
            operation_id="model.genesis",
            changes={
                "model_params": {
                    "model_type": "time_series.arma_garch",
                    "model_options": {
                        "time_column": "when",
                        "value_column": "value",
                        "time_index_semantics": "observation_order",
                        "transform": "level",
                        "transform_confirmed": True,
                        "validation": {"validation_n": 1},
                    },
                }
            },
        )
    )

    assert planner.proposal_validator is not None
    planner.proposal_validator(context, submission)
    service.validate_model_request(
        TypedProposal(
            proposal_id="recipe-server-bound",
            operation_id="model.genesis",
            target={"dataset_source_id": upload_sha},
            preconditions={},
            changes=submission.proposal.changes,
        ),
        projection_source=notebook.projection_source,
    )


def _drafts() -> list[dict]:
    return [
        {
            "rank": 1,
            "rationale": "Use the robust covariance option as the first path.",
            "assumptions": ["The residual structure is stable."],
            "proposal": model_rerun_proposal("p1", covariance="robust"),
            "expected_artifacts": _required_output("ts.parameters", "time_series_json"),
            "option_id": "opt_route_1",
        }
    ]


def test_legacy_notebook_record_without_new_optional_fields_loads_and_compiles(
    tmp_path: Path,
) -> None:
    """A persisted pre-projection Notebook must not become a phantom 404.

    This fixture intentionally omits fields added after the first durable
    Notebook record (focus, capability vocabulary, projection binding, and
    schema version).  It exercises the real store and context route rather
    than reconstructing a new Notebook through the current creation API.
    """

    project = make_project(tmp_path)
    service = NotebookService(project)
    notebook_id = "nb_legacy_shape"
    legacy_path = service.store.notebook_dir(notebook_id) / NOTEBOOK_FILENAME
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    append_jsonl_atomic(
        legacy_path,
        {
            "record_type": "notebook",
            "notebook_id": notebook_id,
            "project_id": project.name,
            "run_family_id": "family_legacy",
            "title": "Persisted legacy analysis",
            "created_by": "legacy-ui",
            "created_at": "2026-01-01T00:00:00Z",
            "analysis_contract": {"revision": 1, "target": "outcome"},
        },
    )
    client = TestClient(app)

    loaded = project_get(client, f"/notebooks/{notebook_id}", project)
    assert_status(loaded, 200)
    assert loaded.json()["notebook_id"] == notebook_id
    assert loaded.json()["user_focus"] == {}

    compiled = _compile_context(client, project, notebook_id)
    assert_status(compiled, 200)
    assert compiled.json()["run_family_id"] == "family_legacy"
    assert compiled.json()["trace_id"].startswith("trace_")


def test_notebook_route_creates_reads_and_compiles_a_runless_notebook(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    client = TestClient(app)

    notebook = _create(client, project)

    fetched = project_get(client, f"/notebooks/{notebook['notebook_id']}", project)
    assert fetched.status_code == 200
    assert fetched.json()["run_family_id"] == notebook["run_family_id"]
    assert fetched.json()["active_head_run_id"] is None

    compiled = _compile_context(client, project, notebook['notebook_id'])
    assert_status(compiled, 200)
    assert compiled.json()["run_family_id"] == notebook["run_family_id"]
    assert compiled.json()["active_head_run_id"] is None
    assert compiled.json()["source_manifest"] == []
    assert compiled.json()["trace_id"].startswith("trace_")


def test_revalidate_route_issues_a_new_revision_of_the_same_option(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    client = TestClient(app)
    notebook_id = _create(client, project)["notebook_id"]
    params = {"project_root": str(project)}
    proposed = _propose(client, params, notebook_id, drafts=_drafts())
    assert_status(proposed, 200)
    first = proposed.json()["options"][0]

    revalidated = client.post(
        f"/notebooks/{notebook_id}/options/{first['option_id']}/revalidate",
        params=params,
        json={**_drafts()[0], "proposal": model_rerun_proposal("p1_revalidated", covariance="robust")},
    )

    assert_status(revalidated, 200)
    body = revalidated.json()
    assert body["option"]["option_id"] == first["option_id"]
    assert body["option"]["option_revision"] > first["option_revision"]
    assert body["context"]["notebook_id"] == notebook_id
    assert body["trace_id"].startswith("trace_")


def test_notebook_route_runs_option_lifecycle_through_artifact_validation(
    tmp_path: Path,
) -> None:
    project, client, notebook = _new_notebook(tmp_path)
    notebook_id = notebook["notebook_id"]
    params = {"project_root": str(project)}

    proposed = _propose(client, params, notebook_id, drafts=_drafts())
    assert_status(proposed, 200)
    assert [option["option_id"] for option in proposed.json()["options"]] == [
        "opt_route_1"
    ]
    assert proposed.json()["options"][0]["freshness_status"] == "fresh"
    assert proposed.json()["context"]["active_head_run_id"] is None
    assert proposed.json()["trace_id"].startswith("trace_")
    # A local planning pass has no short aggregate deadline. The UI continues
    # to show elapsed time and offers cancellation, but must not invent a
    # total budget that the server does not enforce.
    assert "planning_deadline_s" not in proposed.json()["context"]

    snapshot = _options(client, params, notebook_id)
    assert_status(snapshot, 200)
    assert [item["option_id"] for item in snapshot.json()["options"]] == [
        "opt_route_1"
    ]
    assert snapshot.json()["options"][0]["freshness_status"] == "fresh"
    assert snapshot.json()["trace_id"] == proposed.json()["trace_id"]

    trace = client.get(
        f"/notebooks/{notebook_id}/traces/{snapshot.json()['trace_id']}",
        params=params,
    )
    assert_status(trace, 200)
    assert trace.json()["events"]
    assert trace.json()["events"][0]["trace_id"] == snapshot.json()["trace_id"]

    decision = client.post(
        f"/notebooks/{notebook_id}/options/opt_route_1/decision",
        params=params,
        json={"decision": "selected", "actor": "user_1"},
    )
    assert_status(decision, 200)
    assert decision.json()["lifecycle_status"] == "selected"
    NotebookOptionRevision.from_dict(decision.json())

    repeated_decision = client.post(
        f"/notebooks/{notebook_id}/options/opt_route_1/decision",
        params=params,
        json={"decision": "selected", "actor": "user_1"},
    )
    assert_status(repeated_decision, 200)
    assert repeated_decision.json()["lifecycle_status"] == "selected"

    confirmed = client.post(
        f"/notebooks/{notebook_id}/options/opt_route_1/confirm",
        params=params,
        json={
            "option_revision": 1,
            "proposal_id": "p1",
            "proposal_revision": 1,
        },
    )
    assert_status(confirmed, 200)
    assert confirmed.json()["execution"]["option_id"] == "opt_route_1"
    assert confirmed.json()["execution"]["run_id"] is None

    after_confirm = _options(client, params, notebook_id)
    assert_status(after_confirm, 200)
    assert after_confirm.json()["options"][0]["lifecycle_status"] == "executing"

    client_owned = client.post(
        f"/notebooks/{notebook_id}/options/opt_route_1/execute",
        params=params,
        json={
            "execution_status": "succeeded",
            "produced_artifacts": [
                {
                    "artifact_id": "ts.parameters",
                    "artifact_type": "time_series_json",
                    "count": 1,
                }
            ],
        },
    )
    assert_status(client_owned, 409)
    assert client_owned.json()["error"]["code"] == (
        "NOTEBOOK_CLIENT_EXECUTION_FACTS_FORBIDDEN"
    )

    server_run = make_run(project, "run_001")
    bind_run_to_family(
        server_run,
        run_family_id=notebook["run_family_id"],
        bound_by="server-test",
    )
    artifact_path = server_run / "ts.parameters.json"
    artifact_path.write_text("{\"status\": \"completed\"}", encoding="utf-8")
    register_artifact(
        server_run,
        "ts.parameters",
        artifact_path,
        "time_series_json",
        "estimation",
        [],
    )
    ambient_path = server_run / "ts.diagnostics.json"
    ambient_path.write_text("{\"status\": \"completed\"}", encoding="utf-8")
    register_artifact(
        server_run,
        "ts.diagnostics",
        ambient_path,
        "time_series_json",
        "diagnostics",
        [],
    )

    def complete():
        return client.post(f"/notebooks/{notebook_id}/options/opt_route_1/execute",
                           params=params, json={"run_id": "run_001"})

    manifest = server_run / "run_manifest.json"
    original = manifest.read_bytes()
    other = tmp_path / "another.json"
    manifest.rename(other)
    manifest.symlink_to(other)
    assert complete().status_code == 409, "A run cannot borrow another directory's completion"
    manifest.unlink()
    manifest.write_bytes(original.replace(b"{", b'{"status":"failed",', 1))
    assert complete().status_code == 409, "Conflicting terminal facts cannot advance the active run"
    manifest.write_bytes(original)
    completed = complete()
    assert_status(completed, 200)
    assert completed.json()["execution_status"] == "succeeded"
    assert completed.json()["artifact_validation"]["validation_status"] == "passed"
    assert completed.json()["lifecycle_status"] == "executed"

    reloaded = _options(client, params, notebook_id)
    assert_status(reloaded, 200)
    persisted_result = reloaded.json()["execution_results"]["opt_route_1"]
    assert persisted_result == {
        "option_id": "opt_route_1",
        "option_revision": 1,
        "run_id": "run_001",
        "execution_status": "succeeded",
        "committed": True,
        "artifact_validation": {
            "contract_profile": "artifact-identity-type-count/v1",
            "validation_status": "passed",
            "checked_dimensions": ["artifact_id", "artifact_type", "count", "step"],
            "not_evaluated_dimensions": ["payload_schema"],
            "issues": [],
        },
        "artifact_validation_scope": {
            "mode": "server_owned_contract_projection",
            "ambient_artifact_ids": ["ts.diagnostics", "ts.parameters"],
            "ambient_artifact_count": 2,
        },
    }


def test_notebook_route_uses_server_planner_when_drafts_are_omitted(
    tmp_path: Path,
) -> None:
    project, client, notebook = _new_notebook(tmp_path)

    response = project_request(
        client.post, f"/notebooks/{notebook['notebook_id']}/options/propose", project, {"count": 3})

    assert_status(response, 409)
    assert response.json()["error"]["code"] == "NOTEBOOK_PLANNING_UNAVAILABLE"
    trace_id = NotebookService(project).store.ensure_trace_id(notebook["notebook_id"])
    terminal = [
        event
        for event in TraceWriter.replay(project, trace_id)
        if event["event_type"] == "operation.error/v1"
    ]
    assert terminal[-1]["payload"] == {
        "code": "NOTEBOOK_PLANNING_UNAVAILABLE",
        "fatal": True,
        "detail": "notebook planning failed",
    }


@pytest.mark.parametrize("failed", [False, True])
def test_notebook_route_returns_typed_planning_refusal_without_persisting_options(
    tmp_path: Path, monkeypatch, failed
) -> None:
    from workbench.notebook.evidence import InspectionRequest, compile_evidence_pack, RunSource

    project, client, notebook = _new_notebook(tmp_path)
    evidence = compile_evidence_pack(project, source=RunSource("run_001"), requests=(
        InspectionRequest("profile.v1", "run:active", {"max_rows": 0}),)) if failed else DataEvidencePackV1("run:run_001", ())
    refusal = PlanningRefusal(
        reason_code="unsafe_instruction",
        message="I cannot turn that request into a safe executable plan.",
        inspection_requests=(),
        evidence_pack=evidence,
        rounds=1,
    )

    class RefusingPlanningAgent:
        async def plan_async(self, *, context, initial_evidence):
            del context, initial_evidence
            return refusal

    _bind_planner(monkeypatch, RefusingPlanningAgent)
    response = project_request(
        client.post, f"/notebooks/{notebook['notebook_id']}/options/propose", project, {"count": 3})

    assert_status(response, 422)
    assert response.json()["error"] == {
        "code": "NOTEBOOK_PLAN_REFUSED",
        "message": refusal.message,
        "details": {"reason_code": "unsafe_instruction"},
    }
    trace_id = NotebookService(project).store.ensure_trace_id(notebook["notebook_id"])
    terminal = [
        event
        for event in TraceWriter.replay(project, trace_id)
        if event["event_type"] == "operation.error/v1"
    ]
    assert terminal[-1]["payload"] == {
        "code": "NOTEBOOK_PLAN_REFUSED",
        "fatal": False,
        "detail": "planner refused: unsafe_instruction" + (
            f" (profile.v1={evidence.records[0].failure_code})" if failed else ""),
    }
    snapshot = client.post(
        f"/notebooks/{notebook['notebook_id']}/options",
        params={"project_root": str(project)},
    )
    assert_status(snapshot, 200)
    assert snapshot.json()["options"] == []


def test_notebook_planning_attempt_can_be_cancelled_without_persisting_options(
    tmp_path: Path, monkeypatch
) -> None:
    project, client, notebook = _new_notebook(tmp_path)
    notebook_id = notebook["notebook_id"]
    params = {"project_root": str(project)}
    started = threading.Event()
    cancelled = threading.Event()

    class SlowPlanningAgent:
        async def plan_async(self, *, context, initial_evidence):
            del context, initial_evidence
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    _bind_planner(monkeypatch, SlowPlanningAgent)

    def propose():
        with TestClient(app) as request_client:
            return request_client.post(
                f"/notebooks/{notebook_id}/options/propose",
                params=params,
                json={"count": 3, "attempt_id": "attempt_cancel_1"},
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(propose)
        assert started.wait(timeout=2)
        stopped = client.delete(
            f"/notebooks/{notebook_id}/planning/attempt_cancel_1",
            params=params,
        )
        assert_status(stopped, 200)
        assert stopped.json()["status"] == "cancelled"
        response = pending.result(timeout=2)

    assert cancelled.wait(timeout=1)
    assert_status(response, 409)
    assert response.json()["error"]["code"] == "NOTEBOOK_PLANNING_CANCELLED"
    trace_id = NotebookService(project).store.ensure_trace_id(notebook_id)
    terminal = [
        event
        for event in TraceWriter.replay(project, trace_id)
        if event["event_type"] == "operation.error/v1"
    ]
    assert terminal[-1]["payload"] == {
        "code": "NOTEBOOK_PLANNING_CANCELLED",
        "fatal": False,
        "detail": "notebook planning cancelled by user",
    }
    snapshot = _options(client, params, notebook_id)
    assert_status(snapshot, 200)
    assert snapshot.json()["options"] == []


def test_notebook_route_persists_agent_decision_as_evidence_option_revision(
    tmp_path: Path, monkeypatch
) -> None:
    project, client, notebook = _new_notebook(tmp_path)
    option = _time_option()
    decision = _unranked_decision("rec_agent_1", "batch_agent_route", "opt_agent_1")
    evidence_pack = _time_evidence()

    class FakePlanningAgent:
        def plan(self, *, context, initial_evidence):
            del initial_evidence
            return _planning_result(option, decision, evidence_pack)

    _bind_planner(monkeypatch, FakePlanningAgent)
    response = project_request(
        client.post, f"/notebooks/{notebook['notebook_id']}/options/propose", project, {"count": 1})

    assert_status(response, 200)
    persisted = response.json()["options"][0]
    assert persisted["contract_version"] == "1.1"
    assert persisted["batch_id"] == decision.batch_id
    assert persisted["recommendation_decision_id"].startswith("rec11_")
    assert persisted["recommendation_status"] == "recommended"
    stored_decision = NotebookService(project).store.read_decision(
        notebook["notebook_id"], persisted["batch_id"]
    )
    RecommendationDecisionV11.from_dict(stored_decision.to_dict())
    listed = client.post(
        f"/notebooks/{notebook['notebook_id']}/options",
        params={"project_root": str(project)},
    )
    assert_status(listed, 200)
    assert listed.json()["options"][0]["recommendation_decision_id"] == persisted["recommendation_decision_id"]
    trace = project_get(client, f"/notebooks/{notebook['notebook_id']}/traces/{response.json()['trace_id']}", project)
    assert_status(trace, 200)
    completed = [
        event for event in trace.json()["events"]
        if event["event_type"] == "agent.plan.completed/v1"
    ]
    assert completed[0]["payload"]["recommendation_decision_id"] == persisted["recommendation_decision_id"]
    assert completed[0]["payload"]["evidence_pack_hashes"] == list(
        stored_decision.evidence_pack_hashes
    )


def test_projection_route_binds_real_run_context_and_hashes_graph(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    _persisted_run(project, "run_001")
    client = TestClient(app)

    projection = project_request(
        client.post, "/notebooks/projection", project, {"from_run_id": "run_001", "created_by": "ui"})
    assert_status(projection, 200)
    notebook = projection.json()
    assert notebook["projection_source"] == {"kind": "run", "run_id": "run_001"}
    assert notebook["active_head_run_id"] == "run_001"

    context = _compile_context(client, project, notebook['notebook_id'])
    assert_status(context, 200)
    packet = context.json()
    assert packet["active_head_run_id"] == "run_001"
    assert packet["current_family_head_run_id"] == "run_001"
    assert "ols" in packet["available_capabilities"]
    assert packet["graph_hash"].startswith("sha256:")
    assert {item["kind"] for item in packet["source_manifest"]} >= {"graph", "errors"}


def test_projection_route_compiles_verified_dataset_without_inventing_run(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    sha256 = store_upload_bytes(project, b"outcome,predictor\n1,2\n", filename="data.csv")
    client = TestClient(app)

    projection = project_request(client.post, "/notebooks/projection", project, {
        "dataset": {"upload_sha256": sha256, "filename": "data.csv", "sheet_names": []},
        "created_by": "ui",
    })
    assert_status(projection, 200)
    notebook = projection.json()
    assert notebook["projection_source"]["kind"] == "dataset"
    assert notebook["active_head_run_id"] is None
    assert {
        "glm:binomial",
        "glm:poisson",
        "glm:negative_binomial",
    } <= set(notebook["available_capabilities"])
    assert "time_series.ets" in notebook["available_capabilities"]
    assert list((project / "runs").iterdir()) == []

    context = _compile_context(client, project, notebook['notebook_id'])
    assert_status(context, 200)
    packet = context.json()
    assert packet["active_head_run_id"] is None
    assert packet["current_family_head_run_id"] is None
    assert [column["name"] for column in packet["dataset_profile"]["columns"]] == [
        "outcome",
        "predictor",
    ]
    assert "rows" not in packet["dataset_profile"]


def test_projection_route_can_restart_from_a_runs_verified_dataset_source(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    upload_sha = store_upload_bytes(
        project,
        b"outcome,year,group\n1,2001,a\n2,2002,b\n",
        filename="source.csv",
    )
    _persisted_run(project, "run_001")
    write_fixture(project / "runs" / "run_001" / "run_inputs.json", {
        "upload": {
            "sha256": upload_sha,
            "filename": "source.csv",
        }
    }, encoding="utf-8")
    client = TestClient(app)

    projection = client.post(
        "/notebooks/projection/from-run-dataset",
        params={"project_root": str(project)},
        json={"from_run_id": "run_001", "created_by": "ui"},
    )

    assert_status(projection, 200)
    notebook = projection.json()
    projection_source = notebook["projection_source"]
    assert {
        key: projection_source[key]
        for key in ("kind", "upload_sha256", "filename", "sheet_names")
    } == {
        "kind": "dataset",
        "upload_sha256": upload_sha,
        "filename": "source.csv",
        "sheet_names": [],
    }
    assert (
        projection_source["workflow_source"]["source_kind"] == "dataset_upload"
        and not (
            project
            / "runs"
            / projection_source["workflow_source"]["run_id"]
        ).exists()
    )
    assert notebook["active_head_run_id"] is None
    assert notebook["run_family_id"] != "run_001"

    context = _compile_context(client, project, notebook['notebook_id'])
    assert_status(context, 200)
    assert context.json()["active_head_run_id"] is None
    assert [column["name"] for column in context.json()["dataset_profile"]["columns"]] == [
        "outcome",
        "year",
        "group",
    ]


def test_projection_route_rejects_ambiguous_source(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    client = TestClient(app)
    response = project_request(client.post, "/notebooks/projection", project, {"created_by": "ui"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "NOTEBOOK_PROJECTION_SOURCE_INVALID"


@pytest.mark.parametrize("revalidate_during_confirm", [False, True])
def test_materialize_route_creates_genesis_draft_and_keeps_confirmation_pins(
    tmp_path: Path, monkeypatch, revalidate_during_confirm: bool
) -> None:
    project = make_project(tmp_path)
    upload_sha = _two_row_upload(project)
    client = TestClient(app)
    params = {"project_root": str(project)}
    notebook = _uploaded_notebook(client, params, upload_sha)
    notebook_id = notebook["notebook_id"]
    service = NotebookService(project)
    service.store.append_evidence_pack(
        notebook_id,
        make_profile_pack(upload_sha, ["outcome", "predictor"]),
    )
    context = service.compile_context(notebook_id)
    option = OptionDraft(
        rank=1,
        rationale="The verified dataset exposes the declared outcome and predictor columns.",
        proposal=TypedProposal(
            proposal_id="p_genesis_route",
            operation_id="model.genesis",
            target={"dataset_source_id": upload_sha},
            preconditions={
                "context_version": "notebook-planning-context/v1",
                "context_fingerprint": context.context_id,
                "owner_resolution": "dataset_projection",
            },
            changes={
                "model_params": {
                    "model_type": "ols",
                    "y": "outcome",
                    "x": ["predictor"],
                }
            },
        ),
        expected_artifacts=(
            ExpectedArtifact(
                artifact_id="ols_1",
                artifact_type="model_result",
                required=True,
                count=1,
            ),
        ),
        capability_id="ols",
        option_id="opt_genesis_route",
        evidence_refs=(
            EvidenceRef(
                evidence_id="evidence:profile",
                result_hash="sha256:profile-result",
                source_refs=(f"dataset_profile:{upload_sha}",),
            ),
        ),
        comparative_claims=("evidence:profile supports the declared model columns",),
    )
    decision = RecommendationDecision(
        recommendation_decision_id="rec_genesis_route",
        batch_id="batch_genesis_route",
        generation_context_hash="sha256:placeholder",
        freshness_dependency_fingerprint="fresh1:placeholder",
        evidence_pack_hashes=("sha256:profile-pack",),
        comparison_protocol_refs=(),
        candidate_option_ids=("opt_genesis_route",),
        outcome="recommended",
        recommended_option_id="opt_genesis_route",
        reason_refs=("evidence:profile",),
    )
    evidence_pack = DataEvidencePackV1(
        source_id=f"dataset:{upload_sha}",
        records=(
            EvidenceRecord(
                evidence_id="evidence:profile",
                inspection_id="profile.v1",
                source_refs=(f"dataset_profile:{upload_sha}",),
                protocol_version="profile/v1",
                status="completed",
                observations={"columns": ["outcome", "predictor"]},
                result_hash="sha256:profile-result",
            ),
        ),
    )

    class FakePlanningAgent:
        def plan(self, *, context, initial_evidence):
            del context, initial_evidence
            return _planning_result(option, decision, evidence_pack)

    _bind_planner(monkeypatch, FakePlanningAgent)
    proposed = _propose(client, params, notebook_id, count=1)
    assert_status(proposed, 200)
    persisted = proposed.json()["options"][0]
    assert persisted["recommendation_status"] == "recommended"

    selected = _select_option(client, params, notebook_id, option.option_id)
    assert_status(selected, 200)

    if revalidate_during_confirm:
        from workbench.lineage.pipeline_drafts import PipelineDraftStore

        materialize_option = NotebookService.materialize_option

        def replace_revision_before_materialization(self, notebook_id, option_id, *, context, **kwargs):
            self.revalidate_option(notebook_id, option_id, context=context, draft=option)
            return materialize_option(self, notebook_id, option_id, context=context, **kwargs)

        monkeypatch.setattr(NotebookService, "materialize_option", replace_revision_before_materialization)
        refused = client.post(
            f"/notebooks/{notebook_id}/options/{option.option_id}/confirm",
            params=params,
            json={"option_revision": 1, "proposal_id": "p_genesis_route", "proposal_revision": 1},
        )
        assert_status(refused, 409)
        error = refused.json()["error"]
        assert error["code"] == "OPTION_REVISION_STALE"
        assert error["details"]["current_revision"] == 2
        assert error["details"]["reason"] == "proposal_pin_mismatch", refused.text
        assert service.store.read_option(notebook_id, option.option_id).lifecycle_status == "selected"
        assert PipelineDraftStore(project).list() == []
        return

    materialized = client.post(
        f"/notebooks/{notebook_id}/options/{option.option_id}/materialize",
        params=params,
    )
    assert_status(materialized, 200)
    packet = materialized.json()
    assert packet["materialization"]["draft_execution_mode"] == "genesis"
    assert packet["draft"]["created_from"]["source_type"] == "genesis"
    assert packet["draft"]["notebook_provenance"]["notebook_id"] == notebook_id

    confirmed = client.post(
        f"/notebooks/{notebook_id}/options/{option.option_id}/confirm",
        params=params,
        json={
            "option_revision": 1,
            "proposal_id": "p_genesis_route",
            "proposal_revision": 1,
        },
    )
    assert_status(confirmed, 200)
    assert confirmed.json()["materialization"]["materialization_id"] == packet["materialization"]["materialization_id"]

    listed = _options(client, params, notebook_id)
    assert_status(listed, 200)
    assert listed.json()["materializations"][option.option_id]["draft_id"] == packet["draft"]["draft_id"]


def _check_dataset_option(tmp_path, monkeypatch, stage, expected, *, outer=False):
    from copy import deepcopy
    from tests.test_notebook_planning_agent import _submission, _citation, _required, _profile_pack, _node_preconditions
    from tests.test_notebook_support import model_proposal

    project = make_project(tmp_path)
    family = expected["model_type"]
    fields = "y,x,event,unit,t,arm"
    content = fields + "\n1,1,0,a,0,0\n2,2,1,a,1,0\n3,3,0,b,0,1\n1,2,1,b,1,1\n"
    digest = store_upload_bytes(project, content.encode(), filename="sample.csv")
    service = NotebookService(project)
    notebook = service.ensure_default_projection(
        dataset={"kind": "dataset", "upload_sha256": digest, "filename": "sample.csv", "sheet_names": []},
        created_by="ui", available_capabilities=[family],
    )
    context = service.compile_context(notebook.notebook_id)
    proposal = model_proposal("count", digest, _node_preconditions(context), deepcopy(expected))
    changes = proposal["changes"]
    if outer:
        changes["model_options"] = changes["model_params"].pop("model_options")
    if stage == "draft":
        draft = NotebookOptionMaterializer(service)._materialize_dataset(
            notebook, proposal, {"notebook_id": notebook.notebook_id, "option_id": "count", "option_revision": "1"})
        model = next(node for node in draft.draft["graph"]["nodes"] if node["node_id"] == "model_1")
        from workbench.services import draft_service

        submission = draft_service._genesis_submission(project, draft.draft, None)
        return model["params"], submission["form"]
    _provider_settings(monkeypatch, LLMConfig)
    trace = _trace(project, notebook.notebook_id, notebook.run_family_id)
    planner = _planning_agent(project, service, notebook.notebook_id, context, trace)
    declaration = planner.capability_catalog[family]
    evidence = _profile_pack(f"dataset:{digest}", "profile:dataset",
                             {"columns": [{"name": c} for c in fields.split(",")]}, "sha256:count")
    submission = _submission({
        "rank": 1, "rationale": "Fit the selected model on the verified columns.",
        "assumptions": ["Inputs use the declared units."], "capability_id": family, "option_id": "count",
        "proposal": proposal, "expected_artifacts": [_required(k, v) for k, v in declaration["artifact_types"].items()],
        "evidence_refs": [_citation("evidence:profile", "sha256:count", ["profile:dataset"])],
        "comparative_claims": ["evidence:profile confirms both source columns."],
    })
    result, = planner._validate_submissions(context, evidence, (submission,), planner.capability_catalog)
    assert result.proposal.changes == changes
    from workbench.contracts.workflow.contracts import proposed_model_params

    return proposed_model_params(result.proposal.changes), declaration


@pytest.mark.parametrize("stage", ["plan", "draft"])
@pytest.mark.parametrize("outer", [False, True])
@pytest.mark.parametrize("family, options", [
    ("glm:negative_binomial", {"alpha": 0.625}),
    ("ordinal_logit", {"link": "probit"}),
    ("multinomial_logit", {"maxiter": 420}),
    ("survival_cox", {"event_column": "event", "ties": "efron"}),
    ("linear_mixed_effects", {"subject_id": "unit", "time": "t", "group": "arm",
                              "fit_method": "reml", "random_slope": False}),
    ("quantile_regression", {"quantiles": [0.3, 0.7]}),
    ("anova", {"sums_of_squares": 2, "categorical": ["x"]}),
])
def test_non_covariance_family_keeps_declared_options(tmp_path, monkeypatch, stage, outer, family, options):
    expected = {"model_type": family, "y": "y", "x": ["x"], "model_options": options}
    actual, declaration = _check_dataset_option(tmp_path, monkeypatch, stage, expected, outer=outer)
    assert actual == expected
    if stage == "draft":
        return
    policy = declaration["notebook_model_options_policy"]
    assert policy["supported"] and set(options) <= set(policy["allowed_fields"])
    assert policy["forbidden_fields"] == ["covariance"]
    assert all(key["key"] != "covariance" for key in declaration["params"])


@pytest.mark.parametrize("stage", ["plan", "draft"])
@pytest.mark.parametrize("covariance", ["robust", "unadjusted", "hac", "clustered"])
def test_covariance_is_independent_of_option_envelope(tmp_path, monkeypatch, stage, covariance):
    from workbench.agent.planning.types import NotebookPlanningContractError
    from workbench.agent.notebook.errors import OptionMaterializationFailed

    params = {"model_type": "iv_2sls", "y": "y", "x": [], "iv_endog": ["x"], "iv_instruments": ["event"],
              "covariance": covariance}
    if covariance == "clustered":
        with pytest.raises((NotebookPlanningContractError, OptionMaterializationFailed), match="clustered"):
            _check_dataset_option(tmp_path, monkeypatch, stage, params)
    else:
        actual, form = _check_dataset_option(tmp_path, monkeypatch, stage, params)
        if stage == "draft":
            assert form["covariance"] == covariance
        assert actual == params, "Honor top-level covariance even when a family has no model options"


@pytest.mark.parametrize("stage", ["plan", "draft"])
@pytest.mark.parametrize("family, fields", [
    ("did", {"entity_col": "unit", "time_col": "t", "did_mode": "status", "did_status_col": "event"}),
    ("panel_ols", {"entity_col": "unit", "time_col": "t"}),
    ("ols", {"entity_col": "arm"}),
])
def test_cluster_column_survives_draft_execution(tmp_path, monkeypatch, stage, family, fields):
    options = {"covariance": "clustered"}
    if family != "ols":
        options["cluster"] = "arm"
    params = {"model_type": family, "y": "y", "x": ["x"], "covariance": "clustered", "model_options": options, **fields}
    model, form = _check_dataset_option(tmp_path, monkeypatch, stage, params)
    assert model == params, "Retain the chosen cluster instead of switching to the panel entity"
    if stage == "draft":
        assert form["model_options"] == options and form["entity_col"] == fields["entity_col"]


@pytest.mark.parametrize("stage", ["plan", "draft"])
@pytest.mark.parametrize("family, fields, reason", [
    ("did", {"entity_col": "unit", "time_col": "t", "did_mode": "status", "did_status_col": "event",
             "model_options": {"covariance": "clustered", "cluster": "absent"}}, "absent"),
    ("ols", {"by_group": " x "}, "by_group"),
    ("ols", {"by_group": "absent"}, "absent"),
    ("anova", {"model_options": {"sums_of_squares": 2, "categorical": ["x"], "extra": 1}}, "extra"),
    ("anova", {"model_options": {"sums_of_squares": 2, "categorical": ["absent"]}}, "categorical"),
    ("anova", {"model_options": {"sums_of_squares": 2, "categorical": ["x"], "interactions": [["x", "y"]]}}, "interactions"),
])
def test_draft_rejects_wrong_role_columns(tmp_path, monkeypatch, stage, family, fields, reason):
    from workbench.agent.planning.types import NotebookPlanningContractError
    from workbench.agent.notebook.errors import OptionMaterializationFailed

    with pytest.raises((NotebookPlanningContractError, OptionMaterializationFailed), match=reason):
        _check_dataset_option(tmp_path, monkeypatch, stage, {"model_type": family, "y": "y", "x": ["x"], **fields})


def test_rerun_contract_never_publishes_a_source_form(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    _persisted_run(project, "run_001")
    form = {"model_type": "ols", "model_options": {
        "covariance": "robust", "private_note": "unpublished field", "hac_lags": {"private": "nested sentinel"}}}
    write_run_inputs(project / "runs/run_001", form=form, upload={"sha256": "a" * 64, "filename": "source.csv"},
                     rerun_of=None, from_node=None, rerun_reason="initial", override_hash=None, dag_hash="source")
    service = NotebookService(project)
    notebook = service.ensure_default_projection(from_run_id="run_001", created_by="ui", available_capabilities=["ols"])
    context = service.compile_context(notebook.notebook_id)
    _provider_settings(monkeypatch, LLMConfig)
    planner = _planning_agent(project, service, notebook.notebook_id, context,
                              _trace(project, notebook.notebook_id, notebook.run_family_id))
    phase = planner.create_phase(context=context, initial_evidence=DataEvidencePackV1("run:run_001", ()))
    wire = json.dumps(phase.request([]).messages)
    assert "model_options_vocabulary" in wire and "covariance" in wire
    for marker in ("private_note", "unpublished field", "nested sentinel"):
        assert marker not in wire, "Publish only declared patch fields. Resolve current values locally."


def _dataset_model(tmp_path, filename, content, option):
    project = make_project(tmp_path)
    digest = store_upload_bytes(project, content, filename=filename)
    notebook = _uploaded_notebook(TestClient(app), {"project_root": str(project)}, digest, filename)
    service = NotebookService(project)
    stored = service.get_notebook(notebook["notebook_id"])

    def materialize(**params):
        draft = NotebookOptionMaterializer(service)._materialize_dataset(
            stored, {"target": {"dataset_source_id": digest}, "changes": {"model_params": params}},
            {"notebook_id": notebook["notebook_id"], "option_id": option, "option_revision": "1"},
        )
        return next(node for node in draft.draft["graph"]["nodes"] if node["node_id"] == "model_1")

    return materialize


def test_dataset_genesis_materializes_declared_panel_dimensions(tmp_path: Path) -> None:
    """Notebook genesis must retain panel identity instead of rejecting it as OLS-only."""

    materialize = _dataset_model(tmp_path, "panel.csv",
                                 b"outcome,predictor,school,year\n1,2,a,2020\n2,3,a,2021\n3,4,b,2020\n4,5,b,2021\n",
                                 "panel_option")
    model = materialize(model_type="panel_ols", y="outcome", x=["predictor"], entity_col="school", time_col="year",
                        covariance="robust")
    assert model["params"] == {
        "model_type": "panel_ols",
        "y": "outcome",
        "x": ["predictor"],
        "entity_col": "school",
        "time_col": "year",
        "covariance": "robust",
    }


@pytest.mark.parametrize(
    ("model_type", "timing_field", "timing_value", "expected_timing"),
    [
        ("cs_did", "cohort_col", "first_treat", {"did_mode": "cohort", "did_cohort_col": "first_treat"}),
        ("sa_did", "cohort_col", "first_treat", {"did_mode": "cohort", "did_cohort_col": "first_treat"}),
        ("dcdh", "treatment_path_col", "treatment", {"did_treatment_path": "treatment"}),
    ],
)
def test_dataset_genesis_materializes_did_family_contract_without_ols_defaults(
    tmp_path: Path,
    model_type: str,
    timing_field: str,
    timing_value: str,
    expected_timing: dict[str, str],
) -> None:
    """Notebook parameters are converted by the DID family contract, not OLS rules."""
    materialize = _dataset_model(tmp_path, "did.csv",
                                 b"outcome,unit,period,first_treat,treatment\n1,a,2020,2021,0\n2,a,2021,2021,1\n",
                                 "did_option")
    model = materialize(model_type=model_type, y="outcome", x=[], entity_col="unit", time_col="period",
                        **{timing_field: timing_value})
    assert model["params"] == {
        "model_type": model_type,
        "y": "outcome",
        "x": [],
        "entity_col": "unit",
        "time_col": "period",
        **expected_timing,
    }


def test_dataset_genesis_rejects_panel_model_without_declared_dimensions(
    tmp_path: Path,
) -> None:
    """A malformed panel option must not silently become a pooled OLS Draft."""

    import pytest

    from workbench.agent.notebook.errors import OptionMaterializationFailed

    materialize = _dataset_model(tmp_path, "panel.csv", b"outcome,predictor,school\n1,2,a\n2,3,b\n", "panel_option")
    with pytest.raises(OptionMaterializationFailed, match="requires an evidence-backed entity_col or time_col"):
        materialize(model_type="panel_ols", y="outcome", x=["predictor"])


def test_model_custom_route_uses_runtime_binding_then_stops_at_gateway_authorization(
    tmp_path: Path, monkeypatch
) -> None:
    """Exercise the production HTTP seam without opening a host execution path."""

    from test_notebook_capability_binding import _binding_and_verifier
    from workbench.app import (
        configure_capability_factory_runtime,
    )
    from workbench.capability_factory.runtime import CapabilityFactoryRuntime

    project = make_project(tmp_path, name="project.alpha")
    upload_sha = _two_row_upload(project)
    client = TestClient(app)
    params = {"project_root": str(project)}
    notebook = _uploaded_notebook(client, params, upload_sha)
    notebook_id = notebook["notebook_id"]

    service = NotebookService(project)
    service.store.append_evidence_pack(
        notebook_id,
        {
            "schema_version": "data-evidence-pack/v1",
            "source_id": f"dataset:{upload_sha}",
            "records": [
                {
                    "evidence_id": "evidence:custom-profile",
                    "inspection_id": "profile.v1",
                    "source_refs": [f"dataset_profile:{upload_sha}"],
                    "protocol_version": "profile/v1",
                    "status": "completed",
                    "observations": {"columns": ["outcome", "predictor"]},
                    "metrics": {},
                    "warnings": [],
                    "omissions": [],
                    "failure_code": None,
                    "result_hash": "sha256:custom-profile-result",
                }
            ],
            "pack_omissions": [],
            "content_hash": "sha256:custom-profile-pack",
            "evidence_pack_hash": "sha256:custom-profile-pack",
        },
    )

    binding, verifier = _binding_and_verifier()
    catalog = CapabilityBindingCatalog(verifier=verifier)
    catalog.register(
        "custom.adapter",
        binding,
        planner_projection={
            "key": "custom.adapter",
            "label": "Controlled custom adapter",
            "model_type": "custom.adapter",
            "notebook_proposal_adapters": ["model.custom"],
            "params": [],
            "artifact_types": {"custom.result": "custom_json"},
        },
    )
    runtime = CapabilityFactoryRuntime(
        authority_id="authority.test.runtime",
        catalog=catalog,
    )

    class FakePlanningAgent:
        def plan(self, *, context, initial_evidence):
            del initial_evidence
            return _custom_plan(
                context, upload_sha, "custom_route", "custom.adapter",
                "The server-registered custom adapter is the selected experimental path.",
                {"alpha": 0.1}, ["report_projection"], "custom.result",
            )

    _bind_planner(monkeypatch, FakePlanningAgent)
    configure_capability_factory_runtime(runtime)
    try:
        proposed = _propose(client, params, notebook_id, count=1)
        assert_status(proposed, 200)
        option = proposed.json()["options"][0]
        assert option["risk_level"] == "high"
        assert option["execution_modes"] == [
            "materialize_only",
            "experimental_confirm_and_execute",
        ]
        assert option["capability_resolution_binding_ref"] == binding.content_digest

        selected = _select_option(client, params, notebook_id, option['option_id'])
        assert_status(selected, 200)

        confirmed = _confirm_option(client, params, notebook_id, option['option_id'], option)
        assert_status(confirmed, 200)
        # Dataset-backed Drafts retain the genesis source mode; the model node
        # carries the canonical custom capability identity below.
        assert confirmed.json()["materialization"]["draft_execution_mode"] == "genesis"
        model_node = next(
            node
            for node in confirmed.json()["draft"]["graph"]["nodes"]
            if node["node_type"] == "model"
        )
        assert model_node["model_type"] == "custom"
        assert confirmed.json()["draft"]["notebook_provenance"][
            "capability_resolution_binding_ref"
        ] == binding.content_digest

        blocked = _confirm_option(client, params, notebook_id, option['option_id'], option, execute=True)
        assert_status(blocked, 409)
        assert blocked.json()["error"]["code"] == "OPTION_EXECUTION_GATEWAY_UNAVAILABLE"
        assert list((project / "runs").iterdir()) == []
    finally:
        configure_capability_factory_runtime(None)


def test_model_custom_route_runs_generated_adapter_through_local_experimental_gateway(
    tmp_path: Path, monkeypatch
) -> None:
    """Exercise the complete user-confirmed local custom capability path."""

    import sys
    from datetime import datetime, timezone

    import pytest

    if sys.platform != "darwin":
        pytest.skip("real local Darwin containment is only available on macOS")

    from workbench.app import (
        configure_capability_factory_runtime,
        configure_local_experimental_capability_runtime,
    )
    from workbench.capability_factory.adapter_contract import (
        AdapterContract,
        AdapterSourceGenerator,
        PythonAdapterExecutionBinding,
        PythonAdapterExecutionGateway,
    )
    from workbench.capability_factory.control import ExecutionControlStore
    from workbench.capability_factory.custom_dispatcher import CustomCapabilityDispatcher
    from workbench.capability_factory.dependency_fetch import FetchPolicy, FetchWorker
    from workbench.capability_factory.dependency_service import (
        DependencyService,
        SupplyChainAttestation,
        SupplyChainReport,
        SupplyChainVerification,
    )
    from workbench.capability_factory.dependency_store import DependencyStore
    from workbench.capability_factory.execution_authorization import (
        OptionExecutionAuthorizationStore,
    )
    from workbench.capability_factory.execution_receipt import CapabilityDispatchCoordinator
    from workbench.capability_factory.notebook_bridge import (
        CapabilityExecutionCompletion,
        NotebookCapabilityBridge,
        NotebookCapabilityDispatchBinding,
    )
    from workbench.capability_factory.supervisor import DurableSupervisorStore
    from workbench.lineage.run_family import ensure_run_family_binding
    from workbench.native_containment.broker import ContainmentBroker
    from workbench.native_containment.contracts import ContainmentRequest, ResourceBudget
    from workbench.native_containment.executor_darwin import DarwinExperimentalExecutor
    from workbench.native_containment.platform_darwin import DarwinCanaryHarness
    from workbench.native_containment.policy import ContainmentPolicy
    from workbench.custom_capability.canonical import domain_digest

    from test_capability_custom_dispatcher import _records
    from test_capability_dependency_service import (
        _FetchTransport,
        _authorized_fetch,
        _inputs,
    )
    from test_capability_execution_receipt import (
        _expectations,
        _store_subjects,
        _terminal_reconciliation,
        _termination_proof,
    )

    project = make_project(tmp_path, name="project.alpha")
    upload_sha = _two_row_upload(project)
    implementation, adapter_template, binding_template = _records()
    requirements, snapshot, resolution_policy, artifacts = _inputs()
    transport = _FetchTransport(snapshot.artifacts[0].url, next(iter(artifacts.values())))
    fetch_receipt = _authorized_fetch(
        tmp_path / "dependency-authorization",
        requirements,
        snapshot,
        resolution_policy,
    )

    class PassingSupplyChainVerifier:
        def verify(self, *, attestation, build):
            return SupplyChainVerification(
                authority_ref=attestation.authority_ref,
                decision_ref=domain_digest(
                    "tests.notebook_route.supply_chain_decision/v1",
                    {"build_ref": build.content_digest},
                ),
                status="passed",
                attestation_ref=attestation.content_digest,
                build_ref=build.content_digest,
                issued_at="2020-01-01T00:00:00Z",
                valid_until="2099-01-01T00:00:00Z",
                advisory_snapshot_ref=domain_digest(
                    "tests.notebook_route.supply_chain_snapshot/v1", {"name": "fixture"}
                ),
            )

    dependency_service = DependencyService(
        fetcher=FetchWorker(transport=transport),
        store=DependencyStore(tmp_path / "dependency-store"),
        supply_chain_verifier=PassingSupplyChainVerifier(),
    )
    prepared_dependency = dependency_service.fetch_and_prepare(
        requirements=requirements,
        snapshot=snapshot,
        policy=resolution_policy,
        fetch_policy=FetchPolicy(
            allowed_origins=("https://packages.example.test",),
            max_artifact_bytes=1024 * 1024,
            max_redirects=0,
        ),
        quarantine_root=tmp_path / "dependency-quarantine",
        authorization_receipt=fetch_receipt,
        authorization_root=tmp_path / "dependency-authorization",
    )
    assert prepared_dependency.quarantine_build is not None
    quarantine_build = prepared_dependency.quarantine_build
    scanner_authority_ref = domain_digest(
        "tests.notebook_route.supply_chain_authority/v1",
        {"name": "controlled-local-scanner"},
    )
    license_report = SupplyChainReport(
        report_kind="license",
        build_ref=quarantine_build.content_digest,
        sbom_ref=quarantine_build.sbom_ref,
        authority_ref=scanner_authority_ref,
        status="passed",
        evidence_ref=domain_digest(
            "tests.notebook_route.license_evidence/v1",
            {"sbom_ref": quarantine_build.sbom_ref},
        ),
    )
    vulnerability_report = SupplyChainReport(
        report_kind="vulnerability",
        build_ref=quarantine_build.content_digest,
        sbom_ref=quarantine_build.sbom_ref,
        authority_ref=scanner_authority_ref,
        status="passed",
        evidence_ref=domain_digest(
            "tests.notebook_route.vulnerability_evidence/v1",
            {"sbom_ref": quarantine_build.sbom_ref},
        ),
    )
    dependency_service.store.put_supply_chain_report(license_report)
    dependency_service.store.put_supply_chain_report(vulnerability_report)
    validated_dependency = dependency_service.mark_validated(
        prepared_dependency,
        attestation=SupplyChainAttestation(
            bundle_ref=prepared_dependency.bundle.bundle_ref,
            tree_manifest_ref=quarantine_build.tree_manifest_ref,
            sbom_ref=quarantine_build.sbom_ref,
            license_status="passed",
            vulnerability_status="passed",
            license_report_ref=license_report.content_digest,
            vulnerability_report_ref=vulnerability_report.content_digest,
            authority_ref=scanner_authority_ref,
        ),
    )
    dependency_service.admit_execution_bundle(
        validated_dependency.bundle.bundle_ref,
        scope="project",
    )
    dependency_service.assert_execution_bundle(validated_dependency.bundle.bundle_ref)
    source = AdapterSourceGenerator().generate(
        implementation=implementation,
        provider=lambda _context: (
            "from safe_library import VALUE\n"
            "def adapter(document):\n"
            "    value = document['payload']['value']\n"
            "    return {'status': 'ok', 'value': value + VALUE}\n"
        ),
        output_root=(tmp_path / "generated-adapter").resolve(),
    )
    adapter = AdapterContract.from_implementation(
        implementation=implementation,
        adapter_id="adapter.route.local",
        revision=1,
        entrypoint_ref=source.entrypoint_ref,
        operations=("fit", "predict", "model.custom"),
        consumer_support=dict(adapter_template.consumer_support),
    )
    binding = replace(
        binding_template,
        adapter_ref=adapter.content_digest,
        scope_ref="project.alpha",
        dependency_bundle_ref=validated_dependency.bundle.bundle_ref,
    )
    catalog = CapabilityBindingCatalog(verifier=lambda _binding: None)
    catalog.register(
        "custom.route.adapter",
        binding,
        planner_projection={
            "key": "custom.route.adapter",
            "label": "Local experimental generated adapter",
            "model_type": "custom.route.adapter",
            "notebook_proposal_adapters": ["model.custom"],
            "params": [],
            "artifact_types": {"custom.route.result": "custom_json"},
        },
    )
    now = datetime.now(timezone.utc)
    requests: dict[str, ContainmentRequest] = {}
    reports: dict[str, object] = {}
    result_paths: list[Path] = []
    run_ids: list[str] = []

    policy = ContainmentPolicy(
        profile_id="darwin-seatbelt-experimental-v1",
        filesystem_mode="sealed_readonly",
        network_mode="disabled",
        process_mode="isolated",
        inherited_descriptors=False,
        dependency_tree_writable=False,
        environment_allowlist={"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"},
        locale="C.UTF-8",
        thread_count=1,
        budget=ResourceBudget(10_000, 8_000, 64 * 1024 * 1024, 8, 1_000_000, 100_000),
        allow_weaker_fallback=False,
        resource_enforcement="observed_memory",
    )
    canary = DarwinCanaryHarness(
        python_executable="/usr/bin/python3",
        backend_executable="/usr/bin/sandbox-exec",
    ).run(policy)
    if canary.status != "supported":
        pytest.skip(f"Darwin experimental canary unavailable: {canary.reason_code}")

    def binding_factory(**kwargs):
        authorization = kwargs["authorization"]
        draft = kwargs["draft"]
        notebook = NotebookService(project).get_notebook(kwargs["notebook_id"])
        from workbench.projects import create_run

        run = create_run(project, mode="custom")
        ensure_run_family_binding(
            project,
            run.root,
            rerun_of=None,
            created_by="local_experimental_capability_factory",
            run_family_id=notebook.run_family_id,
        )
        run_ids.append(run.run_id)
        model = next(
            node for node in draft["graph"]["nodes"] if node["node_type"] == "model"
        )
        parameters = dict(model["params"]["parameters"])
        intent = NotebookCapabilityBridge.prepare_intent(
            authorization=authorization,
            run_id=run.run_id,
            input_contract_ref=authorization.artifact_contract_ref,
            output_contract_ref="a" * 64,
            host_containment_ref="b" * 64,
            host_validity_revision=1,
            bundle_validity_revision=1,
            evidence_validity_revision=1,
            admission_validity_revision=1,
        ).intent
        plan = CustomCapabilityDispatcher.prepare(
            intent=intent,
            binding=binding,
            adapter=adapter,
            implementation=implementation,
            operation_id="model.custom",
            requested_consumers=("notebook_option_planner", "report_projection"),
        )
        auth_store = OptionExecutionAuthorizationStore(project, clock=lambda: now)
        control_store = ExecutionControlStore(clock=lambda: now)
        _store_subjects(control_store, intent, authorization.authorization_id, now)
        supervisor = DurableSupervisorStore(project)
        coordinator = CapabilityDispatchCoordinator(
            authorization_store=auth_store,
            control_store=control_store,
            supervisor_store=supervisor,
        )
        input_root = (tmp_path / "adapter-input").resolve()
        output_root = (tmp_path / "adapter-output").resolve()
        adapter_binding = PythonAdapterExecutionBinding(
            bundle_ref=intent.bundle_ref,
            output_namespace_ref="c" * 64,
            adapter=adapter,
            source_artifact=source,
            operation="fit",
            payload=parameters,
            input_root=input_root,
            output_root=output_root,
            interpreter=Path("/usr/bin/python3"),
            dependency_roots=(quarantine_build.root,),
        )
        result_paths.append(adapter_binding.result_path)
        darwin_executor = DarwinExperimentalExecutor(
            resolver=adapter_binding.prepare,
            assessment_ref=binding.assessment_ref,
            backend_executable="/usr/bin/sandbox-exec",
        )
        adapter_executor = PythonAdapterExecutionGateway(
            binding=adapter_binding,
            executor=darwin_executor,
        )

        class CapturingExecutor:
            def spawn(self, request, current_policy, current_canary):
                return adapter_executor.spawn(request, current_policy, current_canary)

            def terminate(self, spawned):
                return adapter_executor.terminate(spawned)

            def __call__(self, request, current_policy, current_canary):
                report = adapter_executor(request, current_policy, current_canary)
                reports[request.attempt_id] = report
                return report

        executor = CapturingExecutor()

        def request_factory(attempt_id: str) -> ContainmentRequest:
            request = ContainmentRequest(
                request_id="request.route.custom",
                attempt_id=attempt_id,
                intent_digest=intent.content_digest,
                input_bundle_ref=intent.bundle_ref,
                output_namespace_ref="c" * 64,
                policy_digest=policy.content_digest,
                harness_digest="d" * 64,
            )
            requests[attempt_id] = request
            return request

        def completion_factory(*, result, receipt, binding):
            from workbench.capability_factory.execution_receipt import (
                validate_artifact_contract_v11,
            )
            from workbench.contracts.agent.notebook_option import (
                ArtifactContract,
                ExpectedArtifact,
            )

            payload = adapter_binding.read_result(
                requests[receipt.attempt_id], reports[receipt.attempt_id]
            )
            assert payload == {"status": "ok", "value": 43}
            attempt = binding.coordinator.supervisor_store.read(receipt.attempt_id)
            artifact = {
                "artifact_id": "custom.route.result",
                "artifact_type": "custom_json",
                "step": "fit",
                "lineage_ref": "e" * 64,
                "consumer_projection_ref": authorization.consumer_projection_ref,
                "run_attempt_ref": attempt.content_digest,
                "option_revision_ref": authorization.artifact_contract_ref,
                "artifact_ref": "f" * 64,
                "facet": "parameters",
            }
            validation = validate_artifact_contract_v11(
                ArtifactContract(
                    expected=(
                        ExpectedArtifact(
                            "custom.route.result", "custom_json", step="fit"
                        ),
                    )
                ),
                [artifact],
                option_revision_ref=authorization.artifact_contract_ref,
                run_attempt_ref=attempt.content_digest,
                consumer_projection_ref=authorization.consumer_projection_ref,
                lineage_ref="e" * 64,
                allowed_facets=("parameters",),
            )
            return CapabilityExecutionCompletion(
                artifact_validation=validation,
                object_graph_ref="1" * 64,
                termination_proof=_termination_proof(
                    attempt, authorization.authorization_id
                ),
                terminal_reconciliation=_terminal_reconciliation(
                    attempt,
                    authorization.authorization_id,
                    validation,
                    "1" * 64,
                ),
            )

        return NotebookCapabilityDispatchBinding(
            intent=intent,
            plan=plan,
            policy=policy,
            canary=canary,
            expectations=_expectations(intent, authorization.authorization_id),
            request_factory=request_factory,
            coordinator=coordinator,
            broker=ContainmentBroker(
                host_assessor=lambda _policy: canary,
                executor=executor,
                report_verifier=lambda **_kwargs: "2" * 64,
                require_authenticated_reports=True,
            ),
            executor=executor,
            owner_id="supervisor.route.custom",
            lease_seconds=60,
            attempt_id="attempt.route.custom",
            lease_epoch=1,
            executor_idempotency_key="executor-route-custom",
            reservation_id="reservation.route.custom",
            reservation_idempotency_key="reservation-route-custom",
            now=now,
            completion_factory=completion_factory,
        )

    class FakePlanningAgent:
        def plan(self, *, context, initial_evidence):
            del initial_evidence
            return _custom_plan(
                context, upload_sha, "route_custom", "custom.route.adapter",
                "The server-admitted generated adapter is the selected local experimental path.",
                {"value": 42}, ["notebook_option_planner", "report_projection"], "custom.route.result",
                step="fit", assumptions=("the controlled local fixture is representative",),
            )

    _bind_planner(monkeypatch, FakePlanningAgent)
    runtime = configure_local_experimental_capability_runtime(
        authority_id="authority.local.experimental",
        catalog=catalog,
        dependency_service=dependency_service,
        binding_factory=binding_factory,
        enable=True,
    )
    try:
        client = TestClient(app)
        params = {"project_root": str(project)}
        notebook = _uploaded_notebook(client, params, upload_sha)
        notebook_id = notebook["notebook_id"]
        proposed = _propose(client, params, notebook_id, count=1)
        assert_status(proposed, 200)
        option = proposed.json()["options"][0]
        assert option["risk_level"] == "high"
        assert option["execution_modes"] == [
            "materialize_only",
            "experimental_confirm_and_execute",
        ]
        selected = _select_option(client, params, notebook_id, option['option_id'])
        assert_status(selected, 200)
        executed = _confirm_option(client, params, notebook_id, option['option_id'], option, execute=True)
        assert_status(executed, 200)
        assert executed.json()["dispatch"]["status"] == "completed"
        assert transport.calls == [snapshot.artifacts[0].url]
        assert dependency_service.store.get_quarantine_build(
            binding.dependency_bundle_ref,
            root=quarantine_build.root,
        ) == quarantine_build
        assert dependency_service.admission.history(binding.dependency_bundle_ref)[-1].status == "admitted"
        assert result_paths and result_paths[0].read_text(encoding="utf-8") == (
            '{"status":"ok","value":43}'
        )
        listed = _options(client, params, notebook_id)
        assert_status(listed, 200)
        result = listed.json()["execution_results"][option["option_id"]]
        assert result["committed"] is True
        assert result["capability_execution"]["dispatch_status"] == "completed"
        assert run_ids == [executed.json()["dispatch"]["run_id"]]
        assert result["capability_execution"]["object_graph_ref"] == "1" * 64
        assert runtime.public_status()["execution_gateway_configured"] is True
    finally:
        configure_capability_factory_runtime(None)


def test_notebook_route_uses_server_owned_catalog_for_v12_options(
    tmp_path: Path, monkeypatch
) -> None:
    from test_notebook_capability_binding import _binding_and_verifier
    project = make_project(tmp_path, name="project.alpha")
    upload_sha = _two_row_upload(project)
    client = TestClient(app)
    params = {"project_root": str(project)}
    notebook = _uploaded_notebook(client, params, upload_sha)
    notebook_id = notebook["notebook_id"]

    binding, verifier = _binding_and_verifier()
    catalog = CapabilityBindingCatalog(verifier=verifier)
    catalog.register("ols", binding)

    option = OptionDraft(
        rank=1,
        rationale="The admitted capability is available for this notebook.",
        assumptions=("the capability admission remains current",),
        proposal=TypedProposal(
            proposal_id="p_http_registered",
            operation_id="model.genesis",
            target={"dataset_source_id": upload_sha},
            preconditions={
                "context_version": "notebook-planning-context/v1",
                "owner_resolution": "dataset_projection",
            },
            changes={
                "model_params": {
                    "model_type": "ols",
                    "y": "outcome",
                    "x": ["predictor"],
                }
            },
        ),
        expected_artifacts=(
            ExpectedArtifact("ols_1", "model_result", required=True, count=1),
        ),
        capability_id="ols",
        option_id="opt_http_registered",
        evidence_refs=(),
        comparative_claims=(),
    )

    class FakePlanningAgent:
        def plan(self, *, context, initial_evidence):
            del initial_evidence
            planned_option = replace(
                option,
                proposal=replace(
                    option.proposal,
                    preconditions={
                        **option.proposal.preconditions,
                        "context_fingerprint": context.context_id,
                    },
                ),
            )
            return _recommended(context, planned_option, "http_registered")

    _bind_planner(monkeypatch, FakePlanningAgent)
    configure_notebook_capability_bindings(catalog)
    try:
        response = _propose(client, params, notebook_id, count=1)
        assert_status(response, 200)
        [persisted] = response.json()["options"]
        assert persisted["contract_version"] == "1.2"
        assert persisted["capability_resolution_binding_ref"] == binding.content_digest
        assert persisted["execution_modes"] == ["materialize_only"]
        parsed = NotebookOptionRevisionV12.from_dict(persisted)
        assert parsed.execution_allowed is False
        assert parsed.capability_resolution_binding_ref == binding.content_digest
        listed = _options(client, params, notebook_id)
        assert_status(listed, 200)
        [reloaded] = listed.json()["options"]
        assert reloaded["contract_version"] == "1.2"
        assert reloaded["capability_resolution_binding_ref"] == binding.content_digest
    finally:
        configure_notebook_capability_bindings(None)


def test_notebook_route_rejects_invalid_server_catalog_configuration(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    client = TestClient(app)
    app.state.notebook_capability_bindings = object()
    try:
        response = project_request(
            client.post, "/notebooks", project, {"title": "invalid provider", "created_by": "test"})
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "NOTEBOOK_CAPABILITY_BINDING_PROVIDER_INVALID"
    finally:
        configure_notebook_capability_bindings(None)


def test_replan_route_returns_replanned_option_and_deferred_sibling(
    tmp_path: Path, monkeypatch
) -> None:
    project, client, notebook = _new_notebook(tmp_path)
    notebook_id = notebook["notebook_id"]
    params = {"project_root": str(project)}
    initial = _drafts()
    initial.append(
        {
            **_drafts()[0],
            "rank": 2,
            "option_id": "opt_route_2",
            "proposal": model_rerun_proposal("p2", covariance="clustered"),
        }
    )
    first = _propose(client, params, notebook_id, drafts=initial)
    assert_status(first, 200)

    evidence = EvidenceRef(
        evidence_id="evidence:time",
        result_hash="sha256:time-result",
        source_refs=("time_index:run_001",),
    )
    replanned = OptionDraft(
        rank=1,
        rationale="The bounded time-index inspection still supports the robust path.",
        proposal=TypedProposal.from_dict(model_rerun_proposal("p1-replanned")),
        expected_artifacts=(
            ExpectedArtifact(
                artifact_id="ts.parameters",
                artifact_type="time_series_json",
                required=True,
                count=1,
            ),
        ),
        option_id="opt_route_1",
        evidence_refs=(evidence,),
        comparative_claims=("evidence:time supports the replanned robust path",),
        recommendation_decision_id="rec_replan",
        recommendation_status="insufficient_evidence",
    )
    decision = _unranked_decision("rec_replan", "batch_replan", "opt_route_1")
    evidence_pack = _time_evidence()

    class FakePlanningAgent:
        def plan(self, *, context, initial_evidence):
            del context, initial_evidence
            return SimpleNamespace(
                option_drafts=(replanned,), decision=decision, evidence_pack=evidence_pack
            )

    _bind_planner(monkeypatch, FakePlanningAgent)
    second = _propose(client, params, notebook_id, count=3)
    assert_status(second, 200)
    options = second.json()["options"]
    assert {item["option_id"] for item in options} == {
        "opt_route_1",
        "opt_route_2",
    }
    assert next(item for item in options if item["option_id"] == "opt_route_1")[
        "option_revision"
    ] == 2
    assert next(item for item in options if item["option_id"] == "opt_route_2")[
        "option_revision"
    ] == 1


def test_external_family_focus_marks_options_stale_without_rebinding_source(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    _persisted_run(project, "run_001")
    _persisted_run(project, "run_002", rerun_of="run_001")
    client = TestClient(app)
    params = {"project_root": str(project)}
    projection = client.post(
        "/notebooks/projection",
        params=params,
        json={"from_run_id": "run_001", "created_by": "ui"},
    ).json()
    notebook_id = projection["notebook_id"]

    proposed = _propose(client, params, notebook_id, drafts=_drafts())
    assert_status(proposed, 200)

    after = client.post(
        f"/notebooks/{notebook_id}/options",
        params={**params, "focused_run_id": "run_002"},
    )
    assert_status(after, 200)
    assert after.json()["context"]["active_head_run_id"] == "run_001"
    assert after.json()["context"]["current_family_head_run_id"] == "run_002"
    assert after.json()["options"][0]["freshness_status"] == "stale"
    assert client.get(
        f"/notebooks/{notebook_id}", params=params
    ).json()["projection_source"] == {"kind": "run", "run_id": "run_001"}


def test_execution_authorization_is_issued_only_by_the_server() -> None:
    """There is no route for a client to submit an execution authorization.

    Authorizations bind server-owned facts (capability binding, materialized
    draft hash, admission and runtime policy); confirm-and-execute issues and
    persists them inside the server. The former client-envelope route could
    not succeed for any input and was removed in v1.8.12.
    """
    from workbench.agent.notebook.service import NotebookService as Service

    paths = {getattr(route, "path", "") for route in app.routes}
    paths |= {
        getattr(route, "path", "")
        for included in app.routes
        if hasattr(included, "original_router")
        for route in included.original_router.routes
    }
    assert not any(path.endswith("/authorize-execution") for path in paths)
    assert "/notebooks/{notebook_id}/options/{option_id}/confirm-and-execute" in paths
    # The server-side issuance the confirm path relies on stays.
    assert callable(Service.authorize_option_execution)

    response = TestClient(app).post(
        "/notebooks/nb_x/options/opt_x/authorize-execution",
        params={"project_root": "/tmp/none"},
        json={"authorization": {}},
    )
    assert response.status_code in {404, 405}


def _stale_option(tmp_path: Path) -> tuple[TestClient, dict, str, dict]:
    project = make_project(tmp_path)
    client = TestClient(app)
    params = {"project_root": str(project)}
    notebook_id = _create(client, project)["notebook_id"]
    proposed = _propose(client, params, notebook_id, drafts=_drafts())
    assert_status(proposed, 200)
    focus = client.put(f"/notebooks/{notebook_id}/focus", params=params, json={"goal": "Explain the robust fit."})
    assert_status(focus, 200)
    listed = _options(client, params, notebook_id)
    assert_status(listed, 200)
    option = listed.json()["options"][0]
    assert option["freshness_status"] == "stale"
    return client, params, notebook_id, {**option, "stale_dependencies": listed.json()["stale_dependencies"]}


def test_the_options_packet_names_the_current_batch(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    client = TestClient(app)
    params = {"project_root": str(project)}
    notebook_id = _create(client, project)["notebook_id"]
    empty = _options(client, params, notebook_id)
    assert_status(empty, 200)
    assert empty.json()["current_batch_id"] is None

    proposed = _propose(client, params, notebook_id, drafts=_drafts())
    assert_status(proposed, 200)
    listed = _options(client, params, notebook_id).json()

    newest = max(listed["options"], key=lambda option: option["created_at"])
    assert listed["current_batch_id"] == newest["batch_id"]


def _revalidate(client: TestClient, params: dict, notebook_id: str, option_id: str, revision: int):
    return client.post(
        f"/notebooks/{notebook_id}/options/{option_id}/revalidate-stored",
        params=params,
        json={"option_revision": revision, "actor": "user"},
    )


def test_the_options_packet_names_what_changed_and_the_stored_option_becomes_fresh(tmp_path: Path) -> None:
    client, params, notebook_id, option = _stale_option(tmp_path)
    assert option["stale_dependencies"] == {option["option_id"]: ["user_focus"]}

    response = _revalidate(client, params, notebook_id, option["option_id"], option["option_revision"])

    assert_status(response, 200)
    revised = response.json()["option"]
    assert revised["option_revision"] == option["option_revision"] + 1
    assert revised["supersedes_option_revision"] == option["option_revision"]
    assert revised["freshness_status"] == "fresh"
    for field in ("rank", "rationale", "assumptions", "typed_proposal_id", "artifact_contract", "risk_level"):
        assert revised[field] == option[field], field
    after = _options(client, params, notebook_id).json()
    assert after["options"][0]["freshness_status"] == "fresh"
    assert after["stale_dependencies"] == {}
    events = TraceWriter.replay(Path(params["project_root"]), response.json()["trace_id"])
    requested = [event for event in events if event["event_type"].startswith("option.revalidation.requested")]
    assert [event["payload"] for event in requested] == [{
        "option_id": option["option_id"],
        "option_revision": option["option_revision"],
        "actor": "user",
        "source": "stored_revision",
        "changed_dependencies": ["user_focus"],
    }]


def test_a_fresh_option_is_not_revalidated(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    client = TestClient(app)
    params = {"project_root": str(project)}
    notebook_id = _create(client, project)["notebook_id"]
    option = _propose(client, params, notebook_id, drafts=_drafts()).json()["options"][0]

    response = _revalidate(client, params, notebook_id, option["option_id"], option["option_revision"])

    assert_status(response, 409)
    assert response.json()["error"]["code"] == "OPTION_NOT_REVALIDATABLE"


def test_a_revision_the_person_did_not_see_is_refused(tmp_path: Path) -> None:
    client, params, notebook_id, option = _stale_option(tmp_path)

    response = _revalidate(client, params, notebook_id, option["option_id"], option["option_revision"] + 1)

    assert_status(response, 409)
    assert response.json()["error"]["code"] == "OPTION_REVISION_STALE"


def test_a_rejected_option_stays_closed(tmp_path: Path) -> None:
    client, params, notebook_id, option = _stale_option(tmp_path)
    rejected = client.post(
        f"/notebooks/{notebook_id}/options/{option['option_id']}/decision",
        params=params,
        json={"decision": "rejected", "actor": "user"},
    )
    assert_status(rejected, 200)

    response = _revalidate(client, params, notebook_id, option["option_id"], option["option_revision"])

    assert_status(response, 409)
    assert response.json()["error"]["code"] == "OPTION_NOT_REVALIDATABLE"


def test_what_changed_is_unknown_when_the_generating_context_was_not_recorded(tmp_path: Path) -> None:
    client, params, notebook_id, option = _stale_option(tmp_path)
    for blob in (Path(params["project_root"]) / CONTEXT_BLOB_DIRNAME).glob("*.json"):
        blob.unlink()

    listed = _options(client, params, notebook_id).json()

    assert listed["stale_dependencies"] == {option["option_id"]: None}
    response = _revalidate(client, params, notebook_id, option["option_id"], option["option_revision"])
    assert_status(response, 200)


def test_an_evidence_backed_option_keeps_its_evidence_and_capability_artifacts(tmp_path: Path, monkeypatch) -> None:
    project = make_project(tmp_path)
    client = TestClient(app)
    params = {"project_root": str(project)}
    notebook_id = _create(client, project)["notebook_id"]
    draft = _time_option()
    decision = _unranked_decision("rec_agent_1", "batch_agent_route", "opt_agent_1")
    pack = _time_evidence()

    class FakePlanningAgent:
        def plan(self, *, context, initial_evidence):
            return _planning_result(draft, decision, pack)

    monkeypatch.setattr("workbench.agent.planning.factory.notebook_planner", lambda *args, **kwargs: FakePlanningAgent())
    proposed = _propose(client, params, notebook_id, count=1)
    assert_status(proposed, 200)
    assert client.put(f"/notebooks/{notebook_id}/focus", params=params, json={"goal": "Forecast again."}).status_code == 200
    option = _options(client, params, notebook_id).json()["options"][0]
    assert option["contract_version"] == "1.1" and option["freshness_status"] == "stale"

    response = _revalidate(client, params, notebook_id, option["option_id"], option["option_revision"])

    assert_status(response, 200)
    revised = response.json()["option"]
    assert revised["contract_version"] == "1.1"
    assert revised["freshness_status"] == "fresh"
    for field in ("evidence_refs", "comparative_claims", "recommendation_decision_id", "recommendation_status",
                  "artifact_contract", "batch_id"):
        assert revised[field] == option[field], field
