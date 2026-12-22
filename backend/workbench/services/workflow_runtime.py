"""Stable entry point for compiled workflow execution.

Services live in workflow_runtime_parts; dispatcher identity strings remain stable.
"""

from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from pathlib import Path
from typing import Any, Callable, Mapping

import numpy as np
import pandas as pd

from ..checks.ar_cancellation import check_cancellation
from ..events import get_event_manager
from ..statistical_exploration import (
    ExplorationSpec,
    STATA_QUANTILE_METHOD,
    execute_exploration,
    resolve_statistical_source,
)
from .workflow import WorkflowDraft, WorkflowExecutionError, WorkflowStep, WorkflowStepResult
from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS, workflow_dispatcher_key
from ..research_contracts import input_request, uses_saved_kernels
from ..research_specifications import POSTESTIMATION_DISPATCHER
from .workflow_capability_registry import ExecutionCapabilities, WORKFLOW_CAPABILITY_DISPATCHER
from .workflow_runtime_parts.datasets import (
    _exploration_spec,
    _persist_numeric_derivation,
)
from .workflow_runtime_parts.inputs import _lineage_source, _workflow_input_frame, _upstream_numeric_steps
from .workflow_runtime_parts.models import (
    _execute_model_genesis_branches, _branch_kernel, required_branch_figures,
)
from .workflow_runtime_parts.operations import (
    _exploration_step,
    _persist_data_management_step,
    _persist_exploration_result,
    _percentile_step,
)
from .workflow_runtime_parts.postestimation import (
    _execute_model_joint_f_test,
    _execute_model_quadratic_stationary_point,
    _execute_model_white_test,
    _persist_model_post_estimation_result,
    _persist_p7_pack_result,
    _persist_workflow_capability_result,
)
from .pack_registry import pack_result_status
from .workflow_runtime_parts.reports import _execute_workflow_report


from .research_history import (
    MAX_PROJECTED_POST_ESTIMATION_RESULTS,
    collect_post_estimation_results,
    count_post_estimation_results,
)

__all__ = ["build_workflow_step_executor"]

_PARALLEL_EXPLORATION_OPERATIONS = frozenset({"summarize", "summarize_detail", "misstable"})
_PARALLEL_EXPLORATION_MAX_ROWS = 8192
_PARALLEL_EXPLORATION_MAX_COLUMNS = 8


def _bounded_exploration_spec(frame: pd.DataFrame, step: WorkflowStep) -> ExplorationSpec | None:
    spec = step.spec
    if (
        step.operation_id != "statistical.explore"
        or step.operation_version != "v1"
        or spec.get("operation") not in _PARALLEL_EXPLORATION_OPERATIONS
        or "plots" in spec
        or "source" in spec
        or spec.get("filters", []) != []
    ):
        return None
    options = spec.get("options")
    if options and (spec["operation"] != "summarize_detail"
                    or options != {"quantile_method": STATA_QUANTILE_METHOD}):
        return None
    columns = spec.get("selected_columns") or ()
    if not 0 < len(columns) <= _PARALLEL_EXPLORATION_MAX_COLUMNS or not frame.columns.is_unique:
        return None
    for column in columns:
        if not isinstance(column, str) or column not in frame.columns:
            return None
        series = frame[column]
        dtype = series.dtype
        if (not isinstance(dtype, np.dtype) or dtype.kind not in "iuf" or dtype.itemsize > 8
                or not series.to_numpy(copy=False).flags.c_contiguous):
            return None
    return _exploration_spec(spec)


def build_workflow_step_executor(
    project_root: Path | str,
    draft: WorkflowDraft,
    *,
    custom_step_executor=None,
    on_source_resolved: Callable[[Mapping[str, Any]], None] | None = None,
):
    """Return one callback that dispatches only the compiled step identities.

    ``model.custom`` is intentionally an injected gateway.  The default
    runtime has no authority to reserve, spawn, or dispatch it; the caller
    must supply a gateway that has already joined Proposal/Risk authorization,
    the exact binding, and the B1 broker.
    """
    execute, _ = build_workflow_runtime(
        project_root, draft, custom_step_executor=custom_step_executor,
        on_source_resolved=on_source_resolved,
    )
    return execute


