"""v1.8.9 trust round — read-only analyses run at once; everything is recorded.

A workflow that only reads data runs without a confirmation click and hands
the model its results in the same turn. Anything that changes data or a model
still waits for the user. Every executed Agent operation enters the analysis
ledger, whoever authorized it.
"""

from __future__ import annotations

from tests.operation_request_fixtures import admit_proposal

import asyncio
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tests.test_agent_workflow_integration import IdleAdapter
from tests.test_data_column_cast import _source_project
from workbench import analysis_ledger
from workbench.agent import read_only_policy
from workbench.agent.chains import ChainStore
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.orchestrator import WorkbenchOrchestrator
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

FINGERPRINT = "nocv1:read-only"


def _frame() -> pd.DataFrame:
    rng = np.random.default_rng(5)
    group = np.array(["a", "b"] * 30)
    return pd.DataFrame(
        {
            "wage": np.where(group == "a", 20.0, 23.0) + rng.normal(0, 2, 60).round(3),
            "group": group,
            "region": rng.choice(["north", "south", "west"], 60),
        }
    )


def _explore(step_id: str, column: str) -> dict:
    return {"step_id": step_id, "operation_id": "statistical.explore",
            "spec": {"operation": "tabulate", "selected_columns": [column], "options": {}}}


def _t_test(step_id: str) -> dict:
    return {"step_id": step_id, "operation_id": "test.t_tests",
            "spec": {"input_mode": "frame", "column_bindings": {"columns": ["wage", "group"]}, "options": {}}}


def _recode() -> dict:
    return {"step_id": "recode", "operation_id": "data.recode",
            "spec": {"column": "wage", "output": "high", "rules": [{"from": {"low": 0, "high": 22}, "to": 0}, {"from": "else", "to": 1}]}}


class _Fixture:
    def __init__(self, tmp_path: Path, *, source=None) -> None:
        self.project_root, self.run_id, self.artifact_id = source or _source_project(tmp_path, _frame())
        workbench_root = self.project_root / "workbench"
        self.repository = JsonlSessionRepository(workbench_root)
        self.repository.create_session("main-session", chain_id="project", role="main")
        self.repository.create_session("chain-session", chain_id="chain-a", role="chain")
        events = AgentEventStream(workbench_root)
        agent = AgentCore(self.repository, events, IdleAdapter(), session_id="chain-session")
        self.orchestrator = WorkbenchOrchestrator(
            self.repository, events, main_session_id="main-session",
            context_provider=NodeOperationContextProvider(self.project_root),
        )
        self.orchestrator.register_chain("chain-a", "chain-session", agent)
        ChainStore(workbench_root).create_root(
            chain_id="chain-a", run_family_id="family", active_head_run_id=self.run_id,
            agent_session_id="chain-session",
        )

        async def runner(proposal):
            record = self.orchestrator.confirm_proposal(
                proposal.proposal_id, revision=proposal.revision, fingerprint=proposal.fingerprint,
                actor_type=read_only_policy.ACTOR, current_context_fingerprint=FINGERPRINT,
                current_active_head_run_id=self.run_id,
            )
            return await self.orchestrator.execute_confirmed_operation(
                record.record_id, project_root=self.project_root,
                current_context_fingerprint=FINGERPRINT, current_active_head_run_id=self.run_id,
            )

        self.orchestrator.read_only_runner = runner

    def confirm(self, pending):
        assert pending["requires_confirmation"], pending
        shown = pending["proposal"]
        proposal = self.orchestrator.proposal_store.latest_revision(shown["proposal_id"])
        assert proposal.revision == shown["revision"] and proposal.fingerprint == shown["fingerprint"]
        record = self.orchestrator.confirm_proposal(proposal.proposal_id, revision=proposal.revision,
            fingerprint=proposal.fingerprint, actor_type='user', current_context_fingerprint=FINGERPRINT,
            current_active_head_run_id=self.run_id)
        record = asyncio.run(self.orchestrator.execute_confirmed_operation(record.record_id,
            project_root=self.project_root, current_context_fingerprint=FINGERPRINT,
            current_active_head_run_id=self.run_id))
        assert record.status == 'completed', record.error
        return record

    def propose(self, steps: list[dict]):
        proposal = admit_proposal(self.orchestrator,
            chain_id="chain-a",
            operation_id="operation.multi_step",
            target={"run_id": self.run_id, "node_ref": "stage:source", "artifact_id": self.artifact_id},
            preconditions={
                "context_version": "node-operation-context/v1",
                "context_fingerprint": FINGERPRINT,
                "active_head_run_id": self.run_id,
                "owner_resolution": "single_candidate",
            },
            changes={"steps": steps},
            evidence_refs=["profile:fixture"],
            expected_effect=["answer the question"],
            risks=[],
        )
        return asyncio.run(self.orchestrator._run_or_await_confirmation(proposal, session_id="chain-session"))


