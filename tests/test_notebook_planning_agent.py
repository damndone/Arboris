"""Typed provider loop tests with deterministic fake adapters."""
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import AsyncIterator

import pytest

from tests.workflow_fixtures import dependent_step, workflow_step
from tests.operation_request_fixtures import tool_event, tool_request, node_target, node_conditions
from workbench.agent.model import ModelRequest, ModelStreamEvent
from workbench.agent.notebook.evidence import DataEvidencePackV1, EvidenceRecord, InspectionRequest
from workbench.contracts.agent.notebook_option import ExpectedArtifact
from workbench.agent.notebook.planning_agent import (
    NOTEBOOK_TOOLS,
    NotebookPlanningAgent,
    NotebookPlanningContractError,
    NotebookPlanningTimeout,
    NotebookPlanningUnavailable,
)
from workbench.agent.planning.normalize import (
    _canonicalize_provider_option_batch,
    _parse_submissions,
    _submission,
    _strict_typed_proposal,
)
from workbench.agent.notebook.producer import (
    generate_option_batch,
    option_drafts_from_submissions,
)
from workbench.agent.operations import OperationRegistry
from workbench.contracts.common.errors import OperationValidationError
from workbench.agent.notebook.store import ProjectionSource, WorkflowSource
from workbench.agent.context_compiler import (
    attach_domain_memory_projection,
    compile_notebook_planning_context,
)
from workbench.agent.context_compiler import freshness_dependency_fingerprint
from workbench.agent.notebook.proposal import TypedProposal
from workbench.agent.notebook.recommendation import (
    RecommendationValidationError,
    RecommendationValidator,
)
from workbench.contracts.agent.notebook_option import MemoryDefaultSource
from workbench.agent.workflow_contracts import validate_workflow_steps
from tests.test_notebook_support import make_project, workflow_proposal, model_proposal


def _context(
    project: Path,
    *,
    active_head_run_id: str | None = None,
    projection_source: dict | None = None,
):
    return compile_notebook_planning_context(
        project,
        notebook_id="nb_plan",
        run_family_id="family_plan",
        active_head_run_id=active_head_run_id,
        analysis_contract={"revision": 1, "target": "y"},
        available_capabilities=["time_series.ets"],
        projection_source=projection_source,
    )


def _profile_pack(source_id, source_ref, observations, result_hash):
    return DataEvidencePackV1(
        source_id=source_id,
        records=(
            EvidenceRecord(
                evidence_id="evidence:profile",
                inspection_id="profile.v1",
                source_refs=(source_ref,),
                protocol_version="profile/v1",
                status="completed",
                observations=observations,
                result_hash=result_hash,
            ),
        ),
    )


def _evidence() -> DataEvidencePackV1:
    return DataEvidencePackV1(
        source_id="run:run_001",
        records=(
            EvidenceRecord(
                evidence_id="evidence:time",
                inspection_id="time_index.v1",
                source_refs=("time_index:run_001",),
                protocol_version="time-index/v1",
                status="completed",
                observations={
                    "candidate_column": "when",
                    "columns": [{"name": "outcome"}, {"name": "treatment"}],
                },
                result_hash="sha256:time-result",
            ),
        ),
    )


def _complete_baseline_evidence() -> DataEvidencePackV1:
    time = _evidence().records[0]
    records = []
    for key in ("profile", "quality", "time_index", "sample"):
        if key == "time_index":
            records.append(replace(time, observations={}))
        else:
            observed = {"columns": [{"name": "when"}, {"name": "outcome"}]} if key != "quality" else {}
            records.append(EvidenceRecord(f"evidence:{key}.v1", f"{key}.v1", (f"{key}:run_001",),
                                          f"{key}/v1", "completed", observed, result_hash=f"sha256:{key}.v1"))
    return DataEvidencePackV1("run:run_001", tuple(records))


def _submit_call(*, capability_id: str = "time_series.ets", run_id: str = "notebook:nb_plan") -> dict:
    return {
        "options": [
            {
                "rank": 1,
                "rationale": "The time index supports this registered path.",
                "assumptions": ["time semantics remain unchanged"],
                "capability_id": capability_id,
                "option_id": "opt_ets",
                "proposal": {
                    "proposal_id": "prop_ets",
                    "proposal_revision": 1,
                    "operation_id": "model.rerun",
                    "operation_version": "v1",
                    "target": node_target(run_id, "stage:model", "node-hash", "forest-node-key"),
                    "preconditions": node_conditions(
                        "node-operation-context/v1", "nocv1:test", run_id, "single_candidate",
                    ),
                    "changes": {"model_options": {"model_type": "ets"}},
                },
                "expected_artifacts": [
                    _required("ets_1", "model_result")
                ],
                "evidence_refs": [
                    {"evidence_id": "evidence:time", "result_hash": "sha256:time-result", "source_refs": ["time_index:run_001"]}
                ],
                "comparative_claims": ["evidence:time supports the path"],
            }
        ]
    }


def _pinned_rerun_submit_call(context) -> dict:
    """Return the generic submit fixture with its server-published pin."""

    pins = NotebookPlanningAgent._execution_pins(context)["rerun_preconditions_by_target"]
    assert len(pins) == 1
    call = _submit_call(run_id=str(context.active_head_run_id))
    proposal = call["options"][0]["proposal"]
    proposal["target"] = pins[0]["target"]
    proposal["preconditions"] = pins[0]["preconditions"]
    return call


def _inspect(call_id, inspection_id, target_ref, arguments, *, reason=None):
    request = {"inspection_id": inspection_id, "target_ref": target_ref, "arguments": arguments}
    if reason is not None:
        request["why_needed"] = reason
    return tool_request(call_id, "request_notebook_inspections", {"requests": [request]})


def _submit(call_id, arguments):
    return tool_request(call_id, "submit_notebook_option_batch", arguments)


def _submission_correction(tmp_path, invalid):
    adapter = ScriptedAdapter([
        _time_index_call(), _submit("submit-invalid", invalid), _submit("submit-valid", _submit_call())
    ])
    result = _plan_empty_run(_ets_agent(adapter), tmp_path)
    assert len(result.option_drafts) == 1
    assert len(adapter.requests) == 3
    messages = adapter.requests[2].messages
    assert any(message.get("role") == "tool" and "rejected" in message["content"] for message in messages)
    return messages[-1]["content"]


def _dataset_context(tmp_path, digest):
    return _context(make_project(tmp_path), projection_source={"kind": "dataset", "upload_sha256": digest})


def _rerun_context(tmp_path):
    return replace(_context(make_project(tmp_path), active_head_run_id="run_001"), bounded_lineage=[{
        "node_id": "stage:model", "kind": "model", "node_hash": "node-hash",
        "forest_node_key": "forest-node-key", "context_fingerprint": "nocv1:test",
    }])


def _required(artifact_id, artifact_type):
    return {"artifact_id": artifact_id, "artifact_type": artifact_type, "required": True, "count": 1, "step": None}


def _citation(evidence_id, result_hash, source_refs):
    return {"evidence_id": evidence_id, "result_hash": result_hash, "source_refs": source_refs}


def _column_profile(source_id, source_ref, result_hash, names):
    return _profile_pack(source_id, source_ref, {"columns": [{"name": name} for name in names]}, result_hash)


def _profile_option(capability, option_id, *, rationale, assumptions, proposal, digest, source,
                    model_id=None, evidence="evidence:profile", claim=True):
    return _submission({
        "rank": 1,
        "rationale": rationale,
        "assumptions": assumptions,
        "capability_id": capability,
        "option_id": option_id,
        "proposal": proposal,
        "expected_artifacts": [_required(model_id, "model_result")] if model_id else [],
        "evidence_refs": [_citation(evidence, digest, [source])],
        "comparative_claims": [f"{evidence} confirms the declared source columns."] if claim else [],
    })


def _memory_context(context, key, *, memory_id, revision, content_hash, domain, lesson, target, match):
    return attach_domain_memory_projection(context, {
        "contract_version": "domain-memory-context-input/v3",
        "retrieval_ref": f"retrieval-{key}",
        "scope_ref": f"scope-{key}",
        "outcome": "used",
        "reason": "approved hint",
        "entries": [{
            "memory_id": memory_id,
            "revision": revision,
            "content_hash": content_hash,
            "memory_kind": "project_domain_fact",
            "domain_tags": [domain],
            "compact_lesson": lesson,
            "recommended_effect_kind": "assumption_check_hint",
            "recommended_target_refs": [target],
            "source_summary_refs": [f"summary-{key}"],
            "match_reason": [match],
            "apply_mode": "suggest_default",
            "apply_mode_reason": "verifier_current",
            "vocabulary_version": "notebook-memory-defaults-v1",
            "source_scope_ref": f"scope-{key}",
            "memory_source": {"memory_id": memory_id, "revision": revision},
            "memory_authority": "non_authoritative_hint",
        }],
        "omissions": [],
        "bounded": True,
        "preference_ref": f"preference-{key}",
        "memory_authority": "non_authoritative",
    })


class SequencedAdapter:
    def __init__(self, submit_args: dict) -> None:
        self.submit_args = submit_args
        self.requests: list[ModelRequest] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        if len(self.requests) == 1:
            yield tool_event(
                request.request_id, "inspect-1", "request_notebook_inspections",
                {
                    "requests": [
                        {
                            "inspection_id": "time_index.v1",
                            "target_ref": "run:active",
                            "arguments": {"max_rows": 10},
                            "why_needed": "validate index",
                        },
                    ],
                },
            )
        else:
            yield tool_event(request.request_id, "submit-1", "submit_notebook_option_batch", self.submit_args)
        yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")


class ScriptedAdapter:
    def __init__(self, calls: list[dict]) -> None:
        self.calls = calls
        self.requests: list[ModelRequest] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        call = self.calls[min(len(self.requests) - 1, len(self.calls) - 1)]
        yield ModelStreamEvent.tool_call_delta(request.request_id, call)
        yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")


class NoNamedToolChoiceAdapter(ScriptedAdapter):
    supports_named_tool_choice = False


class FailingAdapter:
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        yield ModelStreamEvent.from_error(request.request_id, "provider_unavailable")


class TextOnlyAdapter:
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        yield ModelStreamEvent.text_delta(request.request_id, "use ETS")
        yield ModelStreamEvent.done(request.request_id)


class InvalidArgumentsThenSubmitAdapter:
    def __init__(self, submit_args: dict) -> None:
        self.submit_args = submit_args
        self.requests: list[ModelRequest] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        if len(self.requests) == 1:
            yield ModelStreamEvent.from_error(
                request.request_id,
                "provider_tool_arguments_invalid",
            )
            return
        yield ModelStreamEvent.tool_call_delta(
            request.request_id,
            _submit("submit-corrected", self.submit_args),
        )
        yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")


def _ets_agent(adapter):
    return NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {}},
        inspection_executor=lambda requests, current: _evidence(),
    )


def _time_index_call():
    return _inspect("inspect-valid", "time_index.v1", "run:active", {})


def _plan_empty_run(agent, tmp_path):
    return agent.plan(
        context=_context(make_project(tmp_path)),
        initial_evidence=DataEvidencePackV1("run:run_001", ()),
    )


def _node_preconditions(context):
    return {
        "context_version": "node-operation-context/v1",
        "context_fingerprint": freshness_dependency_fingerprint(context),
        "owner_resolution": "single_candidate",
    }


def test_provider_plan_runs_registered_inspection_then_submits_batch(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    evidence = _evidence()
    adapter = SequencedAdapter(_submit_call())
    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        inspection_executor=lambda requests, current: evidence,
    )

    result = agent.plan(context=_context(project), initial_evidence=DataEvidencePackV1("run:run_001", ()))

    assert result.inspection_requests[0].inspection_id == "time_index.v1"
    assert len(result.option_drafts) == 1
    assert [tool["tool_id"] for tool in adapter.requests[0].tools] == [tool["tool_id"] for tool in NOTEBOOK_TOOLS]
    planning_payload = json.loads(adapter.requests[0].messages[1]["content"])
    planning_context = planning_payload["context"]
    assert planning_payload["evidence_citation_policy"] == {
        "completed_evidence_refs": [],
        "non_citable_evidence": [],
    }
    assert planning_context["generation_context_hash"].startswith("sha256:")
    assert planning_context["freshness_dependency_fingerprint"].startswith("fresh1:")
    assert planning_context["execution_pins"]["rerun_preconditions"]["context_version"] == "node-operation-context/v1"
    assert planning_context["typed_operation_contracts"]["model.genesis"]["changes_allowed_fields"] == [
        "table_params",
        "model_params",
        "model_options",
    ]
    recipe_payload = planning_payload["capability_catalog"]["time_series.ets"][
        "recipe_contract"
    ]
    assert recipe_payload["recipe_id"] == "time_series.ets"
    assert recipe_payload["required_inputs"] == ["time_column", "value_column"]
    assert recipe_payload["expected_artifacts"] == {"ets_1": "model_result"}
    assert recipe_payload["result_projection"] == "forecast_summary"
    assert recipe_payload["parameter_vocabulary"]["owner_contract"] == "time_series.ets@v1"
    assert "Comparative claims are bound by the option's structured evidence_refs" in adapter.requests[0].messages[0]["content"]
    assert "Treat completed evidence already supplied in the initial Evidence Pack as sufficient" in adapter.requests[0].messages[0]["content"]
    assert "completed evidence refs" in adapter.requests[0].messages[0]["content"]
    assert "dataset_source_id" in adapter.requests[0].messages[0]["content"]
    assert "execution_pins" in adapter.requests[0].messages[0]["content"]


