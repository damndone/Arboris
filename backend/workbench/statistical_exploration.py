"""Typed, source-bound statistical exploration contracts.

The code lives in the statistical_exploration_* modules; this module keeps the import path.
"""

from __future__ import annotations

from .statistical_exploration_spec import (
    ExplorationOperation,
    ExplorationSpec,
    FilterOperator,
    FilterSpec,
    GROUPABLE_OPERATIONS,
    SCHEMA_VERSION,
    STATA_QUANTILE_METHOD,
    StatisticalExplorationValidationError,
    canonical_spec_json,
    exploration_fingerprint,
)
from .statistical_exploration_compute import (
    _apply_filters,
    _stata_percentile,
    execute_exploration,
)
from .statistical_exploration_persist import (
    _persist_exploration_exports,
    persist_exploration,
    resolve_statistical_source,
)

__all__ = [
    "SCHEMA_VERSION",
    "STATA_QUANTILE_METHOD",
    "ExplorationSpec",
    "FilterSpec",
    "StatisticalExplorationValidationError",
    "canonical_spec_json",
    "execute_exploration",
    "exploration_fingerprint",
]
