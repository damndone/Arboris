"""Model tools: bounded read-only context projection."""

from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby
import json
from contextvars import copy_context
from pathlib import Path
import math
from typing import Any
from ...analysis_loop.time_series_compare import project_time_series_result
from ..tools import ToolVisibleError
from ...services.model_evidence import model_evidence_ref
from ..context_compiler import (
    read_model_results,
    CONTEXT_DATA_PROFILE_REF,
    read_context_artifact_index,
    read_context_data_profile,
)
from ..bounds import _public_stat_number
from ...services.lmm_coefficients import project_published_coefficients
from .coefficients import (
    _public_requested_model_coefficients,
    _run_term_labeler,
)
from .iv_diagnostics import iv_coefficient_inference, selected_iv_diagnostics
from .figures import (
    MODEL_VECTOR_FIGURES,
    _bounded_model_figure_numeric_source,
)
from .requests import (
    InspectProjectCoefficientTransformsRequest,
    InspectProjectLinearInteractionEffectsRequest,
    InspectProjectModelCoefficientsRequest,
    InspectProjectModelFigureEvidenceRequest,
    InspectProjectStatisticalEvidenceRequest,
    InspectRepeatedMeasuresRecipeRequest,
    InspectTimeSeriesSummaryRequest,
)
from .summaries import (
    _bounded_node,
    _bounded_statistics_evidence,
)



def _coefficient_models(run_root: Path):
    return project_published_coefficients(run_root, read_model_results(run_root))


def _read_requested_models(run_root: Path, terms: tuple[str, ...], *, results=None) -> list[dict[str, Any]]:
    models = []
    labeler = _run_term_labeler(run_root)
    if results is None:
        results = _coefficient_models(run_root)
    for result in results:
        public_model = _public_requested_model_coefficients(
            run_id=run_root.name,
            result=result,
            requested_terms=terms,
            labeler=labeler,
            run_root=run_root,
        )
        if public_model is not None:
            if public_model["model_type"] == "iv_2sls":
                public_model["iv_diagnostics"] = selected_iv_diagnostics(run_root, public_model["model_id"])
                kernel = iv_coefficient_inference(run_root, public_model["model_id"])
                if kernel is not None:
                    public_model["coefficient_inference"] = kernel
            models.append(public_model)
    return models


COEFFICIENT_PAGE_CHARS = 6500