def test_provider_invalid_tool_json_gets_one_bounded_contract_correction(
    tmp_path: Path,
) -> None:
    """A complete malformed tool payload is corrected, never executed or hidden."""

    project = make_project(tmp_path)
    adapter = InvalidArgumentsThenSubmitAdapter(_submit_call())
    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
    )

    result = agent.plan(context=_context(project), initial_evidence=_evidence())

    assert len(result.option_drafts) == 1
    assert len(adapter.requests) == 2
    assert "tool-call arguments were not valid JSON" in adapter.requests[1].messages[-1][
        "content"
    ]
    assert "automatically materializes residuals_vs_<predictor>" in adapter.requests[0].messages[0]["content"]
    assert "do not claim that a separate scatter step is required" in adapter.requests[0].messages[0]["content"]
    assert "only when the current context includes an eligible approved memory default" in (
        adapter.requests[0].messages[0]["content"]
    )
    assert "Every time-series Recipe must explicitly set" not in (
        adapter.requests[0].messages[0]["content"]
    )
    assert len(adapter.requests) == 2


@pytest.mark.parametrize("provider", [ScriptedAdapter, NoNamedToolChoiceAdapter])
def test_complete_baseline_evidence_allows_submission_or_refusal_without_another_inspection(tmp_path, provider):
    adapter = provider([_submit("submit-first", _submit_call())])
    result = NotebookPlanningAgent(
        adapter=adapter, capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
    ).plan(context=_context(make_project(tmp_path)), initial_evidence=_complete_baseline_evidence())
    assert len(result.option_drafts) == len(adapter.requests) == 1
    assert [tool["tool_id"] for tool in adapter.requests[0].tools] == [
        "submit_notebook_option_batch", "decline_notebook_plan",
    ]
    assert adapter.requests[0].model_config == {}, "keep the refusal tool available"


@pytest.mark.parametrize("reason", ["complete", "spent", "absent", "unregistered"])
def test_planner_does_not_offer_or_echo_an_unavailable_inspection(tmp_path, reason):
    first = [_time_index_call()] if reason == "spent" else []
    evidence = _complete_baseline_evidence() if reason == "complete" else _evidence()
    if first:
        evidence = replace(evidence, records=())
    hidden = _inspect("hidden", "profile.v1", "run:active", {})
    adapter = ScriptedAdapter([*first, hidden, _submit("final", _submit_call())])
    calls = []
    agent = _ets_agent(adapter)
    agent.max_inspection_rounds = 1
    agent.inspection_executor = None if reason == "absent" else lambda batch, _: calls.extend(batch) or _evidence()
    if reason == "unregistered":
        agent.available_inspections = frozenset({"not_published"})
    result = agent.plan(context=_context(make_project(tmp_path)), initial_evidence=evidence)
    assert len(result.option_drafts) == 1 and len(calls) == len(first)
    assert len(adapter.requests) == len(first) + 2
    for request in adapter.requests[len(first):]:
        assert [t["tool_id"] for t in request.tools] == ["submit_notebook_option_batch", "decline_notebook_plan"]
    assert "hidden" not in str(adapter.requests[-1].messages), "do not echo calls for undeclared tools"


def test_action_mode_publishes_and_enforces_one_checked_draft_path(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    adapter = SequencedAdapter(_submit_call())
    context = replace(
        _context(project),
        user_focus={"goal": "Fit the declared model.", "interaction_mode": "action"},
    )

    result = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        inspection_executor=lambda _requests, _current: _evidence(),
    ).plan(context=context, initial_evidence=DataEvidencePackV1("run:run_001", ()))

    submit_tool = next(
        tool
        for tool in adapter.requests[0].tools
        if tool["tool_id"] == "submit_notebook_option_batch"
    )
    assert submit_tool["input_schema"]["properties"]["options"]["maxItems"] == 1
    assert "Action mode" in adapter.requests[0].messages[0]["content"]
    assert len(result.option_drafts) == 1


def test_run_notebook_publishes_and_accepts_one_source_pinned_composed_workflow(
    tmp_path: Path,
) -> None:
    """A Notebook must expose the same declared-term workflow the runtime owns."""

    context = replace(
        _context(make_project(tmp_path), active_head_run_id="run_source"),
        bounded_lineage=[
            {
                "node_id": "stage:raw",
                "kind": "dataset_stage",
                "stage": "source",
                "artifact_id": "_uploads/source.csv",
                "workflow_artifact_id": "raw_source_csv",
                "context_fingerprint": "nocv1:workflow-source",
            }
        ],
    )
    workflow = NotebookPlanningAgent._typed_operation_contracts(context)[
        "operation.multi_step"
    ]
    assert workflow["target_exact"] == {
        "run_id": "run_source",
        "node_ref": "stage:raw",
        "artifact_id": "raw_source_csv",
    }

    evidence = _column_profile(
        "run:run_source", "profile:run_source", "sha256:profile",
        ["response", "exposure", "stratum"],
    )
    submission = _profile_option(
        "ols", "opt_composed",
        rationale="Fit declared categorical and quadratic terms in one reviewable workflow.",
        assumptions=[],
        proposal=workflow_proposal(
            "prop_composed", workflow["target_exact"], workflow["preconditions_exact"], [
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
                            "categorical": ["stratum"],
                            "polynomials": [
                                {"column": "exposure", "degree": 2}
                            ],
                        }
                    ],
                }),
                dependent_step("test_quadratic", "model.joint_f_test", ["estimate"], {
                    "branch_id": "curved",
                    "term_selectors": [
                        {"kind": "polynomial", "column": "exposure"}
                    ],
                }),
                dependent_step("stationary_point", "model.quadratic_stationary_point", ["estimate"],
                    {"branch_id": "curved", "column": "exposure"}),
            ],
        ),
        digest="sha256:profile", source="profile:run_source",
    )
    agent = NotebookPlanningAgent(
        adapter=TextOnlyAdapter(),
        capability_catalog={"ols": {"model_type": "ols"}},
    )

    normalized = agent._validate_submissions(
        context, evidence, (submission,), {"ols": {"model_type": "ols"}}
    )
    draft = option_drafts_from_submissions(context, normalized)[0]

    # A composed workflow creates one independently registered primary model
    # result per declared branch.  The server owns this count and the registry
    # step label; a provider cannot make a healthy workflow fail by guessing
    # either from its human workflow step id.
    assert draft.expected_artifacts == (
        ExpectedArtifact(
            artifact_id="ols_1",
            artifact_type="model_result",
            required=True,
            count=2,
            step=None,
        ),
    )


def test_composed_workflow_derives_artifacts_from_each_declared_model_family(
    tmp_path: Path, monkeypatch,
) -> None:
    """A comparison workflow is admitted from its model steps, not one outer label."""

    context = replace(
        _context(make_project(tmp_path), active_head_run_id="run_source"),
        bounded_lineage=[
            {
                "node_id": "stage:raw",
                "kind": "dataset_stage",
                "stage": "source",
                "artifact_id": "_uploads/source.csv",
                "workflow_artifact_id": "raw_source_csv",
                "context_fingerprint": "nocv1:mixed-workflow-source",
            }
        ],
    )
    workflow = NotebookPlanningAgent._typed_operation_contracts(context)[
        "operation.multi_step"
    ]
    evidence = _column_profile(
        "run:run_source", "profile:run_source", "sha256:mixed-profile",
        ["response", "exposure", "firm", "year"],
    )
    submission = _profile_option(
        "panel_ols", "opt_mixed_models",
        rationale="Compare two declared, reviewable estimators over the same source.",
        assumptions=[],
        proposal=workflow_proposal(
            "prop_mixed_models", workflow["target_exact"], workflow["preconditions_exact"], [
                workflow_step("estimate_panel", "model.genesis", {
                    "model_family": "panel_ols",
                    "covariance": "clustered",
                    "entity_col": "firm",
                    "time_col": "year",
                    "branches": [
                        {
                            "branch_id": "within",
                            "outcome": "response",
                            "predictors": ["exposure"],
                        }
                    ],
                }),
                workflow_step("estimate_dummy_fe", "model.genesis", {
                    "model_family": "ols",
                    "covariance": "robust",
                    "branches": [
                        {
                            "branch_id": "dummy_fe",
                            "outcome": "response",
                            "predictors": ["exposure"],
                            "categorical": ["firm", "year"],
                        }
                    ],
                }),
            ],
        ),
        digest="sha256:mixed-profile", source="profile:run_source",
    )
    catalog = {
        "ols": {"model_type": "ols"},
        "panel_ols": {"model_type": "panel_ols"},
    }
    agent = NotebookPlanningAgent(adapter=TextOnlyAdapter(), capability_catalog=catalog)

    from workbench.contracts.workflow import graph

    checked = []
    original = graph._validate_step_spec

    def record(operation, spec):
        checked.append(spec["model_family"])
        return original(operation, spec)

    monkeypatch.setattr(graph, "_validate_step_spec", record)
    normalized = agent._validate_submissions(context, evidence, (submission,), catalog)
    assert checked == ["panel_ols", "ols"], "Reuse registry admission while checking the observed columns"
    assert normalized[0].expected_artifacts == (
        ExpectedArtifact("ols_1", "model_result", required=True, count=1, step=None),
        ExpectedArtifact("panel_ols_1", "model_result", required=True, count=1, step=None),
    )


def test_pure_p7_workflow_needs_no_synthetic_model_root(tmp_path: Path) -> None:
    """An ordinary analysis request may compile to one real P7 step directly."""

    source = ProjectionSource(
        kind="dataset",
        upload_sha256="a" * 64,
        filename="synthetic_control.csv",
        workflow_source=WorkflowSource(
            run_id="run_source",
            node_ref="stage:raw",
            artifact_id="raw_synthetic_control.csv",
            source_sha256="b" * 64,
        ),
    )
    context = replace(
        _context(make_project(tmp_path), projection_source=source.to_dict()),
        user_focus={
            "goal": (
                "Estimate the treatment effect for treated_sc after period 3 "
                "using d1, d2, and d3 as the comparison units."
            )
        },
    )
    workflow = NotebookPlanningAgent._typed_operation_contracts(context)[
        "operation.multi_step"
    ]
    evidence = _column_profile(
        "dataset:synthetic-control", "profile:synthetic-control", "sha256:synthetic-control-profile",
        ["treated_sc", "d1", "d2", "d3"],
    )
    submission = _profile_option(
        "synthetic_control.fit", "opt_synthetic_control",
        rationale="Estimate the requested counterfactual from the three comparison units.",
        assumptions=["Periods 0 through 2 define the pre-treatment interval."],
        proposal=workflow_proposal(
            "prop_synthetic_control", workflow["target_exact"], workflow["preconditions_exact"], [
                workflow_step("estimate_counterfactual", "synthetic_control.fit", {
                    "input_mode": "typed",
                    "column_bindings": {
                        "outcomes": ["treated_sc", "d1", "d2", "d3"]
                    },
                    "options": {
                        "treated_unit": "treated_sc",
                        "donor_pool": ["d1", "d2", "d3"],
                        "periods": [0, 1, 2, 3, 4, 5],
                        "pre_periods": [0, 1, 2],
                        "post_periods": [3, 4, 5],
                        "solver_policy": {
                            "solver": "scipy_slsqp",
                            "max_iter": 500,
                            "tolerance": 1e-10,
                            "constraint_tolerance": 1e-8,
                        },
                        "tolerance_policy": {
                            "weight_sum": 1e-8,
                            "constraint": 1e-8,
                            "finite": 0.0,
                        },
                    },
                })
            ],
        ),
        digest="sha256:synthetic-control-profile", source="profile:synthetic-control", claim=False,
    )
    catalog = {
        "synthetic_control.fit": {
            "capability_kind": "pack",
            "notebook_proposal_adapters": ["operation.multi_step"],
        }
    }
    agent = NotebookPlanningAgent(adapter=TextOnlyAdapter(), capability_catalog=catalog)

    normalized = agent._validate_submissions(context, evidence, (submission,), catalog)

    assert all(
        step["operation_id"] != "model.genesis"
        for step in normalized[0].proposal.changes["steps"]
    )
    assert normalized[0].expected_artifacts[0].artifact_type == "notebook_workflow_result"

    placebo_proposal = replace(
        submission.proposal,
        changes={
            "steps": [
                {
                    **submission.proposal.changes["steps"][0],
                    "operation_id": "synthetic_control.placebo",
                }
            ]
        },
    )
    leaked_schema_field = replace(
        submission,
        capability_id="synthetic_control.placebo",
        proposal=placebo_proposal,
        assumptions=("The placebo_policy remains unchanged.",),
    )
    with pytest.raises(
        NotebookPlanningContractError,
        match="user-visible option text contains internal protocol vocabulary",
    ):
        agent._assert_user_visible_domain_language(leaked_schema_field)


