"""Prepare the registered request and dispatch one Workbench run."""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException, UploadFile

from ..artifacts import write_json
from ..config import load_config
from ..domain import GuardrailIssue, Severity
from ..engine.context import RunInterruptionRequested
from ..events import get_event_manager, run_key
from ..lineage.hashing import dag_hash, override_hash
from ..lineage.role_layer import canonicalize_focal_x
from ..lineage.role_inputs_from_ctx import STRUCTURAL_FOCAL_FAMILIES
from ..lineage.run_family import ensure_run_family_binding
from ..lineage.run_inputs import read_run_inputs, write_run_inputs
from ..lineage.upload_store import copy_upload, resolve_upload, store_upload_bytes, store_upload_file
from ..model_options import (
    ModelOptionsBinding,
    ModelOptionsError,
    bind_new_model_options,
    canonicalize_model_options,
    merge_model_options,
    parse_model_options,
    verify_binding_owner_for_model_type,
    verify_bound_model_options,
)
from ..orchestrator import (
    _lineage,
    _run_workflow,
    _write_manifest,
    parse_by_group_request,
    parse_imputation_request,
)
from .execution_profile import LMM_MODEL_TYPE as _LMM_MODEL_TYPE, require_lmm_containment as _require_lmm_frozen_containment
from ..projects import create_run
from ..repository.run_repository import _resolve_project_root
from ..column_types import record_version
from .run_lifecycle import existing_terminal, observed_manifest, workflow_failure, with_issue
from ..run_request import (
    FIELDS_BY_NAME, bind_run_model, column_selector, execution_evidence, normalize_labels as _normalize_labels,
    parse_column_selector, normalize_statistical_tests, optional_bool, workflow_options,
)

UPLOAD_CHUNK_BYTES = 1024 * 1024

def _upload_header(source: bytes | Path, upload_filename: str, sheet_name: str | None = None) -> Any:
    """Read just the header, using the declared format for extensionless registered blobs."""
    import io

    from ..tabular_io import TABULAR_SUFFIXES, read_upload

    suffix = Path(upload_filename).suffix.lower()
    return read_upload(io.BytesIO(source) if isinstance(source, bytes) else source,
                       suffix=suffix if suffix in TABULAR_SUFFIXES else ".csv", nrows=0, sheet_name=sheet_name)


def _statistical_file_labels(source: bytes | Path, upload_filename: str) -> dict[str, object]:
    """Read the metadata from the same registered file or incoming buffer as the model."""
    import io

    from ..tabular_io import read_statistical_labels, statistical_format

    fmt = statistical_format(upload_filename or "")
    if fmt is None:
        return {}
    return read_statistical_labels(io.BytesIO(source) if isinstance(source, bytes) else source, fmt)


def _imported_labels(source: bytes | Path, upload_filename: str, sheet_name: str | None = None,
                     inherited: Mapping[str, str] | None = None) -> dict[str, object]:
    """The labels a file declares, and the header of each column whose own name cleaning cannot keep.

    Cleaned names hold ASCII letters and digits only, so a header written in another script would survive
    nowhere a person or the Agent reads: three Chinese headers became column, column_2 and column_3.
    ``inherited`` holds the variable labels of the run whose dataset this is; the columns still here keep theirs.
    """
    from ..cleaning import cleaned_headers

    labels = _statistical_file_labels(source, upload_filename)
    declared = dict(labels.get("variable_labels") or {})
    try:
        headers = cleaned_headers(_upload_header(source, upload_filename, sheet_name).columns)
    except Exception:  # noqa: BLE001 - the run reads the file next and reports why it cannot
        return labels
    for original, cleaned in headers.items():
        if any(letter.isalpha() and not letter.isascii() for letter in original):
            declared.setdefault(cleaned, declared.get(original, original))
    kept = set(headers.values())
    declared = {**{column: label for column, label in (inherited or {}).items() if column in kept}, **declared}
    return {**labels, "variable_labels": declared} if declared else labels


def _dataset_variable_labels(root: Path, dataset_source: Mapping[str, object] | None) -> dict[str, str]:
    """What the run a dataset comes from calls its columns. Names only: levels and missing codes are not carried."""
    source_run = str((dataset_source or {}).get("source_run_id") or "")
    if not source_run:
        return {}
    try:
        form = (read_run_inputs(root / "runs" / source_run) or {}).get("form")
    except (OSError, ValueError):
        return {}
    labels = form.get("labels") if isinstance(form, Mapping) else None
    names = labels.get("variable_labels") if isinstance(labels, Mapping) else None
    return dict(names) if isinstance(names, Mapping) else {}


