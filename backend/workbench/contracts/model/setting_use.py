"""Bind the run's nonempty settings to the selected operations before fitting."""
from __future__ import annotations

from ...run_request import DESIGN_FIELDS, FIELDS_BY_NAME, has_sampling_design, optional_bool, validate_submission
from ...survey.fields import DESIGN_FIELD_SPECS
from .family import MODEL_FAMILY_CONTRACTS, _DID_MODE_COLUMNS

_SOURCE = {"mode": "pipeline", "sheet_name": "ingestion", "transpose": "ingestion", "labels": "measurement"}
_OPERATIONS = {
    **_SOURCE, "model_type": "model selection", "y": "outcome", "x": "predictors",
    "imputation": "imputation", "by_group": "group fits", "statistical_tests": "statistical tests",
    "entity_col": "dataset classification", "time_col": "dataset classification",
    "estimation_engine": "engine selection",
}
_DEFAULTS = {
    "did_mode": "cohort", "cs_control_group": "never", "cs_est_method": "dr", "cs_base_period": "varying",
    "survey_df": "design", "survey_lonely_psu": "fail",
}
_PREDICTION_COLUMNS = {
    "grouped": ("prediction_group_column",), "temporal": ("prediction_time_column",),
    "panel": ("prediction_entity_column", "prediction_time_column"), "iid": (),
}


def _active(key, value):
    if isinstance(value, str):
        value = value.strip()
    if value is None or value == "" or value == {} or value == [] or value == ():
        return False
    if key in ("honest_did", "transpose") and not optional_bool(value):
        return False
    if key in ("cs_anticipation", "prediction_cv_folds") and str(value) == "0":
        return False
    return not (FIELDS_BY_NAME[key].encoding == "json" and value == "{}")


class SettingError(ValueError):
    def __init__(self, code, message, fields):
        super().__init__(message)
        self.code = code
        self.fields = tuple(sorted(fields))


def _refuse(fields, reason, *, code="SETTING_NOT_APPLICABLE"):
    names = ", ".join(sorted(fields))
    raise SettingError(code, f"{names} cannot be used here. {reason}", fields)


def _bind_design(contract, form, fields, uses):
    submitted = fields.intersection(DESIGN_FIELDS)
    if not submitted:
        return
    for kind in contract.allows_weights if contract else ():
        uses[f"{kind}_weight"] = f"{kind} weighting"
    if not has_sampling_design(form):
        extras = {key for key in submitted if key.startswith("survey_") and form[key] != _DEFAULTS.get(key)}
        if extras or "sampling_weight" in submitted:
            reason = "Specify survey_strata_col or survey_psu_col for a sampling design, or remove the design settings."
            code = (f"{contract.family.upper()}_SAMPLING_WEIGHT_UNSUPPORTED"
                    if contract and "sampling_weight" in submitted else "SURVEY_DESIGN_INCOMPLETE")
            _refuse(submitted, f"{code}: {reason}", code=code)
        return
    if not contract or not contract.survey_glm_family or not contract.survey_glm_link:
        _refuse(submitted, "Choose an estimator with sampling-design support, or remove the design.",
                code="SURVEY_DESIGN_UNSUPPORTED")
    if submitted.intersection(("analysis_weight", "frequency_weight")):
        _refuse(submitted, "Use only sampling_weight or equal weights with a sampling design.")
    tests = form.get("statistical_tests")
    if "statistical_tests" in fields:
        if not isinstance(tests, dict) or any(tests.values()):
            targets = f" ({', '.join(sorted(tests))})" if isinstance(tests, dict) else ""
            _refuse(["statistical_tests"],
                    f"Ordinary sample tests{targets} require independent observations. "
                    "Remove these requests and use a design-based test of the model coefficients.",
                    code="STATISTICAL_TESTS_DESIGN_UNSUPPORTED")
        uses["statistical_tests"] = "empty test request"
    for spec in DESIGN_FIELD_SPECS:
        name = spec["key"]
        if name in fields and spec.get("options") and form[name] not in spec["options"]:
            _refuse([name], "Choose " + ", ".join(spec["options"]) + ".")
        uses[name] = spec["label"]
    if "survey_weight_frame" in fields and "sampling_weight" not in fields:
        _refuse(submitted, "Declare sampling_weight or omit survey_weight_frame for an equal-weight design.")
    kind = form.get("survey_replicate_type")
    if ("survey_replicate_weights" in fields) != (kind == "provided"):
        _refuse(["survey_replicate_type", "survey_replicate_weights"],
                "Choose provided with replicate weight columns, or omit the columns for generated replicates.")
    columns = form.get("survey_replicate_weights")
    if kind == "provided" and isinstance(columns, (list, tuple)):
        if len(set(columns)) < 2 or len(set(columns)) != len(columns):
            _refuse(["survey_replicate_weights"], f"Select at least two distinct replicate columns. Received {', '.join(columns)}.")
    if kind and "survey_fpc_col" in fields:
        _refuse(["survey_replicate_type", "survey_fpc_col"], "Use linearization for a finite population correction.")
    if kind and form.get("survey_lonely_psu") not in (None, "", "fail"):
        _refuse(["survey_replicate_type", "survey_lonely_psu"], "Use linearization to choose a single-PSU policy.")
    if "covariance" in fields:
        _refuse(["covariance", *submitted], "A sampling design supplies its own variance. Omit covariance.")
    uses.pop("covariance", None)


def prediction_settings(form):
    return sorted(key for key in FIELDS_BY_NAME if key.startswith("prediction_") and _active(key, form.get(key)))


