"""Deterministic split planning with explicit final-holdout isolation."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import random
from typing import Any, Sequence

import numpy as np

from ..native_io import json_bytes
from .contracts import ContractError


def _compact_json(value: Any) -> bytes:
    options = dict(sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    encoded = json_bytes(value, **options)
    return encoded if encoded is not None else json.dumps(value, **options).encode()


@dataclass(frozen=True)
class SplitAssignment:
    row_ref: str
    partition: str
    cv_fold: int | None

    def to_dict(self) -> dict[str, Any]:
        return {"row_ref": self.row_ref, "partition": self.partition, "cv_fold": self.cv_fold}


@dataclass(frozen=True)
class SplitPlanReceipt:
    strategy: str
    effective_parameters: dict[str, Any]
    assignments: tuple[SplitAssignment, ...]

    def _payload(self, assignments: list[dict[str, Any]]) -> dict[str, Any]:
        profile_id = {
            "iid": "iid_holdout_kfold",
            "random": "iid_holdout_kfold",
            "grouped": "grouped_holdout_groupkfold",
            "temporal": "temporal_holdout_rolling",
            "panel": "panel_holdout_grouped_time",
        }[self.strategy]
        return {
            "payload_schema": "workbench.prediction.split-plan",
            "schema_version": 1,
            "strategy": self.strategy,
            "profile_id": profile_id,
            "profile_version": 1,
            "effective_parameters": self.effective_parameters,
            "assignments": assignments,
        }

    def to_dict(self) -> dict[str, Any]:
        return self._payload([assignment.to_dict() for assignment in self.assignments])

    @property
    def content_hash(self) -> str:
        """Hash the same compact UTF-8 payload without materializing every assignment dict."""
        return split_content_hash(self._payload([]), self.assignments)


def split_content_hash(metadata: dict, assignments: Sequence) -> str:
    """Canonical split digest for both in-memory receipts and persisted assignments."""
    header = {k: v for k, v in metadata.items() if k not in ("content_hash", "assignments")}
    prefix, suffix = _compact_json({**header, "assignments": []}).split(b'"assignments":[]', 1)
    digest = hashlib.sha256(prefix + b'"assignments":[')
    batch_size = 2048
    for start in range(0, len(assignments), batch_size):
        batch = assignments[start:start + batch_size]
        if start:
            digest.update(b",")
        if isinstance(batch[0], SplitAssignment):
            batch = [assignment.to_dict() for assignment in batch]
        digest.update(memoryview(_compact_json(batch))[1:-1])
    digest.update(b"]" + suffix)
    return "sha256:" + digest.hexdigest()


def build_split_plan(
    *,
    row_refs: Sequence[str],
    strategy: str,
    final_holdout_fraction: float,
    cv_folds: int,
    shuffle: bool,
    random_seed: int,
    groups: Sequence[str] | None = None,
    time_values: Sequence[Any] | None = None,
) -> SplitPlanReceipt:
    """Build one immutable assignment for baseline, candidates, and controls.

    Group shuffling must consume the historical row-shuffle draws first.
    """

    if strategy == "panel":
        raise ContractError(
            "PREDICTION_SPLIT_PROFILE_NOT_SUPPORTED",
            "panel split execution is reserved for a later profile",
        )
    if strategy not in {"iid", "random", "grouped", "temporal"}:
        raise ContractError("PREDICTION_SPLIT_STRATEGY_INVALID", "unknown executable split strategy")
    if len(row_refs) < 2 or len(set(row_refs)) != len(row_refs):
        raise ContractError("PREDICTION_ROW_IDENTITY_INVALID", "row_refs must be unique and contain at least two rows")
    if not 0 < final_holdout_fraction < 1:
        raise ContractError("PREDICTION_SPLIT_PARAMETERS_INVALID", "final holdout fraction must be between zero and one")
    if not isinstance(cv_folds, int) or cv_folds < 2:
        raise ContractError("PREDICTION_SPLIT_PARAMETERS_INVALID", "cv_folds must be at least two")
    if strategy == "grouped" and (groups is None or len(groups) != len(row_refs)):
        raise ContractError("PREDICTION_GROUP_COLUMN_REQUIRED", "grouped split requires one group per row")
    if strategy == "temporal" and (time_values is None or len(time_values) != len(row_refs)):
        raise ContractError("PREDICTION_TIME_COLUMN_REQUIRED", "temporal split requires one time value per row")
    if time_values is not None and len(time_values) != len(row_refs):
        raise ContractError("PREDICTION_TIME_COLUMN_INVALID", "time_values must align with row_refs")

    if strategy == "temporal":
        assert time_values is not None
        if any(value is None for value in time_values):
            raise ContractError("PREDICTION_TIME_COLUMN_INVALID", "temporal split cannot order missing time values")
        try:
            ordered_indices = sorted(range(len(row_refs)), key=lambda index: time_values[index])
        except TypeError:
            ordered_indices = sorted(range(len(row_refs)), key=lambda index: str(time_values[index]))
        period_keys = list(dict.fromkeys(str(time_values[index]) for index in ordered_indices))
        del ordered_indices
        holdout_period_count = max(1, math.ceil(len(period_keys) * final_holdout_fraction))
        development_periods = period_keys[:-holdout_period_count]
        holdout_periods = set(period_keys[-holdout_period_count:])
        if len(development_periods) < cv_folds + 1:
            raise ContractError(
                "PREDICTION_SPLIT_PARAMETERS_INVALID",
                "temporal development periods must include a warmup period and at least cv_folds validation periods",
            )
        validation_periods = development_periods[1:]
        fold_by_period = {
            period: min(cv_folds - 1, position * cv_folds // len(validation_periods))
            for position, period in enumerate(validation_periods)
        }
        assignments = tuple(
            SplitAssignment(ref, "final_holdout", None) if period in holdout_periods
            else SplitAssignment(ref, "development", fold_by_period.get(period))
            for ref, period in zip(row_refs, map(str, time_values), strict=True)
        )
        parameters = {
            "final_holdout_fraction": final_holdout_fraction,
            "cv_folds": cv_folds,
            "shuffle": False,
            "random_seed": random_seed,
            "time_binding": "declared",
            "time_order": "ascending",
            "holdout_period_count": holdout_period_count,
            "cv_warmup_periods": 1,
        }
        return SplitPlanReceipt(strategy=strategy, effective_parameters=parameters, assignments=assignments)

    rng = random.Random(random_seed)
    if strategy == "grouped":
        assert groups is not None
        unique_groups = list(dict.fromkeys(groups))
        if len(unique_groups) < cv_folds + 1:
            raise ContractError("PREDICTION_SPLIT_PARAMETERS_INVALID", "group count is too small for holdout and CV folds")
        if shuffle:
            rng.shuffle(bytearray(len(row_refs)))
            rng.shuffle(unique_groups)
        holdout_group_count = max(1, math.ceil(len(unique_groups) * final_holdout_fraction))
        development_count = len(unique_groups) - holdout_group_count
        if development_count < cv_folds:
            raise ContractError("PREDICTION_SPLIT_PARAMETERS_INVALID", "development groups are fewer than cv_folds")
        fold_by_group = {unique_groups[i]: i % cv_folds for i in range(development_count)}
        folds = (fold_by_group.get(groups[i], -1) for i in range(len(row_refs)))
    else:
        holdout_count = max(1, math.ceil(len(row_refs) * final_holdout_fraction))
        development_count = len(row_refs) - holdout_count
        if development_count < cv_folds:
            raise ContractError("PREDICTION_SPLIT_PARAMETERS_INVALID", "development rows are fewer than cv_folds")
        fold_numbers = np.arange(len(row_refs), dtype=np.intp)
        fold_numbers[:development_count] %= cv_folds
        fold_numbers[development_count:] = -1
        if shuffle:
            order = np.arange(len(row_refs), dtype=np.intp)
            rng.shuffle(memoryview(order))
            fold_numbers[order] = fold_numbers.copy()
            del order
        folds = memoryview(fold_numbers)

    assignments = tuple(
        SplitAssignment(row_ref, "development", fold) if fold >= 0
        else SplitAssignment(row_ref, "final_holdout", None)
        for row_ref, fold in zip(row_refs, folds, strict=True)
    )
    parameters: dict[str, Any] = {
        "final_holdout_fraction": final_holdout_fraction,
        "cv_folds": cv_folds,
        "shuffle": shuffle,
        "random_seed": random_seed,
    }
    if groups is not None:
        parameters["group_binding"] = "declared"
    if time_values is not None:
        parameters["time_binding"] = "declared"
    return SplitPlanReceipt(strategy=strategy, effective_parameters=parameters, assignments=assignments)