@pytest.mark.parametrize("workflow_available", [True, False])
def test_planning_packet_references_only_exact_duplicate_step_contracts(
    tmp_path: Path, workflow_available: bool
) -> None:
    from workbench.agent.planning.factory import _notebook_p7_capability_catalog

    source = ProjectionSource(
        kind="dataset",
        upload_sha256="a" * 64,
        filename="survey.csv",
        workflow_source=WorkflowSource(
            run_id="run_source",
            node_ref="stage:raw",
            artifact_id="raw_survey.csv",
            source_sha256="b" * 64,
        ) if workflow_available else None,
    )
    context = _context(make_project(tmp_path), projection_source=source.to_dict())
    catalog = _notebook_p7_capability_catalog()
    different = "synthetic_control.fit"
    catalog[different]["workflow_step_contract"]["ui_description"] = "A distinct description."
    catalog["custom.no_step"] = {"workflow_step_contract": {"description": "Catalog only."}}
    catalog["custom.no_contract"] = {"label": "Without a step contract"}
    original = json.loads(json.dumps(catalog))
    planner = NotebookPlanningAgent(adapter=TextOnlyAdapter(), capability_catalog=catalog)
    phase = planner.create_phase(context=context, initial_evidence=_evidence())
    request = phase.request([])
    packet = json.loads(request.messages[1]["content"])
    projected = packet["capability_catalog"]
    assert phase.checkpoint()["catalog"] == catalog
    assert json.loads(json.dumps(catalog)) == original

    if not workflow_available:
        assert "operation.multi_step" not in packet["context"]["typed_operation_contracts"]
        assert projected == original
        return

    keep_full = {different, "custom.no_step", "custom.no_contract"}
    assert {name for name, item in projected.items() if "workflow_step_contract_ref" not in item} == keep_full
    for operation_id, entry in original.items():
        wire_entry = dict(projected[operation_id])
        if operation_id not in keep_full:
            assert "workflow_step_contract" not in wire_entry
            pointer = wire_entry.pop("workflow_step_contract_ref")
            resolved = packet
            for component in pointer.split("/")[1:]:
                resolved = resolved[component.replace("~1", "/").replace("~0", "~")]
            wire_entry["workflow_step_contract"] = resolved
        assert wire_entry == entry


def test_ordinary_user_goal_reaches_a_typed_p7_plan_without_protocol_language(
    tmp_path: Path,
) -> None:
    """The user supplies an analysis goal; the provider supplies protocol fields."""

    source = ProjectionSource(
        kind="dataset",
        upload_sha256="a" * 64,
        filename="survey.csv",
        workflow_source=WorkflowSource(
            run_id="run_source",
            node_ref="stage:raw",
            artifact_id="raw_survey.csv",
            source_sha256="b" * 64,
        ),
    )
    ordinary_goal = "请帮我看看这份问卷数据里哪些变量缺失得最严重。"
    context = replace(
        _context(make_project(tmp_path), projection_source=source.to_dict()),
        user_focus={"goal": ordinary_goal, "interaction_mode": "action"},
    )
    pin = NotebookPlanningAgent._typed_operation_contracts(context)[
        "operation.multi_step"
    ]
    evidence = _column_profile(
        "dataset:survey", "profile:survey", "sha256:survey-profile",
        ["age", "income"],
    )
    adapter = ScriptedAdapter(
        [
            tool_request(
                "submit-p7", "submit_notebook_option_batch",
                {
                    "options": [
                        {
                            "rank": 1,
                            "rationale": "Summarize missing values for every column.",
                            "assumptions": [],
                            "capability_id": "missingness.profile",
                            "option_id": "opt_missingness",
                            "proposal": workflow_proposal(
                                'prop_missingness', pin['target_exact'], pin['preconditions_exact'],
                                [
                                    workflow_step('profile_missingness', 'missingness.profile',
                                        {'input_mode': 'frame', 'column_bindings': {}, 'options': {}}),
                                ],
                            ),
                            "expected_artifacts": [],
                            "evidence_refs": [
                                _citation("evidence:profile", "sha256:survey-profile", ["profile:survey"]),
                            ],
                            "comparative_claims": [],
                        },
                    ],
                },
            )
        ]
    )

    result = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={
            "missingness.profile": {
                "capability_kind": "pack",
                "notebook_proposal_adapters": ["operation.multi_step"],
            }
        },
    ).plan(context=context, initial_evidence=evidence)
    provider_context = json.loads(adapter.requests[0].messages[1]["content"])[
        "context"
    ]

    assert (
        provider_context["content"]["user_focus"]["goal"] == ordinary_goal
        and all(
            token not in ordinary_goal
            for token in ("operation.multi_step", "model.genesis", "capability_id")
        )
        and [
            step["operation_id"]
            for step in result.submissions[0].proposal.changes["steps"]
        ]
        == ["missingness.profile"]
        and result.submissions[0].expected_artifacts[0].artifact_type
        == "notebook_workflow_result"
    )


def test_workflow_capability_id_must_not_name_the_multi_step_envelope(tmp_path: Path) -> None:
    """The workflow envelope is not itself the requested analytical capability."""

    source = ProjectionSource(
        kind="dataset",
        upload_sha256="a" * 64,
        filename="source.csv",
        workflow_source=WorkflowSource(
            run_id="run_source",
            node_ref="stage:raw",
            artifact_id="raw-source.csv",
            source_sha256="b" * 64,
        ),
    )
    context = _context(make_project(tmp_path), projection_source=source.to_dict())
    workflow = NotebookPlanningAgent._typed_operation_contracts(context)[
        "operation.multi_step"
    ]
    submission = _submission(
        {
            "rank": 1,
            "rationale": "Use the declared workflow entry point.",
            "assumptions": [],
            "capability_id": "operation.multi_step",
            "option_id": "opt_wrong_capability_id",
            "proposal": workflow_proposal(
                "prop_wrong_capability_id", workflow["target_exact"], workflow["preconditions_exact"], [],
            ),
            "expected_artifacts": [],
            "evidence_refs": [],
            "comparative_claims": [],
        }
    )
    agent = NotebookPlanningAgent(
        adapter=TextOnlyAdapter(),
        capability_catalog={"ols": {"model_type": "ols"}},
    )

    with pytest.raises(NotebookPlanningContractError, match="must name a server-published") as caught:
        agent._validate_submissions(
            context,
            DataEvidencePackV1("dataset:source", ()),
            (submission,),
            {"ols": {"model_type": "ols"}},
        )

    correction = agent._correction_instruction(
        error=caught.value,
        context=context,
        evidence=DataEvidencePackV1("dataset:source", ()),
        correction_number=1,
    )
    assert "Do not use operation.multi_step itself" in correction
    assert "time_series.ets" in correction


def test_workflow_dependency_shape_error_gets_a_machine_actionable_correction(
    tmp_path: Path,
) -> None:
    """A provider must be told the exact list shape, not merely that a plan failed."""

    context = _context(make_project(tmp_path))
    correction = NotebookPlanningAgent._correction_instruction(
        error=NotebookPlanningContractError(
            "typed proposal failed registry validation: workflow step estimate depends_on "
            "must be step ids"
        ),
        context=context,
        evidence=DataEvidencePackV1("run:run_001", ()),
        correction_number=1,
    )

    assert "JSON array" in correction
    assert "[\"source_step\"]" in correction
    assert "omit depends_on" in correction
    assert "Never use a string, object, branch_id, or artifact id" in correction


def test_workflow_dependency_shape_distinguishes_omitted_empty_and_invalid_string() -> None:
    """No dependency and an empty dependency list are valid but not conflated with a string."""

    base = workflow_step("profile", "statistical.explore", {"operation": "summarize", "selected_columns": ["outcome"]})
    explicit_empty = dependent_step("detail", "statistical.explore", [],
        {"operation": "summarize_detail", "selected_columns": ["outcome"]})

    omitted = validate_workflow_steps([base])
    empty = validate_workflow_steps([explicit_empty])

    assert omitted[0]["depends_on"] == []
    assert empty[0]["depends_on"] == []
    with pytest.raises(OperationValidationError, match="depends_on must be step ids"):
        validate_workflow_steps([{**explicit_empty, "depends_on": "profile"}])


def test_provider_gets_workflow_step_envelope_correction_after_misplaced_spec_fields(
    tmp_path: Path,
) -> None:
    """A composed workflow must correct parameters misplaced beside ``spec``.

    The step envelope is shared by every workflow operation.  This regression
    protects the Provider correction loop without teaching it about a
    particular dataset, model, or exercise.
    """

    source = ProjectionSource(
        kind="dataset",
        upload_sha256="a" * 64,
        filename="source.csv",
        workflow_source=WorkflowSource(
            run_id="run_source",
            node_ref="stage:raw",
            artifact_id="raw-source.csv",
            source_sha256="b" * 64,
        ),
    )
    context = _context(make_project(tmp_path), projection_source=source.to_dict())
    workflow = NotebookPlanningAgent._typed_operation_contracts(context)[
        "operation.multi_step"
    ]
    evidence = _column_profile(
        "dataset:source", "profile:source", "sha256:profile",
        ["response", "exposure"],
    )
    option = {
        "rank": 1,
        "rationale": "Estimate a bounded, reviewable source-pinned model.",
        "assumptions": [],
        "capability_id": "ols",
        "option_id": "opt_workflow",
        "proposal": workflow_proposal(
            "prop_workflow", workflow["target_exact"], workflow["preconditions_exact"], [
                workflow_step("estimate", "model.genesis", {
                    "model_family": "ols",
                    "branches": [
                        {
                            "branch_id": "primary",
                            "outcome": "response",
                            "predictors": ["exposure"],
                        }
                    ],
                })
            ],
        ),
        "expected_artifacts": [
            {
                "artifact_id": "ols_1",
                "artifact_type": "model_result",
                "required": True,
                "count": 1,
                "step": "estimate",
            }
        ],
        "evidence_refs": [
            _citation("evidence:profile", "sha256:profile", ["profile:source"])
        ],
        "comparative_claims": [
            "evidence:profile confirms the declared source columns."
        ],
    }
    invalid = {"options": [json.loads(json.dumps(option))]}
    invalid_step = invalid["options"][0]["proposal"]["changes"]["steps"][0]
    invalid_step["operation"] = "fit"
    invalid_step["selected_columns"] = ["response", "exposure"]

    adapter = ScriptedAdapter(
        [
            _inspect("inspect-profile", "profile.v1", "dataset:active", {}),
            _submit("submit-invalid", invalid),
            _submit("submit-valid", {"options": [option]}),
        ]
    )
    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"ols": {"model_type": "ols"}},
        inspection_executor=lambda requests, current: evidence,
    )

    result = agent.plan(
        context=context,
        initial_evidence=DataEvidencePackV1("dataset:source", ()),
    )

    assert len(result.option_drafts) == 1
    correction = adapter.requests[2].messages[-1]["content"]
    assert "workflow step contains unknown field(s)" in correction
    assert "step_id, operation_id, spec" in correction
    assert "inside spec" in correction


