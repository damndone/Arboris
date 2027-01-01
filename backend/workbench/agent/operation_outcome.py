"""Publish confirmed results and their lineage, including reruns that reuse an identical node."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping
from ..canonical import load_request_json
from ..egress import RESEARCH_RESULTS_LINE, OutcomeText, ResultSection
from ..services.operation_presentation import LONG_LIST, RESULT_VIEW_CHARS, checked_workflow_step, project_value, result_view, workflow_receipt_owner
from .bounds import listed
from ..repository.operation_records import TERMINAL, completed_steps

OUTCOME_NAME = "workbench_operation_result"
_FAILED_HEAD = "and the Workbench executed it: status failed."
_FAILURE_LINE = "It failed: "


def recorded_failure(message: Mapping[str, Any]) -> str | None:
    """The reason the Workbench recorded for an operation that ran and failed, in Ask and in Auto."""
    content = message.get("content")
    if not isinstance(content, str):
        return None
    if message.get("role") == "system" and message.get("name") == OUTCOME_NAME:
        head, _, rest = content.partition("\n" + _FAILURE_LINE)
        return _failure_reason(rest.partition("\n")[0]) if head.endswith(_FAILED_HEAD) else None
    if message.get("role") != "tool" or message.get("name") != "run_operation":
        return None
    try:
        packet = json.loads(content)
    except ValueError:
        return None
    output = packet.get("output") if isinstance(packet, dict) else None
    operation = output.get("operation") if isinstance(output, dict) else None
    if not isinstance(operation, dict) or operation.get("status") != "failed":
        return None
    return _failure_reason(json.dumps(operation.get("error"), ensure_ascii=False))


def _failure_reason(line: str) -> str | None:
    """The words of a recorded error; a long one was cut before it reached the conversation."""
    try:
        error, _ = json.JSONDecoder().raw_decode(line)
    except ValueError:
        return line.partition('"message": "')[2].replace('\\"', '"') or None
    reason = error.get("message") if isinstance(error, dict) else error
    return reason if isinstance(reason, str) else None


def produced_run(record: Mapping[str, Any]) -> str | None:
    from .context_tools_support.requests import _PROJECT_RUN_ID_RE

    outputs = record.get("outputs") or {}
    execution = record.get("execution") or {}
    bindings = execution.get("bindings") or {}
    for value in (outputs.get("target_run_id"), outputs.get("child_run_id"), bindings.get("child_run_id"), execution.get("child_run_id")):
        if isinstance(value, str) and _PROJECT_RUN_ID_RE.fullmatch(value):
            return value
    return None


def _json(path: Path) -> Any:
    try:
        if path.is_symlink():
            return None
        if path.parent.name == "model_results":
            from ..artifacts import read_model_result_without_sample_rows

            return read_model_result_without_sample_rows(path)
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _model_facts(run, entries):
    from ..report_view_model import fit_settings
    from ..services.results_service import registered_fit_settings
    from .context_compiler import has_context_artifact_index
    from .context_tools_support.requests import _PROJECT_RUN_ID_RE

    if not isinstance(entries, dict) or (run / "model_results").is_symlink():
        return {}
    keys = {node.partition(":")[2]: entry for node, entry in entries.items()
            if node.startswith("model:") and isinstance(entry, dict)
            and _PROJECT_RUN_ID_RE.fullmatch(node.partition(":")[2])}
    if not keys:
        return {}
    if has_context_artifact_index(run):
        fits = registered_fit_settings(run, keys)
    else:
        fits = {}
        for key in keys:
            result = _json(run / "model_results" / f"{key}.json")
            if isinstance(result, dict) and result.get("model_id", key) == key:
                fits[key] = None, fit_settings(result)
        if has_context_artifact_index(run):
            return {}
    nodes = {}
    for key, (digest, settings) in fits.items():
        settings.pop("engine_fallback_reason", None)
        nodes[f"model:{key}"] = {"node_hash": keys[key].get("node_hash"), "result_sha256": digest, **settings}
    return nodes


def model_nodes(project_root: Path, run_id: str) -> dict[str, dict[str, Any]]:
    """Read the exact result behind each node. An invalid index never falls back to an unindexed fit."""
    from .context_tools_support.requests import _PROJECT_RUN_ID_RE

    run = Path(project_root) / "runs" / run_id
    if not _PROJECT_RUN_ID_RE.fullmatch(run_id) or run.is_symlink():
        return {}
    return _model_facts(run, _json(run / "node_index.json"))


def identical_runs(
    project_root: Path, run_id: str, *, nodes: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, list[str]]:
    """Other runs holding a node with the same content hash, per model node."""

    if nodes is None:
        nodes = model_nodes(project_root, run_id)
    mine = {node: info["node_hash"] for node, info in nodes.items() if info.get("node_hash")}
    if not mine:
        return {}
    found: dict[str, list[str]] = {node: [] for node in mine}
    runs_root = Path(project_root) / "runs"
    for other in sorted(runs_root.iterdir()) if runs_root.is_dir() else []:
        if other.name == run_id or other.name.startswith("_") or other.is_symlink() or not other.is_dir():
            continue
        index = _json(other / "node_index.json") or {}
        matching = {node: item for node, digest in mine.items() if isinstance(index, dict)
                    and isinstance(item := index.get(node), dict) and item.get("node_hash") == digest}
        for node, facts in _model_facts(other, matching).items():
            if facts == nodes[node]:
                found[node].append(other.name)
    return {node: runs for node, runs in found.items() if runs}


def outcome(project_root: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    run_id = produced_run(record)
    facts: dict[str, Any] = {
        "operation_record_id": record.get("record_id"),
        "operation_id": record.get("operation_id"),
        "proposal_id": record.get("proposal_id"),
        "status": record.get("status"),
        "produced_run_id": run_id,
    }
    if record.get("status") == "completed" and completed_steps(record) is None:
        return {**facts, "produced_run_id": None, "verification": {"passed": False}}
    if record.get("error"):
        facts["error"] = record.get("error")
    if run_id and record.get("status") == "completed":
        facts["model_nodes"] = model_nodes(project_root, run_id)
        facts["identical_runs"] = identical_runs(project_root, run_id, nodes=facts["model_nodes"])
    return facts


def outcome_extras(
    project_root: Path, session_id: str, record: Any, *, receipt: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Include execution results, plan progress and delivery checks in Ask confirmations as in Auto."""

    from . import plans as plan_module
    from .context_tools import NodeOperationContextProvider
    from .delivery import delivery_check, delivery_digest

    extras: dict[str, Any] = {}
    head = _conversation_head(project_root, getattr(record, "chain_id", None))
    if head:
        extras["conversation_head_run_id"] = head
    if record.status == "completed":
        if completed_steps(record) is None:
            return extras
        try:
            results = NodeOperationContextProvider(project_root).executed_workflow_results(record)
        except Exception:  # the receipt still goes out; the results stay readable by id
            results = []
        if results:
            extras["results"] = results
        else:
            # A confirmed refit is no workflow, so its estimates came with no result: every refit in
            # the 2026-11-08 NVIDIA positions was followed by an inspect_project_model_coefficients
            # call the outcome message itself asked for. Hand them over, as workflows do.
            if receipt is None:
                run_id = produced_run(record.to_dict()) if hasattr(record, "to_dict") else None
                nodes = model_nodes(project_root, run_id) if run_id else {}
            else:
                run_id, nodes = receipt.get("produced_run_id"), receipt.get("model_nodes")
            if run_id and nodes:
                try:
                    estimates = NodeOperationContextProvider(project_root).produced_model_estimates(run_id)
                except Exception:  # the run stays readable with inspect_project_model_coefficients
                    estimates = None
                if estimates and estimates.get("models") and all(
                    item.get("run_id") == run_id and f"model:{item.get('model_id')}" in nodes
                    for item in estimates["models"]
                ):
                    extras["model_estimates"] = estimates
    store = plan_module.PlanStore(Path(project_root) / "workbench")
    try:
        try:
            plan, changed = store.apply_receipt(session_id, record)
        except plan_module.PlanError as exc:
            extras.update(plan_update_conflict=True, plan_update_reason=str(exc))
            if getattr(record, "agent_session_id", None) != session_id:
                return extras
            plan, changed = store.current(session_id), []
        if changed:
            extras["plan_steps_marked"] = {"steps": changed, "status": "done" if record.status == "completed" else "failed"}
        digest = delivery_digest(delivery_check(project_root, plan, session_id=session_id))
        if digest:
            if extras.get("plan_update_conflict") and plan is not None:
                digest["current_plan_version"] = plan.version
            extras["delivery"] = digest
    except (OSError, ValueError, KeyError):
        pass
    return extras