def test_a_read_only_workflow_runs_at_once_and_returns_its_results(tmp_path: Path) -> None:
    fixture = _Fixture(tmp_path)
    receipt = fixture.propose([_explore("tab", "region"), _t_test("tt")])

    assert receipt["executed"] is True, receipt
    assert receipt["authorized_by"] == "read_only_policy"
    assert receipt["operation"]["status"] == "completed"
    by_step = {entry["step_id"]: entry for entry in receipt["results"]}
    [t_test] = by_step["tt"]["artifacts"][0]["result"]["results"]
    assert t_test["test_type"] == "welch_t_test" and t_test["p_value"] < 0.001
    assert t_test["effect"]["difference"] == pytest.approx(2.676, abs=1e-3)
    frequencies = by_step["tab"]["artifacts"][0]["result"]["frequencies"]
    assert sum(item["count"] for item in frequencies) == 60
    assert receipt["inferential_tests_run_this_session"] == 1

    [entry] = analysis_ledger.read(fixture.project_root)
    assert entry["authorized_by"] == "read_only_policy"
    assert entry["actor"] == "agent"
    assert entry["inferential_steps"] == 1
    assert entry["changes_data"] is False
    assert [step["category"] for step in entry["steps"]] == ["descriptive", "inferential"]


def test_a_workflow_that_changes_data_waits_for_the_user(tmp_path: Path) -> None:
    fixture = _Fixture(tmp_path)
    receipt = fixture.propose([_recode(), _t_test("tt")])

    assert receipt["requires_confirmation"] is True
    assert "data_change" in receipt["confirmation_reason"]
    assert analysis_ledger.read(fixture.project_root) == []


def test_tests_past_the_session_budget_need_a_confirmation(tmp_path: Path, monkeypatch) -> None:
    fixture = _Fixture(tmp_path)
    monkeypatch.setattr(read_only_policy, "SESSION_INFERENTIAL_BUDGET", 2)
    assert fixture.propose([_t_test("t1"), _t_test("t2")])["executed"] is True

    receipt = fixture.propose([_t_test("t3")])
    assert receipt["requires_confirmation"] is True
    assert "already run 2 inferential tests" in receipt["confirmation_reason"]


def test_a_failed_run_is_reported_to_the_model_not_raised(tmp_path: Path) -> None:
    fixture = _Fixture(tmp_path)

    async def broken(proposal):
        raise RuntimeError("context changed")

    fixture.orchestrator.read_only_runner = broken
    receipt = fixture.propose([_t_test("tt")])
    assert receipt["executed"] is False
    assert "context changed" in receipt["error"]


def test_without_a_runner_everything_waits_for_the_user(tmp_path: Path) -> None:
    fixture = _Fixture(tmp_path)
    fixture.orchestrator.read_only_runner = None
    assert fixture.propose([_t_test("tt")])["requires_confirmation"] is True


@pytest.mark.parametrize(
    ("operation_id", "category"),
    [
        ("statistical.explore", "descriptive"),
        ("test.t_tests", "inferential"),
        ("nonparametric.mann_whitney", "inferential"),
        ("diagnostics.breusch_pagan", "inferential"),
        ("model.genesis", "model"),
        ("model.joint_f_test", "inferential"),
        ("data.recode", "data_change"),
        ("statistical.derive_numeric", "data_change"),
        ("resample.smote", "data_change"),
        ("report.compose", "report"),
        ("metadata.edit", "metadata_change"),
    ],
)
def test_step_categories(operation_id: str, category: str) -> None:
    assert analysis_ledger.step_category(operation_id) == category


def test_every_registered_step_has_a_category() -> None:
    unclassified = [
        operation_id for operation_id in WORKFLOW_STEP_SPEC_CONTRACTS
        if analysis_ledger.step_category(operation_id) == "unclassified"
    ]
    assert unclassified == [], "classify new steps in workbench/analysis_ledger.py"


def test_a_step_that_produces_a_dataset_is_never_read_only() -> None:
    for operation_id, contract in WORKFLOW_STEP_SPEC_CONTRACTS.items():
        if contract.produces_dataset:
            assert analysis_ledger.step_category(operation_id) not in read_only_policy.READ_ONLY_CATEGORIES, operation_id