def merge_labels(base: object, patch: object) -> dict[str, object]:
    """Layer a labels patch over existing labels, column by column.

    A patch changes only what it names: relabelling one variable must not drop
    the value labels, measurement levels or missing codes already declared --
    losing a missing code silently re-admits it as a valid value. ``None``
    removes a field or a column's declaration.
    """

    merged: dict[str, object] = {
        key: dict(value) for key, value in (base or {}).items() if isinstance(value, Mapping)
    } if isinstance(base, Mapping) else {}
    if not isinstance(patch, Mapping):
        return merged
    for field_name, columns in patch.items():
        if columns is None:
            merged.pop(field_name, None)
            continue
        if not isinstance(columns, Mapping):
            merged[field_name] = columns  # left for _normalize_labels to reject
            continue
        current = dict(merged.get(field_name) or {})
        for column, value in columns.items():
            if value is None:
                current.pop(column, None)
            else:
                current[column] = value
        merged[field_name] = current
    return {key: value for key, value in merged.items() if value != {}}


class LmmExecutionAdmissionError(RuntimeError):
    """Closed pre-fit LMM admission failure with no path or parser detail."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _record_lmm_persistence_failure(*, admission: object, code: str, retryable: bool) -> None:
    """Use the admission-bound sink; generic lifecycle files are forbidden."""

    from ..services.pinned_run_directory import _persist_lmm_lifecycle_failure

    _persist_lmm_lifecycle_failure(
        admission=admission, code=code, retryable=retryable
    )


def _safe_lmm_lifecycle_failure(exc: Exception) -> tuple[str, bool]:
    """Normalize every admitted LMM failure without examining exception text."""

    from ..services.pinned_run_directory import LmmPersistenceError, PinnedRunError

    if isinstance(exc, LmmPersistenceError):
        return exc.code, exc.retryable
    if isinstance(exc, (PinnedRunError, LmmExecutionAdmissionError)):
        code = exc.code
        return (code if code.startswith("LMM_") else "LMM_LIFECYCLE_FAILED", False)
    return "LMM_LIFECYCLE_FAILED", False


def _admit_lmm_execution_for_bg_run(
    *, run_root: Path, run_id: str, model_type: str,
    model_options: dict[str, object] | None, model_options_binding: dict[str, str] | None,
) -> object | None:
    """Create the one pre-fit LMM handoff from a pinned, matching input snapshot."""

    if model_type != "linear_mixed_effects":
        return None
    from ..canonical import canonical_json_v1
    from ..services.pinned_run_directory import _new_lmm_execution_admission, open_pinned_run_directory, seal_executed_input_v1

    if run_root.name != run_id or not isinstance(model_options, dict) or not isinstance(model_options_binding, dict):
        raise LmmExecutionAdmissionError("LMM_EXECUTION_BINDING_REQUIRED")
    pinned = open_pinned_run_directory(run_root.parent, run_id)
    try:
        snapshot = pinned.read_run_inputs_snapshot().value
        form = snapshot.get("form")
        if not isinstance(form, dict) or form.get("model_type") != "linear_mixed_effects":
            raise LmmExecutionAdmissionError("LMM_EXECUTION_BINDING_REQUIRED")
        if canonical_json_v1(form.get("model_options")) != canonical_json_v1(model_options) or canonical_json_v1(form.get("model_options_binding")) != canonical_json_v1(model_options_binding):
            raise LmmExecutionAdmissionError("LMM_EXECUTION_BINDING_REQUIRED")
        seal = seal_executed_input_v1(pinned, {
            "schema_version": 1,
            "model_type": "linear_mixed_effects",
            "model_options": model_options,
            "model_options_binding": model_options_binding,
        })
        return _new_lmm_execution_admission(pinned, seal)
    except BaseException:
        pinned.close()
        raise


def _safe_int(value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _safe_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_json_str_array(raw: str, label: str) -> list[str]:
    if not isinstance(raw, str):
        raise HTTPException(status_code=422, detail=f"{label} must be a JSON array of column-name strings.")
    if not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid {label} JSON: {exc}")
    if not isinstance(parsed, list) or not all(isinstance(c, str) for c in parsed):
        raise HTTPException(status_code=422, detail=f"{label} must be a JSON array of column-name strings.")
    return parsed


async def _read_upload_bytes(file: UploadFile, max_bytes: int) -> bytes:
    """Read an upload fully into memory, enforcing the project size cap."""
    buf = bytearray()
    while chunk := await file.read(UPLOAD_CHUNK_BYTES):
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail="Uploaded file exceeds project size limit.",
            )
    return bytes(buf)


async def _write_upload(file: UploadFile, target: Path, max_bytes: int) -> None:
    written = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as handle:
        while chunk := await file.read(UPLOAD_CHUNK_BYTES):
            written += len(chunk)
            if written > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail="Uploaded file exceeds project size limit.",
                )
            handle.write(chunk)


#: Form fields persisted as objects rather than as JSON text. `model_options`
#: is handled separately by the merge itself; these are the rest.
_STRUCTURED_FORM_OVERRIDES = frozenset({"labels", "statistical_tests"})


def encode_form_override(key: str, value: object) -> object:
    """Encode an operation override using the run form's wire format.

    Use legacy text for simple column names and a JSON array for ambiguous selectors.
    """
    if key in {"x", "focal_x"} and isinstance(value, list):
        columns = [str(item) for item in value]
        return column_selector(columns)
    if key in _STRUCTURED_FORM_OVERRIDES and isinstance(value, dict):
        return value
    return json.dumps(value) if isinstance(value, (list, dict)) else str(value)


def merge_form_overrides(
    source_form: Mapping[str, Any], overrides: Mapping[str, object]
) -> dict[str, Any]:
    merged = _combine_overrides(source_form, overrides)
    if options := merged["model_options"]:
        merged["model_options"] = bind_new_model_options(merged.get("model_type", "auto"), options).payload
    return merged


def _combine_overrides(source_form, overrides):
    from ..contracts.model.result_versions import FIT_POLICY_KEY
    if FIT_POLICY_KEY in overrides:
        raise ValueError(f"{FIT_POLICY_KEY} belongs to the saved analysis. Start a new analysis to change it.")
    if "model_options_binding" in overrides:
        raise ModelOptionsError(
            "MODEL_OPTIONS_BINDING_CLIENT_MANAGED",
            "model_options_binding is generated only by the server.",
        )

    has_replacement = "model_options" in overrides
    patch_options = overrides.get("model_options", {})
    if not isinstance(patch_options, Mapping):
        raise ModelOptionsError(
            "MODEL_OPTIONS_NOT_OBJECT", "model_options must be a JSON object."
        )

    # Keep the ordinary form wire values, but never carry the server-owned
    # binding forward from a parent. A new non-empty payload is bound again at
    # submission time for the current target handler.
    merged: dict[str, Any] = {
        key: source_form[key]
        for key in source_form
        if key not in {"model_options", "model_options_binding"}
    }
    if "covariance" in overrides and "covariance" in patch_options and patch_options["covariance"] != overrides["covariance"]:
        raise ModelOptionsError(
            "MODEL_OPTIONS_COVARIANCE_CONFLICT",
            "Specify the same covariance in the rerun and its model options.",
        )
    source_model_type = str(source_form.get("model_type", "auto"))
    target_model_type = str(overrides.get("model_type", source_model_type))
    target_changed = source_model_type != target_model_type

    if target_changed and has_replacement:
        # A cross-model replacement is target-owned input. Do not parse,
        # hash, validate, or otherwise read the source options/binding: an old
        # owner can be retired, malformed, or unavailable without contaminating
        # a complete new target payload.
        next_options = canonicalize_model_options(patch_options)
    elif target_changed:
        source_has_options = _has_nonempty_model_options(
            source_form.get("model_options", {})
        )
        if source_has_options:
            # A non-empty cross-model payload is never inherited. The only
            # safe path is an explicit target-owned replacement.
            raise ModelOptionsError(
                "MODEL_OPTIONS_REPLACEMENT_REQUIRED",
                "changing model_type requires an explicit model_options replacement.",
            )
        # Empty legacy source payloads retain v1.7.2 behavior.
        next_options = canonicalize_model_options(patch_options)
    else:
        source_binding = source_form.get("model_options_binding")
        if source_binding is not None:
            # Compare owner metadata before reading the source payload. A
            # resolved id/contract change is a model identity change, so a
            # complete replacement must not be tainted by an old payload or
            # its hash (even when the public model_type text is unchanged).
            source_owner = ModelOptionsBinding.from_dict(source_binding)
            try:
                verify_binding_owner_for_model_type(source_owner, target_model_type)
            except ModelOptionsError as exc:
                if exc.code != "MODEL_OPTIONS_OWNER_MISMATCH":
                    raise
                if not has_replacement:
                    raise ModelOptionsError(
                        "MODEL_OPTIONS_REPLACEMENT_REQUIRED",
                        "changing resolved model identity requires an explicit model_options replacement.",
                    ) from exc
                next_options = canonicalize_model_options(patch_options)
            else:
                # Same-owner reuse is the only path that reads source options,
                # so it must first prove payload/hash integrity.
                source_bound = verify_bound_model_options(
                    source_form.get("model_options", {}), source_binding
                )
                assert source_bound.binding is not None
                if "covariance" in overrides and "covariance" in source_bound.payload:
                    patch_options = {**patch_options, "covariance": overrides["covariance"]}
                elif "covariance" in patch_options and "covariance" in source_bound.payload:
                    merged["covariance"] = patch_options["covariance"]
                next_options = merge_model_options(source_bound.payload, patch_options, model_type=target_model_type)
        else:
            source_options_raw = source_form.get("model_options", {})
            source_has_options = _has_nonempty_model_options(source_options_raw)
            if source_has_options and not has_replacement:
                raise ModelOptionsError(
                    "MODEL_OPTIONS_OWNER_MISSING",
                    "non-empty source model_options require an explicit replacement or migration.",
                )
            # An old, unbound payload can be discarded only by a complete
            # replacement, which is validated by the current target below.
            next_options = canonicalize_model_options(patch_options)

    merged["model_options"] = next_options
    merged.update(
        {
            key: encode_form_override(key, value)
            for key, value in overrides.items()
            if key not in {"model_options", "model_options_binding", "labels"}
        }
    )
    if "labels" in overrides:
        merged["labels"] = merge_labels(source_form.get("labels"), overrides["labels"])
    return merged


def _has_nonempty_model_options(value: object) -> bool:
    """Check whether a persisted source carries options without normalizing it."""

    if isinstance(value, str):
        return value.strip() not in {"", "{}"}
    if isinstance(value, Mapping):
        return bool(value)
    return value is not None


class RerunDeclarationError(ValueError):
    """A rerun patch whose declarations cannot do what they claim."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _declared_levels(overrides: Mapping[str, object]) -> dict[str, object]:
    labels = overrides.get("labels")
    if not isinstance(labels, Mapping):
        return {}
    levels = labels.get("measurement_level")
    return dict(levels) if isinstance(levels, Mapping) else {}


