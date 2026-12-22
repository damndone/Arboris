"""Multivariate pack adapters (PCA, EFA, reliability, clustering, correspondence, discriminant, MANOVA)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import cache
from types import MappingProxyType
from typing import cast

import pandas as pd

from .base import (
    P7PackAdapterError, Request, Result, _binding_columns, _option, _request_parts, _require_columns,
    execute_frame_pack, frame_call,
)

_COMPLETE_CASE = "complete_case_v1"
_DIMENSIONS = 2
_PCA_MATRIX = "correlation"
_PCA_SELECTION = "all"


def execute_multivariate(frame: pd.DataFrame | None, request: Request) -> Result:
    return execute_frame_pack(frame, request, "multivariate", _multivariate_calls())


def _multivariate_missing_policy(options: Mapping[str, object]) -> str:
    return str(_option(options, "missing_policy", _COMPLETE_CASE))


def _correspondence_table(frame, bindings):
    from workbench.engine.packs.multivariate.correspondence import MAX_CA_CATEGORIES
    from .base import count_table

    return count_table(frame, bindings, MAX_CA_CATEGORIES)


def validate_multivariate_inputs(frame, request):
    from workbench.engine.packs.multivariate import clustering, common, correspondence, discriminant, manova, pca

    op, roles, options = _request_parts(request)
    _require_columns(frame, roles)
    policy = _multivariate_missing_policy(options)
    if op == "multivariate.discriminant":
        discriminant.prepare_supervised(frame, roles["features"], roles["target"])
    elif op == "multivariate.manova":
        manova.prepare_frame(frame, roles["responses"], roles["factors"], roles.get("covariates", []), policy, 0)
    elif op == "multivariate.correspondence":
        table = _correspondence_table(frame, roles)
        correspondence.validate_contingency_values(table)
        correspondence.validate_dimensions(int(options.get("n_dimensions", _DIMENSIONS)), maximum_rank=min(table.shape) - 1)
    elif op == "multivariate.mca":
        _, n, _, labels, *_ = correspondence.prepare_mca(frame, columns=roles["columns"], missing_policy=policy)
        correspondence.validate_dimensions(int(options.get("n_dimensions", _DIMENSIONS)), maximum_rank=min(n, len(labels)) - 1)
    else:
        _, _, values = common.check_numeric_frame(frame, roles["columns"], missing_policy=policy)
        if op == "multivariate.pca":
            pca.validate_component_selection(
                component_selection=options.get("component_selection", _PCA_SELECTION),
                n_components=options.get("n_components"), variance_threshold=options.get("variance_threshold"),
                n_variables=values.shape[1], matrix=options.get("matrix", _PCA_MATRIX),
            )
        elif op == "multivariate.clustering":
            clustering.validate_seed(_option(options, "algorithm"), options.get("random_state"))
            clustering.validate_selection(selection=_option(options, "selection"), n_clusters=options.get("n_clusters"),
                                           candidate_ks=options.get("candidate_ks"), n_observations=len(values))


def _execute_multivariate_correspondence(
    _operation_id, source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.multivariate import fit_correspondence

    table = _correspondence_table(source, bindings)
    return fit_correspondence(table, n_dimensions=int(_option(options, "n_dimensions", _DIMENSIONS)))


def _execute_multivariate_manova(
    _operation_id, source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.multivariate import fit_manova

    interaction_terms = _option(options, "interaction_terms")
    if not isinstance(interaction_terms, Sequence) or isinstance(interaction_terms, (str, bytes)):
        raise P7PackAdapterError("multivariate interaction_terms must be an array")
    return fit_manova(
        source,
        response_columns=_binding_columns(bindings, "responses"),
        factor_columns=_binding_columns(bindings, "factors"),
        covariate_columns=(
            _binding_columns(bindings, "covariates") if "covariates" in bindings else ()
        ),
        interaction_terms=cast(Sequence[Sequence[str]], interaction_terms),
        intercept=bool(_option(options, "intercept")),
        missing_policy=str(_option(options, "missing_policy")),
        max_retained_positions=int(_option(options, "max_retained_positions", 500)),
    )


@cache
def _multivariate_calls():
    from workbench.engine.packs import multivariate as pack

    return MappingProxyType({
        "multivariate.pca": frame_call(
            pack.fit_pca, matrix=_PCA_MATRIX, component_selection=_PCA_SELECTION, n_components=None,
            variance_threshold=None, missing_policy=_COMPLETE_CASE, include_scores=False, max_score_rows=100,
        ),
        "multivariate.efa": frame_call(pack.fit_efa, missing_policy=_COMPLETE_CASE),
        "multivariate.cronbach_alpha": frame_call(
            pack.cronbach_alpha, {"columns": "items"}, reverse_scored=None, reverse_bounds=None,
            missing_policy=_COMPLETE_CASE,
        ),
        "multivariate.clustering": frame_call(
            pack.fit_clustering, n_clusters=None, candidate_ks=None, random_state=None, linkage="ward",
            metric="euclidean", max_iter=300, tol=0.0001, include_assignments=False,
            max_assignment_rows=500, missing_policy=_COMPLETE_CASE,
        ),
        "multivariate.correspondence": _execute_multivariate_correspondence,
        "multivariate.mca": frame_call(pack.fit_mca, n_dimensions=_DIMENSIONS, missing_policy=_COMPLETE_CASE),
        "multivariate.discriminant": frame_call(
            pack.fit_discriminant, priors=None, test_size=None, random_state=None, include_predictions=False,
            max_prediction_rows=500, missing_policy=_COMPLETE_CASE,
        ),
        "multivariate.manova": _execute_multivariate_manova,
    })
