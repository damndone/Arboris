"""Method advice from the current source's bounded, server-verified metadata."""
from __future__ import annotations

import re
from collections.abc import Mapping

from ..canonical import sha256_canonical
from .methods import PANEL_DID_DISCOVERY, STAGGERED_DID_COMPARISON, candidate

_OUTCOME_FAMILIES = {"continuous": ("ols",), "binary": ("logit", "probit"),
                     "count": ("poisson", "negative_binomial"), "ordinal": ("ordinal_logit",),
                     "nominal": ("multinomial_logit",)}
_FAMILY_GROUPS = {"glm:binomial": "logit", "glm:poisson": "poisson", "glm:negative_binomial": "negative_binomial",
                  "ols_robust": "ols", "ols_clustered": "ols", "ols_hac": "ols"}
_SOURCE = ("run_id", "node_ref", "artifact_id", "sha256")
_TIMING_ROLES = {"common": ("did_treat_col", "did_post_col"), "staggered": ("did_cohort_col",),
                 "switching": ("did_status_col",)}
_RIGHT_SKEW = 1.0
_TIMING_FAMILIES = {"common": ("did",), "staggered": ("cs_did", "sa_did"), "switching": ("dcdh",)}


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _text(value, limit=120):
    return isinstance(value, str) and bool(value.strip()) and value.isprintable() and len(value.encode("utf-8")) <= limit


def _source(facts):
    raw = _mapping(facts.get("source"))
    if all(_text(raw.get(key)) for key in _SOURCE) and re.fullmatch(r"[0-9a-f]{64}", raw["sha256"]):
        return {key: raw[key] for key in _SOURCE}
    return {}


def _usable_column(column):
    return (column is not None and column.get("missing_rate") != 1
            and (column.get("unique_count") is None or
                 type(column["unique_count"]) is int and column["unique_count"] >= 2))


def _distinct(columns, names):
    return all(_text(name) and _usable_column(columns.get(name)) for name in names) and len(set(names)) == len(names)


def _is_indicator(column):
    return column and column.get("unique_count") == 2


def _numeric_storage(column):
    return re.fullmatch(r"(?:(?:u?int|float)(?:8|16|32|64)|double|bool(?:ean)?)(?:\[pyarrow\])?",
                        str(column.get("dtype", "")), re.IGNORECASE) is not None


def _check_numeric_roles(columns, names, confirm):
    pending = [name for name in names if not _numeric_storage(columns[name])]
    if pending:
        confirm.append("Before fitting, verify numeric conversion locally for " + ", ".join(pending)
                       + ". Numeric strings can be used directly.")


def _possible_event(column):
    if not column or column.get("missing_rate") == 1:
        return False
    count = column.get("unique_count")
    return count is None or (type(count) is int and count >= 1 and (count <= 2 or not _numeric_storage(column)))


def _two_period_comparison(design, columns, outcome, rows, panel):
    if (design.get("comparison_intent") != "two_group_two_period_did" or panel
            or design.get("kind") not in (None, "cross_section", "repeated_cross_section")
            or design.get("outcome_type") not in (None, "continuous")
            or design.get("outcome_column", outcome) != outcome
            or design.get("treatment_timing") not in (None, "common")
            or any(key in design for key in ("iv_endog", "iv_instruments", "event_col", "duration_col",
                                              "subject_id", "group", "did_cohort_col", "did_status_col"))
            or type(rows) is not int or rows < 4):
        return False
    indicators = sum(_is_indicator(column) and _usable_column(column) for column in columns.values())
    measures = [columns.get(outcome)] if _text(outcome) else columns.values()
    return indicators >= 2 and any(
        _usable_column(column) and type(column.get("unique_count")) is int and column["unique_count"] > 2
        and re.fullmatch(r"(?:u?int|float)(?:8|16|32|64)", str(column.get("dtype")), re.IGNORECASE)
        for column in measures
    )