def reject_invalid_rerun_declarations(
    source_form: Mapping[str, Any],
    overrides: Mapping[str, object],
    upload_bytes: bytes | Path,
    upload_filename: str = "",
    *,
    metadata_edit: bool = False,
) -> None:
    """Refuse measurement-level declarations that cannot take effect.

    Shared by the manual rerun route and the Agent rerun service, so both paths
    enforce the same rules:

    - a declared column must exist in the data (v1.8.7 A2-6: an invented name
      would apply to nothing while the user believes it was declared);
    - a patch whose only change is declaring columns outside the model must not
      run. A measurement level changes how a model column is treated; it never
      adds a column to the model. Running it produced a child identical to its
      parent under a proposal that said the column had been added.
    """

    from ..cleaning import normalize_column_name

    levels = _declared_levels(overrides)
    labels_patch = overrides.get("labels")
    declared_missing = (
        labels_patch.get("user_missing_values") if isinstance(labels_patch, Mapping) else None
    )
    # Both act in the pipeline on the uploaded data, so both must name its
    # columns; display labels may also name columns derived later.
    acting = {**levels, **(dict(declared_missing) if isinstance(declared_missing, Mapping) else {})}
    if not acting:
        return

    try:
        header = _upload_header(upload_bytes, upload_filename, source_form.get("sheet_name") or None)
    except Exception:
        header = None
    if header is not None:
        known = {str(name) for name in header.columns}
        known |= {normalize_column_name(str(name)) for name in header.columns}
        missing = sorted(str(column) for column in acting if str(column) not in known)
        if missing:
            raise RerunDeclarationError(
                "MEASUREMENT_LEVEL_UNKNOWN_COLUMN",
                "measurement_level names column(s) not present in the dataset: "
                + ", ".join(missing),
            )

    if metadata_edit:
        # An explicit metadata edit (the Variable view) may declare any column;
        # it claims no model effect, so there is nothing to mislead about.
        return
    other_changes = set(overrides) - {"labels"}
    labels = overrides.get("labels")
    other_label_changes = (
        {key for key, value in labels.items() if key != "measurement_level" and value}
        if isinstance(labels, Mapping)
        else set()
    )
    if other_changes or other_label_changes:
        return
    y = str(source_form.get("y") or "").strip()
    x = parse_column_selector(str(source_form.get("x") or ""))
    if not y or not x:
        # Automatic variable selection: which columns the model uses is not
        # known until it runs, so a declaration may still matter.
        return
    model_columns = {normalize_column_name(name) for name in (y, *x)}
    outside = sorted(
        str(column)
        for column in levels
        if normalize_column_name(str(column)) not in model_columns
    )
    if len(outside) == len(levels):
        raise RerunDeclarationError(
            "RERUN_HAS_NO_MODEL_EFFECT",
            "This rerun would leave the model unchanged: "
            + ", ".join(outside)
            + f" is not a model variable (model: {y} ~ {' + '.join(x)}). A measurement "
            "level only changes how a column already in the model is treated; it never "
            "adds a column. To add a column as a regressor, propose model.genesis with "
            "it in predictors or categorical; to only record the declaration, propose "
            "metadata.edit.",
        )


