from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .artifacts import read_json, read_model_result_without_sample_rows
from .column_types import version_facts
from .contracts.model.presentation import coefficient_cell, comparison_probability, parameter_key, parameter_label, parameter_roles, reported_label, sample_metadata, tail_fields
from .contracts.model.result_versions import LEGACY_POLICY, ResultVersionError, ResultVersions, VERSION_FIELDS, VERSIONS_KEY, method_facts
from .formula_terms import categorical_level, interaction_factors, public_term
from .narrative.render import render_template


DEFAULT_SIGNIFICANCE_LEVELS: dict[str, float] = {
    "***": 0.01,
    "**": 0.05,
    "*": 0.1,
}


def additive_count_terms(terms):
    """A unit slope may only be read for a plain column unaffected by other terms."""
    names = {term for term in terms if isinstance(term, str) and term.isidentifier()}
    related = {name for term in terms if isinstance(term, str) and not term.isidentifier()
               for name in re.findall(r"\w+", term)}
    return names - related - {"Intercept", "const", "_cons"}


def _count_ratio_view(model):
    receipt = model.get(VERSIONS_KEY)
    if (not isinstance(receipt, Mapping) or receipt.get("inference_policy_version") in (None, LEGACY_POLICY)
            or model.get("confidence_level") not in (None, .95, 95)):
        return {}
    try:
        ResultVersions.for_result(receipt, model)
    except ResultVersionError:
        return {}
    ratios, coefficients = model.get("irr"), model.get("coefficients")
    if not isinstance(ratios, Mapping) or not isinstance(coefficients, Mapping):
        return {}
    validated = {}
    terms = additive_count_terms(coefficients)
    for term, cell in coefficients.items():
        if term not in terms or not isinstance(ratios.get(term), Mapping) or not isinstance(cell, Mapping):
            continue
        if cell.get("source_id") != f"model_results.{model['model_id']}.coefficients.{term}":
            continue
        logs = [cell.get(key) for key in ("estimate", "ci_lower", "ci_upper")]
        se = cell.get("std_error")
        if (any(type(v) not in (int, float) or not math.isfinite(v) for v in [*logs, se])
                or se < 0 or not logs[1] <= logs[0] <= logs[2]):
            continue
        radius = 1.959963984540054 * se
        if not all(math.isclose(bound, expected, rel_tol=1e-12, abs_tol=1e-14)
                   for bound, expected in zip(logs[1:], (logs[0] - radius, logs[0] + radius))):
            continue
        try:
            irr = [math.exp(v) for v in logs]
            percentages = [100 * math.expm1(v) for v in logs]
        except OverflowError:
            continue
        if min(irr) <= 0 or not all(math.isfinite(v) for v in percentages):
            continue
        validated[term] = dict(zip(("estimate", "lower", "upper", "percent_change", "percent_lower", "percent_upper"),
                                   [*irr, *percentages]))
    return validated


_FIT_FIELDS = (
    "nobs", "nobs_basis", "n_rows", "covariance", "covariance_estimator", "confidence_level",
    "requested_engine_version", "numerical_engine_version", "inference_policy_version",
)


def fit_settings(result: Mapping[str, Any]) -> dict[str, Any]:
    """Project recorded settings without deriving missing inference choices from a family name."""
    evidence = [part for part in (result, result.get("inference_config"), result.get("covariance_evidence"))
                if isinstance(part, Mapping)]
    settings = {}
    nobs = result.get("nobs")
    if type(nobs) in (int, float) and nobs > 0 and (type(nobs) is int or nobs.is_integer()):
        settings["nobs"] = nobs
    settings.update(sample_metadata(result))
    for key in ("covariance", "covariance_estimator", "confidence_level"):
        values = [part[key] for part in evidence if part.get(key) is not None]
        if key == "confidence_level":
            if not all(type(v) in (int, float) and (0 < v < 1 or 1 < v < 100) for v in values):
                continue
            values = [v if v < 1 else v / 100 for v in values]
        elif not all(isinstance(v, str) and 0 < len(v) <= 128 and v.isprintable() for v in values):
            continue
        if values and all(v == values[0] for v in values):
            settings[key] = values[0]
    receipt = result.get(VERSIONS_KEY)
    if receipt is None and "numerical_engine_version" in result:
        receipt = {key: result[key] for key in VERSION_FIELDS if key in result}
    if receipt is not None:
        try:
            versions = ResultVersions.for_result(receipt, result).as_dict()
        except ResultVersionError:
            return settings
        settings.update(versions)
    settings.update(method_facts(result))
    if "fit_policy_version" in result:
        settings["fit_policy_version"] = result["fit_policy_version"]
    return settings


