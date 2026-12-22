"""The project's record of every analysis and data change, in the order made.

Researchers fork: they recode, drop, subset, re-specify and test again. Each
choice is legitimate on its own; choosing among them by their p-values is not.
Workbench cannot see intent, but it can make the path visible. Every executed
analysis step and every data change is appended here -- by the user in the UI
or by the Agent, confirmed by a person or run under the read-only policy -- and
the report discloses it (see ``analysis_disclosure``).

The ledger is append-only JSONL under the project's ``workbench/`` namespace.
It is a disclosure record, not a replay log: lineage stays the source of truth
for what produced a result.

``step_category`` classifies every registered workflow step. A step the table
does not name is ``unclassified`` and is disclosed as such; the ledger test
fails until someone classifies it.
"""

from __future__ import annotations

import json
import hashlib
import logging
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from .repository.operation_records import workflow_step_states
from .jsonl_store import append_jsonl_atomic, iter_jsonl, jsonl_writer

SELECTION_REFUSAL = (
    "Choosing observations, variables or specifications for statistical significance is prohibited. "
    "Report the original result or compare prespecified alternatives with all results disclosed."
)

Category = Literal[
    "data_change", "metadata_change", "deletion", "model", "inferential", "descriptive", "report", "export",
    "unclassified",
]
CATEGORIES: tuple[str, ...] = (
    "data_change", "metadata_change", "deletion", "model", "inferential", "descriptive", "report", "export",
    "unclassified",
)
# Deleting a run changes what the project shows, so it is disclosed with the
# data changes: a deleted run is a path that was taken and then hidden.
CHANGING_CATEGORIES = frozenset({"data_change", "metadata_change", "deletion"})

# Exact ids first, then prefixes; the first match wins.
_EXACT: Mapping[str, str] = {
    "statistical.explore": "descriptive",
    "statistical.derive_boolean": "descriptive",
    "statistical.derived_group_summarize": "descriptive",
    "statistical.derive_numeric": "data_change",
    "nonparametric.robust_summary": "descriptive",
    "missingness.profile": "descriptive",
    "network.centrality": "descriptive",
    "time_series.acf": "descriptive",
    "time_series.pacf": "descriptive",
    "survival.kaplan_meier": "descriptive",
    "meta.effect_size": "descriptive",
    "multivariate.cronbach_alpha": "descriptive",
    "roc.curve": "descriptive",
    "roc.calibration": "descriptive",
    "matching.balance": "descriptive",
    "time_series.arima": "model",
    "time_series.var": "model",
    "time_series.vecm": "model",
    "time_series.irf": "model",
    "time_series.local_level": "model",
    "time_series.local_level_fit": "model",
    "time_series.native_arima": "model",
    "time_series.arima_residual_check": "model",
    "time_series.native_sarima": "model",
    "time_series.native_arimax": "model",
    "time_series.native_sarimax": "model",
    "time_series.native_var": "model",
    "time_series.native_vecm": "model",
    "time_series.varma11_fixed_ma": "model",
    "time_series.native_arfima": "model",
    "time_series.markov_switching": "model",
    "time_series.holt_winters_additive": "model",
    "time_series.holt_winters_fit_alpha": "model",
    "time_series.holt_winters_fit_joint": "model",
    "time_series.ets_trend": "model",
    "time_series.ets_trend_estimate": "model",
    "time_series.native_volatility": "model",
    "time_series.native_egarch": "model",
    "time_series.native_igarch": "model",
    "time_series.figarch_fixed": "model",
    "time_series.correlogram": "descriptive",
    "time_series.stationarity_statistic": "descriptive",
    "time_series.johansen_rank": "descriptive",
    "quant.replay": "descriptive",
    "quant.replay_fee_comparison": "descriptive",
    "quant.replay_tail_risk": "descriptive",
    "quant.rolling_risk": "descriptive",
    "quant.min_variance": "descriptive",
    "quant.min_variance_walk_forward": "descriptive",
    "synthetic_control.fit": "model",
    "iv.gmm": "model",
    "matching.att": "model",
    "treatment_effects.estimate": "model",
    "missing_data.rubin_pool": "model",
    "model.joint_f_test": "inferential",
    "model.white_test": "inferential",
    "model.quadratic_stationary_point": "inferential",
    "metadata.edit": "metadata_change",
    "graph.fork": "descriptive",
    "code.execute": "data_change",
    "external.query": "export",
    # UI actions that are not workflow steps
    "run.delete": "deletion",
    "run.submit": "model",
    "run.rerun": "model",
    "notebook.note.save": "metadata_change",
}
_PREFIXES: tuple[tuple[str, str], ...] = (
    ("data.", "data_change"),
    ("resample.", "data_change"),
    ("imputation.", "data_change"),
    ("report.", "report"),
    ("export.", "export"),
    ("model.", "model"),
    ("prediction.", "model"),
    ("glm.", "model"),
    ("multivariate.", "model"),
    ("power_analysis.", "descriptive"),
    ("test.", "inferential"),
    ("nonparametric.", "inferential"),
    ("multiple_comparisons.", "inferential"),
    ("diagnostics.", "inferential"),
    ("categorical.", "inferential"),
    ("spatial.", "inferential"),
    ("time_series.", "inferential"),
    ("survival.", "inferential"),
    ("iv.", "inferential"),
    ("meta.", "inferential"),
    ("resampling.", "inferential"),
    ("repeated_measures_anova.", "inferential"),
    ("synthetic_control.", "inferential"),
    ("postestimation.", "inferential"),
)