def test_provider_can_request_three_distinct_bounded_inspections_before_submitting(
    tmp_path: Path,
) -> None:
    """Valid sequential inspections must not exhaust a two-turn implementation limit."""

    inspection_ids = ("profile.v1", "quality.v1", "time_index.v1")
    adapter = ScriptedAdapter(
        [
            _inspect(f"inspect-{inspection_id}", inspection_id, "run:active", {})
            for inspection_id in inspection_ids
        ]
        + [
            _submit("submit-after-inspections", _submit_call())
        ]
    )

    def inspect(requests: tuple[InspectionRequest, ...], current: DataEvidencePackV1) -> DataEvidencePackV1:
        del current
        inspection_id = requests[0].inspection_id
        if inspection_id == "time_index.v1":
            return _evidence()
        return DataEvidencePackV1(
            source_id="run:run_001",
            records=(
                EvidenceRecord(
                    evidence_id=f"evidence:{inspection_id}",
                    inspection_id=inspection_id,
                    source_refs=(f"{inspection_id}:run_001",),
                    protocol_version=f"{inspection_id}/v1",
                    status="completed",
                    result_hash=f"sha256:{inspection_id}",
                ),
            ),
        )

    result = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        inspection_executor=inspect,
    ).plan(
        context=_context(make_project(tmp_path)),
        initial_evidence=DataEvidencePackV1("run:run_001", ()),
    )

    assert [request.inspection_id for request in result.inspection_requests] == list(inspection_ids)
    assert len(result.option_drafts) == 1
    assert len(adapter.requests) == 4


def test_provider_reuses_an_identical_in_session_inspection_without_executing_it_twice(
    tmp_path: Path,
) -> None:
    """A repeated read-only request replays bounded evidence, not work or failure."""

    repeated = _inspect("inspect-time", "time_index.v1", "run:active", {})
    adapter = ScriptedAdapter(
        [
            repeated,
            {**repeated, "tool_call_id": "inspect-time-again"},
            _submit("submit-after-reuse", _submit_call()),
        ]
    )
    executions: list[tuple[InspectionRequest, ...]] = []

    def inspect(
        requests: tuple[InspectionRequest, ...], current: DataEvidencePackV1
    ) -> DataEvidencePackV1:
        del current
        executions.append(requests)
        return _evidence()

    result = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        inspection_executor=inspect,
        max_contract_corrections=0,
    ).plan(
        context=_context(make_project(tmp_path)),
        initial_evidence=DataEvidencePackV1("run:run_001", ()),
    )

    assert [request.inspection_id for request in result.inspection_requests] == ["time_index.v1"]
    assert len(executions) == 1
    assert len(adapter.requests) == 3


@pytest.mark.parametrize(("first", "second"), [({}, {"max_rows": 5}), ({"max_rows": 1}, {"max_rows": True})])
def test_provider_rejects_a_changed_duplicate_inspection_without_relabeling_evidence(
    tmp_path: Path, first, second,
) -> None:
    """Keep arguments type-sensitive when binding evidence to a repeated inspection."""

    adapter = ScriptedAdapter([
        _inspect(call_id, "time_index.v1", "run:active", arguments)
        for call_id, arguments in (("inspect-time", first), ("inspect-time-changed", second))
    ])
    executions: list[tuple[InspectionRequest, ...]] = []

    def inspect(
        requests: tuple[InspectionRequest, ...], current: DataEvidencePackV1
    ) -> DataEvidencePackV1:
        del current
        executions.append(requests)
        return _evidence()

    with pytest.raises(
        NotebookPlanningContractError,
        match="duplicate inspection id has conflicting arguments",
    ):
        NotebookPlanningAgent(
            adapter=adapter,
            capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
            inspection_executor=inspect,
            max_contract_corrections=0,
        ).plan(
            context=_context(make_project(tmp_path)),
            initial_evidence=DataEvidencePackV1("run:run_001", ()),
        )

    assert len(executions) == 1


def test_model_custom_planning_contract_exposes_intent_but_rejects_authority_fields(
    tmp_path: Path,
) -> None:
    project = make_project(tmp_path)
    context = _context(
        project,
        projection_source={
            "kind": "dataset",
            "upload_sha256": "a" * 64,
        },
    )
    contracts = NotebookPlanningAgent._typed_operation_contracts(context)
    assert contracts["model.custom"]["changes_allowed_fields"] == [
        "operation",
        "input_handle",
        "parameters",
        "consumer_slots",
    ]

    proposal = {
        "proposal_id": "prop_custom",
        "proposal_revision": 1,
        "operation_id": "model.custom",
        "operation_version": "v1",
        "target": {"dataset_source_id": "a" * 64},
        "preconditions": {
            "context_version": "node-operation-context/v1",
            "context_fingerprint": "fresh1:test",
            "owner_resolution": "dataset_projection",
        },
        "changes": {
            "operation": "fit",
            "input_handle": "table_1",
            "parameters": {"alpha": 0.1},
            "consumer_slots": ["report_projection"],
        },
    }
    parsed = _strict_typed_proposal(proposal)
    assert parsed.operation_id == "model.custom"
    assert parsed.changes["operation"] == "fit"

    with pytest.raises(NotebookPlanningContractError, match="server-owned"):
        _strict_typed_proposal(
            {
                **proposal,
                "changes": {
                    **proposal["changes"],
                    "binding_ref": "b" * 64,
                },
            }
        )


def test_provider_plan_runs_target_model_options_validator_before_accepting_batch(
    tmp_path: Path,
) -> None:
    """A provider proposal is not executable until the target pack accepts it."""

    calls = [_submit_call(), _submit_call()]
    adapter = ScriptedAdapter(
        [
            _inspect("inspect-1", "time_index.v1", "run:active", {},
                     reason="validate index"),
            _submit("submit-1", calls[0]),
            _submit("submit-2", calls[1]),
        ]
    )
    seen: list[dict] = []

    def validate_target(_context, submission) -> None:
        seen.append(dict(submission.proposal.changes["model_options"]))
        if len(seen) == 1:
            raise NotebookPlanningContractError(
                "model_options target contract rejected [MODEL_OPTIONS_INVALID_VALUE]"
            )

    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        inspection_executor=lambda requests, current: _evidence(),
        proposal_validator=validate_target,
    )

    result = _plan_empty_run(agent, tmp_path)

    assert len(result.option_drafts) == 1
    assert len(seen) == 2
    assert any(
        "model_options target contract rejected" in str(message.get("content"))
        for message in adapter.requests[2].messages
        if message.get("role") == "user"
    )


def test_provider_plan_surfaces_a_bounded_timeout(tmp_path: Path) -> None:
    class SlowAdapter:
        async def stream(self, request):
            await asyncio.sleep(0.05)
            yield ModelStreamEvent.done(request.request_id)

    agent = NotebookPlanningAgent(
        adapter=SlowAdapter(),
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        model_timeout_s=0.001,
    )

    with pytest.raises(NotebookPlanningTimeout, match="exceeded"):
        _plan_empty_run(agent, tmp_path)


def test_provider_plan_enforces_one_total_planning_budget(tmp_path: Path) -> None:
    class SlowCorrectingAdapter:
        async def stream(self, request):
            await asyncio.sleep(0.03)
            yield tool_event(request.request_id, "unknown", "unknown_tool", {})
            yield ModelStreamEvent.done(request.request_id)

    agent = NotebookPlanningAgent(
        adapter=SlowCorrectingAdapter(),
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        model_timeout_s=0.1,
        planning_timeout_s=0.05,
    )

    with pytest.raises(NotebookPlanningTimeout, match="total budget"):
        _plan_empty_run(agent, tmp_path)


def test_provider_plan_without_total_deadline_allows_bounded_corrections(
    tmp_path: Path,
) -> None:
    class SlowCorrectingAdapter:
        def __init__(self) -> None:
            self.requests: list[ModelRequest] = []

        async def stream(self, request):
            self.requests.append(request)
            await asyncio.sleep(0.04)
            if len(self.requests) < 4:
                yield tool_event(request.request_id, f"unknown-{len(self.requests)}", "unknown_tool", {})
            else:
                yield ModelStreamEvent.tool_call_delta(
                    request.request_id,
                    _submit("submit-1", _submit_call()),
                )
            yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")

    adapter = SlowCorrectingAdapter()
    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        model_timeout_s=0.05,
        planning_timeout_s=None,
    )

    result = agent.plan(
        context=_context(make_project(tmp_path)),
        initial_evidence=_evidence(),
    )

    assert len(adapter.requests) == 4
    assert len(result.option_drafts) == 1


def test_option_parser_rejects_more_than_three_options_at_typed_boundary() -> None:
    payload = _submit_call()
    payload["options"] = payload["options"] * 4

    with pytest.raises(NotebookPlanningContractError, match="at most 3"):
        _parse_submissions(payload)


def test_unregistered_inspection_is_rejected_before_execution_and_corrected(
    tmp_path: Path,
) -> None:
    adapter = ScriptedAdapter(
        [
            _inspect("forecast-1", "forecast_rolling_origin.v1", "run:active", {},
                     reason="compare candidates"),
            _submit("submit-1", _submit_call(run_id="run_001")),
        ]
    )
    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        available_inspections=("profile.v1", "quality.v1", "time_index.v1", "sample.v1"),
        inspection_executor=lambda requests, current: pytest.fail(
            "an unavailable inspection must not reach the executor"
        ),
    )

    result = agent.plan(
        context=_context(make_project(tmp_path)),
        initial_evidence=_evidence(),
    )

    assert len(result.option_drafts) == 1
    assert any(
        "inspection is not available" in str(message.get("content"))
        for message in adapter.requests[1].messages
        if message.get("role") == "user"
    )


def test_provider_plan_keeps_evidence_from_multiple_inspection_rounds(tmp_path: Path) -> None:
    profile = EvidenceRecord(
        evidence_id="evidence:profile",
        inspection_id="profile.v1",
        source_refs=("profile:run_001",),
        protocol_version="profile/v1",
        status="completed",
        observations={"row_count": 10},
        result_hash="sha256:profile-result",
    )
    calls = [
        _inspect("inspect-time", "time_index.v1", "run:active", {},
                     reason="validate index"),
        _inspect("inspect-profile", "profile.v1", "run:active", {},
                     reason="validate sample size"),
        tool_request(
            "submit-both", "submit_notebook_option_batch",
            {
                **_submit_call(),
                "options": [
                    {
                        **_submit_call()["options"][0],
                        "evidence_refs": [
                            _citation("evidence:time", "sha256:time-result", ["time_index:run_001"]),
                            _citation("evidence:profile", "sha256:profile-result", ["profile:run_001"]),
                        ],
                    },
                ],
            },
        ),
    ]
    adapter = ScriptedAdapter(calls)

    def inspect(requests, current):
        del current
        if requests[0].inspection_id == "time_index.v1":
            return _evidence()
        return DataEvidencePackV1(source_id="run:run_001", records=(profile,))

    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        inspection_executor=inspect,
    )

    result = _plan_empty_run(agent, tmp_path)

    assert {record.evidence_id for record in result.evidence_pack.records} == {
        "evidence:time",
        "evidence:profile",
    }
    assert result.option_drafts[0].evidence_refs[-1].evidence_id == "evidence:profile"
    assert "evidence:time" in adapter.requests[2].messages[-1]["content"]
    assert "evidence:profile" in adapter.requests[2].messages[-1]["content"]


def test_provider_gets_bounded_correction_for_invalid_inspection_id(tmp_path: Path) -> None:
    adapter = ScriptedAdapter(
        [
            _inspect("inspect-invalid", "inspect_head", "run:active", {}),
            _time_index_call(),
            _submit("submit-valid", _submit_call()),
        ]
    )
    executor_calls: list[tuple[InspectionRequest, ...]] = []
    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {}},
        inspection_executor=lambda requests, current: (executor_calls.append(requests) or _evidence()),
    )

    result = _plan_empty_run(agent, tmp_path)

    assert result.inspection_requests[0].inspection_id == "time_index.v1"
    assert len(executor_calls) == 1
    assert len(adapter.requests) == 3
    correction_messages = adapter.requests[1].messages
    assert any(message.get("role") == "tool" and "rejected" in message["content"] for message in correction_messages)
    assert "inspect_head" in correction_messages[-1]["content"]
    assert "time_index.v1" in correction_messages[-1]["content"]
    assert "forecast_rolling_origin.v1" not in correction_messages[-1]["content"], (
        "suggest only the inspection ids advertised in the current phase")