def _conversation_head(project_root: Path, chain_id: str | None) -> str | None:
    if not chain_id:
        return None
    from .chains import ChainStore
    try:
        head = ChainStore(Path(project_root) / "workbench", create=False).get(chain_id).get("active_head_run_id")
    except (KeyError, OSError, ValueError):
        return None
    return head if isinstance(head, str) and head else None


def _using_the_refit(run_id: str, head: str, nodes: list[str]) -> str:
    """Name the fitted model without changing the active head."""
    named = listed((f"\"{node}\"" for node in nodes), 4, separator=" or ")
    return (f"The conversation's head stays run {head}. In later proposals keep target.run_id and "
            f"preconditions.active_head_run_id at {head}; to use this run's model in a step, set its spec "
            f"model_ref to the model node ({named}, a string) and model_run_id to \"{run_id}\". "
            f"To read it, pass {run_id} in run_ids.")


def outcome_text(facts: Mapping[str, Any]) -> str:
    """The plain JSON string stored in existing conversation journals."""
    return str(published_outcome(facts))


def recorded_outcome(payload, *, prefix=""):
    """Project an identified operation from its facts, independently of the display text."""
    facts = payload.get("metadata")
    stored = payload.get("content")
    if facts is None or facts == {}:
        return prefix + stored if isinstance(stored, str) else None
    unavailable = "Operation receipt unavailable. Read the verified operation again."
    if not isinstance(facts, Mapping) or not isinstance(facts.get("status"), str):
        return unavailable
    try:
        view = published_outcome(facts, prefix=prefix)
    except (AttributeError, TypeError, ValueError, KeyError, RecursionError):
        return unavailable
    if (workflow_receipt_owner(facts) is None and view.section is not None and isinstance(stored, str)
            and view.status == "completed" and prefix + stored != view):
        section = view.section
        text = prefix + stored
        if text.startswith(section.prefix) and text.endswith(section.suffix):
            body = text[len(section.prefix):len(text) - len(section.suffix)]
            try:
                data = load_request_json(body)
                if not _same_receipt_fields(data, load_request_json(section.body)):
                    return view
            except (ValueError, RecursionError):
                return view
            historical = OutcomeText(text)
            historical.section = section._replace(body=body)
            historical.status, historical.receipt = view.status, view.receipt
            historical.record_id, historical.checks = None, view.checks
            return historical
    return view