@dataclass(frozen=True)
class RunSubmission:
    form: dict
    x: list[str]
    options: dict
    evidence: dict

    def record(self, sha, filename, run_id, node, reason, overrides):
        refs = {"rerun_of": run_id, "from_node": node, "rerun_reason": reason,
                "override_hash": override_hash(overrides) if overrides else None}
        return {
            "form": self.form, "upload": {"sha256": sha, "filename": filename}, **refs,
            "dag_hash": dag_hash(sha, self.form), **self.evidence,
            "rerun_inputs": {**self.evidence.get("rerun_inputs", {}), **refs},
        }


def _execution_version(form, resolved, source_inputs, from_node, overrides):
    if source_inputs is not None:
        from ..contracts.model.result_versions import ResultVersionError
        from ..estimation_engine.versions import rerun_choice

        try:
            saved_choice = rerun_choice(source_inputs, from_node)
        except ResultVersionError as error:
            raise ModelOptionsError(error.code, str(error)) from error
        previous = source_inputs.get("contract_summary") or {}
        if (isinstance(previous, Mapping) and previous.get("covariance_explicit") is False
                and previous.get("model_type") == form.get("model_type", "auto")
                and previous.get("covariance") == resolved.covariance and "covariance" not in overrides
                and "covariance" not in (overrides.get("model_options") or {})):
            resolved = replace(resolved, explicit=False)
        if not {"estimation_engine", "numerical_engine_version"}.intersection(overrides):
            form["estimation_engine"] = saved_choice
    if "numerical_engine_version" in overrides:
        form["estimation_engine"] = form.pop("numerical_engine_version")
    elif overrides.get("estimation_engine") == "reference":
        form["estimation_engine"] = "v1"
    if "estimation_engine" in form:
        from ..estimation_engine import stored_choice

        engine = stored_choice(form.pop("estimation_engine"))
        if engine:
            form["estimation_engine"] = engine
    return resolved


