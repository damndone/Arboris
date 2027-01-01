"""The run submission request, declared once (V1812-CLI-FROM-CATALOG).

POST /runs builds its form signature from ``RUN_REQUEST_FIELDS`` and
``workbench run`` builds its options from it; both turn the submitted values
into the service's form with ``form_from_request`` and submit through
``services.run_service._submit_run``. A field added here reaches the API, the
generated frontend types and the command line together.

Standard library only: the command line imports this module at start-up.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

Encoding = Literal["text", "json_array", "comma", "json"]


@dataclass(frozen=True)
class RunField:
    """One submission field.

    ``default`` is the form default (``None`` = optional, sent only when
    given; ``required`` fields have none). ``many`` fields repeat on the
    command line and travel as ``encoding`` (a JSON array, or comma-joined).
    ``json`` fields hold a JSON document; the command line also reads one
    from ``@path``.
    """

    name: str
    help: str
    default: str | int | bool | None = ""
    required: bool = False
    many: bool = False
    encoding: Encoding = "text"
    cli_aliases: tuple[str, ...] = ()

    @property
    def annotation(self) -> Any:
        if isinstance(self.default, bool):
            return bool
        if isinstance(self.default, int):
            return int
        if self.default is None and not self.required:
            return str | None
        return str


RUN_REQUEST_FIELDS: tuple[RunField, ...] = (
    RunField("mode", "Pipeline mode.", "auto"),
    RunField("model_type", "Model type; `workbench models` lists them.", "auto"),
    RunField("y", "Outcome column.", None, required=True),
    RunField(
        "x", "Regressor column; repeat for several. Omit for zero-covariate DID families.",
        many=True, encoding="json_array",
    ),
    RunField("sheet_name", "Excel sheet or SQLite table to read."),
    RunField("transpose", "Read the sheet transposed: true | false.", "false"),
    RunField("imputation", "Missing-value imputation request (JSON)."),
    RunField("by_group", "Run the analysis separately by group (JSON)."),
    RunField("entity_col", "Panel entity (unit id) column, or the cluster column for clustered covariance."),
    RunField("time_col", "Panel time-period column."),
    RunField("covariance", "Covariance estimator: hc3 | robust (HC1) | clustered | unadjusted | hac. Default: hc3 for a new OLS "
             "analysis, the family's own default otherwise."),
    RunField("prediction_model_type", "Prediction model: prediction_lasso | prediction_ridge | prediction_random_forest."),
    RunField("prediction_cv_folds", "Cross-validation folds; 0 = engine default.", "0"),
    RunField("prediction_sampling_method", "Class-imbalance resampling: smote | oversample | undersample."),
    RunField("prediction_data_structure", "Prediction data structure: iid | grouped | temporal | panel.", None),
    RunField("prediction_entity_column", "Prediction panel entity column."),
    RunField("prediction_group_column", "Prediction group column."),
    RunField("prediction_time_column", "Prediction time column."),
    RunField("prediction_final_holdout_fraction", "Fraction of rows held out for the final evaluation.", None),
    RunField("prediction_shuffle", "Shuffle before splitting: true | false.", None),
    RunField("frequency_weight", "Frequency-weight column (Stata fweight)."),
    RunField("analysis_weight", "Analytic-weight column (Stata aweight)."),
    RunField("sampling_weight", "Sampling-weight column (Stata pweight)."),
    RunField("survey_strata_col", "Complex survey design: stratum column."),
    RunField("survey_psu_col", "Complex survey design: primary sampling unit column."),
    RunField("survey_fpc_col", "Complex survey design: finite population correction column."),
    RunField(
        "survey_replicate_weights", "Replicate weight column; repeat for several.",
        many=True, encoding="json_array", cli_aliases=("--survey-replicate-weight",),
    ),
    RunField("survey_replicate_type", "Replicate variance method: brr | jackknife | bootstrap | provided."),
    RunField("survey_lonely_psu", "Single-PSU stratum policy: fail | remove | adjust | average | certainty."),
    RunField("survey_weight_frame", "Panel weight semantics: cross_sectional | longitudinal."),
    RunField("survey_subpop", "Subpopulation expression evaluated on the full design."),
    RunField(
        "survey_df",
        "Coefficient test df under a survey design: design (default, #PSU - #strata) | design_minus_p (R survey).",
    ),
    RunField(
        "estimation_engine",
        "Estimation engine: reference (default; bit for bit) | fast (opt-in native engine; agrees with "
        "the reference within 1e-9 relative, covers IV 2SLS with robust or unadjusted covariance).",
    ),
    RunField("iv_endog", "Endogenous regressor; repeat for several.", many=True, encoding="json_array"),
    RunField("iv_instruments", "Instrument column; repeat for several.", many=True, encoding="json_array"),
    RunField("did_mode", "DID design: cohort | two_by_two | status. Default: cohort."),
    RunField("did_cohort_col", "Cohort (first-treatment period) column; required for mode cohort."),
    RunField("did_treat_col", "Treated-group dummy column; required for mode two_by_two."),
    RunField("did_post_col", "Post-period dummy column; required for mode two_by_two."),
    RunField("did_status_col", "Per-period treatment-status column; required for mode status."),
    RunField("did_treatment_path", "Treatment-path column for dCDH (non-absorbing/switching treatment)."),
    RunField("cs_control_group", "Callaway-Sant'Anna control group: never | not_yet. Default: never."),
    RunField("cs_est_method", "Callaway-Sant'Anna estimation method: dr | reg | ipw. Default: dr."),
    RunField("cs_base_period", "Callaway-Sant'Anna base period: varying | universal. Default: varying."),
    RunField("cs_cluster_var", "Cluster column for Callaway-Sant'Anna inference."),
    RunField("cs_anticipation", "Anticipation periods for Callaway-Sant'Anna.", 0),
    RunField("honest_did", "Run the Rambachan-Roth honest-DID sensitivity analysis (slow).", False),
    RunField("focal_x", "Focal regressor; repeat for several.", many=True, encoding="comma"),
    RunField("model_options", "Model options (JSON object); `workbench models MODEL` lists the fields.", "{}", encoding="json"),
    RunField("labels", "Variable and value labels (JSON object).", "{}", encoding="json"),
    RunField("statistical_tests", "Statistical tests to run with the model (JSON object).", "{}", encoding="json"),
)

FIELDS_BY_NAME: Mapping[str, RunField] = {field.name: field for field in RUN_REQUEST_FIELDS}


PREDICTION_FIELDS = tuple(k for k in FIELDS_BY_NAME if k.startswith("prediction_"))
PREDICTION_MODEL_TYPES = frozenset({"prediction_lasso", "prediction_ridge", "prediction_random_forest"})
DESIGN_FIELDS = tuple(k for k in FIELDS_BY_NAME if k.startswith("survey_") or k.endswith("_weight"))
TREATMENT_FIELDS = tuple(k for k in FIELDS_BY_NAME if k.startswith(("did_", "cs_")) and k != "cs_cluster_var")

_PLAIN_FIELDS = tuple(
    name for name, field in FIELDS_BY_NAME.items()
    if name not in {"by_group", "survey_df", "estimation_engine", "cs_anticipation", "honest_did"}
    and field.encoding != "json"
)
_WORKFLOW_OPTIONS = tuple(
    name for name in FIELDS_BY_NAME
    if name not in {"mode", "y", "x", "focal_x", "sheet_name", "transpose", "statistical_tests"}
)
_CONTEXT_KEYS = {
    "imputation": "imputation_request", "by_group": "by_group_request",
    "statistical_tests": "statistical_tests_request", "did_treatment_path": "dcdh_treatment_col",
}


def optional_bool(value: object) -> bool | None:
    """Decode a validated toggle before saving a form or selecting the calculation."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def workflow_options(bound, *, statistical_tests):
    """Only declared execution fields may cross from either Python entry point."""
    options = {name: bound[name] for name in _WORKFLOW_OPTIONS}
    options["honest_did"] = bool(optional_bool(options["honest_did"]))
    options["model_options_binding"] = bound["model_options_binding"]
    options["statistical_tests"] = statistical_tests
    return options


