from __future__ import annotations

import hashlib
import math
from pathlib import Path
from threading import Lock
from typing import Any

import numpy as np
import pandas as pd
from pandas.api.types import is_numeric_dtype

from .artifacts import register_artifact, write_json
from .data_v2 import all_finite, missing_count


#: Pooling accepts at most this many imputations (combinators.multiple_imputation).
MAX_MICE_DATASETS = 100
MAX_MICE_ITERATIONS = 10_000
MAX_MICE_SEED = (1 << 63) - 1


def _validate_mice_options(
    *, m: int, max_iter: int, random_seed: int, max_missing_rate: float
) -> None:
    if type(m) is not int or isinstance(m, bool) or not 1 <= m <= MAX_MICE_DATASETS:
        raise ValueError(
            f"MICE_INVALID_M: m must be an integer between 1 and {MAX_MICE_DATASETS}"
        )
    if (
        type(max_iter) is not int
        or isinstance(max_iter, bool)
        or not 1 <= max_iter <= MAX_MICE_ITERATIONS
    ):
        raise ValueError(
            "MICE_INVALID_MAX_ITER: max_iter must be a positive bounded integer"
        )
    if (
        type(random_seed) is not int
        or isinstance(random_seed, bool)
        or not 0 <= random_seed <= MAX_MICE_SEED
    ):
        raise ValueError("MICE_INVALID_SEED: random_seed must be a bounded integer")
    if (
        type(max_missing_rate) not in {int, float}
        or isinstance(max_missing_rate, bool)
        or not math.isfinite(float(max_missing_rate))
        or not 0.0 <= float(max_missing_rate) <= 1.0
    ):
        raise ValueError(
            "MICE_INVALID_MISSING_RATE: max_missing_rate must be between 0 and 1"
        )


def _derive_mice_seed(base_seed: int, replicate_index: int) -> int:
    if replicate_index == 0:
        # Preserve the established single-imputation seed semantics.  Adding
        # m>1 must not silently perturb existing m=1 artifacts or their model
        # results.
        return base_seed % (1 << 32)
    material = f"mice:v1:{base_seed}:{replicate_index}".encode("ascii")
    # statsmodels' MICEData uses numpy's legacy seed API, whose accepted range
    # is uint32.  The seed is still derived cryptographically and recorded in
    # the manifest so the dataset order remains explicit and reproducible.
    return int.from_bytes(hashlib.sha256(material).digest()[:4], "big")


_MICE_LOCK = Lock()


def draw_mice(frame: pd.DataFrame, seed: int, max_iter: int) -> pd.DataFrame:
    """Statsmodels consumes the process-global NumPy stream throughout each draw."""
    from statsmodels.imputation.mice import MICEData

    with _MICE_LOCK:
        state = np.random.get_state()
        try:
            np.random.seed(seed)
            mice = MICEData(frame.copy(deep=True))
            for _ in range(max_iter):
                mice.update_all()
            return mice.data
        finally:
            np.random.set_state(state)


def _write_completion(frame: pd.DataFrame, completed: pd.DataFrame, path: Path) -> None:
    output = frame.copy(deep=False)
    output[completed.columns] = completed
    output.to_parquet(path, index=False)