def _design_families(design, columns, outcome, panel, basis, confirm):
    """A declared but incomplete study design needs clarification before a primary fit."""
    families = []
    designs = 0
    measurement = design.get("outcome_type")
    linear_response = measurement in ("continuous", "binary", "count")
    timing = design.get("treatment_timing")
    requested_twfe = design.get("requested_family") == "did"
    if requested_twfe or timing is not None or any(key in design for roles in _TIMING_ROLES.values() for key in roles):
        designs += 1
        keys = _TIMING_ROLES.get(timing) if isinstance(timing, str) else None
        names = [design.get(key) for key in keys] if keys else []
        if (linear_response and names and panel and _distinct(columns, [outcome, *panel, *names])
                and (timing == "staggered" or all(_is_indicator(columns[name]) for name in names))):
            families.extend(_TIMING_FAMILIES[timing])
            basis["treatment_timing"] = timing
            basis.update(zip(keys, names))
            level = design.get("assignment_col", basis.get("cluster_col"))
            if _distinct(columns, [level, outcome, *names, panel[1]]):
                confirm.append(f"Was treatment assigned by {level}? If so, consider clustering standard errors by "
                               f"{level}. Check the independent units in each arm.")
            if timing == "staggered":
                confirm.append(STAGGERED_DID_COMPARISON)
        elif requested_twfe and timing is None and panel and linear_response:
            confirm.append(PANEL_DID_DISCOVERY)
        else:
            confirm.append("Verify panel keys, outcome coding, treatment timing and eligibility of comparison units.")
    if design.get("requested_family") == "iv_2sls" or "iv_endog" in design or "iv_instruments" in design:
        designs += 1
        endog, instruments = design.get("iv_endog"), design.get("iv_instruments")
        if (linear_response and isinstance(endog, (list, tuple)) and isinstance(instruments, (list, tuple))
                and 0 < len(endog) <= len(instruments) <= len(columns)
                and _distinct(columns, [outcome, *endog, *instruments])):
            families.append("iv_2sls")
            _check_numeric_roles(columns, [outcome, *endog, *instruments], confirm)
            basis["iv_endog"], basis["iv_instruments"] = list(endog), list(instruments)
        else:
            confirm.append("Verify a numeric estimand, distinct endogenous regressors and enough excluded instruments.")
    if "event_col" in design or "duration_col" in design:
        designs += 1
        event = design.get("event_col")
        if (measurement in ("continuous", "count") and design.get("duration_col") == outcome
                and _text(event) and event != outcome and _possible_event(columns.get(event))):
            families.append("survival_cox")
            basis.update(duration_col=outcome, event_col=event)
            _check_numeric_roles(columns, [outcome], confirm)
            flag = columns[event]
            if not (_is_indicator(flag) and str(flag.get("dtype")).lower() in {"bool", "boolean", "bool[pyarrow]"}):
                confirm.append(f"Before fitting, tabulate {event} locally. Its nonmissing event codes must "
                               "convert to 0/1 with at least one event on the fitting sample.")
        else:
            confirm.append("Bind the requested elapsed duration and a separate event indicator convertible to 0/1 with at least one event.")
    if "subject_id" in design or "group" in design:
        designs += 1
        subject, time, group = design.get("subject_id"), design.get("time_col"), design.get("group")
        if (measurement == "continuous" and panel == (subject, time)
                and _distinct(columns, [outcome, subject, time, group])):
            families.append("linear_mixed_effects")
            basis.update(subject_id=subject, time_col=time, group=group)
        else:
            confirm.append("Confirm distinct subject, visit and study-group roles for the continuous repeated outcome.")
    if designs > 1:
        confirm.append("Several study designs are declared. Choose the estimand and justify which design answers it.")
    if families and linear_response and measurement != "continuous" and (timing or "iv_endog" in design):
        confirm.append("Confirm the additive mean-effect scale for this non-continuous outcome.")
    return designs > 0, families