def step_category(operation_id: str) -> str:
    if operation_id in _EXACT:
        return _EXACT[operation_id]
    for prefix, category in _PREFIXES:
        if operation_id.startswith(prefix):
            return category
    return "unclassified"


@dataclass(frozen=True)
class LedgerStep:
    operation_id: str
    category: str
    detail: str = ""
    # How many tests the step ran: one, or one per group for a by-group step.
    tests: int = 1

    @classmethod
    def of(cls, operation_id: str, detail: str = "", tests: int = 1) -> "LedgerStep":
        return cls(operation_id=operation_id, category=step_category(operation_id), detail=detail,
                   tests=max(int(tests), 1))


@dataclass(frozen=True)
class LedgerEntry:
    """One executed action: a UI call or one Agent operation (with its steps)."""

    actor: Literal["user", "agent"]
    # Who allowed it to run: the user's own action or confirmation, or the
    # read-only analysis policy (Agent analyses that change no data).
    # v1.9.1: or the person's standing permission -- the approved plan, a
    # conversation grant or a project rule (agent/permissions.py).
    authorized_by: Literal["user", "read_only_policy", "approved_plan", "session_grant", "project_rule"]
    source: str  # the route or operation that ran it
    status: Literal["completed", "failed"]
    steps: tuple[LedgerStep, ...]
    run_id: str | None = None
    node_id: str | None = None
    produced_run_id: str | None = None
    summary: str = ""
    session_id: str | None = None
    record_id: str | None = None
    # The data this entry is about, resolved when it is written: a run that
    # is later deleted can no longer be traced back to its data.
    source_upload_sha256: str | None = None
    research_specification: dict[str, Any] | None = None
    at: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="milliseconds"))

    @property
    def categories(self) -> set[str]:
        return {step.category for step in self.steps}

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        if self.research_specification is None:
            value.pop("research_specification")
        else:
            value["specification_status"] = self.research_specification["specification_status"]
            value["specification_reason"] = self.research_specification["reason"]
            value["question_id"] = self.research_specification["question_id"]
        value["steps"] = [asdict(step) for step in self.steps]
        value["inferential_steps"] = sum(step.tests for step in self.steps if step.category == "inferential")
        value["changes_data"] = bool(self.categories & CHANGING_CATEGORIES)
        return value


_LOG = logging.getLogger(__name__)


def ledger_path(project_root: Path | str) -> Path:
    return Path(project_root) / "workbench" / "analysis_ledger.jsonl"


def record(project_root: Path | str, entry: LedgerEntry) -> dict[str, Any]:
    """Publish one entry, preserving the first receipt of an identified operation."""

    payload = entry.to_dict()
    if not payload.get("source_upload_sha256"):
        payload["source_upload_sha256"] = upload_sha(project_root, entry.run_id or entry.produced_run_id)
    if entry.record_id:
        payload.pop("at")
        return _record_event_once(project_root, entry.record_id, "operation", payload)
    append_jsonl_atomic(ledger_path(project_root), payload)
    return payload