def stage_options(bound, *, statistical_tests):
    """Use one typed form for the pipeline context and lineage projection."""
    from .estimation_engine import stored_choice

    form = workflow_options(bound, statistical_tests=statistical_tests)
    for key in ("mode", "y", "x", "sheet_name", "transpose"):
        form[key] = bound[key]
    for key in ("iv_endog", "iv_instruments", "survey_replicate_weights"):
        form[key] = list(form[key] or ())
    for key in ("did_cohort_col", "did_treat_col", "did_post_col", "did_status_col", "did_treatment_path", "cs_cluster_var"):
        form[key] = form[key] or ""
    form["estimation_engine"] = stored_choice(form["estimation_engine"])
    artifacts = {"_" + _CONTEXT_KEYS.get(key, key): value for key, value in form.items()}
    form["x"] = list(form["x"])
    if not form["estimation_engine"]:
        form.pop("estimation_engine")
    if not any(form["labels"].values()):
        form.pop("labels")
    for key in ("by_group", "model_options_binding"):
        if form[key] is None:
            form.pop(key)
    from .lineage.run_inputs import read_run_inputs
    try:
        inputs = read_run_inputs(bound["run_root"])
        saved = inputs.get("form") or {}
    except FileNotFoundError:
        saved = {}
    from .contracts.model.result_versions import FIT_POLICY_KEY
    if FIT_POLICY_KEY in saved:
        form[FIT_POLICY_KEY] = saved[FIT_POLICY_KEY]
        artifacts["_submitted_settings"] = form
        artifacts["_covariance_explicit"] = (inputs.get("contract_summary") or {}).get("covariance_explicit", True)
    for name in ("focal_x", "primary_estimand"):
        if saved.get(name):
            form[name] = artifacts["_" + name] = saved[name]
    from .column_types import LOSSY, RECORD_KEY, version_in_force
    if version_in_force() != LOSSY:
        form[RECORD_KEY] = version_in_force()
    return artifacts, form


