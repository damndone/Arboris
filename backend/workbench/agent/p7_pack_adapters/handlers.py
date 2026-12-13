"""Binding each pack operation to its request validator, executor and result validator."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from types import MappingProxyType

import pandas as pd

from .base import ColumnExtractor, Executor, FrameRequestValidator, P7PackAdapterError, Request, RequestValidator, Result, ResultValidator, _generic_columns, _no_columns, validate_finite_roles, validate_frame_request_passthrough
from .models import validate_categorical_inputs, validate_matching_inputs, execute_treatment_effects, validate_treatment_effects_inputs, validate_treatment_effects_request, execute_categorical, execute_glm, execute_iv, execute_matching, execute_meta, validate_categorical_request, validate_glm_inputs, validate_glm_request, validate_iv_request, validate_matching_request, validate_meta_inputs, validate_meta_request
from .diagnostics import validate_missing_profile, validate_rubin_inputs, execute_diagnostics, execute_missing, validate_diagnostics_inputs, validate_diagnostics_request, validate_missing_request
from .comparisons import validate_repeated_inputs, _GROUP_VALUE_CHECK, _NONPARAMETRIC_INPUT_CHECKS, execute_multiple_comparisons, execute_nonparametric, execute_repeated_measures, execute_resampling, execute_roc, validate_multiple_comparisons_request, validate_nonparametric_request, validate_repeated_measures_request, validate_resampling_request, validate_roc_request
from .multivariate import validate_multivariate_inputs, execute_multivariate, validate_multivariate_request
from .spatial_survival import validate_survival_inputs, execute_spatial, execute_survival, validate_spatial_request, validate_survival_request
from .synthetic_power import validate_power_inputs, execute_power, execute_synthetic, validate_power_request, validate_synthetic_frame_request, validate_synthetic_request
from .time_series import execute_time_series, validate_time_series_inputs, validate_time_series_request
from .results import _validate_treatment_effects_result, P7OperationHandler, _validate_categorical_result, _validate_diagnostics_result, _validate_glm_result, _validate_iv_result, _validate_matching_result, _validate_meta_result, _validate_missing_result, _validate_multiple_comparisons_result, _validate_multivariate_result, _validate_nonparametric_result, _validate_power_result, _validate_repeated_result, _validate_resampling_result, _validate_roc_result, _validate_spatial_result, _validate_survival_result, _validate_synthetic_result, _validate_time_series_result


def _bound_handler(
    operation_id: str,
    *,
    validate_request: RequestValidator,
    execute: Executor,
    validate_result: ResultValidator,
    validate_frame_request: FrameRequestValidator = validate_frame_request_passthrough,
) -> P7OperationHandler:
    """Bind identity once so a family cannot silently handle another operation."""

    def check_identity(payload, kind="request"):
        if payload.get("operation_id") != operation_id:
            raise P7PackAdapterError(
                f"P7 operation handler {operation_id!r} received "
                f"{kind} operation_id={payload.get('operation_id')!r}"
            )

    def request_handler(request: Request) -> Request:
        check_identity(request)
        return validate_request(request)

    def execute_handler(frame: pd.DataFrame | None, request: Request) -> Result:
        check_identity(request)
        return execute(frame, request)

    def result_handler(result: Result) -> None:
        check_identity(result, "result")
        validate_result(result)

    def frame_handler(frame: pd.DataFrame | None, request: Request) -> None:
        check_identity(request)
        validate_frame_request(frame, request)

    return P7OperationHandler(
        validate_request=request_handler,
        execute=execute_handler,
        validate_result=result_handler,
        validate_frame_request=frame_handler,
        has_frame_preflight=validate_frame_request is not validate_frame_request_passthrough,
    )


def _operation_handler_map(
    operation_ids: Sequence[str],
    *,
    validate_request: RequestValidator,
    execute: Executor,
    validate_result: ResultValidator,
    validate_frame_request: FrameRequestValidator = validate_frame_request_passthrough,
) -> Mapping[str, P7OperationHandler]:
    return MappingProxyType(
        {
            operation_id: _bound_handler(
                operation_id,
                validate_request=validate_request,
                execute=execute,
                validate_result=validate_result,
                validate_frame_request=validate_frame_request,
            )
            for operation_id in operation_ids
        }
    )


_BoundedChecks = FrameRequestValidator | Mapping[str, FrameRequestValidator]


@dataclass(frozen=True)
class _FamilyHooks:
    request: RequestValidator
    execute: Executor
    result: ResultValidator
    inputs: _BoundedChecks | None = None
    frame: FrameRequestValidator = validate_frame_request_passthrough


_FAMILY_HANDLER_SPECS = {
    "categorical": _FamilyHooks(validate_categorical_request, execute_categorical,
        _validate_categorical_result, validate_categorical_inputs),
    "glm_extensions": _FamilyHooks(validate_glm_request, execute_glm,
        _validate_glm_result, validate_glm_inputs),
    "iv_gmm": _FamilyHooks(validate_iv_request, execute_iv,
        _validate_iv_result, partial(validate_finite_roles, roles=("outcome",))),
    "treatment_effects": _FamilyHooks(validate_treatment_effects_request, execute_treatment_effects,
        _validate_treatment_effects_result, validate_treatment_effects_inputs),
    "matching": _FamilyHooks(validate_matching_request, execute_matching,
        _validate_matching_result, validate_matching_inputs),
    "meta_analysis": _FamilyHooks(validate_meta_request, execute_meta,
        _validate_meta_result, validate_meta_inputs),
    "missing_data": _FamilyHooks(validate_missing_request, execute_missing,
        _validate_missing_result, {"missingness.profile": validate_missing_profile, "missing_data.rubin_pool": validate_rubin_inputs}),
    "model_diagnostics": _FamilyHooks(validate_diagnostics_request, execute_diagnostics,
        _validate_diagnostics_result, validate_diagnostics_inputs),
    "multiple_comparisons": _FamilyHooks(validate_multiple_comparisons_request, execute_multiple_comparisons,
        _validate_multiple_comparisons_result, _GROUP_VALUE_CHECK),
    "multivariate": _FamilyHooks(validate_multivariate_request, execute_multivariate,
        _validate_multivariate_result, validate_multivariate_inputs),
    "nonparametric": _FamilyHooks(validate_nonparametric_request, execute_nonparametric,
        _validate_nonparametric_result, _NONPARAMETRIC_INPUT_CHECKS),
    "power_analysis": _FamilyHooks(validate_power_request, execute_power,
        _validate_power_result, validate_power_inputs),
    "repeated_measures_anova": _FamilyHooks(validate_repeated_measures_request, execute_repeated_measures,
        _validate_repeated_result, validate_repeated_inputs),
    "resampling": _FamilyHooks(validate_resampling_request, execute_resampling,
        _validate_resampling_result, validate_finite_roles),
    "roc_diagnostics": _FamilyHooks(validate_roc_request, execute_roc,
        _validate_roc_result, partial(validate_finite_roles, roles=("scores",))),
    "spatial_statistics": _FamilyHooks(validate_spatial_request, execute_spatial,
        _validate_spatial_result, partial(validate_finite_roles, roles=("values",))),
    "survival_analysis": _FamilyHooks(validate_survival_request, execute_survival,
        _validate_survival_result, validate_survival_inputs),
    "synthetic_control": _FamilyHooks(validate_synthetic_request, execute_synthetic,
        _validate_synthetic_result, frame=validate_synthetic_frame_request),
    "time_series": _FamilyHooks(validate_time_series_request, execute_time_series,
        _validate_time_series_result, validate_time_series_inputs),
}


def build_p7_family_handler_maps() -> Mapping[str, Mapping[str, P7OperationHandler]]:
    """Project family handlers from the registry's live declarations."""

    from ..p7_pack_registry import P7_FAMILY_DECLARATIONS

    maps: dict[str, Mapping[str, P7OperationHandler]] = {}
    for declaration in P7_FAMILY_DECLARATIONS:
        try:
            hooks = _FAMILY_HANDLER_SPECS[declaration.pack_family]
        except KeyError as exc:
            raise P7PackAdapterError(
                f"P7 family has no handler specification: {declaration.pack_family!r}"
            ) from exc
        maps[declaration.pack_family] = _operation_handler_map(
            declaration.operation_ids, validate_request=hooks.request, execute=hooks.execute,
            validate_result=hooks.result, validate_frame_request=hooks.frame,
        )
    return MappingProxyType(maps)