def test_provider_gets_projection_target_correction_for_failed_inspection(tmp_path: Path) -> None:
    adapter = ScriptedAdapter(
        [
            _inspect("inspect-wrong-target", "profile.v1", "dataset:active", {}),
            _inspect("inspect-right-target", "profile.v1", "run:active", {}),
            _submit("submit-valid", _submit_call()),
        ]
    )
    failed = DataEvidencePackV1(
        "run:run_001",
        (
            EvidenceRecord(
                evidence_id="evidence:target-failed",
                inspection_id="profile.v1",
                source_refs=("inspection_failure:run:run_001",),
                protocol_version="inspection-error/v1",
                status="failed",
                failure_code="TARGET_REF_INVALID",
                result_hash="sha256:target-failed",
            ),
        ),
    )
    calls = 0

    def execute(requests, current):
        nonlocal calls
        calls += 1
        if calls == 1:
            return failed
        return DataEvidencePackV1(
            "run:run_001",
            (
                *_evidence().records,
                EvidenceRecord(
                    evidence_id="evidence:profile-recovered",
                    inspection_id="profile.v1",
                    source_refs=("dataset_profile:run_001",),
                    protocol_version="profile/v1",
                    status="completed",
                    observations={"row_count": 35},
                    result_hash="sha256:profile-recovered",
                ),
            ),
        )

    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {}},
        inspection_executor=execute,
    )
    context = _context(
        make_project(tmp_path),
        projection_source={"kind": "run", "run_id": "run_001"},
    )

    result = agent.plan(context=context, initial_evidence=DataEvidencePackV1("run:run_001", ()))

    assert len(result.option_drafts) == 1
    assert result.decision.outcome == "recommended"
    assert any("TARGET_REF_INVALID" in str(message) for message in adapter.requests[1].messages)
    assert calls == 2
    messages = adapter.requests[1].messages
    assert [call["tool_call_id"] for m in messages for call in m.get("tool_calls", ())] == ["inspect-wrong-target"]
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["inspect-wrong-target"], (
        "Preserve exactly one receipt per failed inspection when adding the revision instructions"
    )
    assert any(
        "target_ref exactly 'run:active'" in str(message)
        for message in adapter.requests[1].messages
    )


def test_provider_gets_bounded_correction_for_invalid_submission(tmp_path: Path) -> None:
    invalid = _submit_call()
    invalid["options"][0]["evidence_refs"][0]["result_hash"] = "sha256:not-the-time-result"
    correction = _submission_correction(tmp_path, invalid)
    assert "option evidence ref is missing, changed, or incomplete" in correction
    assert "sha256:time-result" in correction


def test_provider_rewrites_internal_protocol_vocabulary_before_user_visibility(
    tmp_path: Path,
) -> None:
    """Typed execution details must not leak into visible rationale or assumptions."""

    invalid = _submit_call()
    invalid["options"][0]["assumptions"] = [
        "The server-side typed adapter contract supplies the remaining fields."
    ]
    adapter = ScriptedAdapter(
        [
            _time_index_call(),
            _submit("submit-protocol-leak", invalid),
            _submit("submit-domain-language", _submit_call()),
        ]
    )
    agent = _ets_agent(adapter)

    result = _plan_empty_run(agent, tmp_path)

    assert len(result.option_drafts) == 1
    assert len(adapter.requests) == 3
    correction = adapter.requests[2].messages[-1]["content"]
    assert "user-visible option text contains internal protocol vocabulary" in correction
    assert "domain language" in correction
    assert all(
        "typed adapter" not in text.casefold()
        for draft in result.option_drafts
        for text in (draft.rationale, *draft.assumptions)
    )


def test_provider_corrects_a_server_recommendation_validation_error(tmp_path: Path) -> None:
    """Server-side recommendation rejection remains a bounded Agent correction.

    This occurs after a syntactically valid provider submission.  It must not
    escape as a generic request error because the Agent can submit a corrected,
    evidence-bound candidate batch on its next turn.
    """

    class RejectOnceRecommendationValidator:
        def __init__(self) -> None:
            self.calls = 0
            self.delegate = RecommendationValidator()

        def decide(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RecommendationValidationError("candidate batch is not comparable")
            return self.delegate.decide(**kwargs)

    adapter = ScriptedAdapter(
        [
            _time_index_call(),
            _submit("submit-rejected", _submit_call()),
            _submit("submit-corrected", _submit_call()),
        ]
    )
    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {}},
        inspection_executor=lambda requests, current: _evidence(),
        recommendation_validator=RejectOnceRecommendationValidator(),
    )

    result = _plan_empty_run(agent, tmp_path)

    assert len(result.option_drafts) == 1
    assert len(adapter.requests) == 3
    assert "server recommendation validation failed" in adapter.requests[2].messages[-1]["content"]


def test_provider_accepts_comparative_claim_bound_by_structured_evidence_ref(
    tmp_path: Path,
) -> None:
    """The evidence_refs field, not prose text, binds a comparison claim."""

    submission = _submit_call()
    submission["options"][0]["comparative_claims"] = [
        "The observed time index supports this registered path."
    ]
    agent = NotebookPlanningAgent(
        adapter=SequencedAdapter(submission),
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        inspection_executor=lambda requests, current: _evidence(),
    )

    result = _plan_empty_run(agent, tmp_path)

    assert len(result.option_drafts) == 1


def test_provider_correction_names_only_completed_refs_after_partial_sample_rejection() -> None:
    evidence = DataEvidencePackV1(
        source_id="dataset:active",
        records=(
            EvidenceRecord(
                evidence_id="evidence:profile",
                inspection_id="profile.v1",
                source_refs=("profile:dataset",),
                protocol_version="profile/v1",
                status="completed",
                observations={"columns": [{"name": "outcome"}, {"name": "predictor"}]},
                result_hash="sha256:profile",
            ),
            EvidenceRecord(
                evidence_id="evidence:sample",
                inspection_id="sample.v1",
                source_refs=("sample:dataset",),
                protocol_version="sample/v1",
                status="partial",
                observations={"columns": [{"name": "outcome"}]},
                omissions=(
                    {
                        "section": "sample.columns",
                        "included_count": 8,
                        "available_count": 18,
                        "reason": "sample_column_cap",
                    },
                ),
                result_hash="sha256:sample",
            ),
        ),
    )

    message = NotebookPlanningAgent._correction_instruction(
        error=NotebookPlanningContractError(
            "option evidence ref is missing, changed, or incomplete"
        ),
        context=object(),  # this correction does not consult planning context
        evidence=evidence,
        correction_number=1,
    )

    assert "evidence:profile" in message
    assert "sha256:profile" in message
    assert "evidence:sample" in message
    assert "partial" in message
    assert "must not be cited as completed" in message


def _first_correction(error):
    return NotebookPlanningAgent._correction_instruction(
        error=NotebookPlanningContractError(error), context=object(),
        evidence=DataEvidencePackV1("dataset:active", ()), correction_number=1,
    )


def test_provider_correction_closes_option_batch_top_level_shape() -> None:
    message = _first_correction(
        "option tool arguments must contain only options"
    )

    assert "exactly one top-level field named options" in message
    assert "Do not include" in message
    assert "reasoning" in message


def test_provider_correction_closes_option_submission_field_shape() -> None:
    message = _first_correction(
        "option submission fields are incomplete or unknown"
    )

    assert "rank, rationale, proposal, evidence_refs" in message
    assert "comparative_claims, capability_id, and option_id" in message
    assert "Do not add reasoning" in message


def test_provider_option_envelope_is_repaired_once_from_server_evidence() -> None:
    """Wrapper omissions do not consume a provider correction turn.

    The model still supplies the executable proposal and rationale.  Evidence
    references, the empty comparative-claim set, and the option identity are
    deterministic server-owned envelope fields and can be filled without
    weakening the later typed validation.
    """

    payload = _submit_call(capability_id="ols")
    option = payload["options"][0]
    option.pop("evidence_refs")
    option.pop("comparative_claims")
    option.pop("option_id")
    option.pop("capability_id")
    option["proposal"]["operation_id"] = "model.genesis"
    option["proposal"]["target"] = {"dataset_source_id": "sha256:upload"}
    option["proposal"]["changes"] = {
        "model_params": {
            "model_type": "ols",
            "y": "outcome",
            "x": ["treatment"],
        }
    }
    normalized = _canonicalize_provider_option_batch(
        payload,
        evidence=_evidence(),
        catalog={"ols": {"model_type": "ols"}},
    )

    parsed = _parse_submissions(normalized)
    assert parsed[0].option_id == "option_1"
    assert parsed[0].capability_id == "ols"
    assert parsed[0].comparative_claims == ()
    assert parsed[0].evidence_refs[0].evidence_id == "evidence:time"


@pytest.mark.parametrize("stale_label", [False, True])
@pytest.mark.parametrize("field, value", [("covariance", "robust"), ("model_options", {"covariance": "robust"})])
def test_planner_uses_the_nested_family_to_drop_unsupported_settings(stale_label, field, value):
    proposal = model_proposal("study", "sha256:upload", {}, {
        "model_type": "logit", "y": "outcome", "x": ["x"], field: value,
    })
    proposal["changes"]["model_options"] = {"covariance": "robust"}
    candidate = _profile_option("ols" if stale_label else "logit", "opt-logit",
                                rationale="Binary outcome.", assumptions=[], proposal=proposal,
                                digest="sha256:profile", source="profile:dataset", claim=False)
    policy = {"supported": False, "allowed_fields": []}
    if not stale_label:
        policy.update(forbidden_fields=["covariance", "model_options"], submission_rule="omit_model_options")
    catalog = {"logit": {"model_type": "logit", "notebook_model_options_policy": policy},
               "ols": {"model_type": "ols", "notebook_model_options_policy": {
                   "supported": True, "allowed_fields": ["covariance"]}}}
    normalized = NotebookPlanningAgent._strip_unsupported_model_options(candidate, catalog)
    assert normalized.proposal.changes == {"model_params": {"model_type": "logit", "y": "outcome", "x": ["x"]}}


def test_provider_correction_omits_unsupported_model_options() -> None:
    message = _first_correction(
        "model_options target contract rejected [MODEL_OPTIONS_UNSUPPORTED]: "
        "Model type panel_ols does not declare model_options."
    )

    assert "omit model_options entirely" in message
    assert "related model family" in message


def test_provider_correction_omits_legacy_covariance_for_non_ols_family() -> None:
    message = _first_correction(
        "typed proposal failed registry validation: "
        "model.genesis logit does not accept OLS covariance settings"
    )

    assert "model_params.covariance" in message
    assert "model_options" in message
    assert "omit" in message


def test_provider_correction_keeps_ols_model_options_narrow() -> None:
    message = _first_correction(
        "model_options target contract rejected [OLS_MODEL_OPTIONS_UNKNOWN_FIELD]: "
        "Model type ols rejected model_options: OLS model_options contains unsupported field(s): branches"
    )

    assert "OLS model_options may contain" in message
    assert "covariance field" in message
    assert "branches" in message
    assert "operation.multi_step" in message


def test_provider_correction_keeps_expected_artifact_with_selected_capability() -> None:
    message = _first_correction(
        "expected artifact failed published artifact vocabulary validation: "
        "'logit_1' is not in the published artifact vocabulary"
    )

    assert "selected capability" in message
    assert "logit_1" in message
    assert "ols_1" in message


def _partial_sample_pack():
    sample = EvidenceRecord("evidence:sample", "sample.v1", ("sample:run_001",), "sample/v1", "partial",
                            observations={"columns": [{"name": "outcome"}]},
                            omissions=({"section": "sample.columns", "reason": "sample_column_cap"},),
                            result_hash="sha256:sample-result")
    return DataEvidencePackV1("run:run_001", (*_evidence().records, sample))


def test_provider_prompt_separates_completed_and_partial_evidence_refs(tmp_path):
    evidence = _partial_sample_pack()
    context = _rerun_context(tmp_path)
    adapter = ScriptedAdapter(
        [
            _submit("submit-1", _pinned_rerun_submit_call(context))
        ]
    )
    agent = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
    )

    agent.plan(context=context, initial_evidence=evidence)

    payload = json.loads(adapter.requests[0].messages[1]["content"])
    policy = payload["evidence_citation_policy"]
    assert policy["completed_evidence_refs"] == [
        _citation("evidence:time", "sha256:time-result", ["time_index:run_001"])
    ]
    assert policy["non_citable_evidence"] == [
        {
            "evidence_id": "evidence:sample",
            "status": "partial",
            "omissions": [{"section": "sample.columns", "reason": "sample_column_cap"}],
        }
    ]


