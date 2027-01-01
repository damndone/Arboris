"""Figures drawn when first read, not while the run computes.

Drawing took up to half a run (2026-11-02: 0.6 s of a 1.1 s Agent tool call, 3.4 s of a wide
OLS) for pictures nobody may open. Everything the drawing reads is already persisted by the
run: the cleaned dataset and each model result. So the run records a plan; the first reader of
figures draws them from those files, with the same code, and registers them as before. This
module stays light: Matplotlib loads only when something is drawn.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from .artifacts import read_json, read_model_result_without_row_set, write_json
from .contracts.model.result_versions import FIT_POLICY_KEY, applying_fit_policy, fit_policy

FIGURE_PLAN = "figures/plan.json"
_PLAN_SCHEMA = "workbench.figures.plan/v1"
_DRAWN = "figures/rendered.json"
PREDICTOR_FIGURES = ("residuals_vs", "fitted_vs")
_LOG = logging.getLogger(__name__)


def predictor_figure_id(kind: str, predictor: str) -> str:
    """The one name of a predictor's diagnostic figure, for whoever draws, requires or reads it."""
    return f"{kind}_{re.sub(r'[^0-9A-Za-z_]+', '_', str(predictor)).strip('_') or 'predictor'}"


def predictor_categories(values):
    """A predictor's categories when its fit gave it one term per value, else None."""
    import pandas as pd

    if pd.api.types.is_numeric_dtype(values) or pd.api.types.is_datetime64_any_dtype(values):
        return None
    return pd.Categorical(values.map(str, na_action="ignore"))


def _artifact_paths(run_root: Path) -> dict[str, Path]:
    try:
        records = read_json(run_root / "artifacts_index.json").get("artifacts", [])
    except (FileNotFoundError, OSError, ValueError, AttributeError):
        return {}
    return {str(record.get("artifact_id")): run_root / str(record.get("path"))
            for record in records if isinstance(record, dict) and record.get("path")}


def defer_figures(run_root: Path, *, model_result_ids: list[str], **options) -> bool:
    """Record what create_figures needs. False when an input is not on disk: draw now."""
    paths = _artifact_paths(run_root)
    if any(name not in paths or not paths[name].is_file() for name in ["cleaned_dataset", *model_result_ids]):
        return False
    try:
        options = json.loads(json.dumps(options, allow_nan=False))
    except (TypeError, ValueError):
        return False
    (run_root / "figures").mkdir(parents=True, exist_ok=True)
    plan = {"schema": _PLAN_SCHEMA, "model_result_ids": list(model_result_ids), "options": options}
    if fit_policy() >= 5:
        plan[FIT_POLICY_KEY] = fit_policy()
    write_json(run_root / FIGURE_PLAN, plan)
    return True


def ensure_figures(run_root: Path | str) -> None:
    """Draw a run's deferred figures once; later and concurrent callers find them drawn."""
    run_root = Path(run_root)
    if not (run_root / FIGURE_PLAN).is_file() or (run_root / _DRAWN).is_file():
        return
    from filelock import FileLock

    with FileLock(str(run_root / "figures" / ".render.lock")):
        if (run_root / _DRAWN).is_file():
            return
        try:
            import pandas as pd

            from .cleaning import with_fitted_dates
            from .column_types import applying, run_version
            from .visualization import create_figures

            plan = read_json(run_root / FIGURE_PLAN)
            paths = _artifact_paths(run_root)
            options = plan["options"]
            predictors = [name for key in ("regressors", "iv_endog", "iv_instruments") for name in options.get(key) or ()]
            version = run_version(run_root)
            frame = with_fitted_dates(pd.read_parquet(paths["cleaned_dataset"]), predictors, version)
            model_results = [(name, read_model_result_without_row_set(paths[name])) for name in plan["model_result_ids"]]
            with applying(version), applying_fit_policy(plan):
                figures = create_figures(frame, run_root, model_results=model_results, **options)
            write_json(run_root / _DRAWN, {"schema": _PLAN_SCHEMA, "figures": sorted(figures)})
        except Exception as exc:  # A figure that cannot be drawn must not make the run unreadable.
            _LOG.warning("deferred figures for %s failed: %s", run_root.name, type(exc).__name__)
            write_json(run_root / _DRAWN, {"schema": _PLAN_SCHEMA, "figures": [], "error": type(exc).__name__})