P7_FAMILY_HANDLER_MAPS = build_p7_family_handler_maps()


@dataclass(frozen=True)
class P7FamilyAdapter:
    """Resolve operation-specific hooks through one family-local map."""

    handlers: Mapping[str, P7OperationHandler]
    extract_columns: ColumnExtractor
    bounded_checks: _BoundedChecks | None = None

    def bounded_input_validator(self, operation_id: str) -> FrameRequestValidator | None:
        if isinstance(self.bounded_checks, Mapping):
            return self.bounded_checks.get(operation_id)
        return self.bounded_checks

    def _handler(self, operation_id: object) -> P7OperationHandler:
        if type(operation_id) is not str:
            raise P7PackAdapterError("P7 operation_id must be a string")
        try:
            return self.handlers[operation_id]
        except KeyError as exc:
            raise P7PackAdapterError(
                f"P7 family has no handler for operation: {operation_id!r}"
            ) from exc

    def validate_request(self, request: Request) -> Request:
        return self._handler(request.get("operation_id")).validate_request(request)

    def execute(self, frame: pd.DataFrame | None, request: Request) -> Result:
        return self._handler(request.get("operation_id")).execute(frame, request)

    def validate_result(self, result: Result) -> None:
        self._handler(result.get("operation_id")).validate_result(result)

    def validate_frame_request(self, frame: pd.DataFrame | None, request: Request) -> None:
        self._handler(request.get("operation_id")).validate_frame_request(frame, request)


def _build_family_adapters() -> Mapping[str, P7FamilyAdapter]:
    from ..p7_pack_registry import P7_FAMILY_DECLARATIONS

    return {
        family.pack_family: P7FamilyAdapter(
            P7_FAMILY_HANDLER_MAPS[family.pack_family],
            partial(_generic_columns, option_column_fields=family.option_column_fields)
            if family.consumes_input_frame else _no_columns,
            _FAMILY_HANDLER_SPECS[family.pack_family].inputs,
        )
        for family in P7_FAMILY_DECLARATIONS
    }


P7_FAMILY_ADAPTERS = _build_family_adapters()


def p7_family_adapter(pack_family: str) -> P7FamilyAdapter:
    try:
        return P7_FAMILY_ADAPTERS[pack_family]
    except KeyError as exc:
        raise P7PackAdapterError(
            f"P7 pack family has no typed adapter: {pack_family!r}"
        ) from exc


__all__ = [
    "P7FamilyAdapter",
    "P7OperationHandler",
    "P7PackAdapterError",
    "P7_FAMILY_ADAPTERS",
    "P7_FAMILY_HANDLER_MAPS",
    "p7_family_adapter",
]
