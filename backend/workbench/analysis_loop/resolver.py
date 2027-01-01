"""Read-only resolution of persisted OLS source facts for the golden flow."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..artifacts import read_json
from ..contracts.model.execution_profile import source_eligible_covariances
from ..lineage.run_inputs import read_run_inputs
from ..native_canonical import analysis_row_positions
from ..services.results_service import read_verified_model_results, validate_result_contract
from .contracts import SourceRunContract
from .preflight import validate_source_contract


class AnalysisLoopSourceResolutionError(ValueError):
    """A persisted source cannot be converted into a trusted flow input."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ResolvedAnalysisLoopInputs:
    """Facts resolved from one immutable source run and its model input."""

    source: SourceRunContract
    model_row_ids: tuple[str, ...]
    cluster_values: tuple[Any, ...]
    model_input_artifact: str


@dataclass(frozen=True)
class ResolvedAnalysisLoopRun:
    """Read-only manifest, input, and optional OLS result facts."""

    run_id: str
    run_root: Path
    manifest: dict[str, Any]
    run_inputs: dict[str, Any]
    result: dict[str, Any] | None


def _run_root(project_root: Path | str, run_id: str) -> Path:
    root = Path(project_root).expanduser().resolve()
    runs_root = (root / "runs").resolve()
    candidate = (runs_root / run_id).resolve()
    try:
        candidate.relative_to(runs_root)
    except ValueError as exc:
        raise AnalysisLoopSourceResolutionError(
            "source run is outside the project runs directory",
            code="SOURCE_RUN_INVALID",
        ) from exc
    if not candidate.is_dir():
        raise AnalysisLoopSourceResolutionError(
            "source run directory is missing",
            code="SOURCE_RUN_NOT_FOUND",
        )
    return candidate


def _read_result(run_root: Path) -> dict[str, Any]:
    try:
        results = read_verified_model_results(run_root)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise AnalysisLoopSourceResolutionError(
            "source result artifacts cannot be read",
            code="SOURCE_RESULT_ARTIFACT_MISSING",
        ) from exc
    candidates: list[dict[str, Any]] = []
    for result in results:
        if result.get("model") == "ols":
            candidates.append(result)
    if len(candidates) != 1:
        raise AnalysisLoopSourceResolutionError(
            "exactly one OLS result contract is required",
            code="SOURCE_CONTRACT_UNSUPPORTED",
        )
    result = candidates[0]
    try:
        return validate_result_contract(result)
    except (TypeError, ValueError) as exc:
        raise AnalysisLoopSourceResolutionError(
            "source OLS result contract is unsupported",
            code="SOURCE_CONTRACT_UNSUPPORTED",
        ) from exc