def _estimate_comparison(first, second):
    def recorded(cell):
        value = cell.get("estimate") if isinstance(cell, Mapping) else None
        return type(value) is int or (type(value) is float and math.isfinite(value))

    if not recorded(first) or not recorded(second):
        return None
    a, b = first["estimate"], second["estimate"]
    direction = "higher" if b > a else "lower" if b < a else "equal"
    size = "larger" if abs(b) > abs(a) else "smaller" if abs(b) < abs(a) else "equal"
    signs = ("opposite signs" if a < 0 < b or b < 0 < a else "both zero" if a == b == 0
             else "one zero" if a == 0 or b == 0 else "same sign")
    return f"Model 2 vs Model 1 · {direction} estimate, {size} absolute value, {signs}"


def _compare_columns(models, rows):
    if len(models) != 2:
        return
    (first_id, first), (second_id, second) = models
    if not all(isinstance(first.get(key), str) and first[key] for key in ("y_column", "model_type")):
        return
    if any(first.get(key) != second.get(key) for key in (
            "y_column", "model_type", "kernel_family", "link", "estimand", "scale", "outcome_transform")):
        return
    for row in rows:
        cells = row["models"]
        comparison = _estimate_comparison(cells.get(str(first_id)), cells.get(str(second_id)))
        if comparison:
            row["comparison"] = comparison