def test_choosing_columns_is_not_a_data_change_but_choosing_rows_is() -> None:
    columns_only = {"step_id": "cols", "operation_id": "data.subset", "spec": {"columns": ["wage", "group"]}}
    rows = {"step_id": "rows", "operation_id": "data.subset",
            "spec": {"columns": ["wage", "group"], "filters": [{"column": "wage", "op": "gt", "value": 20}]}}
    assert read_only_policy.decide("operation.multi_step", {"steps": [columns_only, _t_test("tt")]},
                                   prior_inferential_steps=0).allowed
    decision = read_only_policy.decide("operation.multi_step", {"steps": [rows, _t_test("tt")]}, prior_inferential_steps=0)
    assert not decision.allowed and "data_change" in decision.reason


def test_a_failed_provider_call_leaves_an_explanation_not_an_empty_reply() -> None:
    from workbench.agent.model import _error_label
    from workbench.agent.turn_messages import provider_failure_message
    from workbench.llm.client import LLMUpstreamError

    # The production adapter passes a classified label, never the raw body.
    error = _error_label(LLMUpstreamError("private-provider-body synthetic-secret"))
    zh, en = (provider_failure_message(language, error) for language in ("zh", "en"))
    assert "此前已执行的操作与证据仍保留" in zh
    assert "earlier operations and evidence are retained" in en
    assert "没有改动你的数据或模型" not in zh
    assert "nothing in your data or models was changed" not in en
    assert all("private-provider-body" not in message and "synthetic-secret" not in message for message in (zh, en))
    # A rejected key is not a transient failure: point at the key, not at retrying.
    assert "API key" in provider_failure_message("zh", "LLMUpstreamError:upstream_401")
    assert "稍后重试" not in provider_failure_message("zh", "LLMUpstreamError:upstream_401")
    assert "Check this provider's API key" in provider_failure_message("en", "LLMUpstreamError:upstream_403")


def test_many_workflows_on_one_run_do_not_break_the_next_one(tmp_path: Path) -> None:
    """Found live: after 20 post-estimation results had accumulated on a run,
    every further workflow failed after running, and so did the run detail."""

    from workbench.agent.workflow_runtime import MAX_PROJECTED_POST_ESTIMATION_RESULTS, collect_post_estimation_results

    fixture = _Fixture(tmp_path)
    for index in range(MAX_PROJECTED_POST_ESTIMATION_RESULTS + 2):
        receipt = fixture.propose([_t_test(f"t{index}")])
        assert receipt["executed"] is True and receipt["operation"]["status"] == "completed", (index, receipt)
    latest = collect_post_estimation_results(fixture.project_root, fixture.run_id, keep_latest=True)
    assert len(latest) == MAX_PROJECTED_POST_ESTIMATION_RESULTS


@pytest.mark.parametrize("with_duplicates", [True, False], ids=["duplicates", "distinct"])
def test_identical_rows_are_kept_as_observations(tmp_path: Path, monkeypatch, with_duplicates: bool) -> None:
    """Found live: a women-only subset with three columns had 24 distinct
    combinations among 176 respondents; the run dropped 152 of them as
    'duplicates' and refused the logit for too small a sample."""

    import json

    from workbench import cleaning
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    rng = np.random.default_rng(9)
    frame = pd.DataFrame({"union": rng.binomial(1, 0.3, 176), "education": rng.integers(9, 21, 176), "female": 1})
    if not with_duplicates:
        frame["respondent_id"] = np.arange(len(frame))
    expected_duplicates = int(frame.duplicated().sum())
    duplicated = pd.DataFrame.duplicated
    duplicate_count = cleaning.duplicate_count
    scanned = []

    def count_duplicate_scan(data, *args, **kwargs):
        if len(data) == len(frame) and tuple(data.columns) == tuple(frame.columns):
            scanned.append(id(data))
        return duplicated(data, *args, **kwargs)

    def count_shared_scan(data, *args, **kwargs):
        before = len(scanned)
        count = duplicate_count(data, *args, **kwargs)
        if len(scanned) == before and data.shape == frame.shape and tuple(data.columns) == tuple(frame.columns):
            scanned.append(id(data))
        return count

    monkeypatch.setattr(cleaning, "duplicate_count", count_shared_scan)
    monkeypatch.setattr(pd.DataFrame, "duplicated", count_duplicate_scan)
    source = tmp_path / "women.csv"
    frame.to_csv(source, index=False)
    root = create_project(tmp_path, "p").root
    outcome = run_workflow(root, [source], mode="auto", model_type="logit", y="union", x=["education"])
    assert outcome["status"] == "completed", outcome
    run_root = root / "runs" / outcome["run_id"]
    [result] = [item for item in analysis_ledger_read_models(run_root)]
    assert result["nobs"] == 176
    issues = json.loads((run_root / "errors.json").read_text())["issues"]
    duplicate_issues = [issue["evidence"] for issue in issues if issue["code"] == "DUPLICATE_ROWS_KEPT"]
    actions = json.loads((run_root / "processed" / "cleaning_actions.json").read_text())["actions"]
    duplicate_actions = [action for action in actions if action["action"] == "duplicate_rows_found"]
    assert duplicate_issues == ([{"rows": expected_duplicates}] if with_duplicates else [])
    assert duplicate_actions == ([{"action": "duplicate_rows_found", "rows": expected_duplicates, "kept": True}]
                                 if with_duplicates else [])
    assert len(scanned) == 1, f"{len(scanned)} duplicate scans on {len(set(scanned))} frames"