@pytest.mark.parametrize("inspection_id, pack", [("sample.v1", _partial_sample_pack), ("time_index.v1", _evidence)])
def test_provider_reuses_a_canonical_terminal_inspection(tmp_path, inspection_id, pack):
    context = _rerun_context(tmp_path)
    request = _inspect("repeat", inspection_id, "run:active", {},
                       reason="remove the column cap" if inspection_id == "sample.v1" else None)
    adapter = ScriptedAdapter([request, _submit("submit-after-reuse", _pinned_rerun_submit_call(context))])
    agent = NotebookPlanningAgent(
        adapter=adapter, capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
        inspection_executor=lambda *_: pytest.fail("reuse completed and terminal partial inspections"),
    )
    result = agent.plan(context=context, initial_evidence=pack())
    assert len(result.option_drafts) == 1
    assert json.loads(adapter.requests[1].messages[-1]["content"])["reused_inspection_ids"] == [inspection_id]


def test_provider_normalizes_server_owned_dataset_pin_without_correction_turn(tmp_path: Path) -> None:
    upload_sha256 = "sha256:upload-123"
    context = _dataset_context(tmp_path, upload_sha256)
    genesis_preconditions = _node_preconditions(context)
    invalid = _submit_call()
    invalid["options"][0]["proposal"] = {
        **invalid["options"][0]["proposal"],
        "operation_id": "model.genesis",
        "target": {"dataset_source_id": "sha256:not-the-upload"},
        "preconditions": genesis_preconditions,
        "changes": {"model_params": {"model_type": "ols", "y": "outcome", "x": ["treatment"]}},
    }
    adapter = ScriptedAdapter(
        [
            _inspect("inspect-valid", "profile.v1", "dataset:active", {}),
            _submit("submit-invalid", invalid),
        ]
    )
    agent = _ets_agent(adapter)

    result = agent.plan(
        context=context,
        initial_evidence=DataEvidencePackV1("dataset", ()),
    )

    assert len(result.option_drafts) == 1
    assert len(adapter.requests) == 2
    assert result.option_drafts[0].proposal.target == {"dataset_source_id": upload_sha256}


def test_dataset_root_submission_is_canonicalized_to_server_owned_source_pin(
    tmp_path: Path,
) -> None:
    """A provider cannot redirect a dataset-bound Notebook proposal.

    The Notebook already has one immutable source projection.  A malformed
    provider pin is therefore not a user choice that needs a retry; it is
    server-owned envelope data and should be normalized before model-family
    validation.  This keeps source binding as one generic boundary rule for
    every native model family.
    """

    upload_sha256 = "sha256:canonical-upload"
    context = _dataset_context(tmp_path, upload_sha256)
    genesis_preconditions = _node_preconditions(context)
    submission = _submission(
        {
            "rank": 1,
            "rationale": "The source profile supports the declared model.",
            "capability_id": "ols",
            "option_id": "opt-ols-source-pin",
            "proposal": model_proposal(
                "prop-ols-source-pin", "sha256:provider-guessed", genesis_preconditions, {
                    "model_type": "ols",
                    "y": "outcome",
                    "x": ["treatment"],
                },
            ),
            "expected_artifacts": [
                _required("ols_1", "model_result")
            ],
            "evidence_refs": [
                _citation("evidence:time", "sha256:time-result", ["time_index:run_001"])
            ],
            "comparative_claims": [],
        }
    )

    (normalized,) = NotebookPlanningAgent(
        adapter=TextOnlyAdapter(),
        capability_catalog={"ols": {"model_type": "ols"}},
    )._validate_submissions(
        context,
        _evidence(),
        (submission,),
        {"ols": {"model_type": "ols"}},
    )

    assert normalized.proposal.target == {"dataset_source_id": upload_sha256}


def test_native_capability_artifacts_are_canonicalized_from_published_vocabulary(
    tmp_path: Path,
) -> None:
    """Native result ids are server output, not provider guesses."""

    upload_sha256 = "sha256:canonical-artifact-upload"
    context = _dataset_context(tmp_path, upload_sha256)
    payload = _submit_call(capability_id="logit")
    option = payload["options"][0]
    option["proposal"] = {
        **option["proposal"],
        "operation_id": "model.genesis",
        "target": {"dataset_source_id": upload_sha256},
        "preconditions": _node_preconditions(context),
        "changes": {
            "model_params": {
                "model_type": "logit",
                "y": "outcome",
                "x": ["treatment"],
            }
        },
    }
    option["expected_artifacts"] = [
        _required("provider_guess", "json")
    ]

    (normalized,) = NotebookPlanningAgent(
        adapter=TextOnlyAdapter(),
        capability_catalog={"logit": {"model_type": "logit"}},
    )._validate_submissions(
        context,
        _evidence(),
        (_submission(option),),
        {"logit": {"model_type": "logit"}},
    )

    assert normalized.expected_artifacts == (
        ExpectedArtifact(
            artifact_id="logit_1",
            artifact_type="model_result",
            required=True,
            count=1,
            step=None,
        ),
    )


def test_genesis_stale_capability_label_is_bound_to_nested_model_family(
    tmp_path: Path,
) -> None:
    """One stale wrapper label must not select OLS policy or artifacts."""

    upload_sha256 = "sha256:stale-capability-label"
    context = _dataset_context(tmp_path, upload_sha256)
    option = _submit_call(capability_id="ols")["options"][0]
    option["proposal"] = {
        **option["proposal"],
        "operation_id": "model.genesis",
        "target": {"dataset_source_id": upload_sha256},
        "preconditions": _node_preconditions(context),
        "changes": {
            "model_params": {
                "model_type": "logit",
                "y": "outcome",
                "x": ["treatment"],
                "model_options": {"covariance": "robust"},
            },
            "model_options": {"covariance": "robust"},
        },
    }
    submission = _submission(option)
    catalog = {
        "ols": {
            "model_type": "ols",
            "notebook_model_options_policy": {
                "supported": True,
                "allowed_fields": ["covariance"],
            },
        },
        "logit": {
            "model_type": "logit",
            "notebook_model_options_policy": {
                "supported": False,
                "allowed_fields": [],
            },
        },
    }

    normalized = NotebookPlanningAgent(
        adapter=TextOnlyAdapter(), capability_catalog=catalog
    )._validate_submissions(context, _evidence(), (submission,), catalog)

    assert normalized[0].capability_id == "logit"
    assert "model_options" not in normalized[0].proposal.changes
    assert normalized[0].expected_artifacts == (
        ExpectedArtifact("logit_1", "model_result", required=True, count=1, step=None),
    )


def test_provider_normalizes_incomplete_genesis_preconditions_without_correction_turn(
    tmp_path: Path,
) -> None:
    upload_sha256 = "sha256:upload-preconditions"
    context = _dataset_context(tmp_path, upload_sha256)
    invalid = _submit_call()
    invalid["options"][0]["proposal"] = {
        **invalid["options"][0]["proposal"],
        "operation_id": "model.genesis",
        "target": {"dataset_source_id": upload_sha256},
        "preconditions": {},
        "changes": {"model_params": {"model_type": "ols", "y": "outcome", "x": ["treatment"]}},
    }
    adapter = ScriptedAdapter(
        [
            _inspect("inspect-valid", "profile.v1", "dataset:active", {}),
            _submit("submit-invalid", invalid),
        ]
    )
    agent = _ets_agent(adapter)

    result = agent.plan(context=context, initial_evidence=DataEvidencePackV1("dataset", ()))

    assert len(result.option_drafts) == 1
    assert len(adapter.requests) == 2
    assert result.option_drafts[0].proposal.preconditions == _node_preconditions(context)


def test_provider_normalizes_custom_dataset_pin_without_provider_guess(
    tmp_path: Path,
) -> None:
    """Custom dataset proposals use the same source-owned pin as Genesis."""

    upload_sha256 = "sha256:custom-source-pin"
    context = _dataset_context(tmp_path, upload_sha256)
    option = _submit_call(capability_id="custom-capability")["options"][0]
    option["proposal"] = {
        **option["proposal"],
        "operation_id": "model.custom",
        "target": {},
        "preconditions": {},
        "changes": {
            "operation": "fit",
            "input_handle": "dataset:active",
            "parameters": {},
            "consumer_slots": ["result"],
        },
    }
    submission = _submission(option)

    normalized = NotebookPlanningAgent._canonicalize_server_owned_pins(
        context, submission
    )

    assert normalized.proposal.target == {"dataset_source_id": upload_sha256}
    assert normalized.proposal.preconditions == _node_preconditions(context)


def test_notebook_agent_accepts_did_genesis_with_family_timing_and_no_covariates(
    tmp_path: Path,
) -> None:
    """The typed planner must not impose OLS X requirements on DID options."""

    upload_sha256 = "sha256:upload-did"
    context = _dataset_context(tmp_path, upload_sha256)
    evidence = _column_profile(
        "dataset:active", "profile:dataset", "sha256:did-profile",
        ["outcome", "unit", "period", "first_treat"],
    )
    submission = _profile_option(
        "cs_did", "opt_cs_did",
        rationale="The declared timing fields support a cohort DID design.",
        assumptions=["cohort timing is correctly recorded"],
        proposal=model_proposal("prop_cs_did", upload_sha256, _node_preconditions(context), {
            "model_type": "cs_did",
            "y": "outcome",
            "x": [],
            "entity_col": "unit",
            "time_col": "period",
            "cohort_col": "first_treat",
        }),
        digest="sha256:did-profile", source="profile:dataset", model_id="cs_did_1",
    )
    catalog = {"cs_did": {"model_type": "cs_did"}}

    normalized = NotebookPlanningAgent(
        adapter=TextOnlyAdapter(), capability_catalog=catalog
    )._validate_submissions(context, evidence, (submission,), catalog)

    assert normalized[0].proposal.changes["model_params"]["cohort_col"] == "first_treat"


def test_notebook_agent_rejects_an_incomplete_iv_genesis_spec(
    tmp_path: Path,
) -> None:
    """An IV option needs both declared endogeneity and instrument columns."""

    upload_sha256 = "sha256:upload-iv"
    context = _dataset_context(tmp_path, upload_sha256)
    evidence = _column_profile(
        "dataset:active", "profile:dataset", "sha256:iv-profile",
        ["outcome", "endogenous", "instrument"],
    )
    submission = _profile_option(
        "iv_2sls", "opt_iv",
        rationale="The proposed IV design needs an instrument declaration.",
        assumptions=["the instrument is relevant and exogenous"],
        proposal=model_proposal("prop_iv", upload_sha256, _node_preconditions(context), {
            "model_type": "iv_2sls",
            "y": "outcome",
            "x": [],
            "iv_endog": ["endogenous"],
        }),
        digest="sha256:iv-profile", source="profile:dataset", model_id="iv_2sls_1",
    )
    catalog = {"iv_2sls": {"model_type": "iv_2sls"}}

    with pytest.raises(
        NotebookPlanningContractError,
        match="model.genesis iv_2sls requires a non-empty iv_instruments column list",
    ):
        NotebookPlanningAgent(
            adapter=TextOnlyAdapter(), capability_catalog=catalog
        )._validate_submissions(context, evidence, (submission,), catalog)

    completed_params = dict(submission.proposal.changes["model_params"])
    completed_params["iv_instruments"] = ["instrument"]
    complete_submission = replace(
        submission,
        proposal=TypedProposal.from_dict(
            {
                **submission.proposal.to_dict(),
                "changes": {"model_params": completed_params},
            }
        ),
    )
    normalized = NotebookPlanningAgent(
        adapter=TextOnlyAdapter(), capability_catalog=catalog
    )._validate_submissions(context, evidence, (complete_submission,), catalog)

    assert normalized[0].proposal.changes["model_params"]["iv_instruments"] == ["instrument"]


@pytest.mark.parametrize("active_head_run_id", [None, "run_001"])
def test_notebook_agent_admits_recipe_genesis_without_y_or_x_and_rejects_legacy_shape(
    tmp_path: Path, active_head_run_id: str | None
) -> None:
    """A Recipe is a separate input contract, not a univariate regression."""

    upload_sha256 = "sha256:upload-recipe"
    context = _context(
        make_project(tmp_path),
        active_head_run_id=active_head_run_id,
        projection_source={"kind": "dataset", "upload_sha256": upload_sha256},
    )
    evidence = _column_profile(
        "dataset:active", "profile:dataset", "sha256:recipe-profile",
        ["when", "value"],
    )
    model_params = {
        "model_type": "time_series.ets",
        "model_options": {
            "time_column": "when",
            "value_column": "value",
            "error": "add",
            "trend": None,
                "seasonal": None,
                "damped_trend": False,
                "time_index_semantics": "observation_order",
            },
        }
    submission = _profile_option(
        "time_series.ets", "opt_recipe",
        rationale="The evidence-backed time and value fields define one series.",
        assumptions=["the declared observation order is meaningful"],
        proposal=model_proposal(
            "prop_recipe", upload_sha256, _node_preconditions(context), model_params,
        ),
        digest="sha256:recipe-profile", source="profile:dataset", model_id="ets_1",
    )
    catalog = {"time_series.ets": {"model_type": "time_series.ets"}}
    agent = NotebookPlanningAgent(adapter=TextOnlyAdapter(), capability_catalog=catalog)

    normalized = agent._validate_submissions(context, evidence, (submission,), catalog)

    assert normalized[0].proposal.changes["model_params"] == model_params

    legacy_params = {**model_params, "y": "value"}
    legacy_submission = replace(
        submission,
        proposal=TypedProposal.from_dict(
            {
                **submission.proposal.to_dict(),
                "changes": {"model_params": legacy_params},
            }
        ),
    )
    with pytest.raises(
        NotebookPlanningContractError,
        match="RECIPE_REGRESSION_FIELD_FORBIDDEN",
    ):
        agent._validate_submissions(context, evidence, (legacy_submission,), catalog)


