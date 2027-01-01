"""Sampling-design preconditions: check them, then ask.

SPSS and Stata will run an analysis whose assumptions are plainly violated and
say nothing about it -- noticing is left to the user. That is not a gap in those
tools so much as a limit of what a command-driven interface can do. Something
that can read the data can notice on the user's behalf, and this is where the
AI-native claim in the positioning document has to pay for itself.

The red line is absolute and is what keeps this useful rather than obnoxious:

    ask     "region looks like it could be a stratum variable; if the sample was
             stratified, the standard errors here are understated"
    never   "you should declare a stratified design"
    never   "your conclusion does not hold"

Every number is computed here and stored. An Agent quotes these values; it does
not recompute them and does not paraphrase them into new ones. A figure produced
by a language model is not evidence, however plausible it reads.

Assignment follows the same rule. A two-valued treatment that is constant within each unit
of a candidate level (a declared assignment column, a possible PSU, or an undeclared *_id
column) is compatible with assignment at that level, not proof of it: the finding asks whether
treatment was assigned by that level and names it for clustering, with the unit count as its
evidence.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import partial
from typing import Any

import pandas as pd

from .cleaning import as_outcome, as_predictor
from .column_types import LOSSY, version_in_force
from .data_v2 import (
    all_finite, borrow_design_columns, bounded_distinct_count, complete_case_count, complete_case_mask,
    group_variation, numeric_group_sizes,
)

#: A stratum or PSU column is coarse relative to the sample. Beyond this share of
#: distinct values it is an identifier, not a design variable.
_MAX_DISTINCT_SHARE = 0.5
#: Below this, a column is more likely a binary covariate than a design stratum.
_MIN_LEVELS = 3
#: A design effect materially above 1 is worth mentioning; 1.05 is not.
_DEFF_THRESHOLD = 1.2
#: A weight this many times the median means a few rows dominate the estimate.
_WEIGHT_RATIO_THRESHOLD = 10.0

_DESIGN_NAME_HINTS = (
    "stratum", "strata", "psu", "cluster", "region", "district", "block",
    "segment", "ward", "county", "province", "school", "village",
)


def _looks_like_design_column(name: str) -> bool:
    lowered = name.lower()
    return any(hint in lowered for hint in _DESIGN_NAME_HINTS)


def _nests_within(
    frame: pd.DataFrame, child: str, candidates: Mapping[str, tuple[int, int, int]],
) -> str | None:
    """The column `child` sits inside, if any -- the shape of stratum/PSU.

    A PSU nested in a stratum is the structural signature of a multistage
    design, and it is a fact about the data rather than a guess about intent.
    """
    child_levels = candidates[child][0]
    parents = [parent for parent, (levels, _, _) in candidates.items() if levels < child_levels]
    if parents:
        grouped = frame.groupby(child, observed=True)
        for parent in parents:
            if bool((grouped[parent].nunique() == 1).all()):
                return parent
    return None


def collect_design_findings(
    frame: pd.DataFrame,
    *,
    declared: Mapping[str, Any] | None = None,
    survey_design: Mapping[str, Any] | None = None,
    weight_column: str | None = None,
    modelled_columns: Sequence[str] = (),
    rows_before_cleaning: int | None = None,
) -> list[dict[str, Any]]:
    """Facts worth a question, each carrying the numbers behind it."""
    declared = dict(declared or {})
    findings: list[dict[str, Any]] = []

    design_declared = bool(
        str(declared.get("survey_strata_col") or "").strip()
        or str(declared.get("survey_psu_col") or "").strip()
    )

    possible = [] if design_declared else _undeclared_design_findings(frame, modelled_columns)
    level = declared.get("assignment_col")
    treatment = declared.get("treatment_column") or declared.get("did_treat_col")
    levels = [level] if level else [entry["column"] for entry in possible]
    if not level and not design_declared:
        levels.extend(c for c in frame if str(c).lower().endswith("_id") and c not in levels and c not in modelled_columns)
    if levels:
        predictors = [treatment] if treatment else modelled_columns[1:]
        findings.extend(_assignment_findings(frame, levels, predictors))
    findings.extend(possible)

    if survey_design:
        findings.extend(_design_effect_findings(survey_design))
        # The analysis sample is the rows complete on every modelled column:
        # listwise deletion at estimation drops rows just as cleaning would.
        present = [column for column in modelled_columns if column in frame.columns]
        if present and frame.columns.is_unique and frame.columns.nlevels == 1:
            rows_analysed = complete_case_count([frame[column] for column in present])
        else:
            rows_analysed = int(frame[present].notna().all(axis=1).sum()) if present else len(frame)
        findings.extend(
            _filtered_data_findings(rows_analysed, rows_before_cleaning)
        )

    if weight_column and weight_column in frame.columns:
        findings.extend(_weight_findings(frame, weight_column))

    return findings


def _assignment_findings(frame, levels, predictors):
    """A constant indicator within units is compatible with group assignment, not proof of it."""
    indicators = [c for c in predictors if c in frame and bounded_distinct_count(frame[c]) == 2 and not frame[c].hasnans]
    if not indicators:
        return
    for level in levels:
        if level not in frame or frame[level].hasnans:
            continue
        for name in indicators:
            if name == level:
                continue
            profile = group_variation(frame[level], frame[name], sort=False)
            if profile is None:
                grouped = frame.groupby(level, observed=True, sort=False)[name]
                variation = grouped.nunique()
                units, varies = len(variation), (variation > 1).any()
            else:
                units, varies = len(profile[0]), profile[3].any()
            if varies or not 2 <= units < len(frame):
                continue
            arms = grouped.first() if profile is None else frame[name].iloc[profile[1]]
            counts = sorted(int(value) for value in arms.value_counts(sort=False) if value)
            if len(counts) != 2 or sum(counts) != units:
                continue
            yield {
                "kind": "possible_group_assignment", "column": str(level),
                "evidence": {"indicator": str(name), "units": units, "units_per_arm": counts,
                             "rows": len(frame), "within_unit_changes": 0},
                "message": f"{name} is constant within each {level}. Was treatment assigned by {level}? "
                           f"The two arms have {counts[0]} and {counts[1]} distinct units. "
                           f"If so, consider clustering standard errors by {level}. "
                           + ("An arm with one unit provides no within-arm replication. Verify the design before inference."
                              if counts[0] == 1 else "Verify that these units are independent before relying on inference."),
            }


def _undeclared_design_findings(
    frame: pd.DataFrame, modelled_columns: Sequence[str]
) -> list[dict[str, Any]]:
    modelled = set(modelled_columns)
    limit = max(_MIN_LEVELS, int(len(frame) * _MAX_DISTINCT_SHARE))
    candidates = {}
    for column in frame.columns:
        # A column already in the model is being used as a covariate; raising it
        # as a possible stratum would be second-guessing a stated choice.
        if column in modelled or not _looks_like_design_column(str(column)):
            continue
        sizes = numeric_group_sizes(frame[column], max_groups=limit)
        if sizes == ():
            continue
        levels = sizes[0] if sizes is not None else int(frame[column].nunique())
        if not _MIN_LEVELS <= levels <= limit:
            continue
        if sizes is None:
            counts = frame.groupby(column, observed=True).size()
            sizes = levels, int(counts.min()), int(counts.max())
        candidates[column] = sizes

    findings: list[dict[str, Any]] = []
    for column, (levels, smallest, largest) in candidates.items():
        nests = _nests_within(frame, column, candidates)
        findings.append(
            {
                "kind": "possible_undeclared_design",
                "column": str(column),
                "evidence": {
                    "n_distinct": levels,
                    "rows_per_level": {"min": smallest, "max": largest},
                    "nests_within": nests,
                },
                "message": _undeclared_message(str(column), nests),
            }
        )
    return findings


def _undeclared_message(column: str, nests: str | None) -> str:
    if nests:
        return (
            f"Each value of {column} falls inside a single {nests}, the shape a "
            f"primary sampling unit takes within a stratum. This run treated the "
            f"data as a simple random sample. If it came from a multistage design, "
            f"declaring {nests} as the stratum and {column} as the PSU would change "
            "the standard errors."
        )
    return (
        f"{column} was not used in the model and takes a small number of repeated "
        "values, the shape of a stratum variable. This run treated the data as a "
        "simple random sample. If the sample was stratified on it, the standard "
        "errors here are narrower than the design implies."
    )


def _design_effect_findings(survey_design: Mapping[str, Any]) -> list[dict[str, Any]]:
    deff = survey_design.get("design_effect")
    n_eff = survey_design.get("effective_sample_size")
    n_obs = survey_design.get("n_obs")
    if deff is None or n_eff is None or float(deff) < _DEFF_THRESHOLD:
        return []
    return [
        {
            "kind": "design_effect",
            "column": None,
            "evidence": {
                # Carried verbatim so nothing downstream has to re-derive them:
                # a recomputed n_eff would disagree with the result panel.
                "design_effect": deff,
                "effective_sample_size": n_eff,
                "n_obs": n_obs,
            },
            "message": (
                f"The design effect is {float(deff):.2f}: these {int(n_obs)} "
                f"observations carry about as much information as "
                f"{int(round(float(n_eff)))} would under simple random sampling. "
                "That bears on how much weight the intervals can take."
            ),
        }
    ]


def _weight_findings(frame: pd.DataFrame, weight_column: str) -> list[dict[str, Any]]:
    weights = pd.to_numeric(frame[weight_column], errors="coerce").dropna()
    weights = weights[weights > 0]
    if weights.empty:
        return []
    median = float(weights.median())
    maximum = float(weights.max())
    if median <= 0 or maximum / median < _WEIGHT_RATIO_THRESHOLD:
        return []

    share = float(weights[weights >= median * _WEIGHT_RATIO_THRESHOLD].count()) / len(weights)
    return [
        {
            "kind": "extreme_weights",
            "column": weight_column,
            "evidence": {
                "max": maximum,
                "median": median,
                "min": float(weights.min()),
                "max_over_median": maximum / median,
                "share_at_or_above_threshold": share,
            },
            "message": (
                f"The largest weight in {weight_column} is {maximum / median:.0f} times "
                f"the median, and {share:.1%} of rows sit at that level or above. A few "
                "observations therefore carry much of the estimate. Whether that "
                "reflects the sample design or a problem in how the weights were "
                "built is worth a look."
            ),
        }
    ]


def build_precheck(findings: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "contract": "workbench.design_precheck.v1",
        "schema_version": 1,
        "findings": [dict(finding) for finding in findings],
        "note": (
            "Every figure here was computed by the engine. These are observations "
            "and questions, not conclusions; the reading of them is the user's."
        ),
    }


def _filtered_data_findings(
    rows_analysed: int, rows_before: int | None
) -> list[dict[str, Any]]:
    """A design declared over data that lost rows before it was applied.

    Not a refusal -- dropping incomplete rows is ordinary and usually right. But the design names the population the *original* frame was
    drawn from, and the analysis sample no longer is that frame. Weights still
    sum to the population total, so nothing in the output shows the gap.
    """
    if rows_before is None or rows_before <= rows_analysed:
        return []
    dropped = rows_before - rows_analysed
    return [
        {
            "kind": "design_over_filtered_data",
            "column": None,
            "evidence": {
                "rows_before": int(rows_before),
                "rows_analysed": int(rows_analysed),
                "rows_dropped": int(dropped),
                "share_dropped": dropped / rows_before,
            },
            "message": (
                f"{dropped} of {rows_before} rows were removed before the model ran, "
                f"leaving {rows_analysed}. The declared design describes the sample "
                "as originally drawn, so the weights still refer to the full "
                "population while the analysis covers a subset of it. Whether that "
                "gap matters depends on why the rows went."
            ),
        }
    ]


def check_model_bindings(frame, spec):
    """Check declared input roles without fitting or inferring a changed sample."""
    from .contracts.model.family import model_family_contract

    if spec.get("by_group") or spec.get("multiple_imputations"):
        return
    contract = model_family_contract(spec["model_family"])
    if contract.preflight_inputs:
        contract.preflight_inputs(frame, spec)
    fields = contract.fixed_effect_fields
    if not fields:
        return contract
    names = dict.fromkeys(name for branch in spec["branches"] for name in branch.get("predictors", ()))
    columns = [name for name in names if name in frame and frame[name].dtype.kind in "iuf"]
    if not columns or frame.empty:
        return contract
    for field in fields:
        key = spec.get(field)
        if not key or key not in frame or frame[key].hasnans:
            continue
        profile = group_variation(frame[key], *(frame[name] for name in columns), sort=False)
        if profile is None:
            changed = frame.groupby(key, observed=True, sort=False)[columns].nunique(dropna=False).gt(1).any()
        else:
            changed = profile[3].any(axis=1)
        for name, varies in zip(columns, changed):
            if not varies and frame[name].nunique() > 1:
                raise ValueError(
                    f"Predictor {name!r} is absorbed by fixed effects for {key!r}. "
                    "It has no within-group variation. Clustering standard errors alone does not require "
                    "fixed effects. Confirm the intended specification before changing it."
                )
    return contract


def _numeric_sample(frame, outcome, predictors, coerce, *, materialize=False):
    columns = list(dict.fromkeys([outcome, *predictors]))
    selected = coerce(borrow_design_columns(frame, columns), outcome, predictors)
    keep = complete_case_mask(selected)
    if not keep.any():
        raise ValueError("There are no complete rows for the declared outcome and predictors.")
    complete = keep.all()
    for _, column in selected.select_dtypes(include="number").items():
        values = column.to_numpy(dtype=float, na_value=float("nan"), copy=False)
        if not all_finite(values if complete else values[keep]):
            raise ValueError("The complete input rows contain nonfinite numeric values.")
    if materialize:
        return selected if complete else selected.iloc[keep]


def assess_model_inputs(frame, spec, *, coerce, prepare_iv) -> str | None:
    """Use the family's declared sample and role validators, without executing an estimator."""
    from .model_terms import expand_branch_terms

    contract = check_model_bindings(frame, spec)
    if contract is None:
        return None
    if contract.preflight_inputs:
        return "The model's input preparation accepted the declared roles and rows. Execution permissions still apply."
    fields = contract.context_spec_fields
    panel_design = "did_mode" in fields or "cohort_col" in fields
    instrument_design = {"iv_endog", "iv_instruments"}.issubset(contract.required_column_lists)
    numeric_design = contract.result_shape == "coefficient_intervals" and "continuous" in contract.serves_outcome_types
    if not (contract.validate_branch_frame or panel_design or instrument_design or numeric_design):
        return None
    for branch in spec["branches"]:
        branch_frame, predictors, _ = expand_branch_terms(frame, branch)
        outcome = branch["outcome"]
        if contract.validate_branch_frame is not None:
            contract.validate_branch_frame(branch_frame, {**branch, "model_options": spec.get("model_options") or {}})
        elif panel_design:
            from .engine.did_spec import validate_did_spec

            params = contract.build_model_params(spec, branch, predictors, contract.default_covariance)
            validate_did_spec(branch_frame, mode=params["did_mode"], entity=params["entity_col"],
                              time=params["time_col"], y=outcome, cohort=params.get("did_cohort_col"),
                              treat=params.get("did_treat_col"), post=params.get("did_post_col"),
                              status=params.get("did_status_col"))
            _numeric_sample(branch_frame, outcome, predictors, coerce)
        elif instrument_design:
            from .engine.iv_spec import validate_iv_spec

            endog, instruments = spec["iv_endog"], spec["iv_instruments"]
            validate_iv_spec(y=outcome, exog=predictors, endog=endog, instruments=instruments)
            design = [*predictors, *endog, *instruments]
            if len(design) > 64 or len(branch_frame) > 20_000:
                return None
            rows = _numeric_sample(branch_frame, outcome, design, coerce, materialize=True)
            if not prepare_iv(rows, outcome, predictors, endog, instruments):
                return None
        else:
            _numeric_sample(branch_frame, outcome, predictors, coerce)
    if contract.validate_branch_frame is not None:
        return "The model family's input validator accepted the bound branch data."
    if instrument_design:
        return "The reference IV input constructor accepted the complete rows and instrument design."
    if panel_design:
        return "The DID input validator accepted the unit-period and treatment declarations."
    return "The bound branch data has a numeric outcome and usable rows for its declared predictors."