def _tests_per_step(outputs: Mapping[str, Any]) -> dict[str, int]:
    """How many tests each executed step reported (a by-group step: one per group)."""
    counts: dict[str, int] = {}
    for item in workflow_step_states(outputs).values():
        if isinstance(item, Mapping) and isinstance(item.get("row_counts"), Mapping):
            tests = item["row_counts"].get("ledger_count")
            if isinstance(tests, int) and tests > 0:
                counts[str(item.get("step_id"))] = tests
    return counts


def record_operation(project_root, operation, *, repository=None):
    """Publish a terminal top-level operation once, including on restart after an interrupted write."""

    if operation.status not in {"completed", "failed"} or operation.actor_type == "workflow":
        return

    if operation.operation_id == "operation.multi_step":
        tests = _tests_per_step(operation.outputs or {})
        steps = tuple(
            LedgerStep.of(str(step.get("operation_id", "")), str(step.get("step_id", "")),
                          tests=tests.get(str(step.get("step_id", "")), 1))
            for step in (operation.changes.get("steps") or ())
            if isinstance(step, dict)
        )
    else:
        steps = (LedgerStep.of(operation.operation_id),)
    outputs = operation.outputs or {}
    source = operation.operation_id
    if operation.actor_type in {"human_ui", "human_cli"} and repository is not None:
        try:
            metadata = repository.get_metadata(operation.agent_session_id)
        except KeyError:
            metadata = {}
        manual_sources = {
            "manual_operation": "POST /operations/run",
            "manual_operation_cli": "workbench data (CLI)",
        }
        source = manual_sources.get(metadata.get("role"), source)
    summary = ""
    if operation.operation_id == "export.analysis_script":
        summary = "Local " + operation.changes["language"] + " script export"
    elif operation.operation_id == "export.dataset":
        summary = json.dumps(operation.changes, ensure_ascii=False, sort_keys=True)[:300]
    return record(
        project_root,
        LedgerEntry(
            actor="user" if operation.actor_type in {"human_ui", "human_cli"} else "agent",
            authorized_by=(
                operation.actor_type
                if operation.actor_type in {"read_only_policy", "approved_plan", "session_grant", "project_rule"}
                else "user"
            ),
            source=source,
            status="completed" if operation.status == "completed" else "failed",
            steps=steps,
            summary=summary,
            run_id=str(operation.target.get("run_id") or "") or None,
            node_id=str(operation.target.get("node_ref") or "") or None,
            produced_run_id=str(outputs.get("child_run_id") or outputs.get("run_id") or "") or None,
            session_id=operation.agent_session_id,
            record_id=operation.record_id,
            research_specification=operation.execution.get("research_specification"),
        ),
    )


def record_plan_event_once(project_root: Path | str, *, session_id: str, event_type: str,
                           plan_snapshot: Mapping[str, Any], actor: str | None = None) -> dict[str, Any]:
    """Fix an exact research intent before plan authority becomes active.

    This event records a request, not proof that results were unseen or that
    the matching plan commit succeeded. Pre-specified/exploratory status needs
    separate exposure evidence; no analysis count or result is fabricated.
    """
    if event_type not in {"criteria_fixed", "question_change"}:
        raise ValueError("unknown plan event type")
    actor = actor or ("user" if event_type == "criteria_fixed" else "agent")
    if actor not in {"user", "agent"} or event_type == "criteria_fixed" and actor != "user":
        raise ValueError("invalid plan event actor")
    snapshot = json.loads(json.dumps(dict(plan_snapshot), ensure_ascii=False, allow_nan=False))
    identity = ["agent.plan-event.v1", session_id, snapshot["plan_id"], snapshot["version"], event_type]
    event_id = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    payload = {
        "record_type": "research_intent", "event_type": event_type, "event_id": event_id,
        "actor": actor, "authorized_by": "user",
        "source": f"agent.plan.{event_type}", "status": "completed", "steps": [],
        "inferential_steps": 0, "changes_data": False, "session_id": session_id,
        "plan_id": snapshot["plan_id"], "plan_version": snapshot["version"], "plan_snapshot": snapshot,
        "activation": "requires_matching_approved_plan", "summary": "Research intent recorded; no analysis executed.",
    }
    return _record_event_once(project_root, event_id, event_type, payload)