def resolve_analysis_loop_run(
    project_root: Path | str,
    *,
    run_id: str,
    require_result: bool = False,
) -> ResolvedAnalysisLoopRun:
    """Resolve persisted run facts for a terminal observation.

    A failed child may have no result artifact.  In that case callers can
    still build a failed ValidationPacket envelope by leaving
    ``require_result`` false; deterministic validation records the missing
    model evidence instead of fabricating a result.
    """

    run_root = _run_root(project_root, run_id)
    try:
        manifest = read_json(run_root / "run_manifest.json")
        run_inputs = read_run_inputs(run_root)
    except (FileNotFoundError, OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise AnalysisLoopSourceResolutionError(
            "run is missing a required persisted manifest or input contract",
            code="RUN_CONTRACT_UNSUPPORTED",
        ) from exc
    if not isinstance(manifest, dict) or not isinstance(run_inputs, dict):
        raise AnalysisLoopSourceResolutionError(
            "run manifest or inputs are malformed",
            code="RUN_CONTRACT_UNSUPPORTED",
        )

    try:
        candidates = [
            item for item in read_verified_model_results(run_root) if item.get("model") == "ols"
        ]
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise AnalysisLoopSourceResolutionError(
            "run result artifacts cannot be read",
            code="RUN_RESULT_ARTIFACT_INVALID",
        ) from exc
    if len(candidates) > 1:
        raise AnalysisLoopSourceResolutionError(
            "run has more than one OLS result contract",
            code="RUN_CONTRACT_UNSUPPORTED",
        )
    result = candidates[0] if candidates else None
    if result is not None:
        try:
            result = validate_result_contract(result)
        except (TypeError, ValueError) as exc:
            raise AnalysisLoopSourceResolutionError(
                "run OLS result contract is unsupported",
                code="RUN_CONTRACT_UNSUPPORTED",
            ) from exc
    if require_result and result is None:
        raise AnalysisLoopSourceResolutionError(
            "run has no readable OLS result artifact",
            code="RUN_RESULT_ARTIFACT_MISSING",
        )
    return ResolvedAnalysisLoopRun(
        run_id=run_id,
        run_root=run_root,
        manifest=dict(manifest),
        run_inputs=dict(run_inputs),
        result=result,
    )


def _read_source_contract(
    project_root: Path | str, run_id: str, review=None,
) -> tuple[ResolvedAnalysisLoopRun, SourceRunContract]:
    run_root = _run_root(project_root, run_id)
    if review and (review.root != run_root or review.run_id != run_id):
        raise AnalysisLoopSourceResolutionError("Rerun source changed.", code="SOURCE_RUN_INVALID")
    try:
        manifest = review.manifest if review else read_json(run_root / "run_manifest.json")
        run_inputs = review.inputs if review else read_run_inputs(run_root)
        result = _read_result(run_root)
    except AnalysisLoopSourceResolutionError:
        raise
    except (FileNotFoundError, OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise AnalysisLoopSourceResolutionError(
            "source run is missing a required persisted contract",
            code="SOURCE_CONTRACT_UNSUPPORTED",
        ) from exc
    if not isinstance(manifest, dict) or not isinstance(run_inputs, dict):
        raise AnalysisLoopSourceResolutionError(
            "source run manifest or inputs are malformed",
            code="SOURCE_CONTRACT_UNSUPPORTED",
        )
    sample = result.get("analysis_sample")
    row_order = sample.get("row_order") if isinstance(sample, dict) else None
    stable_ids = result.get("stable_result_ids")
    if (
        not isinstance(row_order, list)
        or any(type(value) is not str or not value for value in row_order)
        or not isinstance(stable_ids, list)
    ):
        raise AnalysisLoopSourceResolutionError(
            "source analysis sample or result IDs are not stable",
            code="SOURCE_ANALYSIS_ROWS_UNSTABLE",
        )
    lineage = run_inputs.get("source_lineage")
    if not isinstance(lineage, dict):
        lineage = {
            "source_run_id": run_inputs.get("rerun_of"),
            "from_node": run_inputs.get("from_node"),
        }
    source = SourceRunContract(
        run_id=run_id,
        status=str(manifest.get("status") or "unknown"),
        model="ols",
        covariance=str(result.get("covariance") or result.get("covariance_wire") or ""),
        result_artifact=result,
        run_inputs=run_inputs,
        lineage=lineage,
        contract_version=result.get("contract_version"),
        result_ids=tuple(stable_ids),
        primary_estimand=(
            result.get("primary_estimand")
            if isinstance(result.get("primary_estimand"), dict)
            else None
        ),
        result_labels={
            str(coefficient.get("result_id")): str(
                coefficient.get("display_name") or coefficient.get("term") or result_id
            )
            for result_id, coefficient in (result.get("coefficients") or {}).items()
            if isinstance(coefficient, dict) and isinstance(coefficient.get("result_id"), str)
        },
        dataset_schema={
            "y_column": result.get("y_column"),
            "x_columns": result.get("x_columns", []),
            "analysis_sample_fingerprint": result.get("analysis_sample_fingerprint"),
        },
        analysis_row_ids=tuple(row_order),
    )
    source_run = ResolvedAnalysisLoopRun(
        run_id=run_id,
        run_root=run_root,
        manifest=manifest,
        run_inputs=run_inputs,
        result=result,
    )
    return source_run, source


def _model_input_path(run_root: Path, result: dict[str, Any]) -> tuple[str, Path]:
    declared = result.get("dataset_snapshot")
    artifact_id = declared.get("model_input_artifact") if isinstance(declared, dict) else None
    if not isinstance(artifact_id, str) or not artifact_id:
        try:
            index = read_json(run_root / "artifacts_index.json")
        except (FileNotFoundError, OSError, TypeError, ValueError, json.JSONDecodeError):
            index = {}
        for record in index.get("artifacts", []) if isinstance(index, dict) else []:
            if not isinstance(record, dict) or record.get("artifact_id") != "ols_1":
                continue
            inputs = record.get("inputs")
            if isinstance(inputs, list):
                artifact_id = next(
                    (item for item in inputs if item in {"cleaned_dataset", "imputed_dataset"}),
                    None,
                )
                if artifact_id:
                    break
    if not isinstance(artifact_id, str) or not artifact_id:
        for candidate_id in ("imputed_dataset", "cleaned_dataset"):
            candidate = run_root / "processed" / f"{candidate_id}.parquet"
            if candidate.is_file():
                artifact_id = candidate_id
                break
    if not isinstance(artifact_id, str) or not artifact_id:
        raise AnalysisLoopSourceResolutionError(
            "the model input artifact cannot be resolved",
            code="SOURCE_DATASET_ARTIFACT_MISSING",
        )
    path = (run_root / "processed" / f"{artifact_id}.parquet").resolve()
    try:
        path.relative_to(run_root.resolve())
    except ValueError as exc:
        raise AnalysisLoopSourceResolutionError(
            "the model input artifact resolved outside the source run",
            code="SOURCE_DATASET_ARTIFACT_INVALID",
        ) from exc
    if not path.is_file():
        raise AnalysisLoopSourceResolutionError(
            "the model input artifact is missing",
            code="SOURCE_DATASET_ARTIFACT_MISSING",
        )
    return artifact_id, path


def _source_refusal(run_id: str, validation) -> str:
    """Name the failed source check, the values it found and, where the loop declares one, the fit it reads."""

    found = ", ".join(f"{key} {value}" for key, value in sorted(validation.evidence.items()))
    reads = {
        "SOURCE_MODEL_UNSUPPORTED": "a completed ols fit",
        "SOURCE_COVARIANCE_UNSUPPORTED": "an ols fit with covariance "
        + " or ".join(source_eligible_covariances("ols")) + "; cluster_variable sets the clustering",
    }.get(validation.code)
    return (validation.code + (f" (run {run_id}: {found})" if found else "")
            + (f". The analysis loop reads {reads}; fit that as its source, or read run {run_id}'s own results"
               if reads else ""))


def resolve_analysis_loop_inputs(
    project_root: Path | str,
    *,
    run_id: str,
    cluster_variable: str,
) -> ResolvedAnalysisLoopInputs:
    """Resolve source, analysis rows and exact cluster values without writes."""
    inputs, _ = resolve_analysis_loop_source(
        project_root, run_id=run_id, cluster_variable=cluster_variable,
    )
    return inputs


def resolve_analysis_loop_source(
    project_root: Path | str,
    *,
    run_id: str,
    cluster_variable: str,
    review=None,
) -> tuple[ResolvedAnalysisLoopInputs, ResolvedAnalysisLoopRun]:
    """Resolve cluster inputs and terminal source facts from one result read."""

    if type(cluster_variable) is not str or not cluster_variable:
        raise AnalysisLoopSourceResolutionError(
            "cluster_variable must be a non-empty exact string",
            code="CLUSTER_VARIABLE_REQUIRED",
        )
    source_run, source = _read_source_contract(project_root, run_id, review)
    assert source_run.result is not None  # Source resolution requires a validated result.
    artifact_id, path = _model_input_path(source_run.run_root, source_run.result)
    try:
        frame = pd.read_parquet(path)
    except (OSError, ValueError, ImportError) as exc:
        raise AnalysisLoopSourceResolutionError(
            "the model input artifact cannot be read",
            code="SOURCE_DATASET_ARTIFACT_INVALID",
        ) from exc
    if cluster_variable not in frame.columns:
        raise AnalysisLoopSourceResolutionError(
            "cluster_variable is not an exact model-input column",
            code="CLUSTER_VARIABLE_NOT_FOUND",
        )
    source = replace(
        source,
        dataset_schema={
            "columns": {
                str(column): {"dtype": str(frame[column].dtype)}
                for column in frame.columns
            }
        },
    )
    validation = validate_source_contract(source)
    if not validation.valid:
        raise AnalysisLoopSourceResolutionError(
            "source run does not satisfy the OLS golden-flow contract: " + _source_refusal(run_id, validation),
            code=validation.code,
        )
    positions = analysis_row_positions(
        frame.index, source.analysis_row_ids, len(source.analysis_row_ids), allow_positional=True,
    )
    if positions is None:
        raise AnalysisLoopSourceResolutionError(
            "source analysis row IDs cannot be aligned to the model input artifact",
            code="SOURCE_ANALYSIS_ROWS_UNRESOLVED",
        )
    clusters = frame[cluster_variable].iloc[positions]
    if isinstance(clusters.dtype, (np.dtype, pd.StringDtype)):
        values = tuple(clusters)
    else:
        values = tuple(clusters.tolist())
    if len(values) != len(source.analysis_row_ids):
        raise AnalysisLoopSourceResolutionError(
            "cluster vector is not aligned to the source analysis rows",
            code="CLUSTER_ROW_ALIGNMENT_INVALID",
        )
    inputs = ResolvedAnalysisLoopInputs(
        source=source,
        model_row_ids=source.analysis_row_ids,
        cluster_values=values,
        model_input_artifact=artifact_id,
    )
    return inputs, source_run


__all__ = [
    "AnalysisLoopSourceResolutionError",
    "ResolvedAnalysisLoopInputs",
    "ResolvedAnalysisLoopRun",
    "resolve_analysis_loop_run",
    "resolve_analysis_loop_inputs",
    "resolve_analysis_loop_source",
]