def build_regression_table(
    model_results: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    variable_labels: Mapping[str, Any] | None = None,
    significance_levels: Mapping[str, float] | None = None,
    value_labels: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project multiple model packets into a side-by-side report table.

    This is a report projection only: coefficient values and provenance fields
    are copied as-is, while the significance marker is derived from the packet's
    p-value using the explicitly supplied (or default) cutoffs.
    """

    from .term_labels import TermLabeler

    labeler = TermLabeler(variable_labels=variable_labels, value_labels=value_labels)
    cutoffs = dict(significance_levels or DEFAULT_SIGNIFICANCE_LEVELS)
    ordered_cutoffs = sorted(
        ((str(marker), float(cutoff)) for marker, cutoff in cutoffs.items()),
        key=lambda item: item[1],
    )

    model_views: list[dict[str, Any]] = []
    first_fit: dict[tuple[str, ...], int] = {}
    first_inference: dict[tuple[str, ...], int] = {}
    rows_by_term: dict[tuple[str, str], dict[str, Any]] = {}
    identities = set()
    for model_id, model_result in model_results:
        model_key = str(model_id)
        if not model_key or model_key in identities:
            raise ValueError("Report columns require distinct registered result references.")
        identities.add(model_key)
        model_views.append(
            {
                "id": model_key,
                "label": _group_label(
                    model_result.get("model_label") or reported_label(model_result) or model_result.get("model_type") or model_key,
                    model_result.get("by_group"),
                ),
                "model_type": model_result.get("model_type"),
                **fit_settings(model_result),
                "r_squared": model_result.get("r_squared"),
                "adjusted_r_squared": model_result.get("r_squared_adj"),
                **({"pseudo_r2": model_result["pseudo_r2"]} if model_result.get("pseudo_r2") is not None else {}),
                # The terms every standard error in this column is conditional
                # on. A table pasted into a paper without them reports a
                # precision the analysis did not have.
                "survey_design": _design_summary(model_result.get("survey_design")),
                "multiple_imputation": model_result.get("multiple_imputation"),
                "by_group": model_result.get("by_group"),
            }
        )
        column = model_views[-1]
        column["outcome"] = model_result.get("y_column")
        level = column.get("confidence_level")
        if level is not None:
            column["confidence_label"] = f"{level * 100:g}% CI"
        fit = tuple(model_result.get(key) for key in (
            "dataset_snapshot_fingerprint", "analysis_sample_fingerprint", "point_estimation_fingerprint",
        ))
        inference_id = model_result.get("inference_config_fingerprint")
        if all(isinstance(part, str) and part for part in (*fit, inference_id)):
            position = len(model_views)
            fit_position = first_fit.setdefault(fit, position)
            inference_position = first_inference.setdefault((*fit, inference_id), position)
            if inference_position != position:
                column["same_settings_as"] = inference_position
            elif fit_position != position:
                column["same_fit_as"] = fit_position
        count_ratios = _count_ratio_view(model_result)
        if count_ratios:
            model_views[-1]["count_ratios"] = count_ratios
        coefficients = model_result.get("coefficients", {})
        if not isinstance(coefficients, Mapping):
            continue
        roles = parameter_roles(model_result, comparison=len(model_results) > 1)
        for term_number, (term, values) in enumerate(coefficients.items(), start=1):
            if not isinstance(values, Mapping):
                continue
            term_key = str(term)
            role = roles.get(term, "")
            row = rows_by_term.setdefault(
                parameter_key(term_key, role, model_result),
                {
                    "term": term_key,
                    "label": parameter_label(labeler.label(term_key) if role in ("", "slope") else term_key, role, model_result),
                    "models": {},
                },
            )
            cell = coefficient_cell(model_result, term, values)
            if role:
                cell["parameter_role"] = role
            if cell.get("source_id"):
                cell["report_source_anchor"] = f"coefficient-{len(model_views)}-{term_number}"
            cell["significance"] = _regression_significance_marker(
                comparison_probability(values), ordered_cutoffs
            )
            row["models"][model_key] = cell

    from .econometrics.criteria import criteria_comparison

    _compare_columns(model_results, rows_by_term.values())
    return {
        "payload_schema": "workbench.regression-table",
        "schema_version": 1,
        "models": model_views,
        **criteria_comparison([model for _, model in model_results]),
        "rows": [
            {
                **row,
                "models": {
                    model["id"]: row["models"].get(model["id"])
                    for model in model_views
                },
            }
            for row in rows_by_term.values()
        ],
        "significance": {
            "cutoffs": {marker: cutoff for marker, cutoff in ordered_cutoffs},
            "legend": "; ".join(
                f"{marker} p < {cutoff:g}" for marker, cutoff in ordered_cutoffs
            ),
        },
    }


def _regression_significance_marker(
    p_value: Any,
    ordered_cutoffs: Sequence[tuple[str, float]],
) -> str:
    try:
        parsed = float(p_value)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(parsed):
        return ""
    for marker, cutoff in ordered_cutoffs:
        if parsed < cutoff:
            return marker
    return ""


def _export_fields(model):
    recorded = ("r_squared", "adjusted_r_squared", "pseudo_r2", "method_version", "method_notice", "always_treated_excluded",
                "fit_policy_version")
    return (*_FIT_FIELDS, *(key for key in recorded if model.get(key) is not None))


def coefficient_export_rows(table: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for model in table["models"]:
        model_id = model["id"]
        settings = {field: model.get(field) for field in _export_fields(model)}
        for term in table["rows"]:
            cell = term["models"].get(model_id)
            if cell is None:
                continue
            values = {k: v for k, v in cell.items() if k not in {"report_source_anchor", "significance"}}
            rows.append({**values, **settings, "model_id": model_id, "term": term["term"],
                         "comparison": term.get("comparison")})
    return rows


def regression_table_export_rows(
    regression_table: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Flatten the side-by-side packet into scalar-friendly XLSX rows."""

    if not isinstance(regression_table, Mapping):
        return []
    raw_models = regression_table.get("models", [])
    models = [model for model in raw_models if isinstance(model, Mapping)]
    raw_rows = regression_table.get("rows", [])
    export_rows: list[dict[str, Any]] = []
    for row in raw_rows:
        if not isinstance(row, Mapping):
            continue
        export_row: dict[str, Any] = {
            "term": row.get("term", ""),
            "label": row.get("label", row.get("term", "")),
        }
        if row.get("comparison"):
            export_row["comparison"] = row["comparison"]
        cells = row.get("models", {})
        for model in models:
            model_id = str(model.get("id", ""))
            if model.get("survey_design"):
                export_row[f"{model_id} survey design"] = model["survey_design"]
            for key in _export_fields(model):
                export_row[f"{model_id} {key}"] = model.get(key)
            cell = cells.get(model_id) if isinstance(cells, Mapping) else None
            for field in (
                "estimate",
                "std_error",
                "confidence_interval",
                "ci_lower",
                "ci_upper",
                "p_value",
                "p_value_display",
                *(("log_p_value",) if isinstance(cell, Mapping) and "log_p_value" in cell else ()),
                "significance",
                "source_id",
            ):
                export_row[f"{model_id} {field}"] = (
                    cell.get(field) if isinstance(cell, Mapping) else None
                )
        export_rows.append(export_row)
    return export_rows


def marginal_effect_table(result, source, model_source):
    """Use the verified response-scale estimates unchanged across report formats."""
    rows = [[item["variable"], item["estimate"], item["std_error"], *item["ci"],
             item.get("statistic"), tail_fields(item).get("p_value_display", item.get("p_value"))]
            for item in result["effects"]]
    distribution = result["distribution"]
    if result["df"] is not None:
        distribution += f"({result['df']:g})"
    target = result.get("prediction_target")
    notes = [
        f"Model {result['model_id']} in run {result['model_run_id']}.",
        f"N = {result['nobs']}. Effects on the response scale. {100 * result['level']:.6g}% confidence intervals.",
        f"{distribution} reference distribution with {result.get('covariance_estimator') or 'unspecified'} covariance.",
    ]
    if target:
        notes.append(f"Prediction target is {target}.")
    return {
        "kind": "margins", "source": source, "model_source": model_source,
        "title": "Average marginal effects" if result["at"] == "average" else "Marginal effects at the predictor means",
        "columns": ["Variable", "Estimate", "SE", "CI lower", "CI upper", "Statistic", "p-value"],
        "rows": rows, "notes": notes,
    }


def logit_main_effects(terms, predictors):
    """Recognize plain main effects and treatment contrasts in the fitted design."""
    declared = set(predictors)
    if not declared:
        return {}
    effects = {}
    for term in terms:
        if term in {"Intercept", "const", "_cons"}:
            continue
        if len(interaction_factors(term)) > 1:
            return {}
        contrast = categorical_level(term)
        column, level = contrast if contrast else (public_term(term), None)
        if column not in declared:
            return {}
        effects[term] = (column, level)
    return effects


def build_report_view_model(
    summary: dict[str, Any],
    run_root: Path,
    *,
    descriptive_stats: list[dict[str, Any]] | None = None,
    statistical_tests: dict[str, Any] | None = None,
    statistical_evidence: dict[str, Any] | None = None,
    regression_table: dict[str, Any] | None = None,
    exploration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    diagnostics = summary.get("diagnostics", {})

    def _render_issues(issues: list[dict]) -> list[dict]:
        result: list[dict] = []
        for issue in issues:
            tk = issue.get("template_key", "")
            params = issue.get("template_params", {})
            if tk:
                try:
                    text = render_template(tk, params)
                except (KeyError, ValueError):
                    text = issue.get("message", "")
            else:
                text = issue.get("message", "")
            result.append({
                "text": text,
                "code": issue.get("code", ""),
                "severity": issue.get("severity", ""),
                "variables": issue.get("variables", []),
            })
        return result

    coeff_rows = summary.get("coefficients_summary", {}).get("rows", [])
    identity = summary.get("model_identity", {})
    is_logit = identity.get("model_family") == "logit"
    effects = logit_main_effects((row.get("variable", "") for row in coeff_rows),
                                 identity.get("x_variables") or []) if is_logit else {}
    coeff_views: list[dict] = []
    for row in coeff_rows:
        guide = row.get("interpretation_guide", "standard")
        tk = row.get("template_key", "")
        # Guardrail: categorical/dummy variables must not use continuous templates
        if guide == "categorical_levels_vs_reference":
            tk = "coef_categorical"
        elif tk in ("coef_continuous_association",) and row.get("level"):
            # Has a level → likely categorical, don't use continuous text
            tk = "coef_categorical"
        if row.get("interpretation_text"):
            text = row["interpretation_text"]
            if guide == "warn_joint":
                text += " Interpret this term jointly with its related predictor."
        elif is_logit:
            term = row.get("variable", "")
            estimate = _format_estimate(row.get("estimate"))
            column, level = effects.get(term, (None, None))
            if level is not None:
                text = (f"At the same values of the other predictors, {column} = {level} differs from "
                        f"the fitted reference category by {estimate} in log-odds.")
            elif column is not None and tk == "coef_continuous_association":
                text = (f"Holding the other predictors fixed, a one-unit increase in {column} "
                        f"is associated with a change of {estimate} in log-odds.")
            else:
                text = f"The fitted coefficient for {term} on the log-odds scale is {estimate}."
            if guide == "warn_joint":
                text += " Interpret this term jointly with its related predictor."
        elif tk:
            try:
                text = render_template(tk, {
                    "variable": row.get("display_name", row.get("variable", "")),
                    "estimate": _format_estimate(row.get("estimate")),
                    "p_label": row.get("significance_label", "not reported"),
                    "y": summary.get("model_identity", {}).get("y_variable", "y"),
                    "level": row.get("level", ""),
                    "reference": "1",
                })
            except (KeyError, ValueError):
                text = row.get("message", "")
        else:
            text = ""
        coeff_views.append({
            "text": text,
            "variable": row.get("variable", ""),
            "interpretation_guide": guide,
        })

    nc = summary.get("narrative_contract", {})
    has_treatment = nc.get("constraints", {}).get("must_not_interpret_treatment_independently", False)
    if has_treatment:
        try:
            causal_text = render_template("causal_caution_with_treatment", {})
        except (KeyError, ValueError):
            causal_text = ""
    else:
        try:
            causal_text = render_template("causal_caution_default", {})
        except (KeyError, ValueError):
            causal_text = ""

    ds = descriptive_stats if descriptive_stats is not None else _load_if_exists(run_root / "staged" / "data_profile.json")
    st = statistical_tests if statistical_tests is not None else _load_if_exists(run_root / "staged" / "statistical_test_summaries.json")

    model_diag: dict[str, Any] = {}
    diag_dir = run_root / "model_results"
    if diag_dir.is_dir():
        for path in sorted(diag_dir.glob("diagnostics_*.json")):
            try:
                data = read_json(path)
                if isinstance(data, dict):
                    model_diag[path.stem] = data
            except Exception:
                pass

    critical_errors = _render_issues(diagnostics.get("blockers", []))
    if exploration is not None and exploration.get("status") != "completed":
        # Report text is read by whoever ran the workflow, so it must describe
        # the workflow, not the exercise this feature was first built for.
        critical_errors.append(
            {
                "text": (
                    "The statistical workflow did not complete; "
                    "the final report is blocked."
                ),
                "code": "WORKFLOW_INCOMPLETE",
                "severity": "BLOCKER",
                "variables": [],
            }
        )

    versions = {}
    if regression_table and (run_root / "run_inputs.json").is_file():
        receipts = read_json(run_root / "run_inputs.json").get(VERSIONS_KEY, {})
        if not isinstance(receipts, dict):
            raise ValueError("RESULT_VERSIONS_INVALID: model receipts must be an object.")
        for model in regression_table["models"]:
            model_id = model["id"]
            if model_id in receipts:
                receipt = ResultVersions.from_dict(receipts[model_id], model_id=model_id).as_dict()
                if any(key in model and model[key] != value for key, value in receipt.items()):
                    raise ValueError("RESULT_VERSIONS_INVALID: the fit and run receipts disagree.")
                versions[model_id] = receipt

    return {
        "title": summary.get("model_identity", {}).get("model_label", "Econometrics Report"),
        "facts": _build_facts_list(summary) + version_facts(run_root) + _survey_design_facts(run_root),
        "critical_errors": critical_errors,
        "warnings": _render_issues(diagnostics.get("warnings", [])),
        "cautions": _render_issues(diagnostics.get("cautions", [])),
        "system_notes": _render_issues(diagnostics.get("info", [])),
        "coefficient_interpretations": coeff_views,
        "causal_caution": causal_text,
        "descriptive_stats": ds,
        "statistical_tests": st,
        "statistical_evidence": (
            statistical_evidence
            if statistical_evidence is not None
            else _load_if_exists(run_root / "statistical_tests" / "evidence.json")
        ),
        "regression_table": regression_table,
        "model_versions": versions,
        "model_family_evidence": summary.get("model_family_evidence"),
        "exploration": exploration,
        "model_diagnostics": model_diag,
        "model_quality": summary.get("model_quality"),
    }


def _build_facts_list(summary: dict[str, Any]) -> list[str]:
    mi = summary.get("model_identity", {})
    pp = summary.get("preprocessing", {})

    exposure_var = pp.get("exposure_variable")
    x_vars = mi.get("x_variables", [])
    display_x = [v for v in x_vars if v != exposure_var] if exposure_var else x_vars

    model_label = mi.get("model_label", "")
    if exposure_var:
        model_label = f"Poisson rate model with log({exposure_var}) as offset"

    facts = [
        f"Model: {model_label}",
        f"y = {mi.get('y_variable', '')};  X = {', '.join(display_x)}",
    ]
    if exposure_var:
        facts.append(f"Exposure/offset: log({exposure_var}), coefficient fixed at 1")
    facts.extend([
        f"Rows used: {mi.get('n_observations', 0)} · Columns: {pp.get('column_count_after_encoding', mi.get('n_predictors_after_encoding', 0) + 1)}",
        f"Dataset kind: {mi.get('dataset_kind', 'unknown')}",
    ])
    imputation = pp.get("imputation", {})
    if isinstance(imputation, dict) and imputation.get("method") == "mice" and imputation.get("status") == "completed":
        facts.append(_mice_imputation_fact(imputation))
    encoded = pp.get("categorical_encoded", [])
    if encoded:
        names = ", ".join(e["variable"] for e in encoded)
        facts.append(f"Categorical variable(s): {names} (dummy-coded in model)")
    return facts


def _group_label(label: str, by_group: Any) -> str:
    """A by-group result's column header says which group it is."""
    if isinstance(by_group, Mapping) and by_group.get("column"):
        return f"{label} [{by_group['column']} = {by_group.get('key')}]"
    return label


def _mice_imputation_fact(imputation: dict[str, Any]) -> str:
    columns = imputation.get("imputed_columns", [])
    columns_text = ", ".join(str(column) for column in columns) if columns else "none"
    persisted = imputation.get("persisted_datasets", 0)
    if persisted == 1:
        return (
            f"MICE imputation: one imputed dataset, fitted as if it were observed; imputed "
            f"columns: {columns_text}. Standard errors do not reflect the uncertainty of the "
            "imputation."
        )
    if imputation.get("pooled_estimates"):
        return (
            f"Multiple imputation (MICE): m = {persisted} imputed datasets; imputed columns: "
            f"{columns_text}. Each dataset was fitted separately and the estimates pooled by "
            "Rubin's rules with Barnard–Rubin degrees of freedom."
        )
    return (
        f"Multiple imputation (MICE): {persisted} imputed datasets; imputed columns: "
        f"{columns_text}; pooled estimates were not produced."
    )


def _format_estimate(estimate: Any) -> str:
    if estimate is None:
        return "N/A"
    try:
        return f"{float(estimate):+.4f}"
    except (ValueError, TypeError):
        return str(estimate)


def _load_if_exists(path: Path) -> Any | None:
    if path.is_file():
        try:
            return read_json(path)
        except Exception:
            return None
    return None


def _survey_design_facts(run_root: Path) -> list[str]:
    """State the design in the report, or say nothing at all.

    A design-based standard error that lives only in a JSON artifact leaves the
    report claiming a precision the analysis did not have -- and the report is
    where the number gets read. Appended to the facts rather than given its own
    section so it sits beside the sample size and the model label, which is
    where a reader looks for the terms an interval is conditional on.

    Nothing is emitted for a run without a declared design: a section present on
    every run stops carrying information.
    """
    for path in sorted((run_root / "model_results").glob("*.json")):
        if path.name.startswith("diagnostics_"):
            continue
        try:
            payload = read_model_result_without_sample_rows(path)
        except (OSError, ValueError):
            continue
        design = payload.get("survey_design") if isinstance(payload, dict) else None
        if not isinstance(design, dict):
            continue

        facts = [
            f"Design-based standard errors use {_design_variance(design)} over "
            f"{design.get('n_strata', 0)} strata and {design.get('n_psu', 0)} PSUs "
            f"(strata = {design.get('strata_column') or 'one'}, PSU = {design.get('psu_column') or 'observation'})",
            _design_df_fact(design),
        ]
        if design.get("weight_column"):
            facts.append(f"Survey weights from {design['weight_column']}.")
        if design.get("link"):
            information = " with observed information" if design.get("information") else ""
            facts.append(f"Survey fit v{payload['fit_policy_version']} uses the {design['link']} link{information}.")
        if payload.get("diagnostics_unavailable"):
            facts.append(payload["diagnostics_unavailable"])
        if isinstance(design.get("fpc"), dict):
            fpc = design["fpc"]
            facts.append(f"Finite population correction: single-stage {fpc.get('units')} "
                         f"from {fpc.get('column')}; each stratum uses its full-design sampling fraction.")
            for row in fpc.get("strata", []):
                facts.append(
                    f"FPC stratum {row['stratum']}: {row['sampled_psus']} sampled PSUs; "
                    f"sampling fraction {row['sampling_fraction']:.6g}; "
                    f"variance factor {row['variance_factor']:.6g}"
                    + (f"; population PSUs {row['population_psus']}" if "population_psus" in row else "")
                )
        deff = design.get("design_effect")
        n_eff = design.get("effective_sample_size")
        if design.get("equal_weights"):
            facts.append("Equal sampling weights.")
        if design.get("design_effect_unavailable"):
            facts.append(design["design_effect_unavailable"])
        if deff is not None and n_eff is not None:
            facts.append(
                f"Design effect {float(deff):.2f}; effective sample size "
                f"{float(n_eff):.1f} of {design.get('n_obs')} observations"
            )
        if design.get("subpopulation"):
            facts.append(
                f"Subpopulation: {design['subpopulation']} "
                "(taken on the full design, not by filtering the data first)"
            )
        return facts
    return []


def _design_variance(design: Mapping[str, Any]) -> str:
    """Name the variance method. A random one can only be repeated from its number of draws and its seed."""
    if design.get("replicate_seed") is None:
        if design.get("replicate_type") and design.get("replicates_attempted"):
            return f"{design['replicate_type']} ({design['replicates_attempted']:,} replicates)"
        return str(design.get("variance_method", "linearization"))
    return f"{design['replicate_type']} ({design['replicates_attempted']:,} replicates, seed {design['replicate_seed']})"


def _design_df_fact(design: Mapping[str, Any]) -> str:
    from .survey.design import recorded_df_convention

    convention, df = recorded_df_convention(design)
    if convention == "design":
        return (
            f"Coefficient tests and intervals use t({df}), the design degrees of freedom "
            "(PSUs minus strata, as in Stata svy), not the sample size"
        )
    return (
        f"Coefficient tests and intervals use t({df}): the design degrees of freedom "
        f"({design.get('degf')}) less the parameters plus one, as in R survey"
    )


def _design_summary(design: Any) -> str:
    """One cell's worth of design, or nothing.

    Compressed to a string rather than nested: this travels into XLSX, where a
    cell holds a scalar, and a reader scanning a pasted table needs the terms at
    a glance more than they need the full packet.
    """
    if not isinstance(design, Mapping):
        return ""
    from .survey.design import recorded_df_convention

    parts = [
        f"{_design_variance(design)} design-based SE",
        f"strata={design.get('strata_column')}",
        f"PSU={design.get('psu_column')}",
        f"degf={design.get('degf')}",
        "t df={1} ({0})".format(*recorded_df_convention(design)),
    ]
    if design.get("equal_weights"):
        parts.append("equal weights")
    if design.get("weight_column"):
        parts.append(f"weight={design['weight_column']}")
    if design.get("link"):
        parts.append(f"{design['link']} link")
    if design.get("subpopulation"):
        parts.append(f"subpopulation={design['subpopulation']}")
    deff = design.get("design_effect")
    if isinstance(design.get("fpc"), dict):
        parts.append(f"FPC={design['fpc'].get('column')} ({design['fpc'].get('units')}, single-stage)")
    if deff is not None:
        parts.append(f"DEFF={float(deff):.2f}")
    return "; ".join(parts)