def _same_receipt_fields(stored, current, measure=False):
    """A legacy estimate may differ, but counts, filters and identities bind exactly."""
    if isinstance(current, dict):
        if not isinstance(stored, dict) or stored.keys() != current.keys() or current.get("status") == "unverified":
            return False
        measures = ()
        if "obs" in current:
            measures = ("mean", "sd", "variance", "min", "max", "median")
        elif "term" in current:
            measures = ("estimate", "std_error", "statistic", "p_value", "ci_low", "ci_high")
        elif "model_id" in current and "run_id" in current:
            measures = ("r_squared", "adj_r_squared")
        return all(_same_receipt_fields(stored[key], value, key in measures) for key, value in current.items())
    if isinstance(current, list):
        return (isinstance(stored, list) and len(stored) == len(current)
                and all(_same_receipt_fields(a, b) for a, b in zip(stored, current)))
    if measure and type(current) in (int, float):
        return type(stored) in (int, float)
    return type(stored) is type(current) and stored == current


def published_outcome(facts: Mapping[str, Any], *, prefix: str = "") -> OutcomeText:
    """Build the bounded provider view and its evidence together."""

    if facts.get("status") == "completed" and completed_steps(facts) is None:
        return OutcomeText.publish({**facts, "status": "unverified"}, [
            "Operation result unverified. Inspect the inconsistent execution receipt before continuing."
        ], prefix=prefix)
    head = (
        f"The person confirmed proposal {facts.get('proposal_id')} ({facts.get('operation_id')}), "
        f"and the Workbench executed it: status {facts.get('status')}."
    )
    lines = [head]
    section = None
    from .fit_attention import fit_checks_line, published_attention, receipt_attention

    results = facts.get("results")
    if isinstance(results, list) and facts.get("status") == "completed":
        owner = workflow_receipt_owner(facts)
        results = [_result_step(item, owner) for item in results if isinstance(item, Mapping)]
    from ..services.model_evidence import conflicting_model_sources

    run_id = facts.get("produced_run_id")
    estimates = facts.get("model_estimates")
    if conflicting_model_sources(estimates, owner=run_id):
        estimates = None
    workflow_results, estimates, attention = published_attention(
        results, estimates) if facts.get("status") == "completed" else (None, None, [])
    if facts.get("error"):
        lines.append(f"{_FAILURE_LINE}{json.dumps(facts['error'], ensure_ascii=False)[:600]}.")
    if facts.get("status") not in TERMINAL:
        lines.append(
            (f"It is producing run {run_id}. " if run_id else "")
            + "It has not finished yet: do not report results; you will be told when it finishes."
        )
        return OutcomeText.publish(facts, lines, prefix=prefix)
    if run_id and facts.get("status") == "completed":
        lines.append(f"It produced run {run_id}, a new version in the lineage; the run the conversation started from is unchanged.")
        head = facts.get("conversation_head_run_id")
        if head and head != run_id and facts.get("model_nodes"):
            lines.append(_using_the_refit(run_id, head, list(facts["model_nodes"])))
        for node, info in (facts.get("model_nodes") or {}).items():
            covariance = info.get("covariance")
            estimator = info.get("covariance_estimator")
            if covariance:
                lines.append(f"- {node} in run {run_id} ran with covariance {covariance}" + (f" ({estimator})." if estimator else "."))
            elif estimator:
                lines.append(f"- {node} in run {run_id} used {estimator} standard errors.")
        for node, runs in (facts.get("identical_runs") or {}).items():
            lines.append(
                f"- The same {node} already existed in run(s) {', '.join(runs)} (identical inputs, so identical results); "
                "the lineage shows them as one node. Say so: the result is not new."
            )
        shown = json.dumps(estimates, ensure_ascii=False) if estimates else ""
        if not workflow_results and estimates and len(shown) <= ESTIMATES_CHARS:
            lines.append(
                f"Its model_estimates, below, are what inspect_project_model_coefficients returns for run {run_id}: "
                "report them. Call inspect_project_model_coefficients only to compare with another run or for "
                "runs_not_shown or terms_not_shown. Do not say you could not execute it: confirming executed it."
            )
            section = ResultSection("model", "model_estimates: ", shown)
            lines.append(section)
        elif not workflow_results:
            lines.append(
                f"Read the new results with inspect_project_model_coefficients using run_ids [{run_id}] "
                "(add the original run to compare), and report them. Do not say you could not execute it: confirming executed it."
            )
    if workflow_results:
        results = [result for result in workflow_results if isinstance(result, Mapping)]
        lines.extend(refusal_lines(results))
        model_runs = list(dict.fromkeys(
            branch["run_id"] for result in results
            for branch in result.get("model_branches", []) if isinstance(branch, Mapping) and branch.get("run_id")
        ))
        research = next((step["research"] for step in results if (step.get("research") or {}).get("results")), None)
        compact = json.dumps(research, ensure_ascii=False, separators=(",", ":")) if research else ""
        if compact and len(compact) <= RESULTS_CHARS:
            section = ResultSection("research", RESEARCH_RESULTS_LINE, compact)
            lines.append(section)
        else:
            if any("research" in step for step in results):
                results = [{key: value for key, value in step.items() if key != "research"} for step in results]
            if model_runs:
                lines.append("The workflow produced model branches " + json.dumps(model_runs[:16], ensure_ascii=False)
                             + (f" ({len(model_runs) - 16} further runs omitted; inspect completed operations)" if len(model_runs) > 16 else "")
                             + ". Each step's model_estimates are what inspect_project_model_coefficients returns for those runs; "
                             "call it only for runs_not_shown or terms_not_shown.")
            lines.append("To read an artifact below again, call inspect_operation_artifact with its artifact_id alone; "
                         "add operation_record_id only if the tool says the id is ambiguous. "
                         "Entries for unavailable artifacts are not numerical evidence, nor are artifacts_without_result_view; "
                         "use their stated reader where supplied.")
            section = _workflow_section(results, budget=RESULTS_CHARS)
            lines.append(section)
    checks = fit_checks_line(attention) if facts.get("status") in TERMINAL else None
    if checks:
        lines.append(checks)
    if facts.get("plan_steps_marked"):
        marked = facts["plan_steps_marked"]
        lines.append(f"Plan step(s) {', '.join(marked['steps'])} marked {marked['status']} by the Workbench.")
    from .delivery import delivery_lines
    lines.extend(delivery_lines(facts.get("delivery")))
    return OutcomeText.publish(facts, lines, section=section, prefix=prefix,
                               checks=receipt_attention(attention) if checks else None)