def advise_design(facts: Mapping) -> dict:
    """Project an already admitted facts packet. No raw data or model results are accessed."""
    facts = _mapping(facts)
    dataset = _mapping(facts.get("dataset"))
    design = _mapping(facts.get("design"))
    source = _source(facts)
    model = _mapping(facts.get("model"))
    outcome = model.get("outcome")
    items = dataset.get("columns")
    columns = {}
    if isinstance(items, (list, tuple)):
        columns = {item["name"]: item for item in items if isinstance(item, Mapping) and _text(item.get("name"))}
    confirm = []
    basis = {}
    result = {"schema": "workbench.design_advisor.v1", "source": source,
              "outcome": outcome if _text(outcome) and outcome in columns else None,
              "basis": basis, "candidates": [], "needs_confirmation": confirm}
    if not source:
        confirm.append("Bind the analysis to a registered data source.")
        return result
    if _two_period_comparison(design, columns, outcome, dataset.get("row_count"), facts.get("panel")):
        result["playbook_id"] = "two_group_two_period"
        confirm.append(
            "Use user-stated roles and levels (outcome, group, period, control, treated, pre, post). If a role or level meaning is ambiguous, ask one focused question. Check that all four cells have "
            "nonmissing support on the same complete cases. Four aggregate means give only a descriptive contrast. "
            "For unit-level data write operation.multi_step changes.steps: statistical.explore summarize (selected_columns, "
            "group_by, group_values), data.feature_recipe for the interaction and model.genesis OLS with intercept and "
            "both main effects. The interaction equals treated minus control "
            "changes in unweighted means. One pre-period cannot test parallel trends. Check composition and sampling; "
            "one city or assignment unit per arm precludes reliable cluster inference."
        )
        return result
    if (not result["outcome"] or not _usable_column(columns.get(outcome))
            or type(dataset.get("row_count")) is not int or dataset["row_count"] < 2):
        confirm.append("Identify a measured outcome with usable variation in the selected source.")
        return result
    measurement = design.get("outcome_type")
    if (design.get("outcome_column", outcome) != outcome or
            measurement == "binary" and not _is_indicator(columns[outcome])):
        confirm.append("Reconcile the outcome measurement with the selected column and its observed levels.")
        return result
    cluster = design.get("cluster_col")
    clustered = _text(cluster) and cluster != outcome and _usable_column(columns.get(cluster))
    if cluster is not None and not clustered:
        confirm.append("Verify the cluster identifier and the independent units of the design.")
    hints = design.get("candidate_instruments")
    if (isinstance(hints, (tuple, list)) and any(_text(name) and name in columns for name in hints)
            and "iv_instruments" not in design):
        confirm.append("Confirm the proposed instrument roles and substantive exclusion restriction.")
    kind = design.get("kind")
    pair = _mapping(facts.get("panel"))
    panel = (pair.get("entity_col"), pair.get("time_col"))
    if kind not in ("panel", None) or not _distinct(columns, [outcome, *panel]):
        panel = ()
    if kind in ("panel", "time_series", "cross_section", "repeated_cross_section", "unknown_mixed"):
        basis["kind"] = kind
    if isinstance(measurement, str) and measurement in _OUTCOME_FAMILIES:
        basis["outcome_type"] = measurement
    if panel:
        basis["entity_col"], basis["time_col"] = panel
    if clustered:
        basis["cluster_col"] = cluster
    specified, families = _design_families(design, columns, outcome, panel, basis, confirm)
    origin = "design" if specified else "structure"
    if not specified:
        if kind == "unknown_mixed" or kind == "panel" and not panel:
            confirm.append("Verify repeated units and unique unit-period keys before choosing a design.")
        elif kind == "time_series":
            if _distinct(columns, [outcome, design.get("time_col")]) and measurement == "continuous":
                basis["time_col"] = design["time_col"]
                families = ["time_series.ets", "time_series.arma_garch"]
                confirm.append("Distinguish a mean forecast from conditional volatility or a time-indexed regression.")
            else:
                confirm.append("Verify the ordered time axis and outcome measurement.")
        elif isinstance(measurement, str) and measurement in _OUTCOME_FAMILIES:
            families = ["panel_ols"] if panel and measurement == "continuous" else list(_OUTCOME_FAMILIES[measurement])
            origin = "structure" if families == ["panel_ols"] else "outcome_type"
            if kind == "repeated_cross_section":
                confirm.append("Distinguish changing sample composition across periods from a within-unit estimand.")
            if panel and measurement != "continuous":
                confirm.append("Select the marginal or unit-specific estimand and account for repeated outcomes.")
        else:
            confirm.append("Confirm the outcome measurement level; the seed model does not establish it.")
    if measurement == "continuous" and families:
        _scale_and_distribution(facts, design, outcome, families, basis, confirm)
    if families:
        basis["candidates_from"] = "design" if "estimand_scope" in basis else origin
    result["candidates"] = [candidate(family, clustered=clustered) for family in families]
    return result


