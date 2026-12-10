from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
from pathlib import Path

import pandas as pd
import pytest

from workbench.agent.core import AgentCore
from workbench.agent.chains import ChainStore
from workbench.agent.context_tools import InspectTimeSeriesSummaryRequest
from workbench.agent.events import AgentEventStream
from workbench.agent.model import ModelStreamEvent
from workbench.agent.operations import OperationRecordStore
from workbench.agent.orchestrator import WorkbenchOrchestrator
from workbench.agent.proposals import ProposalConfirmation
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolRegistry, ToolVisibleError
from workbench.graph_model import Graph, Node, NodeKind, Stage
from workbench.graph_store import GraphStore


class IdleAdapter:
    async def stream(self, request):
        if False:
            yield request


@pytest.mark.parametrize(("artifact_type", "source"), [
    ("statistical_exploration", {"source_artifact_id": "filtered_table", "source_sha256": "a" * 64}),
    ("workflow_capability_result", {"source": {"artifact_id": "filtered_table", "sha256": "a" * 64,
                                              "path": "/private/source.csv"}}),
])
def test_public_operation_result_keeps_the_producers_input_binding(artifact_type: str, source: dict) -> None:
    from workbench.agent.context_tools import _public_operation_artifact_result

    public, _ = _public_operation_artifact_result(artifact_type, {
        **source, "result": {"filtered_row_count": 12, "filters": []},
    })

    assert public["dataset_source"] == {"artifact_id": "filtered_table", "sha256": "a" * 64}
    assert public["filtered_row_count"] == 12 and public["filters"] == []


def test_public_proportions_result_keeps_estimands_and_sample_bindings() -> None:
    from workbench.agent.context_tools import _public_operation_artifact_result

    public, _ = _public_operation_artifact_result("workflow_capability_result", {
        "request": {"options": {"events_column": "events", "non_events_column": "no_events"}},
        "result": {
            "operation_id": "test.proportions",
            "result": {"results": [{"nobs": 200, "effect": {
                "counts": {"row 1": {"events": 6, "trials": 100}, "row 2": {"events": 10, "trials": 100}},
                "rate_difference": {"estimate": -0.041, "ci_lower": -0.07, "ci_upper": -0.012},
                "risk_ratio": {"estimate": 0.81, "ci_lower": 0.79, "ci_upper": 0.83},
            }}]},
        },
    })

    effect = public["results"][0]["effect"]
    assert effect["rate_difference"] == {"estimate": -0.041, "ci_lower": -0.07, "ci_upper": -0.012}
    assert effect["risk_ratio"]["estimate"] == 0.81
    assert effect["counts"]["row 1"] == {"events": 6, "trials": 100}
    assert public["results"][0]["nobs"] == 200
    assert public["column_roles"] == {"events_column": "events", "non_events_column": "no_events"}


def test_p7_public_projection_preserves_hurdle_approximation_labels() -> None:
    """Agent evidence must not detach an approximate p-value from its method."""

    from workbench.agent.context_tools import _public_operation_artifact_result

    many_coefficients = {
        f"x_{index}": {"estimate": float(index), "standard_error": 0.1, "p_value": 0.04}
        for index in range(120)
    }
    public, omitted = _public_operation_artifact_result(
        "p7_analysis",
        {
            "result": {
                "contract": "glm_extensions.result",
                "contract_version": "1.0",
                "operation_id": "glm.hurdle_poisson",
                "result": {
                    "coefficient_estimands": {
                        "positive_count": many_coefficients
                    },
                    "inference": {
                        "positive_count": {
                            "standard_error_method": "bfgs_inverse_hessian_approximation",
                            "p_value_method": "normal_wald_approximation",
                            "p_value_status": "approximate",
                        }
                    },
                },
            }
        },
    )

    assert public is not None
    assert public["result"]["inference"]["positive_count"] == {
        "standard_error_method": "bfgs_inverse_hessian_approximation",
        "p_value_method": "normal_wald_approximation",
        "p_value_status": "approximate",
    }
    assert omitted == ["raw_artifact_payloads", "raw_rows"]


class CompletedResultAnswerAdapter:
    """Make the Agent consume its own completed-operation evidence before answering."""

    def __init__(self) -> None:
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        if len(self.requests) == 1:
            yield ModelStreamEvent.tool_call_delta(
                request.request_id,
                {
                    "tool_call_id": "call-discover-completed",
                    "tool_id": "inspect_completed_operations",
                    "arguments": {
                        "owner_run_id": "run-a",
                        "op_node_id": "model:ols_1",
                        "active_head_run_id": "run-a",
                    },
                },
            )
            yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")
            return
        if len(self.requests) == 2:
            tool_message = next(
                message
                for message in request.messages
                if message.get("role") == "tool"
                and message.get("name") == "inspect_completed_operations"
            )
            discovered = json.loads(tool_message["content"])["output"]["completed_operations"][0]
            yield ModelStreamEvent.tool_call_delta(
                request.request_id,
                {
                    "tool_call_id": "call-read-completed-artifact",
                    "tool_id": "inspect_operation_artifact",
                    "arguments": {
                        "owner_run_id": "run-a",
                        "op_node_id": "model:ols_1",
                        "active_head_run_id": "run-a",
                        "operation_record_id": discovered["operation_record_id"],
                        "artifact_id": discovered["artifact_ids"][0],
                    },
                },
            )
            yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")
            return
        tool_message = next(
            message
            for message in request.messages
            if message.get("role") == "tool"
            and message.get("name") == "inspect_operation_artifact"
        )
        evidence = json.loads(tool_message["content"])["output"]["artifact_evidence"]
        mean = evidence["result"]["variables"]["outcome"]["mean"]
        artifact_id = evidence["evidence_ref"]["artifact_id"]
        yield ModelStreamEvent.text_delta(
            request.request_id,
            f"The completed summary reports an outcome mean of {mean} (artifact: {artifact_id}).",
        )
        yield ModelStreamEvent.done(request.request_id)


def _write_project_run(project_root: Path, *, run_id: str = "run-a") -> None:
    runs_root = project_root / "runs"
    run_root = runs_root / run_id
    run_root.mkdir(parents=True)
    GraphStore(runs_root).write(
        Graph(
            schema_version=3,
            run_id=run_id,
            nodes={
                "model:ols_1": Node(
                    id="model:ols_1",
                    kind=NodeKind.MODEL,
                    display_label="OLS",
                    created_at="2026-07-14T00:00:00+00:00",
                    parent_stage_id=None,
                    branch_id="main",
                    stage=Stage.MODEL,
                )
            },
            edges={},
            branches={},
        )
    )
    (run_root / "node_index.json").write_text(
        json.dumps({"model:ols_1": {"node_hash": "hash-a"}}),
        encoding="utf-8",
    )
    (run_root / "run_inputs.json").write_text(
        json.dumps({"rerun_of": None, "form": {"model_type": "ols"}}),
        encoding="utf-8",
    )
    (run_root / "run_manifest.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "started_at": "2026-07-14T00:00:00+00:00",
                "model_routing": {
                    "requested_model_type": "ols",
                    "effective_model_type": "ols",
                },
            }
        ),
        encoding="utf-8",
    )
    (run_root / "model_results").mkdir()
    (run_root / "model_results" / "ols_1.json").write_text(
        json.dumps(
            {
                "model_id": "ols_1",
                "model_type": "ols",
                "nobs": 100,
                "coefficients": {"x1": {"estimate": 1.2}},
            }
        ),
        encoding="utf-8",
    )
    (run_root / "diagnostic_summary.json").write_text(
        json.dumps(
            {
                "model_identity": {
                    "model_label": "OLS regression",
                    "model_family": "ols",
                    "y_variable": "y",
                    "x_variables": ["x1"],
                    "n_observations": 100,
                },
                "diagnostics": {
                    "blockers": [],
                    "warnings": [
                        {
                            "issue_id": "issue-1",
                            "severity": "WARNING",
                            "code": "MODEL_DIAGNOSTIC_WARNING",
                            "message": "Review residual variance before interpretation.",
                            "variables": ["x1"],
                            "is_user_action_required": True,
                        }
                    ],
                    "cautions": [],
                    "info": [],
                },
                "run_status": {
                    "report_render_status": "complete",
                    "report_available": True,
                },
                "narrative_contract": {
                    "constraints": {"causal_language_allowed": False}
                },
                "coefficients_summary": {"rows": []},
                "model_quality": {
                    "metrics": {"r_squared": 0.72, "aic": 120.5, "bic": 125.1},
                    "primary_metric_keys": ["r_squared", "aic"],
                },
            }
        ),
        encoding="utf-8",
    )