def parse_column_selector(raw: str, field: str = "x") -> list[str]:
    """Parse a column-selector form field.

    Accepts BOTH wire formats explicitly: comma-separated names (the historical
    `x` format the frontend sends) and a JSON string array (the format
    iv_endog/iv_instruments already use). A JSON array previously "worked" only
    because normalize_column_name stripped the brackets downstream, and `[]`
    turned into a bogus one-column request that blocked the run with
    `missing_columns: [""]`. An empty value is a legal empty selector so
    zero-covariate DID/CS families can be submitted over HTTP.

    Raises ValueError for malformed JSON or non-string entries; _submit_run
    callers convert that to a 422 before any run is created.
    """
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"{field} must be a comma-separated list or a JSON array of column names."
            ) from exc
        if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
            raise ValueError(f"{field} JSON array must contain only column-name strings.")
        return [item.strip() for item in parsed if item.strip()]
    return [part.strip() for part in text.split(",") if part.strip()]


def normalize_statistical_tests(request):
    if request is None:
        return None
    from .model_options import canonicalize_model_options
    return canonicalize_model_options(request)


def column_selector(columns):
    joined = ",".join(columns)
    if any("," in key for key in columns) or joined.lstrip().startswith("["):
        return json.dumps(columns)
    return joined


@dataclass(frozen=True)
class BoundRunModel:
    options: dict
    binding: dict | None
    covariance: str
    explicit: bool


def bind_run_model(model, covariance, options, *, check_cluster=True, new_analysis=None):
    """`new_analysis` holds the other fields of a request that is not a rerun; only
    such a request receives its family's default covariance. A sampling weight brings
    its own design variance, so nothing is written there."""
    from .contracts.model.execution_profile import (
        new_analysis_covariance, require_cluster_binding, resolve_request_covariance,
    )
    from .model_options import bind_new_model_options
    from .contracts.model.result_versions import fit_policy

    bound = bind_new_model_options(model, options)
    if check_cluster:
        require_cluster_binding(model, covariance)
    effective = resolve_request_covariance(model, covariance, bound.payload)
    if (new_analysis is not None and not str(effective or "").strip()
            and str(new_analysis.get("estimation_engine") or "v1") == "v1"
            and not new_analysis.get("sampling_weight") and new_analysis.get("mode") != "import"
            and (fit_policy() < 2 or not has_sampling_design(new_analysis))):
        effective = new_analysis_covariance(model) or effective
    if check_cluster and effective != covariance:
        require_cluster_binding(model, effective)
    return BoundRunModel(
        bound.payload, bound.binding.to_dict() if bound.binding else None, effective,
        bool(str(covariance or "").strip() or bound.payload.get("covariance")),
    )


