from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...artifacts import register_artifact, write_json
from ...cleaning import PredictorRefused, as_predictor, as_time
from ...column_types import LOSSY, version_in_force
from ...domain import GuardrailIssue, Severity
from ..context import ModelingContext, RunEnv


class PreEstimationChecksStage:
    """Pre-estimation model-column validation, X-column numeric coercion,
    and categorical-X detection.

    Extracted verbatim from orchestrator._run_workflow (the block previously
    inlined between YTypeStage and RoleInferenceStage) as part of the V1.5.4
    engine decomposition. Behavior must stay byte-identical.

    Three responsibilities, in order:
      1. ``_model_column_issue`` check — if the user-requested y/x cannot be
         resolved against the cleaned frame, short-circuit ``blocked`` (writes
         errors.json + manifest, flushes recorder).
      2. ``_coerce_x_columns_to_numeric`` — coerce string-typed X columns that
         look numeric. Builds the ``_coerce_dps`` DecisionPoints used by the
         RecordingStage lineage graph.
      3. ``_detect_categorical_x_vars`` — pick out C() encoding candidates and
         build the ``_categorical_dummy_dps`` lineage DecisionPoints.

    All produced locals are stashed into ``ctx.artifacts`` so later stages
    (Estimation, Recording) can read them without bridge re-binding in the
    orchestrator.
    """

    name = "pre_estimation_checks"

    def run(self, ctx: ModelingContext, env: RunEnv) -> ModelingContext:
        from ...orchestrator import (
            _model_column_issue,
            _coerce_x_columns_to_numeric,
            _detect_categorical_x_vars,
            dpf,
        )

        cleaned = ctx.data.frame
        normalized_y = ctx.artifacts["_normalized_y"]
        normalized_x = ctx.artifacts["_normalized_x"]
        actions = ctx.artifacts["_actions"]
        issue_dicts = ctx.artifacts["_issue_dicts"]
        y = ctx.artifacts["_y"]
        x = ctx.artifacts["_x"]
        run_root = env.run_root

        env.step("model_check", "start", "Checking model columns...")
        model_issue = _model_column_issue(cleaned, normalized_y, normalized_x, y, x)
        if model_issue is not None:
            issue_dicts.append(model_issue.to_dict())
            write_json(run_root / "errors.json", {"issues": issue_dicts})
            return _blocked(ctx, env, "Requested model columns not found")
        env.step("model_check", "complete", "Model columns valid")

        if version_in_force() == LOSSY:
            coercion_actions = _coerce_x_columns_to_numeric(cleaned, normalized_x, run_root)
        else:
            coercion_actions = []
            for name in ctx.artifacts.get("_time_candidates") or ():
                if name in cleaned.columns:
                    cleaned[name] = as_time(cleaned[name])
            instruments = [*(ctx.artifacts.get("_iv_endog") or ()), *(ctx.artifacts.get("_iv_instruments") or ())]
            predictor_issues = _type_predictors(
                cleaned, [*normalized_x, *instruments], run_root, ctx.artifacts.get("_labels") or {})
            ctx.artifacts["_date_predictors"] = [
                issue.evidence["column"] for issue in predictor_issues if issue.code == "DATE_PREDICTOR_IN_DAYS"]
            issue_dicts.extend(issue.to_dict() for issue in predictor_issues)
            if predictor_issues:
                write_json(run_root / "errors.json", {"issues": issue_dicts})
            if any(issue.severity is Severity.BLOCKER for issue in predictor_issues):
                return _blocked(ctx, env, "A predictor needs a type before it can be used")

        _coerce_dps: dict[str, Any] = {}
        for action in [*actions, *coercion_actions]:
            if action.get("action") != "coerce_to_numeric" and "conversion_rate" not in action:
                continue
            col = action.get("column")
            if not col:
                continue
            if col not in normalized_x:
                continue
            _coerce_dps[col] = dpf.auto_coerce_to_numeric(
                variable=col,
                conversion_rate=action["conversion_rate"],
            )

        # Detect categorical X variables for C() encoding in model formula
        categorical_vars = _detect_categorical_x_vars(cleaned, normalized_x)

        _categorical_dummy_dps: dict[str, Any] = {}
        for cat_var in categorical_vars:
            if cat_var in cleaned.columns:
                uniques = cleaned[cat_var].dropna().unique()
                # Mixed-dtype object columns can't be sorted directly (TypeError);
                # coerce to str for the audit-trail reference level.
                ref = sorted(map(str, uniques))[0] if len(uniques) else "?"
            else:
                ref = "?"
            _categorical_dummy_dps[cat_var] = dpf.categorical_auto_dummy(
                variable=cat_var,
                n_unique=int(cleaned[cat_var].nunique()) if cat_var in cleaned.columns else 0,
                reference_level=str(ref),
            )

        ctx.artifacts["_coercion_actions"] = coercion_actions
        ctx.artifacts["_coerce_dps"] = _coerce_dps
        ctx.artifacts["_categorical_vars"] = categorical_vars
        ctx.artifacts["_categorical_dummy_dps"] = _categorical_dummy_dps
        return ctx


def _type_predictors(
    frame: Any, names: list[str], run_root: Path, labels: Mapping[str, Any],
) -> list[GuardrailIssue]:
    """Give each predictor the values its fit reads, and disclose dates or refuse what has no single reading."""
    issues: list[GuardrailIssue] = []
    converted: list[dict[str, Any]] = []
    levels = labels.get("measurement_level") or {}
    for name in dict.fromkeys(names):
        if name not in frame.columns:
            continue
        original = frame[name]
        try:
            values = as_predictor(original, categorical=levels.get(name) in ("nominal", "ordinal"))
        except PredictorRefused as error:
            issues.append(GuardrailIssue(Severity.BLOCKER, error.code, str(error), error.evidence))
            continue
        if values is original:
            continue
        frame[name] = values
        original_dtype = str(original.dtype)
        if original_dtype.startswith("datetime64"):
            converted.append({"column": name, "original_dtype": original_dtype, "unit": "day", "origin": "1970-01-01"})
            issues.append(GuardrailIssue(
                Severity.INFO, "DATE_PREDICTOR_IN_DAYS",
                f"Predictor {name!r} is a date. Its coefficient is the change per day (days since 1970-01-01).",
                {"column": name, "unit": "day"}))
    if converted:
        path = run_root / "staged" / "x_coercion_summary.json"
        write_json(path, {"coerced_columns": converted})
        register_artifact(run_root, "x_coercion_summary", path, "metadata", "cleaning", ["cleaned_dataset"])
    return issues


def _blocked(ctx: ModelingContext, env: RunEnv, reason: str) -> ModelingContext:
    from ...orchestrator import _lineage, _safe_flush_recorder, _write_manifest

    env.step("model_check", "blocked", reason)
    _write_manifest(
        env.run_root,
        env.run_id,
        ctx.artifacts["_mode"],
        "blocked",
        _lineage(ctx.artifacts["_input_files"]),
        started_at=ctx.artifacts["_started_at"],
        y=ctx.artifacts["_y"],
        x=ctx.artifacts["_x"],
        requested_model_type=ctx.artifacts["_model_type"],
    )
    _safe_flush_recorder(env.recorder, context="blocked@model_check")
    ctx.terminal_status = "blocked"
    return ctx