def build_workflow_runtime(
    project_root: Path | str,
    draft: WorkflowDraft,
    *,
    custom_step_executor=None,
    on_source_resolved: Callable[[Mapping[str, Any]], None] | None = None,
):
    root = Path(project_root).expanduser().resolve()
    source_context, source_frame = resolve_statistical_source(
        root,
        source_run_id=str(draft.target["run_id"]),
        source_node_id=str(draft.target["node_ref"]),
        source_artifact_id=str(draft.target["artifact_id"]), pin=True,
        kernels_only=uses_saved_kernels(draft.steps, draft.preconditions),
    )
    pinned = draft.preconditions.get("source_artifact_fingerprint")
    if pinned is not None and (
        not isinstance(pinned, str) or pinned.removeprefix("sha256:") != source_context.get("source_sha256")
    ):
        raise WorkflowExecutionError("The registered workflow dataset changed after compilation.")
    if pinned is not None or "data_input_bindings" in draft.preconditions:
        from .research_history import root_frame
        from .workflow_runtime_parts.inputs import check_types

        types = [step.spec.get("data_input_fingerprint", {}).get("schema_sha256") for step in draft.steps
                 if root_frame(step.operation_id, WORKFLOW_STEP_SPEC_CONTRACTS.get(step.operation_id), step.spec)]
        if types:
            if any(digest != types[0] for digest in types):
                raise WorkflowExecutionError("Conflicting input types in the approved steps.")
            check_types(source_context, types[0])
    if on_source_resolved is not None:
        on_source_resolved(source_context)
    dependency_graph = {item.step_id: item.depends_on for item in draft.steps}
    capabilities = ExecutionCapabilities()

    def compute_exploration(frame, spec):
        check_cancellation()
        result = execute_exploration(frame, spec)
        check_cancellation()
        return result

    def publish_exploration(step, spec, future):
        check_cancellation()
        return _persist_exploration_result(
            root=root, draft=draft, lineage=_lineage_source(draft, step, source_context, {}),
            frame=source_frame, spec=spec, result=future.result(),
        )

    def prepare_pair(left, right):
        left_spec = _bounded_exploration_spec(source_frame, left)
        right_spec = _bounded_exploration_spec(source_frame, right)
        if left_spec is None or right_spec is None:
            return {}
        if (_upstream_numeric_steps(draft, left.step_id, dependency_graph)
                or _upstream_numeric_steps(draft, right.step_id, dependency_graph)):
            return {}
        events = get_event_manager()
        if not events.try_acquire_slot():
            return {}
        try:
            check_cancellation()
            prepared = {}
            with ThreadPoolExecutor(max_workers=2) as workers:
                for step, spec in ((left, left_spec), (right, right_spec)):
                    frame = source_frame[list(spec.selected_columns)].copy(deep=True)
                    future = workers.submit(copy_context().run, compute_exploration, frame, spec)
                    prepared[step.step_id] = partial(publish_exploration, step, spec, future)
            return prepared
        finally:
            events.release_slot(None)

    def step_input(step, previous):
        lineage = _lineage_source(draft, step, source_context, previous)
        return lineage, _workflow_input_frame(source_frame, draft, step, dependency_graph, lineage, root)

    def execute(step, previous: Mapping[str, WorkflowStepResult]) -> WorkflowStepResult:
        operation_id = step.operation_id
        dispatcher_key = workflow_dispatcher_key(operation_id)
        if source_frame is None and not uses_saved_kernels((step,)):
            raise WorkflowExecutionError("The operation changed after binding its input. Review the current contract.")
        if dispatcher_key == "workbench.agent.extension_runtime.external_query":
            from .extension_runtime import external_workflow_step
            return external_workflow_step(root, draft, step)
        lineage, step_frame = step_input(step, previous)
        if dispatcher_key == "workbench.agent.workflow_runtime.p7_pack":
            contract = WORKFLOW_STEP_SPEC_CONTRACTS.resolve(operation_id)
            operation = contract.pack
            try:
                request = operation.preflight(step_frame, input_request(operation_id, step.spec), revision=contract.revision)
                result = operation.execute(step_frame, request)
                operation.validate_result(result)
                result_status, result_details = pack_result_status(result)
                if result_status is not None and result_status != "completed":
                    reason_code = result_details.get("reason_code")
                    message = result_details.get("message")
                    detail_parts = [
                        str(value)
                        for value in (reason_code, message)
                        if value is not None
                    ]
                    if len(detail_parts) == 2 and detail_parts[1].startswith(
                        detail_parts[0] + ": "
                    ):
                        detail_parts[1] = detail_parts[1][len(detail_parts[0]) + 2 :]
                    detail = ": ".join(detail_parts)
                    raise WorkflowExecutionError(
                        f"P7 pack {operation_id} returned non-completed result "
                        f"status {result_status!r}"
                        + (f" ({detail})" if detail else "")
                    )
            except Exception as exc:
                raise WorkflowExecutionError(
                    f"P7 pack {operation_id} failed closed: {exc}"
                ) from exc
            return _persist_p7_pack_result(
                root,
                draft,
                step,
                result=result,
                lineage=lineage,
                pack_family=operation.pack_family,
            )
        if dispatcher_key == WORKFLOW_CAPABILITY_DISPATCHER:
            operation = capabilities.require(operation_id)
            request = input_request(operation_id, step.spec)
            try:
                normalized_request, execution = operation.execute_with_context(
                    step_frame, request, project_root=root, revision=WORKFLOW_STEP_SPEC_CONTRACTS.revision,
                )
            except Exception as exc:
                from ..econometrics.optional_deps import OptionalDependencyNotInstalled

                if isinstance(exc, OptionalDependencyNotInstalled):
                    raise WorkflowExecutionError(
                        f"workflow capability {operation_id} blocked/optional_dependency: {exc}"
                    ) from exc
                raise WorkflowExecutionError(
                    f"workflow capability {operation_id} failed closed: {exc}"
                ) from exc
            return _persist_workflow_capability_result(
                root,
                draft,
                step,
                lineage=lineage,
                request=normalized_request,
                execution=execution,
            )
        if dispatcher_key == "workbench.agent.workflow_runtime.data_operation":
            return _persist_data_management_step(
                root=root,
                draft=draft,
                lineage=lineage,
                step=step,
            )
        if dispatcher_key == "workbench.agent.workflow_runtime.statistical_explore":
            from ..contracts.workflow.validation import workflow_explorations

            requests = workflow_explorations(step.spec)
            from .workflow_runtime_parts.projection import exploration_digest

            artifacts, counts, digests = [], {}, {}
            for spec in requests:
                result = _exploration_step(root=root, draft=draft, lineage=lineage, source_frame=step_frame, spec=spec)
                if "plots" not in step.spec:
                    return result
                artifacts.extend(result.artifact_ids)
                digests[result.artifact_ids[0]] = result.product_sha256
                counts["->".join(spec.selected_columns)] = int(result.payload["result"]["plot"]["plotted_row_count"])
            return WorkflowStepResult(artifact_ids=list(dict.fromkeys(artifacts)), row_counts=counts,
                                      product_sha256=exploration_digest(digests))
        if dispatcher_key == "workbench.agent.workflow_runtime.statistical_derive_numeric":
            return _persist_numeric_derivation(
                root=root,
                draft=draft,
                lineage=lineage,
                frame=step_frame,
                step=step,
            )
        if dispatcher_key in {"workbench.agent.workflow_runtime.statistical_derive_boolean",
                               "workbench.agent.workflow_runtime.statistical_derived_group_summarize"}:
            return _percentile_step(root, draft, lineage, step_frame, step, previous, step_input, dependency_graph)
        if dispatcher_key == "workbench.services.genesis":
            return _execute_model_genesis_branches(
                root,
                draft,
                lineage,
                step_frame,
                step,
            )
        if dispatcher_key in {'workbench.agent.workflow_runtime.iv_ar', 'workbench.agent.workflow_runtime.iv_first_stage'}:
            from ..postestimation.comparison_data import resolve_model_owner
            check_cancellation()
            model_root, model_id = resolve_model_owner(
                root, str(draft.target['run_id']), step, 'model_ref', previous, observed=lineage.setdefault("model_inputs", {}),
            )
            if step.operation_id == 'iv.ar_confidence':
                from ..services.iv_ar import compute_ar as compute
            else:
                from ..services.iv_first_stage import compute_first_stage as compute
            result = compute(model_root, model_id, {
                'run_id': str(lineage.get('run_id', draft.target['run_id'])),
                'artifact_id': lineage['artifact_id'], 'sha256': lineage['sha256']}, step_frame)
            check_cancellation()
            hashes, _ = lineage["model_inputs"][model_root, model_id, operation_id]
            if any(result.get(key + "_sha256") != hashes[key] for key in ("model", "completion")):
                raise WorkflowExecutionError("The saved model differs from the inputs used for inference.")
            return _persist_model_post_estimation_result(root, draft, step, artifact_type='post_estimation',
                result=result, model_run_id=model_root.name, model_artifact_id=model_id, lineage=lineage)
        if dispatcher_key == POSTESTIMATION_DISPATCHER:
            from ..postestimation.workflow_steps import execute_postestimation_step

            result, model_run_id, model_id = execute_postestimation_step(
                root, str(draft.target["run_id"]), step, previous=previous, observed=lineage.setdefault("model_inputs", {}),
            )
            return _persist_model_post_estimation_result(
                root,
                draft,
                step,
                artifact_type="post_estimation",
                result=result,
                model_run_id=model_run_id,
                model_artifact_id=model_id,
                lineage=lineage,
            )
        if dispatcher_key == "workbench.agent.workflow_runtime.model_joint_f_test":
            return _execute_model_joint_f_test(
                root, draft, lineage, step_frame, step, previous
            )
        if dispatcher_key == "workbench.agent.workflow_runtime.model_white_test":
            return _execute_model_white_test(
                root, draft, lineage, step_frame, step, previous
            )
        if dispatcher_key == (
            "workbench.agent.workflow_runtime.model_quadratic_stationary_point"
        ):
            return _execute_model_quadratic_stationary_point(
                root, draft, lineage, step_frame, step, previous
            )
        if dispatcher_key == "capability_factory.custom_dispatcher":
            if not callable(custom_step_executor):
                raise WorkflowExecutionError(
                    "model.custom requires an authorized custom capability gateway"
                )
            result = custom_step_executor(
                project_root=root,
                draft=draft,
                step=step,
                previous=previous,
            )
            if not isinstance(result, WorkflowStepResult):
                raise WorkflowExecutionError(
                    "authorized custom capability gateway returned an invalid result"
                )
            return result
        if dispatcher_key == "workbench.agent.workflow_runtime.report":
            return _execute_workflow_report(root, draft, previous, step, source_rows=len(source_frame))
        raise WorkflowExecutionError(
            f"unsupported workflow operation: {step.operation_id}"
        )

    can_prepare_pair = (
        custom_step_executor is None
        and len(draft.steps) >= 2
        and source_frame is not None
        and len(source_frame) <= _PARALLEL_EXPLORATION_MAX_ROWS
        and isinstance(source_frame.index, pd.RangeIndex)
    )
    return execute, prepare_pair if can_prepare_pair else None