def _coefficient_page(models: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Whole runs in request order while they fit one reply; the first run is always shown."""
    shown: list[dict[str, Any]] = []
    unread: list[str] = []
    used = 0
    for run_id, group in groupby(models, key=lambda model: model.get("run_id")):
        group = list(group)
        size = len(json.dumps(group, ensure_ascii=False, default=str))
        if unread or (shown and used + size > COEFFICIENT_PAGE_CHARS):
            unread.append(str(run_id))
            continue
        shown.extend(group)
        used += size
    return shown, unread


class ModelToolsMixin:
    def _verified_model_root(self, run_id: str) -> Path:
        root = self._project_run_root(run_id)
        if root.name != run_id:
            raise ToolVisibleError("PROJECT_RUN_ID_INVALID: a requested run resolves to another run.")
        return root

    def _fitted_branch_coefficients(self, run_id, limit, model_ids):
        root = self._verified_model_root(run_id)
        results = _coefficient_models(root)
        if model_ids is not None:
            results = [m for m in results if isinstance(m, dict) and isinstance(m.get("model_id"), str)
                       and m["model_id"] in model_ids]
        terms = list(dict.fromkeys(
            term for result in results
            if isinstance(result, dict) and isinstance(result.get("coefficients"), dict)
            for term in result["coefficients"]))
        not_shown = terms[limit:] if len(terms) > limit else []
        requested = tuple(terms[:limit] if not_shown else terms)
        return root, _read_requested_models(root, requested, results=results), not_shown

    def inspect_project_model_coefficients(
        self,
        request: InspectProjectModelCoefficientsRequest,
    ) -> dict[str, Any]:
        """Return exact public coefficient evidence for explicitly named terms.

        This deliberately resolves neither a formula nor a raw-data artifact.
        The caller chooses a small set of known project runs and terms; the
        server projects only the persisted public statistics that answer that
        question.  Missing terms remain visible rather than being inferred.
        """

        roots = [self._verified_model_root(run_id) for run_id in request.run_ids]
        if len(roots) <= 1:
            models = _read_requested_models(roots[0], request.terms) if roots else []
        else:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="coefficient-read") as pool:
                futures = [pool.submit(copy_context().run, _read_requested_models, root, request.terms)
                           for root in roots]
                models = [model for future in futures for model in future.result()]
        shown, unread = _coefficient_page(models)
        result = {
            "models": shown,
            "omitted_sections": ["raw_model_results", "raw_rows"],
        }
        if unread:
            result["unread_run_ids"] = unread
            result["next_step"] = ("These runs did not fit in this reply and were not read into it: call again with "
                                   "run_ids " + json.dumps(unread) + " and the same terms.")
        return result

    def inspect_project_model_figure_evidence(
        self,
        request: InspectProjectModelFigureEvidenceRequest,
    ) -> dict[str, Any]:
        """Return the numbers each requested figure was drawn from, bounded."""

        evidence: list[dict[str, Any]] = []
        for item in request.figures:
            if set(item) != {"run_id", "artifact_id"} or not all(
                isinstance(value, str) and value for value in item.values()
            ):
                raise ToolVisibleError(
                    "PROJECT_MODEL_FIGURE_EVIDENCE_INVALID: each figure needs one run_id and artifact_id."
                )
            run_id = item["run_id"]
            artifact_id = item["artifact_id"]
            run_root = self._project_run_root(run_id)
            try:
                index = read_context_artifact_index(run_root)
                records = index.get("artifacts") if isinstance(index, dict) else None
                record = next(
                    (
                        value
                        for value in records or []
                        if isinstance(value, dict) and value.get("artifact_id") == artifact_id
                    ),
                    None,
                )
            except (FileNotFoundError, OSError, ValueError, TypeError) as exc:
                raise ToolVisibleError(
                    "PROJECT_MODEL_FIGURE_EVIDENCE_UNAVAILABLE: the persisted artifact index is unavailable."
                ) from exc
            if not isinstance(record, dict) or record.get("artifact_type") != "figure":
                raise ToolVisibleError(
                    "PROJECT_MODEL_FIGURE_EVIDENCE_UNAVAILABLE: requested artifact is not a persisted figure."
                )
            try:
                from ...figure_context import resolve_figure_ai_context

                packet = resolve_figure_ai_context(
                    self.project_root, run_id=run_id, artifact_id=artifact_id
                )
            except (FileNotFoundError, OSError, TypeError, ValueError) as exc:
                raise ToolVisibleError(
                    "PROJECT_MODEL_FIGURE_EVIDENCE_UNAVAILABLE: figure metadata is unavailable."
                ) from exc
            entry = {"run_id": run_id, "artifact_id": artifact_id, "chart_type": packet["figure"]["chart_type"]}
            if artifact_id.startswith(MODEL_VECTOR_FIGURES):
                models = read_model_results(run_root, include_sample_rows=True)
                if len(models) != 1 or not isinstance(models[0].get("model_id"), str):
                    raise ToolVisibleError(
                        "PROJECT_MODEL_FIGURE_EVIDENCE_UNAVAILABLE: the figure does not resolve to exactly one persisted model."
                    )
                entry["model_id"] = str(models[0]["model_id"])
                numeric_source = _bounded_model_figure_numeric_source(
                    run_root, node_id=f"model:{entry['model_id']}", artifact_id=artifact_id, models=models,
                )
            else:
                source = packet["source"]
                numeric_source = json.loads(source["preview_json"]) if source else None
                if source and source["preview_truncated"]:
                    entry["numeric_source_incomplete"] = True
            if numeric_source is None:
                raise ToolVisibleError(
                    "PROJECT_MODEL_FIGURE_EVIDENCE_UNAVAILABLE: the figure has no bounded numeric evidence."
                )
            evidence.append({
                **entry,
                "numeric_source": numeric_source,
                "evidence_ref": {key: entry[key] for key in ("run_id", "model_id", "artifact_id") if key in entry},
            })
        return {
            "figures": evidence,
            "omitted_sections": ["raw_rows", "raw_model_results", "image_pixels", "figure_paths"],
        }

    def inspect_project_linear_interaction_effects(
        self,
        request: InspectProjectLinearInteractionEffectsRequest,
    ) -> dict[str, Any]:
        """Compute OLS-scale interaction slopes from persisted public inputs.

        This is deliberately a read-only, server-side calculation rather than
        asking a language model to do floating-point arithmetic.  It is only
        available for OLS results, where the requested derivative on the
        recorded outcome scale is beta_focal + beta_interaction * mean(moderator).
        No standard error or interval is implied because that requires a
        covariance term which this bounded reader does not expose.
        """

        effects: list[dict[str, Any]] = []
        for item in request.effects:
            if set(item) != {
                "run_id",
                "focal_term",
                "interaction_term",
                "moderator_column",
            } or not all(isinstance(value, str) and value for value in item.values()):
                raise ToolVisibleError(
                    "PROJECT_INTERACTION_EFFECT_INVALID: each effect must identify one "
                    "run, focal term, interaction term, and moderator column."
                )
            run_id = item["run_id"]
            focal_term = item["focal_term"]
            interaction_term = item["interaction_term"]
            moderator_column = item["moderator_column"]
            if len({focal_term, interaction_term, moderator_column}) != 3:
                raise ToolVisibleError(
                    "PROJECT_INTERACTION_EFFECT_INVALID: focal term, interaction term, "
                    "and moderator column must be distinct."
                )
            run_root = self._project_run_root(run_id)
            matches: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
            for result in read_model_results(run_root):
                model_id = result.get("model_id")
                model_type = result.get("model_type")
                coefficients = result.get("coefficients")
                if (
                    not isinstance(model_id, str)
                    or not isinstance(model_type, str)
                    or not model_type.startswith("ols")
                    or not isinstance(coefficients, dict)
                ):
                    continue
                focal = coefficients.get(focal_term)
                interaction = coefficients.get(interaction_term)
                if (
                    isinstance(focal, dict)
                    and isinstance(interaction, dict)
                    and _public_stat_number(focal.get("estimate")) is not None
                    and _public_stat_number(interaction.get("estimate")) is not None
                ):
                    matches.append((model_id, coefficients, result))
            if len(matches) != 1:
                raise ToolVisibleError(
                    "PROJECT_INTERACTION_EFFECT_UNAVAILABLE: exactly one persisted OLS "
                    f"model in {run_id!r} must contain the requested focal and interaction terms."
                )
            try:
                profile = read_context_data_profile(run_root)
            except (FileNotFoundError, OSError, ValueError) as exc:
                raise ToolVisibleError(
                    "PROJECT_INTERACTION_EFFECT_UNAVAILABLE: the moderator mean is not persisted."
                ) from exc
            columns = profile.get("columns") if isinstance(profile, dict) else None
            metadata = columns.get(moderator_column) if isinstance(columns, dict) else None
            moderator_mean = (
                _public_stat_number(metadata.get("mean"))
                if isinstance(metadata, dict)
                else None
            )
            if moderator_mean is None:
                raise ToolVisibleError(
                    "PROJECT_INTERACTION_EFFECT_UNAVAILABLE: the requested moderator has "
                    "no persisted numeric mean."
                )
            model_id, coefficients, result = matches[0]
            focal_estimate = _public_stat_number(coefficients[focal_term].get("estimate"))
            interaction_estimate = _public_stat_number(
                coefficients[interaction_term].get("estimate")
            )
            assert focal_estimate is not None and interaction_estimate is not None
            marginal_effect = float(focal_estimate) + float(interaction_estimate) * float(moderator_mean)
            if not math.isfinite(marginal_effect):
                raise ToolVisibleError(
                    "PROJECT_INTERACTION_EFFECT_UNAVAILABLE: persisted inputs produced a "
                    "non-finite marginal effect."
                )
            effects.append(
                {
                    "run_id": run_id,
                    "model_id": model_id,
                    "focal_term": focal_term,
                    "interaction_term": interaction_term,
                    "moderator_column": moderator_column,
                    "moderator_mean": moderator_mean,
                    "marginal_effect": marginal_effect,
                    "evidence_ref": {**model_evidence_ref(run_root, result, run_id=run_id),
                                     "profile_ref": CONTEXT_DATA_PROFILE_REF},
                }
            )
        return {
            "effects": effects,
            "omitted_sections": ["raw_model_results", "raw_rows", "correlations"],
        }

    def inspect_project_coefficient_transforms(
        self,
        request: InspectProjectCoefficientTransformsRequest,
    ) -> dict[str, Any]:
        """Apply closed, auditable numeric transforms to one stored coefficient.

        The server returns mathematics only.  It does not infer that a term is
        logged, that an outcome is logged, or that a percentage interpretation
        is appropriate; those are separate conclusions which must be supported
        by the persisted model evidence the Agent cites alongside this result.
        """

        values: list[dict[str, Any]] = []
        for item in request.transforms:
            if set(item) != {"run_id", "term", "transform"} or not all(
                isinstance(value, str) and value for value in item.values()
            ):
                raise ToolVisibleError(
                    "PROJECT_COEFFICIENT_TRANSFORM_INVALID: each item must identify "
                    "one run, term, and registered transform."
                )
            run_id = item["run_id"]
            term = item["term"]
            transform = item["transform"]
            if transform not in {"scale_0_01", "expm1_percent"}:
                raise ToolVisibleError(
                    "PROJECT_COEFFICIENT_TRANSFORM_INVALID: transform must be "
                    "scale_0_01 or expm1_percent."
                )
            run_root = self._project_run_root(run_id)
            matches: list[tuple[str, float, dict[str, Any]]] = []
            for result in read_model_results(run_root):
                model_id = result.get("model_id")
                coefficients = result.get("coefficients")
                coefficient = coefficients.get(term) if isinstance(coefficients, dict) else None
                estimate = (
                    _public_stat_number(coefficient.get("estimate"))
                    if isinstance(coefficient, dict)
                    else None
                )
                if isinstance(model_id, str) and estimate is not None:
                    matches.append((model_id, float(estimate), result))
            if len(matches) != 1:
                raise ToolVisibleError(
                    "PROJECT_COEFFICIENT_TRANSFORM_UNAVAILABLE: exactly one persisted "
                    f"model in {run_id!r} must contain {term!r}."
                )
            model_id, estimate, result = matches[0]
            value = estimate * 0.01 if transform == "scale_0_01" else math.expm1(estimate) * 100.0
            if not math.isfinite(value):
                raise ToolVisibleError(
                    "PROJECT_COEFFICIENT_TRANSFORM_UNAVAILABLE: persisted input produced "
                    "a non-finite transformed value."
                )
            values.append(
                {
                    "run_id": run_id,
                    "model_id": model_id,
                    "term": term,
                    "transform": transform,
                    "value": value,
                    "evidence_ref": model_evidence_ref(run_root, result, run_id=run_id),
                }
            )
        return {
            "transforms": values,
            "omitted_sections": ["raw_model_results", "raw_rows"],
        }

    def inspect_project_statistical_evidence(
        self,
        request: InspectProjectStatisticalEvidenceRequest,
    ) -> dict[str, Any]:
        """Read the statistics evidence packet for named, visible project runs."""

        runs: list[dict[str, Any]] = []
        for run_id in sorted(set(request.run_ids)):
            run_root = self._project_run_root(run_id)
            evidence = _bounded_statistics_evidence(run_root)
            if evidence is None:
                continue
            runs.append({"run_id": run_id, "statistical_evidence": evidence})
        return {
            "runs": runs,
            "omitted_sections": ["raw_artifact_payloads", "raw_rows"],
        }

    def inspect_time_series_summary(
        self,
        request: InspectTimeSeriesSummaryRequest,
    ) -> dict[str, Any]:
        """Return the public projection owned by the run's actual Recipe."""

        canonical, node, manifest = self._read_node_snapshot(request)
        run_root = self.project_root / "runs" / request.owner_run_id
        return {
            **canonical,
            "node": _bounded_node(node),
            **project_time_series_result(run_root, manifest, node.get("id")),
        }

    def inspect_repeated_measures_recipe(
        self,
        request: InspectRepeatedMeasuresRecipeRequest,
    ) -> dict[str, Any]:
        """Return only the sealed, read-only LMM explanation/recovery view."""

        canonical, node, manifest = self._read_node_snapshot(request)
        neutral = {
            "proposal": None,
            "plan_diff": None,
            "explanation": "未提供可用于生成说明的受控 LMM 诊断。",
        }
        if manifest.get("requested_model_type") != "linear_mixed_effects":
            recipe = neutral
        else:
            from ..recipes.lmm_public_result_view import build_repeated_measures_recipe_from_run

            recipe = build_repeated_measures_recipe_from_run(
                self.project_root / "runs", request.owner_run_id
            )
        return {
            **canonical,
            "node": _bounded_node(node),
            "repeated_measures_recipe": recipe,
            "omitted_sections": ["raw_model_results", "persistence_capability"],
        }