def _worker_fields(form, labels, binding):
    values = {key: form.get(key, field.default) for key, field in FIELDS_BY_NAME.items()}
    values.update(
        model_options_binding=binding, labels=labels,
        imputation=parse_imputation_request(values["imputation"]),
        by_group=parse_by_group_request(values["by_group"]),
        prediction_cv_folds=_safe_int(values["prediction_cv_folds"]),
        prediction_final_holdout_fraction=_safe_float(values["prediction_final_holdout_fraction"]),
        prediction_shuffle=optional_bool(values["prediction_shuffle"]),
        cs_anticipation=_safe_int(str(values["cs_anticipation"])),
    )
    for name in ("iv_endog", "iv_instruments", "survey_replicate_weights"):
        values[name] = parse_json_str_array(values[name], name)
    return workflow_options(values, statistical_tests=form.get("statistical_tests") or None)


def preview_upload_labels(source, filename, raw):
    return _declared_labels(_statistical_file_labels(source, filename), parse_model_options(raw))


def _declared_labels(file_labels, declared):
    if file_labels:
        if isinstance(declared, str) and declared:
            declared = parse_model_options(declared)
        declared = merge_labels(file_labels, declared or {})
    return _normalize_labels(declared)


def _prepare_form(form, rerun_of, from_node, overrides, *, source_inputs=None, file_labels=None, new_analysis=False):
    form = {key: value for key, value in form.items() if key != "model_options_binding"}
    from ..contracts.model.result_versions import FIT_POLICY_KEY
    from ..run_request import validate_submission

    if (source_inputs and "recorded_sensitivity" in source_inputs and "honest_did" not in overrides
            and source_inputs["form"].get("model_type") == form.get("model_type")):
        form["honest_did"] = str(source_inputs["recorded_sensitivity"]["enabled"]).lower()
    validate = new_analysis or FIT_POLICY_KEY in form or bool(overrides)
    if validate:
        validate_submission(form)
        if form.get("mode") == "import":
            from ..contracts.model.setting_use import setting_use
            setting_use(form.get("model_type"), form)
        for name in ("transpose", "honest_did"):
            if name in form:
                form[name] = str(bool(optional_bool(form[name]))).lower()
    raw = form.get("model_options", {})
    resolved = bind_run_model(
        form.get("model_type", "auto"), form.get("covariance", ""),
        parse_model_options(raw) if isinstance(raw, str) else raw,
        check_cluster=source_inputs is None or bool(overrides), new_analysis=form if new_analysis else None,
    )
    if resolved.covariance != form.get("covariance", ""):
        form["covariance"] = resolved.covariance
    labels = _declared_labels(file_labels, form.get("labels", {}))
    tests = form.get("statistical_tests")
    if tests is not None:
        form["statistical_tests"] = parse_model_options(tests) if isinstance(tests, str) else normalize_statistical_tests(tests)
    resolved = _execution_version(form, resolved, source_inputs, from_node, overrides)
    form["model_options"] = resolved.options
    if labels:
        form["labels"] = labels
    else:
        form.pop("labels", None)
    if resolved.binding is not None:
        form["model_options_binding"] = resolved.binding
    x = parse_column_selector(form.get("x", ""), "x")
    focal = canonicalize_focal_x(form.get("focal_x", ""), x)
    if validate and form.get("focal_x"):
        selected = parse_column_selector(form["focal_x"], "focal_x")
        if sorted(selected) != sorted(focal) or form.get("model_type") in STRUCTURAL_FOCAL_FAMILIES:
            raise ValueError("focal_x requires distinct model predictors. Omit it for structural roles.")
    if form.get("model_type", "auto") in STRUCTURAL_FOCAL_FAMILIES:
        focal = []
    if focal or form.get("focal_x"):
        form["focal_x"] = column_selector(focal) if focal else ""
    evidence = execution_evidence(form, x, resolved=resolved, rerun_of=rerun_of, from_node=from_node)
    from ..estimation_engine.versions import pin_covariance, pin_method
    from ..contracts.model.result_versions import record_fit_policy

    pin_method(form, source_inputs, from_node, overrides, evidence)
    pin_covariance(form, source_inputs, from_node, evidence)
    options = _worker_fields(form, labels, resolved.binding)
    record_version(form, new_analysis=new_analysis)
    if source_inputs and "labels" in overrides:
        from ..user_missing import check_missing_edits

        check_missing_edits(form, source_inputs["form"])
    record_fit_policy(form, new_analysis=new_analysis)
    return RunSubmission(form, x, options, evidence)