def _write_notebook_workflow_receipt(project_root: Path) -> None:
    """Persist one committed Notebook receipt with sibling model runs.

    This fixture deliberately uses generic response/exposure-style results.  It
    proves the Agent can recover a committed composed workflow from the
    selected branch without teaching it any particular dataset or exercise.
    """

    for run_id in ("source-run", "branch-east", "branch-west"):
        _write_project_run(project_root, run_id=run_id)

    source_root = project_root / "runs" / "source-run"
    artifacts_root = source_root / "artifacts" / "statistical_test"
    artifacts_root.mkdir(parents=True)
    joint_result = artifacts_root / "joint_test.json"
    joint_result.write_text(
        json.dumps(
            {
                "result": {
                    "test_statistic": 12.4,
                    "p_value": 0.003,
                    "raw_rows": [{"response": 1.0}],
                }
            }
        ),
        encoding="utf-8",
    )
    source_root.joinpath("artifacts_index.json").write_text(
        json.dumps(
            {
                "artifacts": [
                    {
                        "artifact_id": "joint-test-result",
                        "artifact_type": "statistical_test",
                        "path": "artifacts/statistical_test/joint_test.json",
                        "sha256": "test-result-sha",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    options_root = project_root / "notebooks" / "notebook-workflow" / "options"
    options_root.mkdir(parents=True)
    (options_root / "committed-workflow.jsonl").write_text(
        "\n".join(
            json.dumps(record)
            for record in (
                {
                    "record_type": "revision",
                    "option_revision": 2,
                    "typed_proposal": {"target": {"run_id": "source-run"}},
                },
                {
                    "record_type": "execution_result",
                    "option_revision": 2,
                    "execution_status": "succeeded",
                    "committed": True,
                    "workflow_execution": {
                        "workflow_id": "workflow-committed",
                        "plan_fingerprint": "plan-committed",
                        "status": "completed",
                        "branch_runs": [
                            {"branch_id": "east", "run_id": "branch-east"},
                            {"branch_id": "west", "run_id": "branch-west"},
                        ],
                        "post_estimation_artifact_ids": ["joint-test-result"],
                    },
                },
                {
                    "record_type": "revision",
                    "option_revision": 1,
                    "typed_proposal": {"target": {"run_id": "source-run"}},
                },
                {
                    "record_type": "execution_result",
                    "option_revision": 1,
                    "execution_status": "succeeded",
                    "committed": True,
                    "workflow_execution": {
                        "workflow_id": "workflow-foreign",
                        "plan_fingerprint": "plan-foreign",
                        "status": "completed",
                        "branch_runs": [
                            {"branch_id": "other", "run_id": "branch-unrelated"}
                        ],
                        "post_estimation_artifact_ids": ["joint-test-result"],
                    },
                },
            )
        )
        + "\n",
        encoding="utf-8",
    )


def _make_orchestrator(
    tmp_path: Path,
    *,
    context_provider=None,
    adapter=None,
) -> WorkbenchOrchestrator:
    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("main-session", chain_id="project", role="main")
    repository.create_session("chain-session", chain_id="chain-a", role="chain")
    events = AgentEventStream(tmp_path / "workbench")
    agent = AgentCore(
        repository,
        events,
        adapter or IdleAdapter(),
        session_id="chain-session",
    )
    orchestrator = WorkbenchOrchestrator(
        repository,
        events,
        main_session_id="main-session",
        context_provider=context_provider,
    )
    orchestrator.register_chain("chain-a", "chain-session", agent)
    return orchestrator


def _write_completed_workflow_result(
    project_root: Path,
    *,
    proposal_id: str = "proposal-workflow-result",
    session_id: str = "chain-session",
    chain_id: str = "chain-a",
    artifact_id: str = "statistical_exploration_summary",
    artifact_type: str = "statistical_exploration",
    artifact_payload: dict | None = None,
) -> tuple[str, str]:
    """Persist one completed workflow record with a public result artifact."""

    run_root = project_root / "runs" / "run-a"
    artifact_path = run_root / "artifacts" / artifact_type / f"{artifact_id}.json"
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    artifact_path.write_text(
        json.dumps(
            artifact_payload
            or {
                "schema_version": "statistical-exploration.v1",
                "source_artifact_id": "cleaned_dataset",
                "source_sha256": "source-sha",
                "spec": {
                    "operation": "summarize",
                    "selected_columns": ["outcome"],
                    "filters": [],
                },
                "result": {
                    "schema_version": "statistical-exploration.v1",
                    "operation": "summarize",
                    "source_row_count": 4,
                    "filtered_row_count": 4,
                    "missing_policy": "variablewise",
                    "variables": {
                        "outcome": {
                            "obs": 4,
                            "mean": 2.5,
                            "std_dev": 1.29,
                            "min": 1.0,
                            "max": 4.0,
                            "raw_rows": [{"outcome": 1.0}],
                        }
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    (run_root / "artifacts_index.json").write_text(
        json.dumps(
            {
                "artifacts": [
                    {
                        "artifact_id": artifact_id,
                        "artifact_type": artifact_type,
                        "path": str(artifact_path.relative_to(run_root)),
                        "sha256": "artifact-sha",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    confirmation = ProposalConfirmation(
        proposal_id=proposal_id,
        operation_id="operation.multi_step",
        operation_version="v1",
        revision=1,
        fingerprint="sha256:proposal-workflow-result",
        session_id=session_id,
        chain_id=chain_id,
        command_id="command-workflow-result",
        target={"run_id": "run-a", "node_ref": "model:ols_1"},
        preconditions={"active_head_run_id": "run-a"},
        actor_type="user",
        confirmed_at="2026-07-28T00:00:00+00:00",
        status="confirmed",
        changes={"steps": []},
    )
    store = OperationRecordStore(project_root / "workbench")
    pending = store.create_pending(confirmation)
    completed = store.append_status(
        pending.record_id,
        "completed",
        outputs={
            "workflow_state": {
                "workflow_id": "workflow-result",
                "status": "completed",
                "steps": {
                    "summary": {
                        "status": "completed",
                        "artifact_ids": [artifact_id],
                        "row_counts": {"source": 4, "filtered": 4},
                    }
                },
            }
        },
    )
    return completed.record_id, artifact_id


def _load_provider_type():
    try:
        module = importlib.import_module("workbench.agent.context_tools")
    except ModuleNotFoundError:
        pytest.fail("provider-backed context module is not registered")
    provider_type = getattr(module, "NodeOperationContextProvider", None)
    assert provider_type is not None, "node context provider is not registered"
    return provider_type


def test_unconfigured_orchestrator_does_not_expose_project_context_tool(
    tmp_path: Path,
) -> None:
    orchestrator = _make_orchestrator(tmp_path)

    tool_ids = {item["tool_id"] for item in orchestrator.tool_registry("chain-a").descriptors()}

    assert "run_operation" in tool_ids
    assert "inspect_node_context" not in tool_ids
    assert "inspect_operation_contract" not in tool_ids
    assert "inspect_diagnostics" not in tool_ids
    assert "inspect_result_summary" not in tool_ids
    assert "inspect_time_series_summary" not in tool_ids
    assert "inspect_artifact_preview" not in tool_ids


def test_configured_chain_exposes_read_only_node_context_provider(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    registry = orchestrator.tool_registry("chain-a")

    tool_ids = {item["tool_id"] for item in registry.descriptors()}
    assert {
        "run_operation",
        "list_project_datasets",
        "inspect_node_context",
        "inspect_operation_contract",
        "inspect_diagnostics",
        "inspect_result_summary",
        "inspect_time_series_summary",
        "inspect_repeated_measures_recipe",
        "inspect_artifact_preview",
    } <= tool_ids
    descriptors = {
        item["tool_id"]: item
        for item in registry.descriptors()
        if item["tool_id"]
        in {
            "list_project_datasets",
            "inspect_node_context",
            "inspect_operation_contract",
            "inspect_diagnostics",
            "inspect_result_summary",
            "inspect_time_series_summary",
            "inspect_repeated_measures_recipe",
            "inspect_artifact_preview",
        }
    }
    assert set(descriptors) == {
        "list_project_datasets",
        "inspect_node_context",
        "inspect_operation_contract",
        "inspect_diagnostics",
        "inspect_result_summary",
        "inspect_time_series_summary",
        "inspect_repeated_measures_recipe",
        "inspect_artifact_preview",
    }
    for descriptor in descriptors.values():
        assert descriptor["side_effect"] == "none"
        assert descriptor["scope_requirements"] == ["project", "chain"]
        # The contract tool returns schema rather than rows, so it carries a
        # larger budget than the row-dumping inspectors — see its definition.
        expected = (
            16384
            if descriptor["tool_id"] == "list_project_datasets"
            else 65536
            if descriptor["tool_id"] == "inspect_operation_contract"
            else 12288
            if descriptor["tool_id"] == "inspect_time_series_summary"
            else 8192
        )
        assert descriptor["max_output_budget"] == expected

    before = {
        path.relative_to(project_root): path.read_bytes()
        for path in project_root.rglob("*")
        if path.is_file()
    }
    result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-context-1",
                "tool_id": "inspect_node_context",
                "arguments": {
                    "request_id": "inspect-1",
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    assert result.output["context_version"] == "node-operation-context/v1"
    assert result.output["context_fingerprint"].startswith("nocv1:")
    assert result.output["owner_run_id"] == "run-a"


    assert result.output["op_node_id"] == "model:ols_1"
    assert result.output["node_hash"] == "hash-a"
    assert result.output["forest_node_key"] == "hash-a"
    assert result.output["owner_resolution"] == "active_head_contains_node"
    assert result.output["node"]["id"] == "model:ols_1"
    assert result.output["node"]["stage"] == "model"
    contract_result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-contract-1",
                "tool_id": "inspect_operation_contract",
                "arguments": {
                    "request_id": "inspect-contract-1",
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                    "operation_id": "model.rerun",
                    "operation_version": "v1",
                },
            },
            session_id="chain-session",
        )
    )

    assert contract_result.ok is True
    assert contract_result.output["context_fingerprint"] == result.output["context_fingerprint"]
    assert contract_result.output["target_type"] == "model"
    assert contract_result.output["operation"] == {
        "operation_id": "model.rerun",
        "operation_version": "v1",
        "effect_level": "mutation",
        "scope_requirements": ["chain", "active_head"],
    }
    assert contract_result.output["contract"]["op_type"] == "ols"
    assert contract_result.output["contract"]["schema_id"] == "ols@v1"
    assert {item["key"] for item in contract_result.output["contract"]["editable_schema"]} >= {
        "model_options",
        "model_type",
    }
    assert {item["key"] for item in contract_result.output["contract"]["analysis_loop_editable_schema"]} == {
        "covariance", "entity_col",
    }

    diagnostics_result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-diagnostics-1",
                "tool_id": "inspect_diagnostics",
                "arguments": {
                    "request_id": "inspect-diagnostics-1",
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert diagnostics_result.ok is True
    assert diagnostics_result.output["context_fingerprint"] == result.output["context_fingerprint"]
    diagnostics = diagnostics_result.output["diagnostics"]
    assert diagnostics["available"] is True
    assert diagnostics["preview_status"] == "complete"
    assert diagnostics["run_status"]["report_render_status"] == "complete"
    assert diagnostics["run_status"]["report_available"] is True
    assert diagnostics["trust_label"] == "interpret_with_caution"
    assert diagnostics["trust_counts"] == {
        "blockers": 0,
        "warnings": 1,
        "cautions": 0,
        "info": 0,
    }
    assert diagnostics["primary_reasons"][0]["reason_key"] == "MODEL_DIAGNOSTIC_WARNING"
    assert diagnostics["diagnostic_highlights"][0]["linked_issue_ids"] == ["issue-1"]
    assert diagnostics["interpretation_restrictions"][0]["restriction_type"] == "causal"
    assert diagnostics_result.output["omitted_sections"] == [
        "artifact_manifest",
        "coefficient_risk",
    ]

    result_summary = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-result-summary-1",
                "tool_id": "inspect_result_summary",
                "arguments": {
                    "request_id": "inspect-result-summary-1",
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result_summary.ok is True
    assert result_summary.output["context_fingerprint"] == result.output["context_fingerprint"]
    summary = result_summary.output["result_summary"]
    assert summary["available"] is True
    assert summary["summary_status"] == "complete"
    assert summary["run_lifecycle_status"] == "completed"
    assert summary["trust_label"] == "interpret_with_caution"
    assert summary["model_identity"] == {
        "model_family": "ols",
        "model_label": "OLS regression",
        "y_variable": "y",
        "n_observations": 100,
        "x_variable_count": 1,
    }
    assert summary["metrics"] == {"r_squared": 0.72, "aic": 120.5, "bic": 125.1}
    assert summary["primary_metric_keys"] == ["r_squared", "aic"]
    assert summary["coefficient_rows"] == []
    assert summary["full_table_ref"] is None
    assert result_summary.output["omitted_sections"] == ["raw_model_results"]

    artifact_result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-artifact-preview-1",
                "tool_id": "inspect_artifact_preview",
                "arguments": {
                    "request_id": "inspect-artifact-preview-1",
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert artifact_result.ok is True
    assert artifact_result.output["context_fingerprint"] == result.output["context_fingerprint"]
    artifact_preview = artifact_result.output["artifact_preview"]
    assert artifact_preview["available"] is True
    assert artifact_preview["preview_status"] == "complete"
    assert artifact_preview["run_lifecycle_status"] == "completed"
    assert artifact_preview["artifact_manifest"]["diagnostic_summary_json"] == {
        "expected": True,
        "available": True,
        "readable": True,
        "artifact_id": "diagnostic_summary",
        "filename": "diagnostic_summary.json",
        "schema_valid": True,
    }
    assert artifact_preview["artifact_manifest"]["primary_model_results"] == {
        "expected": True,
        "available": True,
        "readable": True,
        "model_id": "ols_1",
    }
    assert artifact_result.output["omitted_sections"] == [
        "raw_artifact_payloads",
        "raw_rows",
        "image_pixels",
    ]
    assert before == {
        path.relative_to(project_root): path.read_bytes()
        for path in project_root.rglob("*")
        if path.is_file()
    }


def test_notebook_workflow_results_discover_only_committed_sibling_evidence(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_notebook_workflow_receipt(project_root)
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    registry = orchestrator.tool_registry("chain-a")

    assert "inspect_notebook_workflow_results" in {
        item["tool_id"] for item in registry.descriptors()
    }
    result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-notebook-workflow-results",
                "tool_id": "inspect_notebook_workflow_results",
                "arguments": {
                    "request_id": "inspect-notebook-workflow-results",
                    "owner_run_id": "branch-east",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "branch-east",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    workflows = result.output["notebook_workflows"]
    assert len(workflows) == 1
    workflow = workflows[0]
    assert workflow["workflow_id"] == "workflow-committed"
    assert workflow["branch_runs"] == [
        {"branch_id": "east", "run_id": "branch-east"},
        {"branch_id": "west", "run_id": "branch-west"},
    ]
    assert workflow["post_estimation_evidence"] == [
        {
            "artifact_id": "joint-test-result",
            "artifact_type": "statistical_test",
            "evidence_ref": {
                "run_id": "source-run",
                "artifact_id": "joint-test-result",
                "artifact_type": "statistical_test",
                "sha256": "test-result-sha",
            },
            "result": {"p_value": 0.003, "test_statistic": 12.4},
        }
    ]
    public_output = json.dumps(result.output)
    assert "workflow-foreign" not in public_output
    assert "raw_rows" not in json.dumps(workflow["post_estimation_evidence"])
    assert str(project_root) not in public_output
    assert result.output["omitted_sections"] == ["raw_artifact_payloads", "raw_rows"]


def test_global_workflow_reader_discovers_only_committed_visible_branch_evidence(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_notebook_workflow_receipt(project_root)
    provider = _load_provider_type()(project_root)
    registry = ToolRegistry()
    for definition in provider.global_tool_definitions(session_id="main-session"):
        registry.register(definition)

    result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-global-notebook-workflow-results",
                "tool_id": "inspect_project_notebook_workflow_results",
                "arguments": {"run_ids": ["branch-east"]},
            },
            session_id="main-session",
        )
    )

    assert result.ok is True
    assert result.output["workflows"] == [
        {
            "workflow_id": "workflow-committed",
            "plan_fingerprint": "plan-committed",
            "status": "completed",
            "branch_runs": [
                {"branch_id": "east", "run_id": "branch-east"},
                {"branch_id": "west", "run_id": "branch-west"},
            ],
            "post_estimation_evidence": [
                {
                    "artifact_id": "joint-test-result",
                    "artifact_type": "statistical_test",
                    "evidence_ref": {
                        "run_id": "source-run",
                        "artifact_id": "joint-test-result",
                        "artifact_type": "statistical_test",
                        "sha256": "test-result-sha",
                    },
                    "result": {"p_value": 0.003, "test_statistic": 12.4},
                }
            ],
            "unavailable_post_estimation_artifact_count": 0,
        }
    ]
    assert "workflow-foreign" not in json.dumps(result.output)
    assert "raw_rows" not in json.dumps(result.output["workflows"])


def test_global_workflow_reader_handles_eight_candidates_in_one_bounded_lookup(
    tmp_path: Path,
) -> None:
    """A Main Agent reads one receipt packet, rather than probing every run.

    Project run count must not turn a sibling-model question into a growing
    sequence of Agent tool calls.  The tool is deliberately given eight visible
    candidates in its single bounded request; only the committed workflow's
    public receipt and artifact evidence may be returned.
    """

    project_root = tmp_path / "project"
    _write_notebook_workflow_receipt(project_root)
    candidate_run_ids = ["branch-east"]
    for index in range(1, 8):
        run_id = f"candidate-{index}"
        _write_project_run(project_root, run_id=run_id)
        candidate_run_ids.append(run_id)

    provider = _load_provider_type()(project_root)
    registry = ToolRegistry()
    definitions = provider.global_tool_definitions(session_id="main-session")
    for definition in definitions:
        registry.register(definition)
    descriptor = next(
        item for item in registry.descriptors()
        if item["tool_id"] == "inspect_project_notebook_workflow_results"
    )
    assert descriptor["input_schema"]["properties"]["run_ids"]["maxItems"] >= 8

    result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "one-bounded-project-receipt-lookup",
                "tool_id": "inspect_project_notebook_workflow_results",
                "arguments": {"run_ids": candidate_run_ids},
            },
            session_id="main-session",
        )
    )

    assert result.ok is True
    assert [workflow["workflow_id"] for workflow in result.output["workflows"]] == [
        "workflow-committed"
    ]
    public_workflows = json.dumps(result.output["workflows"])
    assert "raw_rows" not in public_workflows
    assert str(project_root) not in json.dumps(result.output)
    assert result.output["omitted_sections"] == ["raw_artifact_payloads", "raw_rows"]


def test_global_numeric_summary_and_linear_interaction_effect_are_bounded(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    run_root = project_root / "runs" / "run-a"
    (run_root / "model_results" / "ols_1.json").write_text(
        json.dumps(
            {
                "model_id": "ols_1",
                "model_type": "ols",
                "coefficients": {
                    "share": {"estimate": 1.2},
                    "share_x_group": {"estimate": 0.5},
                    "ln_size": {"estimate": -4052.1594},
                    "middle": {"estimate": 0.022887},
                },
            }
        ),
        encoding="utf-8",
    )
    profile_path = run_root / "staged" / "data_profile.json"
    profile_path.parent.mkdir()
    profile_path.write_text(
        json.dumps(
            {
                "row_count": 100,
                "column_count": 2,
                "columns": {
                    "share": {"dtype": "float64", "mean": 0.3, "std": 0.1},
                    "group": {"dtype": "float64", "mean": 0.4, "std": 0.2},
                },
            }
        ),
        encoding="utf-8",
    )
    provider = _load_provider_type()(project_root)
    registry = ToolRegistry()
    for definition in provider.global_tool_definitions(session_id="main-session"):
        registry.register(definition)

    summary = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-global-numeric-summary",
                "tool_id": "inspect_project_numeric_summary",
                "arguments": {"run_id": "run-a", "columns": ["share", "group"]},
            },
            session_id="main-session",
        )
    )
    effects = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-global-linear-interaction-effects",
                "tool_id": "inspect_project_linear_interaction_effects",
                "arguments": {
                    "effects": [
                        {
                            "run_id": "run-a",
                            "focal_term": "share",
                            "interaction_term": "share_x_group",
                            "moderator_column": "group",
                        }
                    ]
                },
            },
            session_id="main-session",
        )
    )
    transformed = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-global-coefficient-transforms",
                "tool_id": "inspect_project_coefficient_transforms",
                "arguments": {
                    "transforms": [
                        {
                            "run_id": "run-a",
                            "term": "ln_size",
                            "transform": "scale_0_01",
                        },
                        {
                            "run_id": "run-a",
                            "term": "middle",
                            "transform": "expm1_percent",
                        },
                    ]
                },
            },
            session_id="main-session",
        )
    )

    assert summary.ok is True
    assert summary.output == {
        "run_id": "run-a",
        "numeric_summary": [
            {"column": "group", "mean": 0.4, "std": 0.2},
            {"column": "share", "mean": 0.3, "std": 0.1},
        ],
        "unavailable_columns": [],
        "evidence_ref": {"run_id": "run-a", "profile_ref": "staged/data_profile.json"},
        "omitted_sections": ["raw_rows", "correlations"],
    }
    assert effects.ok is True
    assert effects.output == {
        "effects": [
            {
                "run_id": "run-a",
                "model_id": "ols_1",
                "focal_term": "share",
                "interaction_term": "share_x_group",
                "moderator_column": "group",
                "moderator_mean": 0.4,
                "marginal_effect": 1.4,
                "evidence_ref": {
                    "run_id": "run-a",
                    "model_id": "ols_1",
                    "result_ref": "model_results:ols_1",
                    "profile_ref": "staged/data_profile.json",
                },
            }
        ],
        "omitted_sections": ["raw_model_results", "raw_rows", "correlations"],
    }
    assert transformed.ok is True
    assert transformed.output == {
        "transforms": [
            {
                "run_id": "run-a",
                "model_id": "ols_1",
                "term": "ln_size",
                "transform": "scale_0_01",
                "value": -40.521594,
                "evidence_ref": {
                    "run_id": "run-a",
                    "model_id": "ols_1",
                    "result_ref": "model_results:ols_1",
                },
            },
            {
                "run_id": "run-a",
                "model_id": "ols_1",
                "term": "middle",
                "transform": "expm1_percent",
                "value": pytest.approx(2.315092),
                "evidence_ref": {
                    "run_id": "run-a",
                    "model_id": "ols_1",
                    "result_ref": "model_results:ols_1",
                },
            },
        ],
        "omitted_sections": ["raw_model_results", "raw_rows"],
    }


def test_workflow_step_contract_is_read_through_the_multi_step_contract(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    provider = _load_provider_type()(project_root)
    registry = ToolRegistry()
    from workbench.agent.operations import OperationRegistry

    operation_registry = OperationRegistry()
    for definition in provider.tool_definitions(
        chain_id="chain-a",
        session_id="chain-session",
        operation_registry=operation_registry,
    ):
        registry.register(definition)

    result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-workflow-step-contract",
                "tool_id": "inspect_operation_contract",
                "arguments": {
                    "request_id": "inspect-workflow-step-contract",
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                    "operation_id": "model.joint_f_test",
                    "operation_version": "v1",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    assert "is a workflow step" in result.output["workbench_notes"][0]
    assert list(result.output["contract"]["step_vocabulary"]["step_operations"]) == ["model.joint_f_test"]


def test_operation_contract_tool_only_advertises_top_level_operations(
    tmp_path: Path,
) -> None:
    """The direct contract tool must not advertise workflow-only child IDs."""

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    provider = _load_provider_type()(project_root)
    from workbench.agent.operations import OperationRegistry

    definition = next(
        definition
        for definition in provider.tool_definitions(
            chain_id="chain-a",
            session_id="chain-session",
            operation_registry=OperationRegistry(),
        )
        if definition.tool_id == "inspect_operation_contract"
    )
    operation_ids = set(
        definition.input_schema["properties"]["operation_id"]["enum"]
    )

    assert "diagnostics.vif" not in operation_ids
    assert "multivariate.pca" not in operation_ids
    assert "model.rerun" in operation_ids
    assert "operation.multi_step" in operation_ids


def test_multi_step_contract_publishes_live_step_vocabulary_on_model_nodes(
    tmp_path: Path,
) -> None:
    """The parent workflow contract must not be shadowed by a model pack."""

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    provider = _load_provider_type()(project_root)
    registry = ToolRegistry()
    from workbench.agent.operations import OperationRegistry

    operation_registry = OperationRegistry()
    for definition in provider.tool_definitions(
        chain_id="chain-a",
        session_id="chain-session",
        operation_registry=operation_registry,
    ):
        registry.register(definition)

    result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-multi-step-contract",
                "tool_id": "inspect_operation_contract",
                "arguments": {
                    "request_id": "inspect-multi-step-contract",
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                    "operation_id": "operation.multi_step",
                    "operation_version": "v1",
                    "step_operation_ids": ["diagnostics.vif"],
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    contract = result.output["contract"]
    assert contract["contract_owner"] == "operation_registry"
    vocabulary = contract["step_vocabulary"]
    # Only the requested step's full specification, without implementation keys.
    assert list(vocabulary["step_operations"]) == ["diagnostics.vif"]
    assert "dispatcher_key" not in vocabulary["step_operations"]["diagnostics.vif"]
    diagnostics_vif = vocabulary["step_operations"]["diagnostics.vif"]
    assert diagnostics_vif["required"] == ["input_mode", "column_bindings"]
    assert diagnostics_vif["field_defaults"] == {"options": {}}
    assert diagnostics_vif["field_enums"]["input_mode"] == ["typed"]


def test_multi_step_contract_without_step_ids_indexes_every_step_compactly(tmp_path: Path) -> None:
    """v1.9.1 M0: the full vocabulary was 250 KB per call; the index keeps every step discoverable."""
    import json as _json

    from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    provider = _load_provider_type()(project_root)
    registry = ToolRegistry()
    from workbench.agent.operations import OperationRegistry

    for definition in provider.tool_definitions(chain_id="chain-a", session_id="chain-session",
                                                operation_registry=OperationRegistry()):
        registry.register(definition)
    arguments = {"owner_run_id": "run-a", "op_node_id": "model:ols_1", "active_head_run_id": "run-a",
                 "operation_id": "operation.multi_step"}
    index = asyncio.run(registry.execute({"tool_call_id": "c1", "tool_id": "inspect_operation_contract",
                                          "arguments": arguments}, session_id="chain-session"))
    vocabulary = index.output["contract"]["step_vocabulary"]
    listed = {line.split(":", 1)[0] for line in vocabulary["step_index"]}
    assert listed == set(WORKFLOW_STEP_SPEC_CONTRACTS)
    assert "step_operations" not in vocabulary and "how_to_get_specs" in vocabulary
    assert len(_json.dumps(index.output, ensure_ascii=False)) < 40_000

    wrong = asyncio.run(registry.execute({"tool_call_id": "c2", "tool_id": "inspect_operation_contract",
                                          "arguments": {**arguments, "step_operation_ids": ["model.genesis", "nope.step"]}},
                                         session_id="chain-session"))
    detail = wrong.output["contract"]["step_vocabulary"]
    assert list(detail["step_operations"]) == ["model.genesis"]
    assert detail["unknown_step_operation_ids"] == ["nope.step"]


def test_completed_workflow_result_is_discoverable_as_bounded_evidence(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    operation_record_id, artifact_id = _write_completed_workflow_result(project_root)
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    registry = orchestrator.tool_registry("chain-a")

    tool_ids = {item["tool_id"] for item in registry.descriptors()}
    assert "inspect_completed_operations" in tool_ids
    assert "inspect_operation_artifact" in tool_ids

    discovery = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-completed-operations",
                "tool_id": "inspect_completed_operations",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert discovery.ok is True
    assert discovery.output["completed_operations"][0] == {
        "operation_record_id": operation_record_id,
        "operation_id": "operation.multi_step",
        "operation_version": "v1",
        "status": "completed",
        "artifact_ids": [artifact_id],
        "workflow": {
            "workflow_id": "workflow-result",
            "status": "completed",
            "steps": [
                {
                    "step_id": "summary",
                    "status": "completed",
                    "artifact_ids": [artifact_id],
                    "row_counts": {"source": 4, "filtered": 4},
                }
            ],
        },
    }

    result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-operation-artifact",
                "tool_id": "inspect_operation_artifact",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                    "operation_record_id": operation_record_id,
                    "artifact_id": artifact_id,
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    evidence = result.output["artifact_evidence"]
    assert evidence["evidence_ref"] == {
        "operation_record_id": operation_record_id,
        "artifact_id": artifact_id,
        "artifact_type": "statistical_exploration",
        "sha256": "artifact-sha",
    }
    assert evidence["result"]["variables"]["outcome"] == {
        "obs": 4,
        "mean": 2.5,
        "std_dev": 1.29,
        "min": 1.0,
        "max": 4.0,
    }
    assert "raw_rows" not in json.dumps(evidence["result"])
    assert "raw_rows" in result.output["omitted_sections"]


def test_rerun_precheck_rejects_non_option_fields_before_confirmation(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)

    with pytest.raises(ToolVisibleError, match="OLS_MODEL_OPTIONS_UNKNOWN_FIELD"):
        orchestrator._precheck_model_options(
            owner_run_id="run-a",
            changes={"model_options": {"x": ["x1", "x2"]}},
        )


def test_rerun_precheck_uses_the_proposals_model_type_for_an_auto_run(
    tmp_path: Path,
) -> None:
    """User review 6: a run fitted with model_type auto refused every
    covariance patch, even with the model_type the error asked for."""

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    inputs = project_root / "runs" / "run-a" / "run_inputs.json"
    inputs.write_text(json.dumps({"rerun_of": None, "form": {"model_type": "auto"}}))
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)

    with pytest.raises(ToolVisibleError, match="also set changes.model_type"):
        orchestrator._precheck_model_options(
            owner_run_id="run-a",
            changes={"model_options": {"covariance": "unadjusted"}},
        )
    for model_type in ("ols", {"old": "auto", "new": "ols"}):
        orchestrator._precheck_model_options(
            owner_run_id="run-a",
            changes={"model_options": {"covariance": "unadjusted"}, "model_type": model_type},
        )
    with pytest.raises(ToolVisibleError, match="OLS_MODEL_OPTIONS_INVALID_COVARIANCE"):
        orchestrator._precheck_model_options(
            owner_run_id="run-a",
            changes={"model_options": {"covariance": "hc3"}, "model_type": "ols"},
        )


def test_operation_artifact_rejects_a_record_from_another_chain(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    _write_completed_workflow_result(project_root)
    foreign_record_id, artifact_id = _write_completed_workflow_result(
        project_root,
        proposal_id="proposal-workflow-result-foreign",
        session_id="other-session",
        chain_id="chain-b",
    )
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)

    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-foreign-operation-artifact",
                "tool_id": "inspect_operation_artifact",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                    "operation_record_id": foreign_record_id,
                    "artifact_id": artifact_id,
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is False
    assert result.error == "ToolVisibleError"
    assert "OPERATION_RESULT_NOT_IN_SCOPE" in result.error_details[0]["message"]


def test_operation_artifact_refuses_an_unregistered_figure_payload(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    operation_record_id, artifact_id = _write_completed_workflow_result(
        project_root,
        artifact_id="plot-packet",
        artifact_type="figure_packet",
        artifact_payload={
            "series": [{"x": 1, "y": 2}],
            "rendered_path": "artifacts/figures/plot.png",
        },
    )
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)

    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-unregistered-figure",
                "tool_id": "inspect_operation_artifact",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                    "operation_record_id": operation_record_id,
                    "artifact_id": artifact_id,
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    evidence = result.output["artifact_evidence"]
    assert evidence["available"] is False
    assert evidence["status"] == "public_result_not_available"
    assert evidence["result"] is None
    assert "registered public Agent result view" in evidence["reason"]
    assert "series" not in json.dumps(result.output)
    assert "raw_artifact_payloads" in result.output["omitted_sections"]


@pytest.mark.parametrize("artifact_type", ["statistical_test", "post_estimation"])
def test_operation_artifact_projects_declared_model_post_estimation_results(
    tmp_path: Path,
    artifact_type: str,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    operation_record_id, artifact_id = _write_completed_workflow_result(
        project_root,
        artifact_id=f"declared_{artifact_type}",
        artifact_type=artifact_type,
        artifact_payload={
            "result": {
                "branch_id": "curved",
                "f_statistic": 12.4,
                "p_value": 0.003,
                "raw_rows": [{"response": 1.0}],
            }
        },
    )
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)

    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-declared-post-estimation",
                "tool_id": "inspect_operation_artifact",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                    "operation_record_id": operation_record_id,
                    "artifact_id": artifact_id,
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    evidence = result.output["artifact_evidence"]
    assert evidence["available"] is True
    assert evidence["evidence_ref"]["artifact_type"] == artifact_type
    assert evidence["result"] == {
        "branch_id": "curved",
        "f_statistic": 12.4,
        "p_value": 0.003,
    }
    assert "raw_rows" not in json.dumps(evidence["result"])


def test_operation_artifact_enforces_a_total_public_result_budget(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    operation_record_id, artifact_id = _write_completed_workflow_result(
        project_root,
        artifact_payload={
            "result": {
                "variables": {
                    f"variable_{index}_{'x' * 120}": {"note": "y" * 400}
                    for index in range(24)
                }
            }
        },
    )
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)

    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-large-public-result",
                "tool_id": "inspect_operation_artifact",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                    "operation_record_id": operation_record_id,
                    "artifact_id": artifact_id,
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    public_result = result.output["artifact_evidence"]["result"]
    assert len(json.dumps(public_result)) <= 7_000
    assert public_result["variables"]["_omitted_item_count"] > 0


def test_operation_artifact_reserves_its_omission_marker(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    operation_record_id, artifact_id = _write_completed_workflow_result(
        project_root,
        artifact_payload={
            "result": {
                "_omitted_item_count": 999,
                "variables": {"outcome": {"mean": 2.5}},
            }
        },
    )
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)

    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-reserved-omission-marker",
                "tool_id": "inspect_operation_artifact",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                    "operation_record_id": operation_record_id,
                    "artifact_id": artifact_id,
                },
            },
            session_id="chain-session",
        )
    )

    public_result = result.output["artifact_evidence"]["result"]
    assert "_omitted_item_count" not in public_result
    assert public_result["variables"]["outcome"]["mean"] == 2.5


def test_agent_uses_completed_operation_evidence_before_answering(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    _write_completed_workflow_result(project_root)
    provider = _load_provider_type()(project_root)
    adapter = CompletedResultAnswerAdapter()
    orchestrator = _make_orchestrator(
        tmp_path,
        context_provider=provider,
        adapter=adapter,
    )

    command = orchestrator.dispatch_to_chain(
        "chain-a",
        objective="Read the completed summary and answer with its mean.",
        allowed_operations=["inspect"],
        budget={"max_steps": 4, "timeout_s": 30},
        context_fingerprint="nocv1:test",
    )
    answer = asyncio.run(orchestrator.execute(command.command_id))

    assert answer == (
        "The completed summary reports an outcome mean of 2.5 "
        "(artifact: statistical_exploration_summary)."
    )
    assert len(adapter.requests) == 3


def test_managed_chain_context_tool_rejects_a_forged_active_head(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    ChainStore(project_root / "workbench").create_root(
        chain_id="chain-a",
        run_family_id="legacy-family:run-b",
        active_head_run_id="run-b",
        agent_session_id="chain-session",
    )

    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-forged-head",
                "tool_id": "inspect_node_context",
                "arguments": {
                    "request_id": "inspect-forged-head",
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is False
    # Still refused; the refusal now names this conversation's own head.
    assert result.error == "ToolVisibleError"
    message = result.error_details[0]["message"]
    assert message.startswith("ACTIVE_HEAD_MISMATCH") and "current head run-b" in message


def test_invalid_node_probe_returns_one_visible_error_with_valid_targets(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)

    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-invalid-node",
                "tool_id": "inspect_node_context",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:does-not-exist",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is False
    assert result.error == "ToolVisibleError"
    message = result.error_details[0]["message"]
    assert "INVALID_OPERATION_TARGET" in message
    assert "model:ols_1" in message


def test_result_summary_bounds_coefficient_rows_and_preserves_artifact_ref(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    summary_path = project_root / "runs" / "run-a" / "diagnostic_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary["coefficients_summary"] = {
        "interpretation_mode": "associational",
        "full_table_ref": "model_results/ols_1.json",
        "rows": [
            {
                "variable": f"x{index}",
                "estimate": index,
                "std_error": 0.1,
                "p_value": 0.05,
                "ci_lower": index - 0.2,
                "ci_upper": index + 0.2,
                "significance_label": "not reported",
                "raw_payload": {"should_not": "leak"},
            }
            for index in range(10)
        ],
    }
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-result-summary-bounded",
                "tool_id": "inspect_result_summary",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    summary_output = result.output["result_summary"]
    assert summary_output["coefficient_row_count"] == 10
    assert summary_output["coefficient_rows_omitted"] == 2
    assert len(summary_output["coefficient_rows"]) == 8
    assert summary_output["coefficient_rows"][0]["ci_lower"] == -0.2
    assert summary_output["coefficient_rows"][0]["ci_upper"] == 0.2
    assert all("raw_payload" not in row for row in summary_output["coefficient_rows"])
    assert summary_output["full_table_ref"] == "model_results/ols_1.json"
    assert summary_output["interpretation_mode"] == "associational"
    assert "raw_model_results" in result.output["omitted_sections"]
    assert "coefficient_rows" in result.output["omitted_sections"]


def test_global_coefficient_inspector_returns_requested_persisted_intervals(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    result_path = project_root / "runs" / "run-a" / "model_results" / "ols_1.json"
    result_path.write_text(
        json.dumps(
            {
                "model_id": "ols_1",
                "model_type": "ols_robust",
                "nobs": 100,
                "r_squared": 0.42,
                "r_squared_adj": 0.41,
                "df_model": 2,
                "df_resid": 97,
                "y_column": "outcome",
                "x_columns": ["share", "control"],
                "entity_col": "firm_id",
                "time_col": "year",
                "covariance": "robust",
                "covariance_estimator": "HC1",
                "covariance_evidence": {
                    "confidence_level": 0.95,
                    "confidence_interval_method": "normal_z",
                },
                "coefficients": {
                    "share": {
                        "estimate": 1.2,
                        "std_error": 0.3,
                        "p_value": 0.001,
                        "ci_lower": 0.61,
                        "ci_upper": 1.79,
                        "source_id": "model_results.ols_1.coefficients.share",
                    },
                    "control": {"estimate": 0.4},
                },
                "raw_rows": [{"outcome": 99}],
            }
        ),
        encoding="utf-8",
    )
    provider = _load_provider_type()(project_root)
    registry = ToolRegistry()
    for definition in provider.global_tool_definitions(session_id="main-session"):
        registry.register(definition)

    result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-global-coefficients",
                "tool_id": "inspect_project_model_coefficients",
                "arguments": {"run_ids": ["run-a"], "terms": ["share"]},
            },
            session_id="main-session",
        )
    )

    assert result.ok is True
    assert result.output == {
        "models": [
            {
                "run_id": "run-a",
                "model_id": "ols_1",
                "model_type": "ols_robust",
                "nobs": 100,
                "r_squared": 0.42,
                "r_squared_adj": 0.41,
                "df_model": 2,
                "df_resid": 97,
                # Since v1.8.11 the inspector states how inference was done, so a
                # design df is never confused with the residual df.
                "inference": {"legacy_asymptotic": False},
                "outcome": "outcome",
                "predictors": ["share", "control"],
                "predictors_omitted": 0,
                "entity_col": "firm_id",
                "time_col": "year",
                "covariance": "robust",
                "covariance_estimator": "HC1",
                "confidence_interval": {"level": 0.95, "method": "normal_z"},
                "covariance_details": {
                    "cluster_variable": None,
                    "cluster_count": None,
                    "cluster_entity": None,
                },
                "multiple_imputation": None,  # not a pooled result
                "by_group": None,  # not a by-group result
                "coefficients": [
                    {
                        "term": "share",
                        "estimate": 1.2,
                        "std_error": 0.3,
                        "p_value": 0.001,
                        "ci_lower": 0.61,
                        "ci_upper": 1.79,
                        "source_id": "model_results.ols_1.coefficients.share",
                    }
                ],
                "missing_terms": [],
                "evidence_ref": {
                    "run_id": "run-a",
                    "model_id": "ols_1",
                    "result_ref": "model_results:ols_1",
                },
            }
        ],
        "omitted_sections": ["raw_model_results", "raw_rows"],
    }
    assert "99" not in json.dumps(result.output)


def test_global_dataset_schema_inspector_exposes_only_bounded_column_metadata(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    profile_path = project_root / "runs" / "run-a" / "staged" / "data_profile.json"
    profile_path.parent.mkdir()
    profile_path.write_text(
        json.dumps(
            {
                "row_count": 100,
                "column_count": 3,
                "columns": {
                    "outcome": {
                        "dtype": "float64",
                        "missing_rate": 0.0,
                        "unique_count": 100,
                        "mean": 999.0,
                    },
                    "year": {
                        "dtype": "int64",
                        "missing_rate": 0.0,
                        "unique_count": 6,
                        "mean": 2007.0,
                    },
                    "group": {
                        "dtype": "object",
                        "missing_rate": 0.1,
                        "unique_count": 4,
                    },
                },
                "correlations": {"outcome": {"year": 0.42}},
            }
        ),
        encoding="utf-8",
    )
    provider = _load_provider_type()(project_root)
    registry = ToolRegistry()
    for definition in provider.global_tool_definitions(session_id="main-session"):
        registry.register(definition)

    result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-global-dataset-schema",
                "tool_id": "inspect_project_dataset_schema",
                "arguments": {"run_id": "run-a"},
            },
            session_id="main-session",
        )
    )

    assert result.ok is True
    assert result.output == {
        "run_id": "run-a",
        "row_count": 100,
        "column_count": 3,
        "columns": [
            {
                "name": "group",
                "dtype": "object",
                "missing_rate": 0.1,
                "unique_count": 4,
            },
            {
                "name": "outcome",
                "dtype": "float64",
                "missing_rate": 0.0,
                "unique_count": 100,
            },
            {
                "name": "year",
                "dtype": "int64",
                "missing_rate": 0.0,
                "unique_count": 6,
            },
        ],
        "columns_omitted": 0,
        "evidence_ref": {
            "run_id": "run-a",
            "profile_ref": "staged/data_profile.json",
        },
        "omitted_sections": [
            "raw_rows",
            "correlations",
            "column_descriptives",
        ],
    }
    assert "999" not in json.dumps(result.output)
    assert '"correlations": {' not in json.dumps(result.output)


def test_chain_context_exposes_the_same_bounded_exact_coefficient_reader(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    provider = _load_provider_type()(project_root)

    definitions = provider.tool_definitions(
        chain_id="chain:run-a",
        session_id="chain-session",
    )

    assert {
        definition.tool_id for definition in definitions
    } >= {"inspect_project_model_coefficients"}


def test_selected_model_result_summary_keeps_public_fit_and_interval_facts(
    tmp_path: Path,
) -> None:
    from workbench.agent.context_tools import InspectResultSummaryRequest

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    result_path = project_root / "runs" / "run-a" / "model_results" / "ols_1.json"
    result_path.write_text(
        json.dumps(
            {
                "model_id": "ols_1",
                "model_type": "ols",
                "nobs": 100,
                "r_squared": 0.42,
                "r_squared_adj": 0.41,
                "coefficients": {
                    "share": {"estimate": 1.2, "ci_lower": 0.61, "ci_upper": 1.79},
                },
            }
        ),
        encoding="utf-8",
    )
    provider = _load_provider_type()(project_root)

    output = provider.inspect_result_summary(
        InspectResultSummaryRequest(
            request_id="summary", owner_run_id="run-a", op_node_id="model:ols_1", active_head_run_id="run-a"
        )
    )

    assert output["result_summary"]["persisted_models"] == [
        {
            "model_id": "ols_1",
            "evidence_ref": {"run_id": "run-a", "model_id": "ols_1", "result_ref": "model_results:ols_1"},
            "nobs": 100,
            "nobs_basis": "rows",
            "r_squared": 0.42,
            "r_squared_adj": 0.41,
            "inference": None,  # no inference evidence recorded in this packet
            "covariance_executed": None,  # no kernel in this fixture
            "inference_suppressed": None,
            "multiple_imputation": None,  # not a pooled result
            "by_group": None,  # not a by-group result
            "coefficients": [{"term": "share", "estimate": 1.2, "std_error": None, "p_value": None, "ci_lower": 0.61, "ci_upper": 1.79}],
        }
    ]


def test_model_summary_binds_inference_facts_to_the_selected_model_beyond_the_preview(tmp_path: Path) -> None:
    from workbench.agent.context_tools import InspectResultSummaryRequest

    project = tmp_path / "project"
    _write_project_run(project)
    models = project / "runs" / "run-a" / "model_results"
    for model_id in ("a_sibling", "b_sibling"):
        (models / f"{model_id}.json").write_text(json.dumps({
            "model_id": model_id, "model_type": "ols", "nobs": 99,
            "survey_design": {"degf": 7},
            "coefficients": {"x1": {"estimate": -9.0}},
        }))
        (models / f"checks_{model_id}.json").write_text(json.dumps({
            "checks": [{"check_id": "sibling.check", "status": "warn"}],
        }))
    (models / "checks_ols_1.json").write_text(json.dumps({
        "checks": [{"check_id": "selected.check", "status": "ok"}],
    }))
    summary_path = models.parent / "diagnostic_summary.json"
    summary = json.loads(summary_path.read_text())
    summary["model_identity"]["n_observations"] = 99
    summary["coefficients_summary"] = {
        "full_table_ref": "model_results/a_sibling.json",
        "rows": [{"variable": "x1", "estimate": -9.0}],
    }
    summary_path.write_text(json.dumps(summary))
    provider = _load_provider_type()(project)
    request = InspectResultSummaryRequest(
        request_id="summary", owner_run_id="run-a", op_node_id="model:ols_1", active_head_run_id="run-a",
    )

    result = provider.inspect_result_summary(request)["result_summary"]
    assert result["model_scope"] == {"model_id": "ols_1", "status": "available", "narrative_scope": "unavailable"}
    assert result["model_identity"] == {}
    assert result["metrics"] == {}
    assert result["coefficient_rows"] == []
    assert result["full_table_ref"] is None
    assert [row["model_id"] for row in result["persisted_models"]] == ["ols_1"]
    assert result["persisted_models"][0]["coefficients"][0]["estimate"] == 1.2
    assert [row["check_id"] for row in result["checks"]] == ["selected.check"]
    assert result["survey_design"] is None
    assert {row["id"] for row in result["regression_table"]["models"]} == {"a_sibling", "b_sibling", "ols_1"}

    (models / "ols_1.json").unlink()
    unavailable = provider.inspect_result_summary(request)["result_summary"]
    assert unavailable["model_scope"]["status"] == "unavailable"
    assert unavailable["persisted_models"] == []
    assert unavailable["checks"] is None
    assert unavailable["survey_design"] is None


def test_model_figure_evidence_exposes_binned_numeric_facts_not_raw_vectors(
    tmp_path: Path,
) -> None:
    """A residual figure needs run-specific evidence without revealing rows."""

    from workbench.agent.context_tools import (
        InspectArtifactPreviewRequest,
        InspectProjectModelFigureEvidenceRequest,
        _bounded_model_figure_numeric_source,
    )

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    run_root = project_root / "runs" / "run-a"
    (run_root / "model_results" / "ols_1.json").write_text(
        json.dumps(
            {
                "model_id": "ols_1",
                "model_type": "ols",
                "nobs": 20,
                "coefficients": {},
                "residuals": [float(index - 10) / 10 for index in range(20)],
                "fitted_values": [float(index) for index in range(20)],
            }
        ),
        encoding="utf-8",
    )
    index = {
        "artifacts": [
            {
                "artifact_id": "residuals_fitted",
                "artifact_type": "figure",
                "path": "figures/residuals_fitted.png",
                "sha256": "figure-sha",
                "inputs": [],
            }
        ]
    }
    (run_root / "artifacts_index.json").write_text(json.dumps(index), encoding="utf-8")
    assert _bounded_model_figure_numeric_source(
        run_root,
        node_id="model:ols_1",
        artifact_id="residuals_fitted",
    ) is not None

    output = _load_provider_type()(project_root).inspect_artifact_preview(
        InspectArtifactPreviewRequest(
            request_id="residual-figure",
            owner_run_id="run-a",
            op_node_id="model:ols_1",
            active_head_run_id="run-a",
        )
    )

    figure = output["artifact_preview"]["figure_evidence"][0]
    assert figure["chart_type"] == "residuals-vs-fitted diagnostic scatter"
    assert figure["numeric_source"]["kind"] == "residuals_vs_fitted_bins"
    assert figure["numeric_source"]["bins"]
    serialized = json.dumps(figure["numeric_source"])
    assert '"residuals":' not in serialized
    assert '"fitted_values":' not in serialized


def test_model_predictor_residual_figure_exposes_binned_numeric_facts_not_rows(
    tmp_path: Path,
) -> None:
    """A persisted residual-vs-predictor chart is answerable without row access."""

    from workbench.agent.context_tools import (
        InspectArtifactPreviewRequest,
        InspectProjectModelFigureEvidenceRequest,
        _bounded_model_figure_numeric_source,
    )

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    run_root = project_root / "runs" / "run-a"
    processed = run_root / "processed"
    processed.mkdir()
    frame = pd.DataFrame({"exposure": list(range(12)), "outcome": list(range(12))})
    frame.to_parquet(processed / "cleaned_dataset.parquet", index=False)
    (run_root / "model_results" / "ols_1.json").write_text(
        json.dumps(
            {
                "model_id": "ols_1",
                "model_type": "ols",
                "nobs": 12,
                "x_columns": ["exposure"],
                "coefficients": {},
                "analysis_sample": {"row_order": [str(index) for index in range(12)]},
                "residuals": [float(index - 5) / 4 for index in range(12)],
                "fitted_values": [float(index) for index in range(12)],
            }
        ),
        encoding="utf-8",
    )
    index = {
        "artifacts": [
            {
                "artifact_id": "cleaned_dataset",
                "artifact_type": "processed_data",
                "path": "processed/cleaned_dataset.parquet",
                "sha256": "dataset-sha",
                "inputs": [],
            },
            {
                "artifact_id": "residuals_vs_exposure",
                "artifact_type": "figure",
                "path": "figures/residuals_vs_exposure.png",
                "sha256": "figure-sha",
                "inputs": [],
            },
        ]
    }
    (run_root / "artifacts_index.json").write_text(json.dumps(index), encoding="utf-8")

    direct = _bounded_model_figure_numeric_source(
        run_root,
        node_id="model:ols_1",
        artifact_id="residuals_vs_exposure",
    )
    assert direct is not None
    assert direct["kind"] == "residuals_vs_predictor_bins"
    assert direct["predictor"] == "exposure"
    assert direct["plotted_observations"] == 12
    assert direct["bins"]

    output = _load_provider_type()(project_root).inspect_artifact_preview(
        InspectArtifactPreviewRequest(
            request_id="predictor-residual-figure",
            owner_run_id="run-a",
            op_node_id="model:ols_1",
            active_head_run_id="run-a",
        )
    )
    figure = next(
        item
        for item in output["artifact_preview"]["figure_evidence"]
        if item["artifact_id"] == "residuals_vs_exposure"
    )
    assert figure["chart_type"] == "residuals-vs-predictor diagnostic scatter"
    assert figure["numeric_source"]["kind"] == "residuals_vs_predictor_bins"
    serialized = json.dumps(figure["numeric_source"])
    assert '"residuals": [' not in serialized
    assert '"exposure": [' not in serialized

    project_figure = _load_provider_type()(project_root).inspect_project_model_figure_evidence(
        InspectProjectModelFigureEvidenceRequest(
            figures=({"run_id": "run-a", "artifact_id": "residuals_vs_exposure"},)
        )
    )
    assert project_figure["figures"][0]["chart_type"] == "residuals-vs-predictor diagnostic scatter"
    assert project_figure["figures"][0]["numeric_source"]["kind"] == "residuals_vs_predictor_bins"
    assert project_figure["figures"][0]["evidence_ref"] == {
        "run_id": "run-a",
        "model_id": "ols_1",
        "artifact_id": "residuals_vs_exposure",
    }


def test_raw_node_preview_exposes_only_registered_statistical_result_facts(
    tmp_path: Path,
) -> None:
    """Direct UI results become readable evidence only through declared inputs."""

    from workbench.agent.context_tools import InspectArtifactPreviewRequest
    from workbench.artifacts import sha256_file

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    run_root = project_root / "runs" / "run-a"
    raw_path = run_root / "raw_snapshot" / "source.csv"
    raw_path.parent.mkdir()
    raw_path.write_text("outcome\n1\n2\n3\n4\n", encoding="utf-8")
    summary_path = run_root / "artifacts" / "statistical_exploration" / "summary.json"
    summary_path.parent.mkdir(parents=True)
    summary_path.write_text(
        json.dumps(
            {
                "result": {
                    "operation": "summarize",
                    "variables": {"outcome": {"mean": 2.5, "raw_rows": [{"outcome": 1}]}},
                }
            }
        ),
        encoding="utf-8",
    )
    graph_store = GraphStore(project_root / "runs")
    graph = graph_store.read("run-a")
    graph_store.write(
        Graph(
            schema_version=graph.schema_version,
            run_id=graph.run_id,
            nodes={
                **graph.nodes,
                "stage:raw": Node(
                    id="stage:raw",
                    kind=NodeKind.DATASET_STAGE,
                    display_label="Raw data",
                    created_at="2026-07-14T00:00:00+00:00",
                    parent_stage_id=None,
                    branch_id="main",
                    stage=Stage.SOURCE,
                    payload_ref="raw_snapshot/source.csv",
                ),
            },
            edges=graph.edges,
            branches=graph.branches,
        )
    )
    node_index = json.loads((run_root / "node_index.json").read_text(encoding="utf-8"))
    node_index["stage:raw"] = {"node_hash": sha256_file(raw_path)}
    (run_root / "node_index.json").write_text(json.dumps(node_index), encoding="utf-8")
    (run_root / "artifacts_index.json").write_text(
        json.dumps(
            {
                "artifacts": [
                    {
                        "artifact_id": "source_data",
                        "artifact_type": "raw_data",
                        "path": "raw_snapshot/source.csv",
                        "sha256": sha256_file(raw_path),
                        "inputs": [],
                    },
                    {
                        "artifact_id": "summary",
                        "artifact_type": "statistical_exploration",
                        "path": "artifacts/statistical_exploration/summary.json",
                        "sha256": sha256_file(summary_path),
                        "inputs": ["source_data"],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    output = _load_provider_type()(project_root).inspect_artifact_preview(
        InspectArtifactPreviewRequest(
            request_id="raw-statistical-result",
            owner_run_id="run-a",
            op_node_id="stage:raw",
            active_head_run_id="run-a",
        )
    )

    evidence = output["artifact_preview"]["public_result_evidence"]
    assert evidence[0]["artifact_id"] == "summary"
    assert evidence[0]["result"]["variables"]["outcome"]["mean"] == 2.5
    assert "raw_rows" not in json.dumps(evidence)


def test_time_series_summary_reads_only_bounded_public_artifacts(
    tmp_path: Path,
) -> None:
    from tests.agent.test_arma_garch_agent_compare import _artifacts

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    run_root = project_root / "runs" / "run-a"
    manifest = json.loads((run_root / "run_manifest.json").read_text(encoding="utf-8"))
    manifest["model_routing"] = {
        "requested_model_type": "time_series.arma_garch",
        "effective_model_type": "time_series.arma_garch",
    }
    (run_root / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    run_inputs = json.loads((run_root / "run_inputs.json").read_text(encoding="utf-8"))
    run_inputs["form"]["model_type"] = "time_series.arma_garch"
    (run_root / "run_inputs.json").write_text(json.dumps(run_inputs), encoding="utf-8")
    artifact_root = run_root / "artifacts" / "time_series"
    artifact_root.mkdir(parents=True)
    for artifact_id, payload in _artifacts().items():
        (artifact_root / f"{artifact_id}.json").write_text(
            json.dumps(
                {
                    "artifact_id": artifact_id,
                    "metadata": {
                        "run_id": "run-a",
                        "source_run_id": None,
                        "node_id": "model:ols_1",
                    },
                    "payload": payload,
                }
            ),
            encoding="utf-8",
        )

    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    before = {
        path.relative_to(project_root): path.read_bytes()
        for path in project_root.rglob("*")
        if path.is_file()
    }
    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-time-series-summary",
                "tool_id": "inspect_time_series_summary",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    summary = result.output["time_series_summary"]
    assert summary["available"] is True
    assert summary["candidate_counts"] == {"mean": 10, "volatility": 1}
    assert len(summary["mean_candidates"]) == 8
    assert summary["conditional_series"] == {
        "available": True,
        "observation_count": 120,
    }
    assert "raw_rows" in result.output["omitted_sections"]
    assert before == {
        path.relative_to(project_root): path.read_bytes()
        for path in project_root.rglob("*")
        if path.is_file()
    }


def test_time_series_summary_reads_blocked_manifest_and_frozen_run_input(
    tmp_path: Path,
) -> None:
    from tests.agent.test_arma_garch_agent_compare import _contract

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    run_root = project_root / "runs" / "run-a"
    run_inputs = json.loads((run_root / "run_inputs.json").read_text(encoding="utf-8"))
    run_inputs["executed_payload"] = {
        "model_type": "time_series.arma_garch",
        "model_options": _contract(),
    }
    run_inputs["form"]["model_type"] = "time_series.arma_garch"
    (run_root / "run_inputs.json").write_text(json.dumps(run_inputs), encoding="utf-8")
    artifact_root = run_root / "artifacts" / "time_series"
    artifact_root.mkdir(parents=True)
    diagnostic = {
        "severity": "blocking",
        "code": "LOG_REQUIRES_POSITIVE_VALUES",
        "message": "Log transforms require positive values.",
        "evidence": {"nonpositive_count": 1},
        "impact": "The confirmed transform cannot run.",
        "recommended_actions": [
            {
                "operation": "model.rerun",
                "patch": {"transform": "level", "transform_confirmed": True},
            }
        ],
    }
    (artifact_root / "ts.artifact_manifest.json").write_text(
        json.dumps(
            {
                "artifact_id": "ts.artifact_manifest",
                "metadata": {"run_id": "run-a", "node_id": "stage:ts-analysis-view"},
                "payload": {
                    "status": "blocked",
                    "terminal_code": diagnostic["code"],
                    "complete": False,
                    "diagnostic": diagnostic,
                },
            }
        ),
        encoding="utf-8",
    )

    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-blocked-time-series-summary",
                "tool_id": "inspect_time_series_summary",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    summary = result.output["time_series_summary"]
    assert summary["available"] is True
    assert summary["terminal_code"] == "LOG_REQUIRES_POSITIVE_VALUES"
    assert summary["recommended_actions"][0]["changes"] == {
        "model_options": {"transform": "level", "transform_confirmed": True}
    }


def test_time_series_summary_projects_a_registered_ets_result_without_raw_series(
    tmp_path: Path,
) -> None:
    """ETS uses its registered model-result artifact, never an OLS fallback."""

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    run_root = project_root / "runs" / "run-a"
    manifest = json.loads((run_root / "run_manifest.json").read_text(encoding="utf-8"))
    manifest["model_routing"] = {
        "requested_model_type": "time_series.ets",
        "effective_model_type": "time_series.ets",
    }
    (run_root / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    run_inputs = json.loads((run_root / "run_inputs.json").read_text(encoding="utf-8"))
    run_inputs["form"]["model_type"] = "time_series.ets"
    (run_root / "run_inputs.json").write_text(json.dumps(run_inputs), encoding="utf-8")
    payload = {
        "result": {
            "contract_version": "1.1",
            "model_type": "time_series.ets",
            "specification": {
                "error": "add",
                "trend": None,
                "seasonal": None,
                "seasonal_periods": None,
                "damped_trend": False,
                "canonical": "ETS(A,N,N)",
            },
            "endog": "sales",
            "n_obs": 12,
            "n_excluded": 0,
            "exclusion_reasons": {},
            "params": {"smoothing_level": 0.4},
            "aic": 21.5,
            "bic": 22.1,
            "log_likelihood": -8.7,
            "sigma2": 0.8,
            "convergence_code": "converged",
            "fit_method": "statsmodels.ets.mle",
            "result_identity": "ets-result-identity",
            "time_index_semantics": "regular_calendar",
        },
        "sample_fingerprint": "sample-fingerprint",
        "diagnostics": [],
        "producer_version": "time_series.ets@1.1",
    }
    artifact_path = run_root / "model_results" / "ets_1.json"
    encoded = json.dumps(payload, sort_keys=True).encode("utf-8")
    artifact_path.write_bytes(encoded)
    (run_root / "artifacts_index.json").write_text(
        json.dumps(
            {
                "artifacts": [
                    {
                        "artifact_id": "ets_1",
                        "artifact_type": "model_result",
                        "path": "model_results/ets_1.json",
                        "sha256": hashlib.sha256(encoded).hexdigest(),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-ets-summary",
                "tool_id": "inspect_time_series_summary",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    summary = result.output["time_series_summary"]
    assert summary["available"] is True
    assert summary["model_type"] == "time_series.ets"
    assert summary["specification"]["canonical"] == "ETS(A,N,N)"
    assert summary["evidence_ref"]["artifact_id"] == "ets_1"
    assert summary.get("sample_fingerprint") is None
    assert "ols" not in json.dumps(summary).lower()

    from workbench.agent.recipes.ets import build_ets_public_result_view

    malformed_params = build_ets_public_result_view(
        {"result": {**payload["result"], "params": "not-a-map"}},
        artifact_id="ets_1",
        artifact_sha256="a" * 64,
    )
    assert malformed_params == {
        "available": False,
        "reason_code": "ETS_PUBLIC_RESULT_MALFORMED",
    }
    malformed_number = build_ets_public_result_view(
        {"result": {**payload["result"], "aic": float("inf")}},
        artifact_id="ets_1",
        artifact_sha256="a" * 64,
    )
    assert malformed_number == {
        "available": False,
        "reason_code": "ETS_PUBLIC_RESULT_MALFORMED",
    }
    bounded = build_ets_public_result_view(
        {
            "result": {
                **payload["result"],
                "exclusion_reasons": {f"reason-{index}": 1 for index in range(20_000)},
            }
        },
        artifact_id="ets_1",
        artifact_sha256="a" * 64,
    )
    assert bounded["available"] is True
    assert len(bounded["sample"]["exclusion_reasons"]) <= 16
    assert bounded["sample"]["exclusion_reasons_omitted"] == 19_984

    payload["result"] = {"model_type": "time_series.ets"}
    corrupted = json.dumps(payload, sort_keys=True).encode("utf-8")
    artifact_path.write_bytes(corrupted)
    (run_root / "artifacts_index.json").write_text(
        json.dumps(
            {
                "artifacts": [
                    {
                        "artifact_id": "ets_1",
                        "artifact_type": "model_result",
                        "path": "model_results/ets_1.json",
                        "sha256": hashlib.sha256(corrupted).hexdigest(),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    malformed = provider.inspect_time_series_summary(
        InspectTimeSeriesSummaryRequest(
            request_id="malformed-ets-summary",
            owner_run_id="run-a",
            op_node_id="model:ols_1",
            active_head_run_id="run-a",
        )
    )
    assert malformed["time_series_summary"] == {
        "available": False,
        "reason_code": "ETS_PUBLIC_RESULT_MALFORMED",
    }

    (run_root / "artifacts_index.json").write_text(
        json.dumps(
            {
                "artifacts": [
                    {
                        "artifact_id": "ets_1",
                        "artifact_type": "model_result",
                        "path": "model_results/ets_1.json",
                        "sha256": "0" * 64,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    tampered = provider.inspect_time_series_summary(
        InspectTimeSeriesSummaryRequest(
            request_id="tampered-ets-summary",
            owner_run_id="run-a",
            op_node_id="model:ols_1",
            active_head_run_id="run-a",
        )
    )
    assert tampered["time_series_summary"] == {
        "available": False,
        "reason_code": "ETS_PUBLIC_RESULT_UNAVAILABLE",
    }


def test_time_series_summary_rejects_manifest_and_input_model_conflict(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    run_root = project_root / "runs" / "run-a"
    manifest = json.loads((run_root / "run_manifest.json").read_text(encoding="utf-8"))
    manifest["model_routing"] = {
        "requested_model_type": "time_series.ets",
        "effective_model_type": "time_series.ets",
    }
    (run_root / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    run_inputs = json.loads((run_root / "run_inputs.json").read_text(encoding="utf-8"))
    run_inputs["form"]["model_type"] = "time_series.arma_garch"
    (run_root / "run_inputs.json").write_text(json.dumps(run_inputs), encoding="utf-8")

    provider = _load_provider_type()(project_root)
    result = provider.inspect_time_series_summary(
        InspectTimeSeriesSummaryRequest(
            request_id="conflicting-time-series-summary",
            owner_run_id="run-a",
            op_node_id="model:ols_1",
            active_head_run_id="run-a",
        )
    )

    assert result["time_series_summary"] == {
        "available": False,
        "reason_code": "TIME_SERIES_MODEL_IDENTITY_CONFLICT",
    }


def test_operation_contract_rejects_unregistered_operation_without_writes(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    registry = orchestrator.tool_registry("chain-a")

    before = {
        path.relative_to(project_root): path.read_bytes()
        for path in project_root.rglob("*")
        if path.is_file()
    }
    result = asyncio.run(
        registry.execute(
            {
                "tool_call_id": "call-contract-unknown",
                "tool_id": "inspect_operation_contract",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                    "operation_id": "graph.unknown",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is False
    # The operation_id schema now enumerates registered operations (live smoke
    # showed the model guessing "rerun"/"run"/"ols"), so an unregistered id is
    # rejected at the schema boundary — earlier than the handler's
    # UnknownOperationError, still fail-closed, still write-free.
    assert result.error == "invalid_tool_arguments"
    # P6-1: the rejection must also say why, or the model can only guess (the
    # live smoke showed it retrying blind). The enum is the whole point here —
    # name it, and list what is actually registered.
    assert result.error_details
    detail = next(d for d in result.error_details if d["path"] == "operation_id")
    assert detail["constraint"] == "enum"
    assert "data.columns.cast" in detail["message"]
    assert "error_details" in result.to_payload()
    assert before == {
        path.relative_to(project_root): path.read_bytes()
        for path in project_root.rglob("*")
        if path.is_file()
    }


def test_diagnostics_preserves_malformed_summary_as_read_only_preview_state(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    (project_root / "runs" / "run-a" / "diagnostic_summary.json").write_text(
        "not json",
        encoding="utf-8",
    )
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-diagnostics-malformed",
                "tool_id": "inspect_diagnostics",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    assert result.output["diagnostics"]["preview_status"] == "malformed"
    assert result.output["diagnostics"]["trust_label"] == "contract_unavailable"


def test_result_summary_preserves_malformed_summary_state_without_raw_results(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    (project_root / "runs" / "run-a" / "diagnostic_summary.json").write_text(
        "not json",
        encoding="utf-8",
    )
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-result-summary-malformed",
                "tool_id": "inspect_result_summary",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    summary = result.output["result_summary"]
    assert summary["available"] is False
    assert summary["summary_status"] == "malformed"
    assert summary["trust_label"] == "contract_unavailable"
    assert result.output["omitted_sections"] == ["raw_model_results"]


def test_artifact_preview_reports_running_lifecycle_without_writes(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    (project_root / "runs" / "run-a" / "run_manifest.json").write_text(
        json.dumps({"status": "running"}),
        encoding="utf-8",
    )
    provider = _load_provider_type()(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=provider)
    before = {
        path.relative_to(project_root): path.read_bytes()
        for path in project_root.rglob("*")
        if path.is_file()
    }
    result = asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {
                "tool_call_id": "call-artifact-preview-running",
                "tool_id": "inspect_artifact_preview",
                "arguments": {
                    "owner_run_id": "run-a",
                    "op_node_id": "model:ols_1",
                    "active_head_run_id": "run-a",
                },
            },
            session_id="chain-session",
        )
    )

    assert result.ok is True
    artifact_preview = result.output["artifact_preview"]
    assert artifact_preview["available"] is False
    assert artifact_preview["preview_status"] == "pending"
    assert artifact_preview["run_lifecycle_status"] == "running"
    assert artifact_preview["artifact_manifest"]["primary_model_results"]["available"] is True
    assert result.output["omitted_sections"] == [
        "raw_artifact_payloads",
        "raw_rows",
        "image_pixels",
    ]
    assert before == {
        path.relative_to(project_root): path.read_bytes()
        for path in project_root.rglob("*")
        if path.is_file()
    }


def _inspect_contract(project_root: Path, provider_type) -> dict:
    from workbench.agent.context_tools import InspectOperationContractRequest
    from workbench.agent.operations import OperationRegistry

    return provider_type(project_root).inspect_operation_contract(
        InspectOperationContractRequest(
            request_id="r1",
            owner_run_id="run-a",
            op_node_id="model:ols_1",
            active_head_run_id="run-a",
            operation_id="model.rerun",
        ),
        operation_registry=OperationRegistry(),
    )


def test_arma_garch_contract_publishes_its_option_vocabulary(tmp_path: Path) -> None:
    """The pack's editable schema is one opaque `model_options` JSON control.

    Without a vocabulary the Agent has to guess field names, closed value sets,
    and server caps, so it writes patches confirmation rejects. The vocabulary
    is what makes a natural-language request into a legal typed patch.
    """

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    run_root = project_root / "runs" / "run-a"
    manifest = json.loads((run_root / "run_manifest.json").read_text(encoding="utf-8"))
    manifest["model_routing"] = {
        "requested_model_type": "time_series.arma_garch",
        "effective_model_type": "time_series.arma_garch",
    }
    (run_root / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    contract = _inspect_contract(project_root, _load_provider_type())["contract"]

    assert contract["op_type"] == "time_series.arma_garch"
    vocabulary = contract["option_vocabulary"]
    paths = {field["path"] for field in vocabulary["fields"]}
    assert {"arma.p", "variance.model", "missing_value_policy"} <= paths
    assert vocabulary["cross_field_rules"]


def test_ols_contract_publishes_its_bounded_option_vocabulary(tmp_path: Path) -> None:
    # OLS now owns a small Agent envelope; publishing it prevents the Agent
    # from guessing the nested covariance field or its closed value set.
    project_root = tmp_path / "project"
    _write_project_run(project_root)

    contract = _inspect_contract(project_root, _load_provider_type())["contract"]

    assert contract["op_type"] == "ols"
    vocabulary = contract["option_vocabulary"]
    assert vocabulary["version"] == "ols-model-options/v2"
    assert vocabulary["fields"]["covariance"]["allowed_values"] == [
        "robust",
        "clustered",
        "unadjusted",
        "hac",
    ]
    # v1.8.10: HAC's own fields, valid only with covariance hac.
    assert {"time_order", "hac_lags"} <= set(vocabulary["fields"])


def test_the_arma_garch_contract_payload_fits_the_tool_output_budget(
    tmp_path: Path,
) -> None:
    """Found by a live DeepSeek turn, not by the deterministic suite.

    The vocabulary made `inspect_operation_contract` exceed the tool's output
    budget, so the tool returned `tool_output_budget_exceeded`, the model
    retried the identical call, and the turn died on the repetition limit. The
    Agent could not read the contract at all -- the opposite of what publishing
    a vocabulary was for. Asserting the vocabulary is *present* was not enough;
    it has to fit in the response the model actually receives.
    """

    from workbench.agent.operations import OperationRegistry

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    run_root = project_root / "runs" / "run-a"
    manifest = json.loads((run_root / "run_manifest.json").read_text(encoding="utf-8"))
    manifest["model_routing"] = {
        "requested_model_type": "time_series.arma_garch",
        "effective_model_type": "time_series.arma_garch",
    }
    (run_root / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    payload = _inspect_contract(project_root, _load_provider_type())
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    budget = next(
        definition.max_output_budget
        for definition in _load_provider_type()(project_root).tool_definitions(
            chain_id="chain-a",
            session_id="chain-session",
            operation_registry=OperationRegistry(),
        )
        if definition.tool_id == "inspect_operation_contract"
    )
    assert budget is not None
    assert len(serialized) <= budget, (
        f"contract payload is {len(serialized)} chars against a {budget} budget; "
        "the Agent would receive tool_output_budget_exceeded instead of the contract"
    )


def _inspect_artifact(orchestrator, **arguments):
    return asyncio.run(
        orchestrator.tool_registry("chain-a").execute(
            {"tool_call_id": "call-artifact", "tool_id": "inspect_operation_artifact", "arguments": arguments},
            session_id="chain-session",
        )
    )


def test_operation_artifact_accepts_the_workflow_id_of_its_own_record(tmp_path: Path) -> None:
    """v1.9.1 smoke: the Agent named the workflow id the result showed, not the record id."""

    from workbench.agent.context_tools_support.workflow_results import _record_ids
    from workbench.agent.operations import OperationRecordStore

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    record_id, artifact_id = _write_completed_workflow_result(project_root)
    record = next(r for r in OperationRecordStore(project_root / "workbench", create=False).list_records()
                  if r.record_id == record_id)
    (workflow_id,) = _record_ids(record) - {record_id}
    orchestrator = _make_orchestrator(tmp_path, context_provider=_load_provider_type()(project_root))

    result = _inspect_artifact(orchestrator, owner_run_id="run-a", op_node_id="model:ols_1",
                               active_head_run_id="run-a", operation_record_id=workflow_id, artifact_id=artifact_id)

    assert result.ok is True, result.error_details
    assert result.output["artifact_evidence"]["evidence_ref"]["operation_record_id"] == record_id


def test_operation_artifact_of_this_conversation_is_read_where_it_ran(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    _write_project_run(project_root, run_id="run-b")
    record_id, artifact_id = _write_completed_workflow_result(project_root)
    foreign_id, _ = _write_completed_workflow_result(project_root, proposal_id="proposal-foreign",
                                                     session_id="other-session", chain_id="chain-b")
    orchestrator = _make_orchestrator(tmp_path, context_provider=_load_provider_type()(project_root))

    own = _inspect_artifact(orchestrator, owner_run_id="run-b", op_node_id="model:ols_1",
                            active_head_run_id="run-b", operation_record_id=record_id, artifact_id=artifact_id)
    foreign = _inspect_artifact(orchestrator, owner_run_id="run-b", op_node_id="model:ols_1",
                                active_head_run_id="run-b", operation_record_id=foreign_id, artifact_id=artifact_id)

    assert own.ok is True
    assert own.output["artifact_evidence"]["evidence_ref"]["operation_record_id"] == record_id
    assert own.output["owner_run_id"] == "run-a"
    # Another conversation's record stays unnamed.
    assert foreign.ok is False and "run-a" not in foreign.error_details[0]["message"]


def test_operation_artifact_says_a_report_file_is_not_a_json_result(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    record_id, _ = _write_completed_workflow_result(project_root, artifact_id="workflow_report_html")
    run_root = project_root / "runs" / "run-a"
    index = json.loads((run_root / "artifacts_index.json").read_text())
    index["artifacts"][0].update({"artifact_type": "report", "path": "reports/workflow.html"})
    (run_root / "artifacts_index.json").write_text(json.dumps(index))
    (run_root / "reports").mkdir()
    (run_root / "reports" / "workflow.html").write_text("<html></html>")
    orchestrator = _make_orchestrator(tmp_path, context_provider=_load_provider_type()(project_root))

    result = _inspect_artifact(orchestrator, owner_run_id="run-a", op_node_id="model:ols_1",
                               active_head_run_id="run-a", operation_record_id=record_id,
                               artifact_id="workflow_report_html")

    assert result.ok is False
    assert "is a .html file" in result.error_details[0]["message"]


def test_operation_artifact_that_is_a_produced_table_points_to_its_rows(tmp_path: Path) -> None:
    """Replay of 22ee4cf2 (qrdata 381): an aggregate's table was read as an artifact and refused as a report."""
    import dataclasses

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    record_id, _ = _write_completed_workflow_result(project_root, artifact_id="aggregate_sha256:abc")
    run_root = project_root / "runs" / "run-a"
    table = "derived/data_operations/aggregate/sha256:abc/data.csv"
    index = json.loads((run_root / "artifacts_index.json").read_text())
    index["artifacts"][0].update({"artifact_type": "derived_data", "path": table})
    (run_root / "artifacts_index.json").write_text(json.dumps(index))
    (run_root / table).parent.mkdir(parents=True)
    (run_root / table).write_text("g,n\na,1\n")
    store = GraphStore(project_root / "runs")
    graph = store.read("run-a")
    node = dataclasses.replace(graph.nodes["model:ols_1"], id="data-aggregate:sha256:abc", kind=NodeKind.DATASET_STAGE,
                               payload_ref=table)
    store.write(dataclasses.replace(graph, nodes={**graph.nodes, node.id: node}))
    orchestrator = _make_orchestrator(tmp_path, context_provider=_load_provider_type()(project_root))

    result = _inspect_artifact(orchestrator, owner_run_id="run-a", op_node_id="model:ols_1",
                               active_head_run_id="run-a", operation_record_id=record_id,
                               artifact_id="aggregate_sha256:abc")

    assert result.ok is False
    message = result.error_details[0]["message"]
    assert message.startswith("OPERATION_ARTIFACT_IS_A_TABLE") and '"data-aggregate:sha256:abc"' in message


def test_project_conversations_read_nodes_named_by_forest_key(tmp_path: Path) -> None:
    """A whole-project conversation has no Chain record, and its context names nodes as
    `<node hash>::<node id>` (live UI check, 2026-11-02: both reads failed as a bare ValueError)."""
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    chain_id = f"project:{project_root}"
    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("main-session", chain_id="project", role="main")
    repository.create_session("project-session", chain_id=chain_id, role="chain")
    events = AgentEventStream(tmp_path / "workbench")
    orchestrator = WorkbenchOrchestrator(repository, events, main_session_id="main-session",
                                         context_provider=_load_provider_type()(project_root))
    orchestrator.register_chain(chain_id, "project-session",
                                AgentCore(repository, events, IdleAdapter(), session_id="project-session"))
    registry = orchestrator.tool_registry(chain_id)

    def read(node_id: str):
        return asyncio.run(registry.execute(
            {"tool_call_id": "call", "tool_id": "inspect_node_context",
             "arguments": {"owner_run_id": "run-a", "op_node_id": node_id, "active_head_run_id": "run-a"}},
            session_id="project-session"))

    assert read("hash-a::model:ols_1").ok is True
    stale = read("hash-b::model:ols_1")
    assert stale.ok is False and "Valid node IDs for run run-a: model:ols_1" in repr(stale)


def test_operation_artifact_is_read_by_its_id_alone(tmp_path: Path) -> None:
    """2,119 live runs: reads needed four ids and the right run among several; about 1,090 refusals were
    addressing. An artifact one completed operation of this conversation declares names its result."""
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    _write_completed_workflow_result(project_root, proposal_id="proposal-foreign", session_id="other-session",
                                     chain_id="chain-b", artifact_id="foreign_only")
    record_id, artifact_id = _write_completed_workflow_result(project_root)
    orchestrator = _make_orchestrator(tmp_path, context_provider=_load_provider_type()(project_root))

    alone = _inspect_artifact(orchestrator, artifact_id=artifact_id)
    foreign = _inspect_artifact(orchestrator, artifact_id="foreign_only")

    assert alone.ok is True
    assert alone.output["artifact_evidence"]["evidence_ref"]["operation_record_id"] == record_id
    assert alone.output["artifact_evidence"]["result"] is not None
    assert foreign.ok is False
    assert foreign.error_details[0]["message"].startswith(
        "OPERATION_RESULT_NOT_IN_SCOPE: no completed operation of this conversation declares artifact foreign_only")


def test_an_artifact_id_two_operations_declare_asks_for_the_record(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    first, artifact_id = _write_completed_workflow_result(project_root)
    second, _ = _write_completed_workflow_result(project_root, proposal_id="proposal-again")
    orchestrator = _make_orchestrator(tmp_path, context_provider=_load_provider_type()(project_root))

    result = _inspect_artifact(orchestrator, artifact_id=artifact_id)
    named = _inspect_artifact(orchestrator, artifact_id=artifact_id, operation_record_id=second)

    message = result.error_details[0]["message"]
    assert result.ok is False and message.startswith("ARTIFACT_ID_AMBIGUOUS: 2 operations")
    assert first in message and second in message
    assert named.ok is True
    assert named.output["artifact_evidence"]["evidence_ref"]["operation_record_id"] == second
