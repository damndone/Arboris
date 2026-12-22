"""Projection service for workflow execution."""

from __future__ import annotations
from typing import Any, Mapping
from ...services.pinned_run_directory import PinnedRunError
from ...services.server_run_artifacts import read_workflow_product
from ...services.research_history import collect_post_estimation_results, count_post_estimation_results
from ..workflow import WorkflowExecutionError, WorkflowStepResult


def _branch_outputs(completed):
    from ..pinned_run_directory import valid_project_run_id

    grouped = {}
    for ref in completed.artifact_ids:
        run, _, key = ref.partition(":")
        if not valid_project_run_id(run) or not key or key in grouped.setdefault(run, set()):
            raise ValueError("Invalid branch output reference")
        grouped[run].add(key)
    branches = completed.model_branches
    stored = {b["run_id"]: b for b in branches or ()}
    if branches is not None and (len(branches) != len(stored) or stored.keys() != grouped.keys()):
        raise ValueError("Branch runs differ from completed outputs")
    return grouped, stored


def _verify_legacy_fit(draft, family, step_spec, requested, predictors, spec):
    """Early receipts omit options in the summary. Require them in the hashed executable graph."""
    from ...research_contracts import same_request
    from .models import branch_parameters

    nodes = draft["graph"]["nodes"]
    params = branch_parameters(family, step_spec, requested, predictors, spec["covariance"])
    if not nodes or nodes[-1].get("node_type") != "model" or not same_request(nodes[-1].get("params"), params):
        raise ValueError("Executed parameters differ from the reviewed specification")


def _check_branch_record(branch, name, spec, model, predictors, ids, *, legacy):
    from ...research_contracts import same_request

    recorded = branch.get("branch_spec")
    if legacy and isinstance(recorded, dict) and "model_options" not in recorded:
        spec = {key: value for key, value in spec.items() if key != "model_options"}
    if (branch.get("branch_id") != name or not same_request(recorded, spec)
            or branch.get("model_id") != model or branch.get("predictor_columns") != predictors
            or sorted(branch["artifact_ids"]) != sorted(ids)):
        raise ValueError("Branch result differs from the reviewed specification")


def completed_branch_runs(root, workflow, step, completed, *, verify=False):
    from ...contracts.model.family import model_family_contract
    from ...lineage.pipeline_drafts import PipelineDraftStore, draft_context
    from ...research_specifications import frozen_branch_spec
    from ..server_run_artifacts import read_completed_draft, require_draft_snapshot
    from ..model_evidence import primary_result_artifact

    family = model_family_contract(step.spec["model_family"])
    expected = {b["branch_id"]: b for b in step.spec["branches"]}
    grouped, stored = _branch_outputs(completed)
    store = PipelineDraftStore(root)
    output = []
    for run, ids in grouped.items():
        saved = read_completed_draft(root / "runs" / run)
        draft = saved["draft"]
        context = draft_context(draft)
        name = context.get("branch_id")
        key = f"{workflow.workflow_id}:{step.step_id}:{name}"
        owner = draft["draft_id"]
        require_draft_snapshot(saved, run, store.dedupe_path(owner, key).name, owner,
                               saved["executed_draft_hash"], "genesis")
        requested = expected.pop(name, None)
        if not requested:
            raise ValueError("The branch is not declared by the reviewed specification")
        spec = frozen_branch_spec(step.spec, requested, family)
        if (context.get("workflow_id") != workflow.workflow_id
                or context.get("workflow_step_id") != step.step_id
                or context.get("model_family") != family.family or context.get("outcome_column") != spec["outcome"]
                or context.get("source_predictor_columns") != spec["predictors"]
                or context.get("workflow_plan_fingerprint") != workflow.plan_fingerprint
                or draft.get("notebook_provenance") != workflow.bindings.get("notebook_provenance")):
            raise ValueError("Branch execution does not belong to this workflow")
        model = None if spec.get("by_group") else family.expected_artifacts[0]
        if (primary_result_artifact(family) if model else "by_group_collection") not in ids:
            raise ValueError("Missing reviewed branch model")
        legacy = "receipt" not in saved
        if legacy:
            _verify_legacy_fit(draft, family, step.spec, requested, context["predictor_columns"], spec)
        if completed.model_branches is not None:
            _check_branch_record(stored[run], name, spec, model, context["predictor_columns"], ids, legacy=legacy)
        if verify:
            from .models import branch_evidence, model_result_digest

            entries, _, kernel = branch_evidence(root / "runs" / run, family, spec, context["predictor_columns"], name)
            current = stored.get(run, {})
            if (current.get("inference_kernel_sha256", kernel) != kernel
                    or "result_sha256" in current and current["result_sha256"] != model_result_digest(entries)):
                raise ValueError("Completed model evidence changed.")
        output.append({"branch_id": name, "run_id": run, "artifact_ids": sorted(ids)})
    if expected:
        raise ValueError("A completed branch is missing")
    return output