def direct_submission(mode, y, x, options, covariance):
    """Preserve the legacy direct-run field order and wire encodings."""
    form = {
        "mode": mode, "model_type": options["model_type"], "covariance": covariance,
        "entity_col": options["entity_col"], "time_col": options["time_col"],
        "iv_endog": json.dumps(list(options["iv_endog"] or ())),
        "iv_instruments": json.dumps(list(options["iv_instruments"] or ())),
        "y": y, "x": column_selector(x),
        "imputation": json.dumps(options["imputation"]) if options["imputation"] is not None else "",
    }
    if options["by_group"] is not None:
        form["by_group"] = json.dumps(options["by_group"])
    for key in (*PREDICTION_FIELDS, *DESIGN_FIELDS, "estimation_engine"):
        if key not in {"survey_df", "estimation_engine"} or options[key]:
            form[key] = options[key]
    form["prediction_cv_folds"] = str(form["prediction_cv_folds"])
    form["survey_replicate_weights"] = json.dumps(list(form["survey_replicate_weights"] or ()))
    form.update((key, options[key]) for key in TREATMENT_FIELDS)
    form["cs_anticipation"] = str(form["cs_anticipation"])
    form["cs_cluster_var"] = options["cs_cluster_var"]
    form["honest_did"] = str(options["honest_did"]).lower()
    form["model_options"] = options["model_options"]
    if options["model_options_binding"] is not None:
        form["model_options_binding"] = options["model_options_binding"]
    for key in ("labels", "statistical_tests"):
        if options[key]:
            form[key] = options[key]
    return form


def execution_evidence(form, x, *, resolved, rerun_of=None, from_node=None, direct=False):
    from .contracts.model.execution_profile import request_contract_summary

    model = form.get("model_type", "auto")
    requested = str(resolved.covariance or "").strip().lower()
    roles = {"entity_col": form.get("entity_col", ""), "y": form.get("y", ""), "x": list(x)}
    confirmed = {"model_type": model, "covariance": requested or "robust", **roles, "model_options": form["model_options"]}
    executable = {**confirmed, "form": form, "rerun_of": rerun_of, "from_node": from_node}
    if form.get("model_options_binding") is not None:
        confirmed["model_options_binding"] = executable["model_options_binding"] = form["model_options_binding"]
    if direct and form.get("labels"):
        executable["labels"] = form["labels"]
    summary = request_contract_summary(model, requested, **roles)
    if not resolved.explicit:
        summary.update(covariance_explicit=False, source_eligible=False)
    return {
        "contract_summary": summary,
        "executable_payload": executable,
        "confirmed_payload": confirmed if rerun_of is not None else None,
    }