def run_mice_imputation(
    frame: pd.DataFrame,
    run_root: Path,
    columns: list[str],
    m: int = 5,
    max_iter: int = 10,
    random_seed: int = 20260429,
    max_missing_rate: float = 0.4,
) -> dict[str, Any]:
    """Run explicit MICE imputation for selected numeric columns.

    m = 1 persists one completed dataset (``imputed_dataset``), which the model
    is then fitted to as if it were observed. m > 1 persists m datasets and a
    manifest; estimation fits each and pools them by Rubin's rules. No dataset
    is written unless every requested one is complete, and with m > 1 a model
    column that has missing values but cannot be imputed blocks the run: the
    pooled result would otherwise drop those rows without saying so.
    """

    _validate_mice_options(
        m=m,
        max_iter=max_iter,
        random_seed=random_seed,
        max_missing_rate=max_missing_rate,
    )
    run_root = Path(run_root)
    imputation_dir = run_root / "imputation"
    processed_dir = run_root / "processed"
    imputation_dir.mkdir(parents=True, exist_ok=True)
    processed_dir.mkdir(parents=True, exist_ok=True)

    selected_columns: list[str] = []
    imputed_columns: list[str] = []
    skipped_columns: list[dict[str, Any]] = []
    missing_counts: dict[str, int] = {}
    seen: set[str] = set()
    for column in columns:
        if column in seen:
            continue
        seen.add(column)
        if column not in frame.columns:
            skipped_columns.append({"column": column, "reason": "not_found"})
            continue
        missing_counts[column] = missing_count(frame[column])
        if not is_numeric_dtype(frame[column]):
            skipped_columns.append({"column": column, "reason": "non_numeric"})
            continue
        missing_rate = missing_counts[column] / len(frame) if len(frame) else math.nan
        if missing_rate > max_missing_rate:
            skipped_columns.append(
                {
                    "column": column,
                    "reason": "missing_rate_above_threshold",
                    "missing_rate": missing_rate,
                    "max_missing_rate": max_missing_rate,
                }
            )
            continue
        selected_columns.append(column)
        if missing_rate > 0:
            imputed_columns.append(column)

    summary: dict[str, Any] = {
        "schema_version": 1,
        "method": "mice",
        "mode": "single_imputation" if m == 1 else "multiple_imputation",
        "status": "skipped",
        "input_artifact": "cleaned_dataset",
        "output_artifact": None,
        "output_artifacts": [],
        "imputed_columns": imputed_columns,
        "selected_columns": selected_columns,
        "skipped_columns": [item["column"] for item in skipped_columns],
        "m": m,
        "persisted_datasets": 0,
        "pooled_estimates": False,
        "dataset_artifacts": [],
        "manifest_artifact": None,
        "derived_seeds": [],
        "max_iter": max_iter,
        "random_seed": random_seed,
        "max_missing_rate": max_missing_rate,
        "row_count": int(len(frame)),
        "rows_imputed": sum(missing_counts[column] for column in imputed_columns),
        "warnings": [],
    }
    decisions = {
        "method": "mice",
        "mode": "single_imputation" if m == 1 else "multiple_imputation",
        "selected_columns": selected_columns,
        "imputed_columns": imputed_columns,
        "skipped_columns": skipped_columns,
    }

    unimputable = [
        item for item in skipped_columns
        if missing_counts.get(item["column"], 0)
    ]
    if m > 1 and unimputable:
        summary["status"] = "failed"
        summary["failure_reason"] = "MICE_COLUMN_NOT_IMPUTABLE"
        summary["remaining_missing_columns"] = [item["column"] for item in unimputable]
        summary["warnings"].append(
            "Multiple imputation was not run: "
            + "; ".join(f"{item['column']} has missing values but {_SKIP_REASONS[item['reason']]}"
                        for item in unimputable)
            + ". Pooled estimates would silently leave those rows out."
        )
    elif imputed_columns and len(selected_columns) >= 2:
        mice_input = frame[selected_columns]
        completed_datasets: list[tuple[int, pd.DataFrame]] = []
        remaining_by_dataset: dict[int, list[str]] = {}
        for replicate_index in range(m):
            derived_seed = _derive_mice_seed(random_seed, replicate_index)
            summary["derived_seeds"].append(derived_seed)
            imputed = mice_input.copy()
            try:
                drawn = draw_mice(mice_input, derived_seed, max_iter)
                imputed.loc[:, selected_columns] = drawn[selected_columns]
            except Exception as exc:
                summary["status"] = "failed"
                summary["failure_reason"] = "MICE_COMPLETION_FAILED"
                summary["warnings"].append(
                    f"MICE dataset {replicate_index + 1} failed closed: {type(exc).__name__}."
                )
                break

            remaining_missing = [
                column for column in imputed_columns if missing_count(imputed[column])
            ]
            if all(imputed[column].dtype == np.dtype(float) for column in selected_columns):
                finite = all(all_finite(imputed[column].to_numpy(copy=False)) for column in selected_columns)
            else:
                try:
                    finite_values = imputed.to_numpy(dtype=float)
                except (TypeError, ValueError, OverflowError) as exc:
                    summary["status"] = "failed"
                    summary["failure_reason"] = "MICE_COMPLETION_FAILED"
                    summary["warnings"].append(
                        f"MICE dataset {replicate_index + 1} could not be checked for finite values ({type(exc).__name__})."
                    )
                    break
                finite = all_finite(finite_values)
            if remaining_missing or not finite:
                remaining_by_dataset[replicate_index] = remaining_missing
                break
            completed_datasets.append((derived_seed, imputed))

        if len(completed_datasets) != m:
            if summary["status"] != "failed":
                summary["warnings"].append(
                    "MICE did not fill all selected missing values; no imputed dataset was persisted."
                )
                summary["status"] = "skipped"
            if remaining_by_dataset:
                summary["remaining_missing_columns"] = sorted(
                    {
                        column
                        for columns in remaining_by_dataset.values()
                        for column in columns
                    }
                )
            # No dataset is written until every requested replicate has passed
            # validation; a partial MI set cannot be mistaken for a valid pool.
        elif m == 1:
            derived_seed, imputed = completed_datasets[0]
            imputed_path = processed_dir / "imputed_dataset.parquet"
            _write_completion(frame, imputed, imputed_path)
            register_artifact(
                run_root,
                "imputed_dataset",
                imputed_path,
                "processed_data",
                "imputation",
                ["cleaned_dataset"],
            )
            summary["status"] = "completed"
            summary["persisted_datasets"] = 1
            summary["dataset_artifacts"] = [
                {
                    "artifact_id": "imputed_dataset",
                    "path": "processed/imputed_dataset.parquet",
                    "seed": derived_seed,
                }
            ]
            summary["output_artifact"] = "imputed_dataset"
            summary["output_artifacts"] = ["imputed_dataset"]
        else:
            dataset_records: list[dict[str, str]] = []
            seed_bindings: list[dict[str, Any]] = []
            for index, (derived_seed, imputed) in enumerate(completed_datasets, start=1):
                artifact_id = f"imputed_dataset_{index:04d}"
                relative_path = f"processed/{artifact_id}.parquet"
                imputed_path = processed_dir / f"{artifact_id}.parquet"
                _write_completion(frame, imputed, imputed_path)
                register_artifact(
                    run_root,
                    artifact_id,
                    imputed_path,
                    "processed_data",
                    "imputation",
                    ["cleaned_dataset"],
                )
                dataset_records.append({"artifact_id": artifact_id, "path": relative_path})
                seed_bindings.append({"artifact_id": artifact_id, "seed": derived_seed})
            manifest = {
                "schema_version": 1,
                "method": "mice",
                "mode": "multiple_imputation",
                "count": m,
                "selected_columns": list(selected_columns),
                "datasets": dataset_records,
                "seed_bindings": seed_bindings,
                "base_seed": random_seed,
                "max_iter": max_iter,
            }
            manifest_path = imputation_dir / "mice_manifest.json"
            write_json(manifest_path, manifest)
            register_artifact(
                run_root,
                "mice_manifest",
                manifest_path,
                "metadata",
                "imputation",
                ["cleaned_dataset"],
            )
            summary["status"] = "completed"
            summary["persisted_datasets"] = m
            summary["dataset_artifacts"] = [
                {
                    "artifact_id": record["artifact_id"],
                    "path": record["path"],
                    "seed": binding["seed"],
                }
                for record, binding in zip(dataset_records, seed_bindings)
            ]
            summary["manifest_artifact"] = "mice_manifest"
            summary["output_artifact"] = "mice_manifest"
            summary["output_artifacts"] = [
                record["artifact_id"] for record in dataset_records
            ]

    summary["warnings"].extend(
        _imputation_warnings(
            selected_columns,
            imputed_columns,
            skipped_columns,
            m,
            int(summary["persisted_datasets"]),
        )
    )

    summary_path = imputation_dir / "mice_summary.json"
    decisions_path = imputation_dir / "mice_decisions.json"
    write_json(summary_path, summary)
    write_json(decisions_path, decisions)
    register_artifact(
        run_root,
        "mice_summary",
        summary_path,
        "metadata",
        "imputation",
        ["cleaned_dataset"],
    )
    register_artifact(
        run_root,
        "mice_decisions",
        decisions_path,
        "metadata",
        "imputation",
        ["cleaned_dataset"],
    )
    return summary


def _imputation_warnings(
    selected_columns: list[str],
    imputed_columns: list[str],
    skipped_columns: list[dict[str, Any]],
    m: int,
    persisted_datasets: int,
) -> list[str]:
    warnings: list[str] = []
    if not selected_columns:
        warnings.append("No supported numeric columns were available for MICE.")
    elif not imputed_columns:
        warnings.append("No selected numeric columns had missing values to impute.")
    elif len(selected_columns) < 2:
        warnings.append("MICE requires at least two supported numeric columns.")
    if skipped_columns:
        names = ", ".join(str(item["column"]) for item in skipped_columns)
        warnings.append(f"Skipped unsupported columns during MICE: {names}.")
    if m == 1 and persisted_datasets == 1:
        warnings.append(
            "One imputed dataset was fitted as if it were observed; standard errors do not "
            "reflect the uncertainty of the imputation. Use m > 1 for pooled estimates."
        )
    return warnings


_SKIP_REASONS = {
    "not_found": "it is not in the data",
    "non_numeric": "it is not numeric, and only numeric columns are imputed",
    "missing_rate_above_threshold": "its missing rate is above the imputation threshold",
}