def _rebind_default_covariance(inputs, form, overrides):
    from ..run_request import has_sampling_design

    previous = inputs.get("contract_summary")
    source = inputs["form"]
    if (not isinstance(previous, Mapping) or previous.get("covariance_explicit") is not False
            or previous.get("model_type") != source.get("model_type", "auto")
            or not source.get("covariance") or previous.get("covariance") != source["covariance"]
            or "covariance" in overrides or "covariance" in (inputs.get("setting_use") or {})):
        return
    if (source.get("model_type", "auto") != form.get("model_type", "auto")
            or has_sampling_design(form) or "covariance" in overrides.get("model_options", {})):
        form["covariance"] = ""


def prepare_rerun(inputs, request, *, reviewing=False):
    """Use the same field owners for review, dispatch and reconstruction."""
    from ..contracts.model.result_versions import FIT_POLICY_KEY
    from ..contracts.model.setting_use import validate_legacy_edits

    try:
        form = _combine_overrides(inputs["form"], request.op_overrides)
        if FIT_POLICY_KEY in form and request.op_overrides:
            _rebind_default_covariance(inputs, form, request.op_overrides)
        elif request.op_overrides:
            validate_legacy_edits(inputs["form"], form, request.op_overrides)
        if reviewing:
            _require_lmm_frozen_containment(form.get("model_type", "auto"))
        return _prepare_form(form, request.source_run_id, request.from_node, request.op_overrides,
                             source_inputs=None if reviewing and not request.from_node else inputs)
    except ModelOptionsError:
        raise
    except HTTPException as exc:
        raise RerunDeclarationError("invalid_run_inputs", str(exc.detail)) from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise RerunDeclarationError("invalid_run_inputs", str(exc)) from exc