_REFUSAL_WORDS = {
    "not_applicable": "but its method does not apply to these inputs and computed no estimate",
    "refused": "but its method refused to compute an estimate",
    "partial": "and computed a result for part of its inputs only",
}


def refusal_lines(results: list[Mapping[str, Any]]) -> list[str]:
    """Say which steps ran without a result, so a saved refusal is not read as an estimate."""
    lines = []
    for step in results:
        found = step.get("calculation")
        words = _REFUSAL_WORDS.get(found.get("state")) if isinstance(found, Mapping) else None
        if words:
            offered = ", ".join(item["operation_id"] for item in found.get("alternatives") or ())
            lines.append(f"Step {step.get('step_id')} ran, {words}: {found.get('reason', '')}"
                         + (f" Methods that take these inputs: {offered}." if offered else ""))
    return lines


#: Room for a confirmed refit's estimates; larger ones are named for a separate read, never cut.
ESTIMATES_CHARS = 6_000

#: Room for an executed workflow's step results in the outcome message. Whole steps are kept;
#: the steps that do not fit are named with their artifact ids so they stay readable. Cutting
#: the JSON at 6,000 characters mid-string instead lost a whole step (QRData 033, round 7),
#: which the Agent then had to read back with a separate call.
RESULTS_CHARS = 9_000