def record_method_choice_once(project_root, *, session_id, choice, request_sha256):
    """Record an observed primary choice independently of plan authorization or analysis counts."""
    from .canonical import sha256_canonical

    basis = {key: value for key, value in choice.items() if key != "request_id"}
    event_id = sha256_canonical(["agent.method_choice.v1", session_id, request_sha256, basis])
    payload = {"record_type": "method_choice", "event_type": "method_choice", "event_id": event_id,
               "actor": "system", "source": "agent.delivery", "status": choice["status"],
               "session_id": session_id, "request_sha256": request_sha256, "steps": [], "inferential_steps": 0,
               "changes_data": False, "method_choice": choice}
    return _record_event_once(project_root, event_id, "method_choice", payload)


def record_primary_refusal(project_root, session_id, plan, primary, attempted, exposure, reason):
    from .canonical import sha256_canonical

    kind = "primary_chain_change_refused"
    identity = [kind, session_id, plan.plan_id, plan.version, primary, attempted, exposure]
    event_id = sha256_canonical(identity)
    return _record_event_once(project_root, event_id, kind, {
        "event_id": event_id, "event_type": kind, "record_type": "research_intent",
        "source": "agent.plan.primary", "actor": "system", "status": "refused", "session_id": session_id,
        "plan_id": plan.plan_id, "plan_version": plan.version, "primary_run_ids": primary,
        "attempted_run_ids": attempted, "result_entry_id": exposure, "summary": reason,
        "steps": [], "inferential_steps": 0, "changes_data": False,
    })


def record_selection_refusal(project_root, *, session_id, proposal_id, fingerprint, origin, operation_ids, reason):
    """Append an idempotent refusal without recording request prose or counting an inference."""
    from .canonical import sha256_canonical

    kind = "outcome_selection_refused"
    event_id = sha256_canonical([kind, session_id, proposal_id, fingerprint, origin])
    return _record_event_once(project_root, event_id, kind, {
        "event_id": event_id, "event_type": kind, "record_type": "research_intent",
        "source": "agent.permissions", "actor": "system", "status": "refused",
        "session_id": session_id, "proposal_id": proposal_id,
        "proposal_fingerprint": fingerprint, "operation_ids": operation_ids,
        "request_origin": origin, "summary": reason,
        "steps": [], "inferential_steps": 0, "changes_data": False,
    })


@contextmanager
def ledger_transaction(project_root, *, require_terminator=False):
    """Read one committed history and append under the same per-project lock."""
    path = ledger_path(project_root)
    with jsonl_writer(path) as publish:
        yield iter_jsonl(path, strict=True, require_terminator=require_terminator), publish


def _record_event_once(project_root, event_id, event_type, payload):
    with ledger_transaction(project_root) as (entries, publish):
        identity = "record_id" if event_type == "operation" else "event_id"
        matches = [item for item in entries if item.get(identity) == event_id]
        if matches:
            recorded = {k: v for k, v in matches[0].items() if k != "at"}
            expected = payload
            if event_type == "method_choice":
                def without_resend_id(event):
                    return {**event, "method_choice": {
                        k: v for k, v in event["method_choice"].items() if k != "request_id"}}
                recorded, expected = without_resend_id(recorded), without_resend_id(expected)
            if event_type == "question_change":
                # This event prepares a generated revision timestamp. The
                # first snapshot owns it; return that exact snapshot to commit.
                # Every other field must still match the same requested change.
                def without_generated_time(value):
                    return {**value, "plan_snapshot": {
                        key: item for key, item in value.get("plan_snapshot", {}).items() if key != "updated_at"}}
                recorded, expected = without_generated_time(recorded), without_generated_time(expected)
            from .research_contracts import same_request
            if event_type == "operation" and expected.get("source_upload_sha256") is None:
                expected = {**expected, "source_upload_sha256": recorded.get("source_upload_sha256")}
            if len(matches) != 1 or not same_request(recorded, expected):
                if event_type == "operation":
                    raise ValueError("operation conflicts with the recorded analysis")
                raise ValueError("plan event conflicts with the recorded research intent")
            return matches[0]
        payload["at"] = datetime.now(UTC).isoformat(timespec="milliseconds")
        publish(payload)
    return payload