def coerce_model_columns(frame, outcome, predictors):
    """Match frozen fit input semantics on a borrowed design without writing to the data source."""
    for index, name in enumerate((outcome, *predictors)):
        if index and name not in frame:
            continue
        column = frame[name]
        if pd.api.types.is_numeric_dtype(column):
            continue
        if version_in_force() != LOSSY:
            frame[name] = as_predictor(column) if index else as_outcome(column)
            continue
        numeric = pd.to_numeric(column, errors="coerce")
        if not index and numeric.isna().all():
            cleaned = column.astype(str).str.replace(r"[$,€£¥\s%]", "", regex=True)
            numeric = pd.to_numeric(cleaned, errors="coerce")
            if numeric.isna().all():
                raise ValueError(
                    f"Column '{outcome}' is non-numeric and could not be converted. "
                    "Check that the correct sheet, column, and transpose setting are selected."
                )
        if not index or numeric.notna().any():
            frame[name] = numeric
    return frame


def prepare_iv_inputs(rows, outcome, predictors, endog, instruments):
    """Ask the reference IV constructor to validate the same complete-case design without fitting."""
    for name in (outcome, *predictors, *endog, *instruments):
        if (name not in rows or not pd.api.types.is_numeric_dtype(rows[name])
                or pd.api.types.is_bool_dtype(rows[name])):
            return False
    try:
        from linearmodels.iv import IV2SLS
    except ImportError:
        return False
    intercept = pd.Series(1.0, index=rows.index, name="Intercept")
    exog = pd.concat([intercept, rows[list(predictors)]], axis=1)
    IV2SLS(rows[outcome], exog, rows[list(endog)], rows[list(instruments)])
    return True


check_model_inputs = partial(assess_model_inputs, coerce=coerce_model_columns, prepare_iv=prepare_iv_inputs)