def exploration_digest(digests):
    """Bind a single publication or all primary results of a grouped or multi-plot step."""
    from ...research_contracts import workflow_fingerprint

    return next(iter(digests.values())) if len(digests) == 1 else workflow_fingerprint(digests).removeprefix("sha256:")


def verify_explorations(products, run_id, receipt, keys):
    digests = {}
    try:
        for key in keys:
            entry = products.entry(run_id, key)
            if entry.get("artifact_type") != "statistical_exploration" or key in digests:
                raise ValueError("invalid exploration registration")
            value = read_workflow_product(products.runs / run_id, entry, lookup=lambda k: products.entry(run_id, k))
            if receipt.result_fingerprint not in (receipt.fingerprint, value.get("fingerprint")):
                raise ValueError("exploration request changed")
            digests[key] = entry["sha256"]
        if receipt.product_sha256 is not None and exploration_digest(digests) != receipt.product_sha256:
            raise ValueError("exploration result changed")
        if len(keys) == 1 and value["spec"].get("operation") == "summarize_detail":
            return value["result"]
    except (OSError, ValueError, PinnedRunError, TypeError, RecursionError) as exc:
        raise WorkflowExecutionError("The completed exploration or its source changed.") from exc


def _record_artifact_ids(record: Mapping[str, Any]) -> list[str]:
    ids: list[str] = []
    for key in ("artifact_id", "transcript_artifact_id"):
        value = record.get(key)
        if isinstance(value, str) and value:
            ids.append(value)
    for value in record.get("exports", []) or []:
        if isinstance(value, Mapping) and isinstance(value.get("artifact_id"), str):
            ids.append(value["artifact_id"])
    for key in ("derived", "plot"):
        value = record.get(key)
        if isinstance(value, Mapping):
            for nested_key in ("artifact_id", "recipe_artifact_id"):
                nested = value.get(nested_key)
                if isinstance(nested, str) and nested:
                    ids.append(nested)
    return list(dict.fromkeys(ids))


def _detail_result(
    previous: Mapping[str, WorkflowStepResult],
    depends_on: tuple[str, ...] | list[str],
    dependency_graph: Mapping[str, tuple[str, ...]] | None = None,
) -> tuple[dict[str, Any], str, str]:
    """Find the percentile evidence this step transitively depends on.

    Resolved through the dependency graph rather than a fixed step id. The
    search is transitive because a plan may legitimately route the evidence
    through an intermediate step — a live agent composed exactly that shape:
    the group comparison depended on the derivation, which depended on the
    detail statistics. Requiring a direct edge would reject a correct plan.
    """

    visited: set[str] = set()
    frontier = list(depends_on)
    while frontier:
        step_id = frontier.pop(0)
        if step_id in visited:
            continue
        visited.add(step_id)
        if dependency_graph is not None:
            frontier.extend(dependency_graph.get(step_id, ()))
        cached = previous.get(step_id)
        if cached is None:
            continue
        result = cached.payload.get("result")
        if not isinstance(result, Mapping):
            continue
        variables = result.get("variables")
        if isinstance(variables, Mapping) and any(
            isinstance(entry, Mapping) and "percentiles" in entry
            for entry in variables.values()
        ):
            return result, step_id, cached.result_fingerprint or ""
    raise WorkflowExecutionError(
        "no dependency of this step provides percentile evidence: "
        + ", ".join(visited)
    )


def _result_row_counts(result: Mapping[str, Any]) -> dict[str, int]:
    counts = {
        "source": int(result.get("source_row_count", 0) or 0),
        "filtered": int(result.get("filtered_row_count", 0) or 0),
    }
    if isinstance(result.get("groups"), list):
        counts["groups"] = len(result["groups"])
    if result.get("correlation_n") is not None:
        counts["correlation_n"] = int(result["correlation_n"])
    return counts