def test_notebook_agent_applies_recipe_memory_default_then_rechecks_current_columns(
    tmp_path: Path,
) -> None:
    """A bounded Recipe default remains subject to current evidence validation."""

    upload_sha256 = "sha256:upload-recipe-memory"
    context = _memory_context(
        _dataset_context(tmp_path, upload_sha256), "recipe-memory",
        memory_id="memory-recipe-observation-order", revision=3, content_hash="b" * 64,
        domain="time-series", match="project-domain",
        lesson="This source is an observation-order series.",
        target="model.genesis.time_series.ets.time_index_semantics.observation_order",
    )
    complete_evidence = DataEvidencePackV1(
        source_id="dataset:active",
        records=(
            EvidenceRecord(
                evidence_id="evidence:recipe-profile",
                inspection_id="profile.v1",
                source_refs=("profile:recipe-dataset",),
                protocol_version="profile/v1",
                status="completed",
                observations={"columns": [{"name": "when"}, {"name": "value"}]},
                result_hash="sha256:recipe-memory-profile",
            ),
        ),
    )
    submission = _profile_option(
        "time_series.ets", "opt-recipe-memory",
        rationale="The verified source contains one time-indexed series.",
        assumptions=["Observation order is the approved interpretation."],
        proposal=model_proposal("prop-recipe-memory", upload_sha256, _node_preconditions(context), {
            "model_type": "time_series.ets",
            "model_options": {
                "time_column": "when",
                "value_column": "value",
                "error": "add",
                "trend": None,
                "seasonal": None,
                "damped_trend": False,
            },
        }),
        digest="sha256:recipe-memory-profile", source="profile:recipe-dataset", model_id="ets_1",
        evidence="evidence:recipe-profile",
    )
    catalog = {"time_series.ets": {"model_type": "time_series.ets"}}
    agent = NotebookPlanningAgent(adapter=TextOnlyAdapter(), capability_catalog=catalog)

    (normalized,) = agent._validate_submissions(
        context, complete_evidence, (submission,), catalog
    )

    assert normalized.proposal.changes["model_params"]["model_options"][
        "time_index_semantics"
    ] == "observation_order"
    params = submission.proposal.changes["model_params"]

    def with_options(inner, outer):
        changes = {"model_params": inner, "model_options": outer}
        return replace(submission, proposal=replace(submission.proposal, changes=changes))

    legacy = with_options({"model_type": params["model_type"]}, params["model_options"])
    assert agent._validate_submissions(context, complete_evidence, (legacy,), catalog) == (normalized,)
    for patch in ({"value_column": "when"}, {"damped_trend": 0}):
        conflicting = with_options(params, {**params["model_options"], **patch})
        with pytest.raises(NotebookPlanningContractError, match="MODEL_OPTIONS_CONFLICT"):
            agent._validate_submissions(context, complete_evidence, (conflicting,), catalog)
    assert normalized.proposal.memory_default_sources[0] == MemoryDefaultSource(
        memory_id="memory-recipe-observation-order",
        revision=3,
        target_ref="model.genesis.time_series.ets.time_index_semantics.observation_order",
        target_label="Time-index interpretation",
        method_risk="high",
        restore_value=None,
    )

    missing_value_evidence = replace(
        complete_evidence,
        records=(
            replace(
                complete_evidence.records[0],
                observations={"columns": [{"name": "when"}]},
            ),
        ),
    )
    with pytest.raises(NotebookPlanningContractError, match="RECIPE_SOURCE_COLUMN_MISSING"):
        agent._validate_submissions(context, missing_value_evidence, (submission,), catalog)


def test_recipe_model_options_rejection_republishes_exact_required_inputs(
    tmp_path: Path,
) -> None:
    correction = NotebookPlanningAgent._correction_instruction(
        error=NotebookPlanningContractError(
            "RECIPE_MODEL_OPTIONS_REQUIRED: time_series.ets requires a model_options object."
        ),
        context=_context(make_project(tmp_path)),
        evidence=_evidence(),
        correction_number=1,
    )

    assert "time_series.ets" in correction
    assert "model_params.model_options" in correction
    assert "model_options" in correction
    assert "time_column" in correction
    assert "value_column" in correction


def test_notebook_agent_applies_a_current_memory_default_with_exact_provenance(
    tmp_path: Path,
) -> None:
    """A planner cannot turn a hint into an unowned or free-text default."""

    upload_sha256 = "sha256:upload-memory-default"
    context = _memory_context(
        _dataset_context(tmp_path, upload_sha256), "memory-default",
        memory_id="memory-ols-covariance", revision=2, content_hash="a" * 64,
        domain="education", match="goal",
        lesson="Use robust covariance for this approved default.",
        target="model.genesis.ols.covariance.robust",
    )
    evidence = _column_profile(
        "dataset:active", "profile:dataset", "sha256:memory-default-profile",
        ["outcome", "exposure"],
    )
    submission = _profile_option(
        "ols", "opt_memory_default",
        rationale="The profile confirms the requested OLS columns.",
        assumptions=["the approved covariance convention remains applicable"],
        proposal=model_proposal("prop_memory_default", upload_sha256, _node_preconditions(context), {
            "model_type": "ols",
            "y": "outcome",
            "x": ["exposure"],
        }),
        digest="sha256:memory-default-profile", source="profile:dataset", model_id="ols_1",
    )

    (normalized,) = NotebookPlanningAgent(
        adapter=TextOnlyAdapter(), capability_catalog={"ols": {"model_type": "ols"}}
    )._validate_submissions(context, evidence, (submission,), {"ols": {"model_type": "ols"}})

    assert normalized.proposal.changes["model_options"] == {"covariance": "robust"}
    assert normalized.proposal.memory_default_sources == (
        MemoryDefaultSource(
            memory_id="memory-ols-covariance",
            revision=2,
            target_ref="model.genesis.ols.covariance.robust",
            target_label="Covariance estimator",
            method_risk="medium",
            restore_value=None,
        ),
    )


@pytest.mark.parametrize("status", ["partial", "failed", "completed"])
def test_planning_validation_and_retry_share_completed_columns(tmp_path, status):
    digest = "a" * 64
    context = _dataset_context(tmp_path, digest)
    profile = _column_profile("dataset:active", "profile", "profile-hash", ["outcome"])
    other = replace(_evidence().records[0], status=status, observations={"columns": [{"name": "other"}]})
    evidence = replace(profile, records=(*profile.records, other))
    proposal = model_proposal("study", digest, _node_preconditions(context),
                              {"model_type": "ols", "y": "outcome", "x": ["other"]})
    candidate = _profile_option("ols", "study", rationale="Contrast.", assumptions=["stable sample"],
                                proposal=proposal, digest="profile-hash", source="profile", model_id="ols_1")
    catalog = {"ols": {"model_type": "ols"}}
    agent = NotebookPlanningAgent(adapter=TextOnlyAdapter(), capability_catalog=catalog)
    message = agent._correction_instruction(error=NotebookPlanningContractError("model.genesis x is not present"),
                                            context=context, evidence=evidence, correction_number=1)
    if status == "completed":
        assert "other" in message and agent._validate_submissions(context, evidence, (candidate,), catalog)
        wrong = replace(candidate.evidence_refs[0], source_refs=("elsewhere",))
        with pytest.raises(NotebookPlanningContractError, match="option evidence ref"):
            agent._validate_submissions(context, evidence, (replace(candidate, evidence_refs=(wrong,)),), catalog)
    else:
        with pytest.raises(NotebookPlanningContractError, match="column|present|input"):
            agent._validate_submissions(context, evidence, (candidate,), catalog)
        assert "other" not in message, "never suggest fields observed only in incomplete data"


def test_provider_rejects_genesis_without_evidence_backed_target(tmp_path: Path) -> None:
    upload_sha256 = "a" * 64
    context = _dataset_context(tmp_path, upload_sha256)
    invalid = _submit_call(capability_id="time_series.ets")
    invalid["options"][0]["proposal"] = {
        **invalid["options"][0]["proposal"],
        "operation_id": "model.genesis",
        "target": {"dataset_source_id": upload_sha256},
        "preconditions": _node_preconditions(context),
        "changes": {"model_params": {"model_type": "ols", "x": ["treatment"]}},
    }
    valid = json.loads(json.dumps(invalid))
    valid["options"][0]["proposal"]["changes"]["model_params"]["y"] = "outcome"
    adapter = ScriptedAdapter(
        [
            _inspect("inspect-profile", "profile.v1", "dataset:active", {}),
            _submit("submit-missing-y", invalid),
            _submit("submit-with-y", valid),
        ]
    )
    agent = _ets_agent(adapter)

    result = agent.plan(
        context=context,
        initial_evidence=DataEvidencePackV1("dataset", ()),
    )

    assert len(result.option_drafts) == 1
    assert "model.genesis model_params must include evidence-backed y" in adapter.requests[2].messages[-1]["content"]


def test_provider_gets_exact_genesis_changes_envelope_after_invalid_fields(tmp_path: Path) -> None:
    upload_sha256 = "sha256:upload-changes"
    context = _dataset_context(tmp_path, upload_sha256)
    genesis_preconditions = _node_preconditions(context)
    invalid = _submit_call()
    invalid["options"][0]["proposal"] = {
        **invalid["options"][0]["proposal"],
        "operation_id": "model.genesis",
        "target": {"dataset_source_id": upload_sha256},
        "preconditions": genesis_preconditions,
        "changes": {"capability_id": "ols", "params": {"model_type": "ols"}},
    }
    valid = {"options": [dict(invalid["options"][0])]}
    valid["options"][0]["proposal"] = {
        **invalid["options"][0]["proposal"],
        "changes": {"model_params": {"model_type": "ols", "y": "outcome", "x": ["treatment"]}},
    }
    adapter = ScriptedAdapter(
        [
            _inspect("inspect-valid", "profile.v1", "dataset:active", {}),
            _submit("submit-invalid", invalid),
            _submit("submit-valid", valid),
        ]
    )
    agent = _ets_agent(adapter)

    result = agent.plan(context=context, initial_evidence=DataEvidencePackV1("dataset", ()))

    assert len(result.option_drafts) == 1
    correction = adapter.requests[2].messages[-1]["content"]
    assert "model.genesis changes contain unknown field(s)" in correction
    assert "table_params" in correction
    assert "model_params" in correction
    assert "model_options" in correction


def test_provider_gets_correction_for_duplicate_executable_options(tmp_path: Path) -> None:
    duplicate = _submit_call()
    duplicate["options"].append(
        {
            **duplicate["options"][0],
            "rank": 2,
            "option_id": "opt_ets_duplicate",
        }
    )
    correction = _submission_correction(tmp_path, duplicate)
    assert "duplicate executable proposals" in correction
    assert "fewer options" in correction


@pytest.mark.parametrize("artifacts", [[], [_required("regression_summary", "json")]], ids=["omitted", "guessed"])
def test_published_capability_owns_its_artifacts_without_an_extra_model_call(tmp_path, artifacts):
    batch = _submit_call()
    batch["options"][0]["expected_artifacts"] = artifacts
    adapter = ScriptedAdapter([_time_index_call(), _submit("submit-invalid", batch)])
    result = _plan_empty_run(_ets_agent(adapter), tmp_path)
    assert len(result.option_drafts) == 1
    assert len(adapter.requests) == 2
    assert result.option_drafts[0].expected_artifacts == (ExpectedArtifact(**_required("ets_1", "model_result")),)