def _submit_run(
    root: Path,
    *,
    form: dict[str, Any] | RunSubmission,
    upload_bytes: bytes | None = None,
    upload_file: Path | None = None,
    registered_upload: Path | None = None,
    upload_filename: str,
    started_at: str,
    rerun_of: str | None = None,
    from_node: str | None = None,
    rerun_reason: str = "initial",
    op_overrides: dict | None = None,
    rerun_from: dict[str, Any] | None = None,
    dataset_source: dict[str, Any] | None = None,
    workbench_context: dict[str, Any] | None = None,
    run_family_id: str | None = None,
    before_dispatch: Callable[[str], None] | None = None,
) -> dict[str, str]:
    """Persist only after resolving every submitted value and checking execution admission."""
    root = Path(root).resolve()
    if sum(v is not None for v in (upload_bytes, upload_file, registered_upload)) != 1:
        raise ValueError("Provide exactly one input buffer, file or verified upload")
    if registered_upload is not None and resolve_upload(root, registered_upload.name) != registered_upload:
        raise ValueError("Registered upload must belong to this project")
    requested = form.form if isinstance(form, RunSubmission) else form
    execution_profile = _require_lmm_frozen_containment(requested.get("model_type", "auto"))
    source = upload_bytes if upload_bytes is not None else upload_file or registered_upload
    if isinstance(form, RunSubmission):
        submission = form
    else:
        inputs = None
        if rerun_of is not None and dataset_source is None:
            from .rerun_service import saved_rerun_inputs

            inputs = saved_rerun_inputs(root, rerun_of)
        labels = None
        if form.get("transpose") == "true":
            labels = _statistical_file_labels(source, upload_filename) if rerun_of is None else None
        elif rerun_of is None or dataset_source is not None:
            labels = _imported_labels(source, upload_filename, form.get("sheet_name") or None,
                                      _dataset_variable_labels(root, dataset_source))
        submission = _prepare_form(form, rerun_of, from_node, op_overrides or {}, source_inputs=inputs, file_labels=labels,
                                   new_analysis=inputs is None)
    form, x_columns = submission.form, submission.x
    if registered_upload is not None:
        sha = registered_upload.name
    elif upload_file is not None:
        sha = store_upload_file(root, upload_file)
    else:
        sha = store_upload_bytes(root, upload_bytes, filename=upload_filename)
    run = create_run(root, mode=form.get("mode", "auto"))
    # Gate 1: a run in a migrated project carries its family membership from
    # birth. A child inherits; a root run adopts a new family. Nothing here
    # re-derives a family from ancestry.
    ensure_run_family_binding(
        root,
        run.root,
        rerun_of=rerun_of,
        created_by="run_service",
        run_family_id=run_family_id,
    )

    source_lineage = {
        "source_run_id": rerun_of,
        "from_node": from_node,
        "rerun_from": rerun_from,
    }
    if dataset_source is not None:
        source_lineage["dataset_source"] = dataset_source

    write_run_inputs(
        run.root, **submission.record(sha, upload_filename, rerun_of, from_node, rerun_reason, op_overrides),
        rerun_from=rerun_from, dataset_source=dataset_source,
        source_lineage=source_lineage, workbench_context=workbench_context,
    )

    uploads_dir = run.root / "_uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    saved_path = uploads_dir / Path(upload_filename or "upload.csv").name
    copy_upload(resolve_upload(root, sha), saved_path)

    events = get_event_manager()
    key = events.register_run(run.run_id, run.root / "workflow_log.jsonl")
    events.mark_active(key)
    try:
        _write_manifest(
            run.root, run.run_id, form.get("mode", "auto"), "running",
            _lineage([saved_path]), started_at=started_at,
            y=form.get("y", ""), x=x_columns,
            requested_model_type=form.get("model_type", "auto"),
            rerun_of=rerun_of,
            from_node=from_node,
            rerun_reason=rerun_reason if rerun_of is not None else None,
            source_lineage=source_lineage if rerun_of is not None else None,
            rerun_from=rerun_from,
            dataset_source=dataset_source,
            source_run_id=rerun_of,
            execution_profile=execution_profile,
        )
        if before_dispatch is not None:
            before_dispatch(run.run_id)

        events.executor.submit(
            _bg_run, run.root, run.run_id, saved_path,
            form.get("mode", "auto"), form.get("y", ""), x_columns, started_at,
            sheet_name=form.get("sheet_name") or None, transpose=form.get("transpose") == "true",
            expected_upload_sha=sha, **submission.options,
        )
    except BaseException:
        events.release_slot(key, return_reservation=True)
        if (run.root / "run_manifest.json").is_file():
            observed_manifest(run.root)
        raise
    return {"run_id": run.run_id, "status": "running"}