def _bind_prediction(form, uses, configured):
    from ...run_request import PREDICTION_MODEL_TYPES as _PREDICTION_MODEL_TYPES

    requested = form.get("prediction_model_type")
    model = form.get("model_type")
    if requested and requested not in _PREDICTION_MODEL_TYPES:
        _refuse(["prediction_model_type"], "Choose " + ", ".join(sorted(_PREDICTION_MODEL_TYPES)) + ".")
    if model in _PREDICTION_MODEL_TYPES and requested and requested != model:
        _refuse(["model_type", "prediction_model_type"], "Select one prediction model.")
    if requested or model in _PREDICTION_MODEL_TYPES or configured:
        structure = form.get("prediction_data_structure")
        if has_sampling_design(form):
            _refuse(["prediction_model_type", "survey_strata_col", "survey_psu_col"],
                    "Prediction does not support a sampling design. Fit the design-based model without prediction.")
        if not structure and model not in _PREDICTION_MODEL_TYPES:
            for name in prediction_settings(form):
                uses[name] = "prediction refused without prediction_data_structure"
            return
        if structure not in _PREDICTION_COLUMNS:
            _refuse(["prediction_data_structure", "prediction_model_type"],
                    "Specify the actual data structure or omit prediction.", code="PREDICTION_DATA_STRUCTURE_UNKNOWN")
        if structure in ("panel", "temporal"):
            _refuse(["prediction_data_structure", *_PREDICTION_COLUMNS[structure]],
                    "No validated prediction split is available for this structure. Omit prediction.",
                    code="PREDICTION_SPLIT_PROFILE_NOT_SUPPORTED")
        for name in ("prediction_model_type", "prediction_data_structure", "prediction_cv_folds", "prediction_shuffle",
                     "prediction_final_holdout_fraction", *_PREDICTION_COLUMNS.get(structure, ())):
            uses[name] = "prediction"


def _bind_model(contract, form, uses):
    if not contract:
        return
    for field in (*contract.context_spec_fields, *contract.run_fields):
        uses[field] = "model specification"
    if contract.cluster_field:
        uses[contract.cluster_field] = "cluster inference"
    if "treatment_path_col" in uses:
        uses["did_treatment_path"] = "treatment path"
    if "did_mode" in uses or "cohort_col" in uses:
        mode = form.get("did_mode") or "cohort"
        if mode not in _DID_MODE_COLUMNS:
            _refuse(["did_mode"], "Choose " + ", ".join(_DID_MODE_COLUMNS) + ".")
        uses["did_mode"] = "treatment coding"
        for group in _DID_MODE_COLUMNS.values():
            for name in group:
                uses.pop(name, None)
        for name in _DID_MODE_COLUMNS[mode]:
            uses[name] = "treatment coding"
    if not contract.uses_controls and form.get("x"):
        if not contract.discloses_unused_controls:
            _refuse(["x"], "This estimator has no controls. Leave the predictor list empty.")
        uses["x"] = "sample selection only, excluded controls listed in the method notice"
    covariance = str(form.get("covariance") or "").strip().lower()
    if form.get("estimation_engine") == "v2" or (
        contract.allows_covariance and covariance in (*contract.genesis_covariances, *contract.run_covariance_aliases)
    ):
        uses["covariance"] = "inference"
    elif covariance == contract.default_covariance and not contract.allows_covariance:
        uses["covariance"] = "model default inference"


def setting_use(family, form, *, accepts_options=None, prediction_enabled=False, explicit_covariance=True):
    """Resolve the setting owners for a concrete family, including automatic routing."""
    from ...lineage.role_inputs_from_ctx import STRUCTURAL_FOCAL_FAMILIES

    validate_submission(form)
    fields = {name for name in FIELDS_BY_NAME if _active(name, form.get(name))}
    if form.get("mode") == "import":
        unused = {k for k in fields - _SOURCE.keys() if form[k] != FIELDS_BY_NAME[k].default}
        if unused:
            _refuse(unused, "Import first, then submit a model with these settings.")
        return {k: _SOURCE[k] for k in sorted(fields & _SOURCE.keys())}
    contract = MODEL_FAMILY_CONTRACTS.get(family)
    uses = dict(_OPERATIONS)
    if accepts_options is None:
        accepts_options = bool(contract and contract.model_options_fields)
    if accepts_options:
        uses["model_options"] = "model options"
    if family not in STRUCTURAL_FOCAL_FAMILIES:
        uses["focal_x"] = "focal predictor roles"
    if not explicit_covariance:
        fields.discard("covariance")
    _bind_model(contract, form, uses)
    _bind_design(contract, form, fields, uses)
    _bind_prediction(form, uses, prediction_enabled)
    unused = {k for k in fields - uses.keys() if form[k] != _DEFAULTS.get(k)}
    if unused:
        _refuse(unused, f"Remove these settings or select a model or operation that uses them. Selected model: {family}.")
    return {k: uses[k] for k in sorted(fields & uses.keys())}


def validate_genesis_design(contract, spec, branches):
    fields = {k: spec[k] for k in DESIGN_FIELDS if k in spec and _active(k, spec[k])}
    if fields:
        for branch in branches:
            covariance = branch.get("covariance") or spec.get("covariance") or (spec.get("model_options") or {}).get("covariance")
            setting_use(contract.family, {**fields, "covariance": covariance})


def validate_legacy_edits(original, form, overrides):
    """Never let a saved, pre-design calculation silently accept a new design."""
    changed = {key for key in overrides if original.get(key) != form.get(key)}
    design = {key for key in DESIGN_FIELDS if (key.startswith("survey_") or key == "sampling_weight")
              and _active(key, form.get(key)) and form[key] != _DEFAULTS.get(key)}
    if design and changed.intersection({*DESIGN_FIELDS, "model_type"}):
        _refuse(design | changed.intersection(DESIGN_FIELDS),
                "The saved calculation cannot reliably apply a changed sampling design. Start a new analysis.")