@pytest.mark.parametrize("field, value", [
    ("expected_artifacts", [{"artifact_id": "ts.parameters"}]),
    ("assumptions", 7), ("comparative_claims", 7), ("rank", []), ("capability_id", []),
])
def test_provider_scalar_shape_errors_enter_bounded_correction(tmp_path, field, value):
    invalid = _submit_call()
    invalid["options"][0][field] = value
    correction = _submission_correction(tmp_path, invalid)
    assert "not executed" in correction
    if field == "expected_artifacts":
        assert "typed fields are invalid" in correction


def test_provider_inspection_shape_errors_enter_bounded_correction(tmp_path: Path) -> None:
    adapter = ScriptedAdapter(
        [
            _inspect("inspect-invalid", "time_index.v1", 7, {}),
            _time_index_call(),
            _submit("submit-valid", _submit_call()),
        ]
    )
    agent = _ets_agent(adapter)

    result = _plan_empty_run(agent, tmp_path)

    assert len(result.option_drafts) == 1
    assert "inspection target_ref" in adapter.requests[1].messages[-1]["content"]


@pytest.mark.parametrize("missing_revision", [False, True])
def test_provider_contract_error_names_missing_and_unknown_proposal_fields(tmp_path, missing_revision):
    invalid = _submit_call()
    proposal = invalid["options"][0]["proposal"]
    if missing_revision:
        proposal.pop("proposal_revision")
    proposal["unexpected"] = "do not ignore"
    correction = _submission_correction(tmp_path, invalid)
    if missing_revision:
        assert "missing proposal_revision" in correction
        assert "unknown unexpected" in correction
    else:
        assert "typed proposal fields" in correction


def test_run_execution_pins_include_the_registry_context_fingerprint(tmp_path: Path) -> None:
    context = replace(
        _context(make_project(tmp_path), active_head_run_id="run_001"),
        bounded_lineage=[
            {
                "node_id": "stage:model",
                "kind": "model",
                "node_hash": "node-hash",
                "forest_node_key": "forest-node-key",
                "context_fingerprint": "nocv1:active-model",
            }
        ],
    )

    pins = NotebookPlanningAgent._execution_pins(context)["rerun_preconditions"]

    assert pins["context_fingerprint"] == "nocv1:active-model"
    assert pins["context_fingerprint_by_node"] == {
        "stage:model": "nocv1:active-model"
    }


def test_workflow_execution_pins_use_server_resolved_raw_artifact_id(tmp_path: Path) -> None:
    """A raw node's CAS path must never be passed as an artifact registry ID."""

    context = replace(
        _context(make_project(tmp_path), active_head_run_id="run_001"),
        bounded_lineage=[
            {
                "node_id": "stage:raw",
                "kind": "dataset_stage",
                "stage": "source",
                "artifact_id": "_uploads/source.csv",
                "workflow_artifact_id": "raw_source_csv",
                "context_fingerprint": "nocv1:raw-source",
            }
        ],
    )

    pins = NotebookPlanningAgent._execution_pins(context)["workflow_source"]

    assert pins["target"] == {
        "run_id": "run_001",
        "node_ref": "stage:raw",
        "artifact_id": "raw_source_csv",
    }


def test_model_rerun_registry_rejects_unknown_change_fields() -> None:
    definition = OperationRegistry().require("model.rerun", "v1")

    changes_schema = definition.proposal_schema["properties"]["changes"]
    assert all(branch["additionalProperties"] is False for branch in changes_schema["oneOf"])

    with pytest.raises(OperationValidationError, match="unknown field"):
        definition.validate(
            target=node_target("run_001", "stage:model", "node-hash", "forest-node-key"),
            preconditions=node_conditions(
                "node-operation-context/v1", "nocv1:active-model", "run_001", "single_candidate",
            ),
            changes={"capability": "ols"},
        )


def test_notebook_provider_tools_describe_typed_payloads() -> None:
    inspection_tool = NOTEBOOK_TOOLS[0]
    inspection_item = inspection_tool["input_schema"]["properties"]["requests"]["items"]

    assert inspection_item["additionalProperties"] is False
    assert set(inspection_item["required"]) == {
        "inspection_id",
        "target_ref",
        "arguments",
    }
    assert set(inspection_item["properties"]) == {
        "inspection_id",
        "target_ref",
        "arguments",
        "why_needed",
    }
    assert set(inspection_item["properties"]["inspection_id"]["enum"]) == {
        "profile.v1",
        "quality.v1",
        "time_index.v1",
        "sample.v1",
        "forecast_rolling_origin.v1",
    }

    submission_tool = NOTEBOOK_TOOLS[1]
    submission_item = submission_tool["input_schema"]["properties"]["options"]["items"]
    assert submission_item["additionalProperties"] is False
    assert {
        "rank",
        "rationale",
        "proposal",
        "evidence_refs",
        "comparative_claims",
        "capability_id",
        "option_id",
    }.issubset(submission_item["required"])
    assert submission_item["properties"]["proposal"]["properties"]["changes"]["additionalProperties"] is False
    assert "proposal_revision" in submission_item["properties"]["proposal"]["required"]


def test_provider_multi_step_schema_uses_the_live_registry_step_shape() -> None:
    """The provider schema must not drift from the executable workflow vocabulary."""

    provider_changes = NOTEBOOK_TOOLS[1]["input_schema"]["properties"]["options"][
        "items"
    ]["properties"]["proposal"]["properties"]["changes"]
    registry_changes = OperationRegistry().require(
        "operation.multi_step"
    ).proposal_schema["properties"]["changes"]

    assert provider_changes["properties"]["steps"] == registry_changes["properties"][
        "steps"
    ]


def test_provider_failure_is_not_replaced_by_fixed_model_paths(tmp_path: Path) -> None:
    with pytest.raises(NotebookPlanningUnavailable):
        NotebookPlanningAgent(adapter=FailingAdapter()).plan(
            context=_context(make_project(tmp_path)), initial_evidence=_evidence()
        )

    with pytest.raises(NotebookPlanningUnavailable, match="configured NotebookPlanningAgent"):
        generate_option_batch(notebook_id="nb_plan")


def test_text_only_completion_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(NotebookPlanningContractError, match="text-only"):
        NotebookPlanningAgent(adapter=TextOnlyAdapter()).plan(
            context=_context(make_project(tmp_path)), initial_evidence=_evidence()
        )


def test_text_only_completion_gets_bounded_typed_tool_correction(
    tmp_path: Path,
) -> None:
    class TextThenToolAdapter:
        def __init__(self) -> None:
            self.requests: list[ModelRequest] = []

        async def stream(self, request):
            self.requests.append(request)
            if len(self.requests) == 1:
                yield ModelStreamEvent.text_delta(request.request_id, "I recommend ETS.")
                yield ModelStreamEvent.done(request.request_id)
                return
            yield ModelStreamEvent.tool_call_delta(
                request.request_id,
                _submit("submit-1", _submit_call()),
            )
            yield ModelStreamEvent.done(request.request_id)

    adapter = TextThenToolAdapter()
    result = NotebookPlanningAgent(
        adapter=adapter,
        capability_catalog={"time_series.ets": {"proposal_adapter": "model.rerun"}},
    ).plan(
        context=_context(make_project(tmp_path)),
        initial_evidence=_evidence(),
    )

    assert len(result.option_drafts) == 1
    assert "must call exactly one" in adapter.requests[1].messages[-1]["content"]


@pytest.mark.parametrize("malformed_json", [False, True])
def test_quoted_option_array_gets_a_type_specific_correction(tmp_path: Path, malformed_json: bool) -> None:
    valid = _submit_call()
    quoted = json.dumps(valid["options"])
    if malformed_json:
        quoted = quoted.replace('"rank": 1,', '"rank": 1', 1)
    adapter = ScriptedAdapter([
        _submit("quoted", {"options": quoted}),
        _submit("array", valid),
    ])
    result = NotebookPlanningAgent(
        adapter=adapter, capability_catalog={"time_series.ets": {}},
    ).plan(context=_context(make_project(tmp_path)), initial_evidence=_evidence())

    assert len(adapter.requests) == 2
    assert result.option_drafts[0].option_id == "opt_ets"
    messages = adapter.requests[1].messages
    rejection = json.loads(messages[-2]["content"])
    assert rejection["status"] == "rejected"
    assert rejection["message"] == "options must be a JSON array"
    assert "Start the options value with [" in messages[-1]["content"]


def test_unregistered_capability_is_rejected(tmp_path: Path) -> None:
    adapter = SequencedAdapter(_submit_call(capability_id="not_registered"))
    agent = _ets_agent(adapter)
    with pytest.raises(NotebookPlanningUnavailable, match="not registered"):
        _plan_empty_run(agent, tmp_path)


def test_run_source_proposal_must_be_rerun_child_of_active_head(tmp_path: Path) -> None:
    adapter = SequencedAdapter(_submit_call(run_id="other_run"))
    agent = _ets_agent(adapter)
    with pytest.raises(NotebookPlanningContractError, match="rerun-child"):
        agent.plan(context=_context(make_project(tmp_path), active_head_run_id="run_001"), initial_evidence=DataEvidencePackV1("run:run_001", ()))


def test_provider_correction_pins_a_rerun_target_when_lineage_admits_one(
    tmp_path: Path,
) -> None:
    """A rejected run-source target must come back with the eligible ones.

    The provider produced a target outside the active head's lineage and the
    server correctly refused it, but the refusal named no usable alternative,
    so the pass ended at a contract error with an otherwise workable request.
    """

    context = _rerun_context(tmp_path)

    message = NotebookPlanningAgent._correction_instruction(
        error=NotebookPlanningContractError(
            "run-source proposal is not a rerun-child of the active head"
        ),
        context=context,
        evidence=DataEvidencePackV1("run:run_001", ()),
        correction_number=1,
    )

    # The exact server-owned pins, so the provider can resubmit rather than guess.
    assert "stage:model" in message
    assert "forest-node-key" in message
    assert "nocv1:test" in message
    assert "model.rerun" in message


def test_provider_correction_falls_back_to_genesis_when_no_rerun_target_exists(
    tmp_path: Path,
) -> None:
    """When the lineage admits no rerun, the provider must be sent to genesis.

    Repeating "not a rerun-child" against a head with no eligible model node
    would ask the provider to satisfy something impossible.
    """

    context = replace(
        _context(make_project(tmp_path), active_head_run_id="run_001"),
        bounded_lineage=[],
    )

    message = NotebookPlanningAgent._correction_instruction(
        error=NotebookPlanningContractError(
            "run-source proposal is not a rerun-child of the active head"
        ),
        context=context,
        evidence=DataEvidencePackV1("run:run_001", ()),
        correction_number=1,
    )

    assert "model.genesis" in message
    assert "no eligible" in message.lower()


def test_one_evidence_projection_retains_both_historical_digests(monkeypatch):
    pack = _evidence()
    legacy = {**pack._content(), "content_hash": pack.content_hash, "evidence_pack_hash": pack.evidence_pack_hash}
    original, reads = EvidenceRecord.to_dict, []

    def read(record):
        reads.append(record.evidence_id)
        return original(record)

    monkeypatch.setattr(EvidenceRecord, "to_dict", read)
    assert pack.to_dict() == legacy
    assert reads == [r.evidence_id for r in pack.records], "Build one immutable representation before hashing"


def test_restarting_a_planning_episode_preserves_the_correction_limit_and_validates_before_mutating(tmp_path):
    context = _context(make_project(tmp_path))
    agent = NotebookPlanningAgent(adapter=TextOnlyAdapter(), max_contract_corrections=1)

    def start():
        return agent.create_phase(context=context, initial_evidence=_evidence(), episode_id="plan")

    phase = start()
    phase.request([])
    text = [ModelStreamEvent.done("r")]
    step = asyncio.run(phase.consume(text))
    saved = json.loads(json.dumps(phase.checkpoint()))
    restored = start()
    restored.restore_checkpoint(saved)
    restored.request(step.append_messages)
    with pytest.raises(NotebookPlanningContractError, match="text-only"):
        asyncio.run(restored.consume(text))
    for change in ({"contract_corrections": -1}, {"rounds": True}, {"inspection_rounds": 99},
                   {"context_fingerprint": "wrong"}, {"batch_id": "another"}, {"episode_id": "another"},
                   {"evidence": {**saved["evidence"], "records": []}},
                   {"schema_version": True}, {"checkpointed_at": None}, {"checkpointed_at": True},
                   {"terminal_inspection_ids": ["not_a_record"]},
                   {"requests_seen": [{"inspection_id": "not_a_record", "target_ref": "run:active"}]}):
        fresh = start()
        with pytest.raises(NotebookPlanningContractError):
            fresh.restore_checkpoint({**saved, **change})
        assert fresh.contract_corrections == fresh.round_number == 0, "Reject bad snapshots before restoring any state"