def _bg_run(
    run_root: Path,
    run_id: str,
    saved_path: Path,
    mode: str,
    y: str,
    x_columns: list[str],
    started_at: str,
    *,
    model_type: str = "auto",
    model_options: dict | None = None,
    model_options_binding: dict | None = None,
    expected_upload_sha: str | None = None,
    **options,
) -> None:
    events = get_event_manager()
    key = run_key(run_id, run_root)

    def _stop_reason() -> str | None:
        if events.is_cancel_requested(key):
            return "cancelled"
        if time.monotonic() >= deadline:
            return "timeout"
        return None

    def _on_step(step: str, status: str, message: str) -> None:
        events.emit(key, {
            "event": f"step_{status}",
            "step": step,
            "message": message,
            "status": status if status not in ("start", "complete") else None,
        })

    with ExitStack() as cleanup:
        cleanup.callback(events.release_slot, key)
        admission = None
        try:
            config = load_config(_resolve_project_root(run_root) / "config.yml")
            deadline = time.monotonic() + float(getattr(config, "run_timeout_s", 1800.0))
            admission = _admit_lmm_execution_for_bg_run(
                run_root=run_root, run_id=run_id, model_type=model_type,
                model_options=model_options, model_options_binding=model_options_binding,
            )
            if callable(close := getattr(admission, "_close_for_test", None)):
                cleanup.callback(close)
            result = _run_workflow(
                run_root, run_id, [saved_path], mode, y, x_columns, config, started_at,
                on_step=_on_step, expected_upload_sha=expected_upload_sha,
                model_type=model_type, model_options=model_options, model_options_binding=model_options_binding,
                **options, lmm_execution_admission=admission, stop_reason=_stop_reason,
            )
            status = result["status"]
            message = f"Workflow {status}"
        except Exception as exc:
            if model_type == _LMM_MODEL_TYPE:
                status, message = _lmm_failure(admission, exc)
            else:
                status, message = _worker_failure(run_root, run_id, mode, saved_path, started_at, y, x_columns, model_type, exc)
        try:
            events.emit_terminal(key, status, message)
        except Exception as exc:
            logging.getLogger(__name__).warning("Workflow notification unavailable (%s)", type(exc).__name__)


def _lmm_failure(admission, exc):
    if isinstance(exc, RunInterruptionRequested):
        code = "LMM_EXECUTION_CANCELLED" if exc.reason == "cancelled" else "LMM_EXECUTION_TIMEOUT"
        retryable = False
    else:
        code, retryable = _safe_lmm_lifecycle_failure(exc)
    if admission is not None:
        try:
            _record_lmm_persistence_failure(admission=admission, code=code, retryable=retryable)
        except Exception:
            logging.getLogger(__name__).warning("LMM lifecycle sink unavailable")
    return "PERSISTENCE_INCOMPLETE", f"LMM persistence incomplete: {code}"


def _worker_failure(root, run_id, mode, saved_path, started_at, y, x, model_type, exc):
    if status := existing_terminal(root):
        return status, f"Workflow {status}"
    if isinstance(exc, RunInterruptionRequested):
        cancelled = exc.reason == "cancelled"
        code = "WORKFLOW_CANCELLED" if cancelled else "WORKFLOW_TIMEOUT"
        message = ("Workflow interrupted by user cancellation." if cancelled
                   else "Workflow interrupted after exceeding the configured run timeout.")
        status = "interrupted"
        issue = GuardrailIssue(Severity.BLOCKER, code, message, {})
    else:
        status, message = "failed", str(exc)
        issue = workflow_failure(exc, model_type, message=message)
    write_json(root / "errors.json", with_issue(root, issue))
    _write_manifest(root, run_id, mode, status, _lineage([saved_path]), started_at=started_at, y=y, x=x,
                    requested_model_type=model_type)
    return status, message if status == "interrupted" else f"Workflow failed: {message}"