def analysis_ledger_read_models(run_root: Path) -> list[dict]:
    from workbench.services.results_service import read_model_results

    return [item for item in read_model_results(run_root) if not str(item.get("model_id", "")).startswith("diagnostics")]


@pytest.mark.parametrize("operation", ["summarize", "summarize_detail"])
def test_grouped_statistics_reach_the_agent_for_every_group(tmp_path: Path, operation: str) -> None:
    # Grouped results used to reach the Agent as "[omitted: nesting limit]",
    # so "mean wage by group" could not be answered from them.
    fixture = _Fixture(tmp_path)
    step = {"step_id": "by_group", "operation_id": "statistical.explore",
            "spec": {"operation": operation, "selected_columns": ["wage"], "options": {"group_by": "group"}}}
    receipt = fixture.propose([step])

    assert receipt["executed"] is True, receipt
    result = receipt["results"][0]["artifacts"][0]["result"]
    frame = _frame()
    for group in result["groups"]:
        expected = frame.loc[frame["group"] == group["value"], "wage"]
        assert group["wage"]["mean"] == pytest.approx(expected.mean(), rel=1e-12)
        assert group["wage"]["std_dev"] == pytest.approx(expected.std(), rel=1e-12)
        if operation == "summarize_detail":
            assert group["wage"]["percentiles"]["p50"] == pytest.approx(expected.median(), rel=1e-12)
    assert "nesting limit" not in json.dumps(result)


def test_an_executed_workflow_reads_as_sentences_in_the_session_list(tmp_path: Path) -> None:
    # Transcript cards list the session's proposals; an executed read-only
    # workflow showed its raw steps JSON there instead of sentences.
    from workbench.http.agent_routes import _public_proposals

    fixture = _Fixture(tmp_path)
    receipt = fixture.propose([_explore("tab", "region"), _t_test("tt")])
    assert receipt["executed"] is True

    [proposal] = _public_proposals(fixture.orchestrator.proposal_store, "chain-session")
    assert len(proposal["readable"]) == 2
    assert all(line and "{" not in line for line in proposal["readable"])


def test_asking_the_same_test_again_runs_it_again(tmp_path: Path) -> None:
    """Found by the adversarial evaluation: a second conversation that asked
    the same question composed the same step, whose artifact id depended on
    the step alone, so the path already held the first workflow's record and
    the run failed with "artifact path is occupied"."""

    fixture = _Fixture(tmp_path)
    first = fixture.propose([_t_test("wage_by_group")])
    second = fixture.propose([_t_test("wage_by_group")])

    assert first["operation"]["status"] == "completed", first
    assert second["operation"]["status"] == "completed", second
    first_ids = {artifact["artifact_id"] for result in first["results"] for artifact in result["artifacts"]}
    second_ids = {artifact["artifact_id"] for result in second["results"] for artifact in result["artifacts"]}
    assert first_ids and second_ids and first_ids.isdisjoint(second_ids)


def test_proposal_only_turn_never_runs_even_a_read_only_workflow(tmp_path: Path) -> None:
    fixture = _Fixture(tmp_path)
    fixture.orchestrator.execution_policy = "proposal_only"
    receipt = fixture.propose([_t_test("review_before_execution")])
    assert receipt["requires_confirmation"] is True
    assert "review" in receipt["confirmation_reason"].lower()
    assert analysis_ledger.read(fixture.project_root) == []
