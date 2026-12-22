"""Backward-compat facade for ``workbench.api``.

The FastAPI app now lives in ``workbench.app`` and route clusters in
``workbench.http.*_routes``. This module re-exports ``app`` (uvicorn target
``workbench.api:app``) plus the handful of private symbols tests import directly
(kept as a stable seam). v1.6.10 D1 decomposition, Phase 4 completion.
"""
from __future__ import annotations

from .app import app
from .lineage.role_inputs_from_ctx import STRUCTURAL_FOCAL_FAMILIES as _STRUCTURAL_FOCAL_FAMILIES
from .lineage.role_layer import canonicalize_focal_x
from .services.draft_materialization import with_focal_control as _inject_focal_x_control
from .repository.run_repository import (
    _read_artifacts_index,
    _resolve_artifact_path,
    _resolve_run_root,
)
from .services.run_service import parse_json_str_array as _parse_json_str_array

def _parse_focal_x(raw: str, x_columns: list[str]) -> list[str]:
    return canonicalize_focal_x(raw, x_columns)


__all__ = [
    "app",
    "_inject_focal_x_control",
    "_read_artifacts_index",
    "_resolve_artifact_path",
    "_resolve_run_root",
    "_STRUCTURAL_FOCAL_FAMILIES",
    "_parse_focal_x",
    "_parse_json_str_array",
]