def _scale_and_distribution(facts, design, outcome, families, basis, confirm):
    """Outcome shape and a distributional estimand refine the continuous-outcome advice."""
    shape = _mapping(facts.get("outcome_shape"))
    skewness = shape.get("skewness")
    if (shape.get("column") == outcome and shape.get("strictly_positive") is True
            and type(skewness) in (int, float) and skewness >= _RIGHT_SKEW):
        basis["outcome_scale"] = "strictly_positive_right_skewed"
        confirm.append(
            f"{outcome} is strictly positive and right-skewed (sample skewness {skewness}). Choose the effect scale "
            "before the primary fit: a proportional or percentage effect (a return, growth rate or elasticity) is "
            f"the slope on log({outcome}), derived with data.feature_recipe recipe_operation_id=log; an additive "
            "effect uses the level. State the chosen scale and report the other as a sensitivity check.")
    if design.get("estimand_scope") == "outcome_distribution" and "quantile_regression" not in families:
        families.append("quantile_regression")
        basis["estimand_scope"] = "outcome_distribution"
        confirm.append(
            f"The question asks whether the effect differs at low and high levels. If those are levels of {outcome} "
            "itself, fit quantile_regression on the full sample at the quantiles that answer it (model_options."
            "quantiles, for example [0.1, 0.25, 0.5, 0.75, 0.9]) with model_options.bootstrap_reps (for example 200), "
            "so Workbench compares adjacent quantile effects. Splitting or selecting the sample by the outcome itself "
            "biases each effect. Report the mean effect beside the quantile effects.")


def departs_from_advice(advice: Mapping, family: str) -> bool:
    """Whether a family fixed before fitting lies outside the advised candidates; a family whose variant is chosen
    at fit time is judged after the fit."""
    names = [item["family"] for item in advice.get("candidates", [])]
    fixed_before_fit = not any(key.startswith(family + ":") for key in _FAMILY_GROUPS)
    return (bool(names) and fixed_before_fit and _FAMILY_GROUPS.get(family, family) not in names
            and not _serves_default_outcome(advice, family))


def _serves_default_outcome(advice: Mapping, family: str) -> bool:
    """Advice that is only the outcome type's default family does not weigh design estimators: a family
    declared to serve that outcome type is no departure; one that does not serve it still is."""
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS

    basis = _mapping(advice.get("basis"))
    contract = MODEL_FAMILY_CONTRACTS.get(family) or MODEL_FAMILY_CONTRACTS.get(_FAMILY_GROUPS.get(family, family))
    return (basis.get("candidates_from") == "outcome_type" and contract is not None
            and basis.get("outcome_type") in contract.serves_outcome_types)


def assess_method_choice(advice: Mapping, family: str, *, reason: str | None = None) -> dict:
    """Bind the actual requested family and model's reason to server-generated advice for the ledger."""
    if (advice.get("schema") != "workbench.design_advisor.v1" or not _source(advice)
            or not _text(family) or not re.fullmatch(r"[a-z][a-z0-9_.:]*", family) or family == "auto"):
        raise ValueError("A method choice must name the selected family and its source-bound advice.")
    if reason is not None and (not isinstance(reason, str) or len(reason) > 1000 or
                               any(not c.isprintable() and c not in "\n\r\t" for c in reason)):
        raise ValueError("Give a method choice reason of at most 1000 characters.")
    names = [item["family"] for item in advice["candidates"]]
    if not names:
        status = "no_recommendation"
    elif _FAMILY_GROUPS.get(family, family) in names:
        status = "recommended"
    elif _serves_default_outcome(advice, family):
        status = "outcome_type_served"
    else:
        status = "override"
    if status == "override" and not (reason and reason.strip()):
        raise ValueError("Explain why the selected model family answers the question better than the design candidates.")
    return {"advice_schema": advice["schema"], "source": _source(advice), "outcome": advice["outcome"],
            "advice_sha256": sha256_canonical(advice),
            "candidate_families": names, "family": family, "status": status, "reason": reason.strip() if reason else None}