def upload_sha(project_root: Path | str, run_id: str | None) -> str | None:
    """The sha256 of the upload a run was estimated on, or None."""

    if not run_id:
        return None
    from .lineage.run_inputs import read_run_inputs

    try:
        inputs = read_run_inputs(Path(project_root) / "runs" / run_id)
    except (OSError, ValueError):
        return None
    upload = inputs.get("upload") if isinstance(inputs, Mapping) else None
    sha = upload.get("sha256") if isinstance(upload, Mapping) else None
    return str(sha) if sha else None


def read(project_root: Path | str) -> list[dict[str, Any]]:
    return list(iter_jsonl(ledger_path(project_root), strict=True))


_FIT_STEPS = frozenset({"model.genesis", "model.rerun", "run.submit", "run.rerun"})


def dataset_tests(entry: Mapping[str, Any]):
    """Count each recorded test or fitted specification once per group, never each coefficient."""
    if entry.get("status") == "completed":
        for step in entry.get("steps") or ():
            if step["category"] == "inferential" or step["operation_id"] in _FIT_STEPS:
                yield step


def inferential_count(entries: Iterable[Mapping[str, Any]], *, session_id: str | None = None,
                      source_upload_sha256: str | None = None) -> int:
    """Keep the permission budget's historical units. Dataset disclosure also covers model fits."""
    total = 0
    for entry in entries:
        if entry.get("status") != "completed" or session_id is not None and entry.get("session_id") != session_id:
            continue
        if source_upload_sha256 is not None:
            if not source_upload_sha256 or entry.get("source_upload_sha256") != source_upload_sha256:
                continue
            total += sum(int(step.get("tests") or 1) for step in dataset_tests(entry)
                         if step["category"] != "inferential")
        total += int(entry.get("inferential_steps") or 0)
    return total


def record_agent_action(
    project_root: Path | str,
    *,
    source: str,
    steps: Iterable[str | LedgerStep],
    session_id: str | None = None,
    run_id: str | None = None,
    node_id: str | None = None,
    summary: str = "",
) -> None:
    """Record something the Agent did at once, without a proposal (an export).

    Like a UI action it has already happened, so a failed write is logged,
    not raised.
    """

    entry = LedgerEntry(
        actor="agent",
        authorized_by="read_only_policy",
        source=source,
        status="completed",
        steps=tuple(step if isinstance(step, LedgerStep) else LedgerStep.of(step) for step in steps),
        run_id=run_id,
        node_id=node_id,
        summary=summary,
        session_id=session_id,
        source_upload_sha256=upload_sha(project_root, run_id) if run_id else None,
    )
    try:
        record(project_root, entry)
    except Exception:  # noqa: BLE001 -- the export already happened
        logging.getLogger(__name__).exception("analysis ledger: could not record Agent action %s", source)


def record_ui_action(
    project_root: Path | str,
    *,
    source: str,
    steps: Iterable[str | LedgerStep],
    run_id: str | None = None,
    node_id: str | None = None,
    produced_run_id: str | None = None,
    summary: str = "",
    source_upload_sha256: str | None = None,
) -> None:
    """Record an action the user took in the UI, after it succeeded.

    The action has already happened, so a failed ledger write must not turn
    it into an error response; it is logged loudly instead.
    """

    entry = LedgerEntry(
        actor="user",
        authorized_by="user",
        source=source,
        status="completed",
        steps=tuple(step if isinstance(step, LedgerStep) else LedgerStep.of(step) for step in steps),
        run_id=run_id,
        node_id=node_id,
        produced_run_id=produced_run_id,
        summary=summary,
        source_upload_sha256=source_upload_sha256,
    )
    try:
        record(project_root, entry)
    except (OSError, ValueError):
        _LOG.exception("analysis ledger write failed for %s", source)
