"""Fixed, committed diagnostic inputs for R00. All model calls use the product workflow."""
from __future__ import annotations


def model(source, family, y="y", x=("x1", "x2"), **options):
    return {"source": "tests/fixtures/" + source,
            "kwargs": {"mode": "auto", "model_type": family, "y": y, "x": list(x), **options}}


FAMILIES = "v186_families/families.csv"
BINARY = "admission/glm_binomial/data.csv"
COUNT = "admission/glm_poisson/data.csv"
PANEL = "admission/panel_ols/data.csv"
CASES = {
    "ols-io": model(FAMILIES, "ols"),
    "wls": model("survey_fpc_v1811/design.csv", "ols", analysis_weight="weight"),
    "panel": model(PANEL, "panel_ols", entity_col="g", time_col="time"),
    "iv": model("admission/iv_2sls/data.csv", "iv_2sls", x=["x1"], iv_endog=["xe"], iv_instruments=["z"]),
    "did": model("admission/did/data.csv", "did", x=[], entity_col="g", time_col="time",
                 did_mode="cohort", did_cohort_col="first_treat"),
    "cs-did": model("cs_did/panel.csv", "cs_did", x=[], entity_col="unit", time_col="period",
                    did_mode="cohort", did_cohort_col="first_treat"),
    "sa-did": model("sa_did/panel_balanced.csv", "sa_did", x=[], entity_col="id", time_col="year",
                    did_mode="cohort", did_cohort_col="cohort"),
    "dcdh": model("dcdh/panel_nonabsorbing.csv", "dcdh", x=[], entity_col="id", time_col="year",
                  did_treatment_path="d"),
    "cox": model(FAMILIES, "survival_cox", y="duration", model_options={"event_column": "event"}),
    "ordinal": model(FAMILIES, "ordinal_logit", y="rating", x=["x1", "x2", "grp"],
                     model_options={"outcome_order": ["low", "mid", "high"]}),
    "multinomial": model(FAMILIES, "multinomial_logit", y="choice", x=["x1", "x2", "grp"],
                         model_options={"base_category": "a"}),
    "quantile": model(FAMILIES, "quantile_regression", model_options={"quantiles": [.25, .5, .75]}),
    "logit": model(BINARY, "logit"), "probit": model(BINARY, "probit"),
    "poisson": model(COUNT, "poisson"),
    "negative-binomial": model("count_models/reference-v3/nb2.csv", "negative_binomial"),
    "glm-binomial": model(BINARY, "glm:binomial"), "glm-poisson": model(COUNT, "glm:poisson"),
    "glm-negative-binomial": model("admission/glm_negative_binomial/data.csv", "glm:negative_binomial",
                                   model_options={"alpha": 1.}),
    "anova": model("anova/anova.csv", "anova", y="score", x=["factor_a", "factor_b"],
                   model_options={"categorical": ["factor_a", "factor_b"],
                                  "interactions": [["factor_a", "factor_b"]], "sums_of_squares": 2}),
    "survey": model("survey_fpc_v1811/design.csv", "ols", sampling_weight="weight",
                    survey_strata_col="stratum", survey_psu_col="psu", survey_fpc_col="population_fpc"),
}


def tabular_operations(project, run_id):
    """Exercise public readers, transformations and registered exporters on the actual fixed table."""
    from workbench.data_operation_registry import get_data_operation
    from workbench.services.data_export import export_dataset
    from workbench.services.dataset_view import dataset_page, load_dataset
    from workbench.statistical_exploration import ExplorationSpec, execute_exploration

    dataset_page(project, run_id, "stage:raw", offset=0, limit=30, sort_by="y", descending=True)
    _, frame = load_dataset(project, run_id, "stage:raw")
    execute_exploration(frame, ExplorationSpec("summarize_detail", ("y", "x1", "x2")))
    execute_exploration(frame, ExplorationSpec("tabulate", ("grp",)))
    results = {}
    specs = {
        "subset": {"columns": ["y", "x1"], "filters": [{"column": "y", "op": "gt", "value": 0}]},
        "recode": {"column": "x1", "output": "band", "rules": [{"from": {"low": -2, "high": 0}, "to": 1},
                                                                {"from": "else", "to": 2}]},
        "dedupe": {"columns": ["grp"], "keep": "first"},
        "reshape": {"direction": "wide_to_long", "id_columns": ["y"], "value_columns": ["x1", "x2"],
                    "var_name": "regressor", "value_name": "value"},
    }
    for name, spec in specs.items():
        result = get_data_operation(name).run(frame, spec)
        results[name] = {"rows": len(result), "columns": len(result.columns)}
    left = frame[["x1", "y"]]
    right = frame[["x1", "grp"]]
    joined = get_data_operation("merge").run(left, {"keys": ["x1"], "how": "left"}, right)
    results["merge"] = {"rows": len(joined), "columns": len(joined.columns)}
    for fmt in ("csv", "dta"):
        export_dataset(project, run_id, "stage:raw", {"format": fmt})
    return results
