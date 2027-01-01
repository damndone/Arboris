"""linearmodels models built from plain float columns instead of through formulaic."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd

from ..contracts.model.term_names import require_unique_terms
from .fit_support import refuse_out_of_range
from .ols_contract import _linearmodels_term


def formula_free_columns(data: pd.DataFrame, columns: Sequence[str]) -> bool:
    """Distinct float64 columns with identifier names: formulaic's matrices are the columns."""
    return len(set(columns)) == len(columns) and all(
        column.isidentifier() and column in data.columns and data[column].dtype == np.float64
        for column in columns)


def panel_formula(y: str, regressors: Sequence[str], *, entity_effects: bool, time_effects: bool) -> str:
    terms = ["1", *[_linearmodels_term(column) for column in regressors]]
    terms += ["EntityEffects"] * entity_effects + ["TimeEffects"] * time_effects
    return f"{_linearmodels_term(y)} ~ {' + '.join(terms)}"


def panel_ols_model(panel_module: Any, data: pd.DataFrame, *, y: str, regressors: Sequence[str],
                    entity_effects: bool, time_effects: bool) -> Any:
    """The model ``PanelOLS.from_formula(panel_formula(...), data)`` builds.

    For float64 columns with identifier names, formulaic's model matrices are those columns of
    ``PanelData(data).dataframe`` plus an ``Intercept`` of ones, byte for byte (checked on the
    1M-row DID, event-study and panel inputs and in tests/test_panel_design.py). Building them
    directly gives PanelOLS the same matrices without formulaic's materialized copy of the data,
    which stayed in reference cycles until a full collection (about 300 MiB per 1M-row fit,
    2026-11-09 footprint diagnostics). Any other column goes through the formula.
    """
    from linearmodels.panel.data import PanelData

    require_unique_terms(["Intercept", *dict.fromkeys(regressors)])
    formula = panel_formula(y, regressors, entity_effects=entity_effects, time_effects=time_effects)
    try:
        if not formula_free_columns(data, [y, *regressors]):
            return panel_module.PanelOLS.from_formula(formula, data=data)
        frame = PanelData(data, convert_dummies=False, copy=False).dataframe
        exog = frame[list(regressors)]
        exog.insert(0, "Intercept", np.ones(len(frame)))
        model = panel_module.PanelOLS(frame[[y]], exog, entity_effects=entity_effects, time_effects=time_effects)
        model.formula = formula
        return model
    except ValueError as exc:
        if "exog does not have full column rank" not in str(exc):
            raise
        refuse_out_of_range(data, regressors)
        columns = _dependent_terms(data, formula, regressors)
        raise ValueError(
            f"PANEL_RANK_DEFICIENT: check for redundant regressors among {', '.join(columns)}. "
            "Use distinct treatment and control columns and remove linear combinations."
        ) from None


def _dependent_terms(data, formula, regressors):
    from linearmodels.panel.model import PanelFormulaParser
    from scipy.linalg import null_space

    try:
        response, design = PanelFormulaParser(formula, data, context={}).data
        x = design.loc[response.notna().all(axis=1)].dropna()
        matrix = x.to_numpy(dtype=float)
        precision = np.finfo(float).eps * max(matrix.shape)
        kernel = null_space(np.linalg.qr(matrix, mode="r"), rcond=precision)
        involved = np.any(abs(kernel) > precision, axis=1)
        columns = [str(name).strip("`") for name in x.columns[involved] if name != "Intercept"]
        if columns:
            return columns
    except (ValueError, TypeError, KeyError, np.linalg.LinAlgError):
        pass
    return list(regressors)