def results_text(results: list[Mapping[str, Any]], *, budget: int = RESULTS_CHARS) -> str:
    """The executed steps' results for the model: one shared read_with, whole steps within ``budget``."""

    return _workflow_section([_result_step(step) for step in results], budget=budget).render()


def _result_step(step, owner=None):
    checked = checked_workflow_step(step, owner)
    if checked is not step:
        return checked
    view = {key: value for key, value in step.items() if key != "read_with"}
    if record := step.get("read_with", {}).get("operation_record_id"):
        view["operation_record_id"] = record
    return view


def _workflow_section(steps, *, budget):
    encoded = []
    used = 0
    for step in steps:
        text = json.dumps(step, ensure_ascii=False)
        if used + len(text) + 2 > budget and step.get("artifacts_without_result_view"):
            view = {k: v for k, v in step.items() if k != "artifacts_without_result_view"}
            view["non_result_artifact_ids_omitted"] = True
            compact = json.dumps(view, ensure_ascii=False)
            if len(compact) < len(text):
                step, text = view, compact
        if used + len(text) + 2 > budget:
            if not encoded:
                encoded.append(json.dumps(project_value(step, max(0, budget - 4)), ensure_ascii=False))
            break
        encoded.append(text)
        used += len(text) + 2
    body = "[" + ", ".join(encoded) + "]"
    prefix = ("Results (the same public view inspect_operation_artifact serves; answer from these, no need to "
              "read them again): ")
    suffix = ""
    later = steps[len(encoded):]
    if later:
        stubs = [{"step_id": step.get("step_id"), "operation_id": step.get("operation_id"), "status": step.get("status"),
                  "artifact_ids": [item.get("artifact_id") for item in step.get("artifacts") or () if isinstance(item, Mapping)],
                  **({"model_branches": step["model_branches"]} if step.get("model_branches") else {})}
                 for step in later]
        suffix = ("\nNot shown for room (read each with inspect_operation_artifact, or model branches with "
                 "inspect_project_model_coefficients): " + json.dumps(stubs, ensure_ascii=False))
    return ResultSection("workflow", prefix, body, suffix)


def unfinished_outcomes(branch: Any) -> list[str]:
    """Operation records whose latest outcome message was not terminal."""

    latest: dict[str, str] = {}
    for entry in branch:
        payload = entry.payload
        if entry.entry_type == "custom_message" and payload.get("name") == OUTCOME_NAME:
            metadata = payload.get("metadata") or {}
            record_id = metadata.get("operation_record_id")
            if isinstance(record_id, str) and latest.get(record_id) not in TERMINAL:
                latest[record_id] = str(metadata.get("status"))
    return [record_id for record_id, status in latest.items() if status not in TERMINAL]