class RunRequestError(ValueError):
    """A submitted value the run service cannot accept; ``detail`` is the API's 422 detail."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def has_sampling_design(form):
    return any(str(form.get(key) or "").strip() for key in ("survey_strata_col", "survey_psu_col"))


def validate_submission(form):
    if form.get("mode", "auto") not in ("auto", "explicit", "import"):
        raise RunRequestError("Unknown mode. Choose auto, explicit or import.")
    for key in ("prediction_cv_folds", "cs_anticipation"):
        value = str(form.get(key, "")).strip()
        if value and not value.isdecimal():
            raise RunRequestError(f"{key} requires a nonnegative integer. Use 0 for the default.")
        if value:
            try:
                int(value)
            except ValueError as exc:
                raise RunRequestError(f"{key} is too large. Use 0 for the default.") from exc
    for key in ("prediction_shuffle", "transpose", "honest_did"):
        value = form.get(key)
        if value is not None and str(value).strip().lower() not in ("", "true", "false", "1", "0", "yes", "no", "on", "off"):
            raise RunRequestError(f"{key} requires true or false.")
    fraction = form.get("prediction_final_holdout_fraction")
    if fraction not in (None, ""):
        try:
            number = float(fraction)
        except (ValueError, TypeError):
            number = math.nan
        if not 0 < number < 1:
            raise RunRequestError("prediction_final_holdout_fraction must be between 0 and 1.")


def encode_many(field: RunField, values: list[str]) -> str:
    """The wire text of a repeated command-line value."""

    if not values:
        return ""
    if field.encoding == "comma":
        return column_selector(values)
    return json.dumps(list(values), ensure_ascii=False)


def _engine_choice(value: Any) -> str:
    from .estimation_engine import EstimationEngineError, stored_choice

    try:
        return stored_choice(value)
    except EstimationEngineError as exc:
        raise RunRequestError(str(exc)) from exc


def normalize_labels(value: object) -> dict[str, object]:
    """Validate the explicit JSON label declaration without touching data values."""

    if value is None or value == "":
        return {}
    from .model_options import canonicalize_model_options
    from .user_missing import FIELD as USER_MISSING_FIELD, normalize_user_missing

    user_missing = (
        normalize_user_missing(value[USER_MISSING_FIELD])
        if isinstance(value, Mapping) and USER_MISSING_FIELD in value
        else None
    )
    payload = canonicalize_model_options(value)
    allowed = {"variable_labels", "value_labels", "measurement_level", USER_MISSING_FIELD}
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise ValueError(f"labels contains unknown field(s): {', '.join(unknown)}")

    variable_labels = payload.get("variable_labels", {})
    value_labels = payload.get("value_labels", {})
    if not isinstance(variable_labels, Mapping) or not isinstance(value_labels, Mapping):
        raise ValueError("labels.variable_labels and labels.value_labels must be objects")

    normalized_variables: dict[str, str] = {}
    for column, label in variable_labels.items():
        if not isinstance(column, str) or not column or not isinstance(label, str) or not label:
            raise ValueError("labels.variable_labels must map non-empty column names to labels")
        normalized_variables[column] = label

    normalized_values: dict[str, dict[str, str]] = {}
    for column, mapping in value_labels.items():
        if not isinstance(column, str) or not column or not isinstance(mapping, Mapping):
            raise ValueError("labels.value_labels must map columns to objects")
        normalized_mapping: dict[str, str] = {}
        for raw_value, label in mapping.items():
            if not isinstance(raw_value, str) or not isinstance(label, str) or not label:
                raise ValueError("labels.value_labels entries must map string values to labels")
            normalized_mapping[raw_value] = label
        normalized_values[column] = normalized_mapping

    measurement_level = payload.get("measurement_level", {})
    if not isinstance(measurement_level, Mapping):
        raise ValueError("labels.measurement_level must be an object")
    normalized_levels: dict[str, str] = {}
    for column, level in measurement_level.items():
        if not isinstance(column, str) or not column or not isinstance(level, str) or not level:
            raise ValueError(
                "labels.measurement_level must map non-empty column names to levels"
            )
        normalized_levels[column] = level

    normalized: dict[str, object] = {
        "variable_labels": normalized_variables,
        "value_labels": normalized_values,
    }
    if normalized_levels:
        normalized["measurement_level"] = normalized_levels
    if user_missing:
        normalized[USER_MISSING_FIELD] = user_missing
    return normalized


def form_from_request(values: Mapping[str, Any]) -> dict[str, Any]:
    """The run service's form from submitted field values.

    ``values`` maps field names to their wire values (missing fields take
    their defaults). JSON documents are parsed here so a malformed one is
    refused before a run slot is taken.
    """

    from .model_options import ModelOptionsError, parse_model_options

    def get(name: str) -> Any:
        return values.get(name, FIELDS_BY_NAME[name].default)

    validate_submission(values)
    try:
        model_options = parse_model_options(get("model_options"))
    except ModelOptionsError as exc:
        raise RunRequestError(exc.code) from exc
    try:
        labels = normalize_labels(parse_model_options(get("labels")))
    except (ModelOptionsError, ValueError) as exc:
        raise RunRequestError(f"INVALID_LABELS: {exc}") from exc
    try:
        statistical_tests = parse_model_options(get("statistical_tests"))
    except ModelOptionsError as exc:
        raise RunRequestError(f"INVALID_STATISTICAL_TESTS: {exc.code}") from exc

    by_group = get("by_group")
    survey_df = get("survey_df")
    estimation_engine = _engine_choice(get("estimation_engine"))
    form = {key: get(key) for key in _PLAIN_FIELDS}
    if str(by_group).strip():
        form["by_group"] = by_group
    if str(survey_df).strip():
        form["survey_df"] = survey_df
    if estimation_engine:
        form["estimation_engine"] = estimation_engine
    form["cs_anticipation"] = str(get("cs_anticipation"))
    form["honest_did"] = str(get("honest_did")).lower()
    form["model_options"] = model_options
    if labels:
        form["labels"] = labels
    if statistical_tests:
        form["statistical_tests"] = statistical_tests
    return form
