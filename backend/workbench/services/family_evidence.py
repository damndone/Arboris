"""Declared Workbench evidence for full reports and bounded views of the same result."""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sized
from itertools import islice
from pathlib import Path
from typing import Any, NamedTuple

from ..artifacts import read_json, registered_artifacts_at
from ..contracts.model.presentation import tail_fields
from ..contracts.model.result_envelope_registry import EvidenceField, ResultEnvelopeDeclaration, declaration_for
from .pinned_run_directory import PinnedRunError
from .server_run_artifacts import read_workflow_product


def report_family_evidence(run_root: Path, primary: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(primary, Mapping):
        return None
    declaration = declaration_for(primary.get("kernel_family") or primary.get("model_type"))
    if declaration is None:
        return None
    if declaration.report_document is not None:
        return _read_document(run_root, declaration.report_document)[0]
    if declaration.report_packet_keys:
        return {
            "contract": declaration.contract,
            **{key: primary.get(key) for key in declaration.report_packet_keys},
        }
    return None


class Cut(NamedTuple):
    """A bounded projection, how many of its own entries it left out, and how many below those."""

    value: Any
    omitted: int = 0
    nested_omitted: int = 0


def head(items: Iterable[Any], limit: int) -> tuple[list[Any], int]:
    """The first ``limit`` items and how many were left out, so a cut list can say so."""

    if isinstance(items, list):
        return items[:limit], max(0, len(items) - limit)
    if limit < 0:
        legacy = list(items)
        return legacy[:limit], max(0, len(legacy) - limit)
    if isinstance(items, Sized):
        return list(islice(items, limit)), max(0, len(items) - limit)
    remaining = iter(items)
    return list(islice(remaining, limit)), sum(1 for _ in remaining)


def listed(names: Iterable[Any], limit: int, *, separator: str = ", ") -> str:
    """Up to ``limit`` names joined, ending in "and N more" when some were left out."""

    shown, more = head(names, limit)
    return separator.join(map(str, shown)) + (f" and {more} more" if more else "")


def public_stat_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(float(value)) else None
    except OverflowError:
        return None


def public_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def bounded_label(value: Any) -> str | None:
    return str(value)[:128] if isinstance(value, str) else None


def bounded_labels(value: Any, *, limit: int = 16) -> Cut:
    if not isinstance(value, list):
        return Cut([])
    shown, omitted = head(value, limit)
    return Cut([str(item)[:128] for item in shown if isinstance(item, str)], omitted)


def _bounded_numeric_list(value: Any, *, limit: int) -> Cut:
    if not isinstance(value, list):
        return Cut([])
    shown, omitted = head(value, limit)
    return Cut([number for item in shown if (number := public_stat_number(item)) is not None], omitted)


def bounded_numeric_fields(
    value: Any,
    *,
    fields: tuple[str, ...],
    string_fields: tuple[str, ...] = (),
    list_fields: tuple[str, ...] = (),
) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, Any] = {}
    for field in fields:
        number = public_stat_number(value.get(field))
        if number is not None:
            result[field] = number
    for field in string_fields:
        label = bounded_label(value.get(field))
        if label is not None:
            result[field] = label
    if "log_p_value" in fields:
        result.pop("log_p_value", None)
        result.update(tail_fields(value))
    for field in list_fields:
        labels = bounded_labels(value.get(field))
        result[field] = labels.value
        if labels.omitted:
            result[f"{field}_omitted"] = labels.omitted
    return result


def _bounded_numeric_map(value: Any, *, fields: tuple[str, ...]) -> Cut:
    if not isinstance(value, dict):
        return Cut({})
    shown, omitted = head(value.items(), 64)
    result: dict[str, dict[str, int | float]] = {}
    for key, cell in shown:
        if not isinstance(key, str) or not isinstance(cell, dict):
            continue
        bounded = bounded_numeric_fields(cell, fields=fields)
        if bounded:
            result[str(key)[:128]] = bounded
    return Cut(result, omitted)


def _bounded_numeric_records(
    value: Any, *, limit: int, fields: tuple[str, ...], string_fields: tuple[str, ...] = ()
) -> Cut:
    shown, omitted = head(value if isinstance(value, list) else [], limit)
    return Cut([bounded_numeric_fields(row, fields=fields, string_fields=string_fields)
                for row in shown if isinstance(row, dict)], omitted)


def _bounded_ordinal_marginal_effects(value: Any) -> Cut:
    if not isinstance(value, list):
        return Cut([])
    shown, omitted = head(value, 16)
    result: list[dict[str, Any]] = []
    for row in shown:
        if not isinstance(row, dict):
            continue
        effects = row.get("average_effect_by_category")
        result.append({
            "variable": bounded_label(row.get("variable")),
            "average_effect_by_category": {},
        })
        if isinstance(effects, dict):
            categories, categories_omitted = head(effects.items(), 16)
            result[-1]["average_effect_by_category"] = {
                str(key)[:128]: number
                for key, item in categories
                if (number := public_stat_number(item)) is not None
            }
            if categories_omitted:
                result[-1]["average_effect_by_category_omitted"] = categories_omitted
    return Cut(result, omitted)


def bounded_ordinal_probabilities(value: Any, *, limit: int = 8) -> Cut:
    if not isinstance(value, list):
        return Cut([])
    shown, omitted = head(value, limit)
    result: list[dict[str, Any]] = []
    for row in shown:
        if not isinstance(row, dict):
            continue
        probabilities = row.get("probabilities")
        categories, categories_omitted = head(probabilities.items() if isinstance(probabilities, dict) else (), 16)
        result.append({
            "row": public_positive_int(row.get("row")),
            "probabilities": {
                str(key)[:128]: number
                for key, item in categories
                if isinstance(key, str) and (number := public_stat_number(item)) is not None
            } if isinstance(probabilities, dict) else {},
            **({"probabilities_omitted": categories_omitted} if categories_omitted else {}),
        })
    return Cut(result, omitted)


def _bounded_parallel_lines(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    result = bounded_numeric_fields(value, fields=(), string_fields=("status", "method"))
    result["slope_ranges"] = {}
    if isinstance(value.get("slope_ranges"), dict):
        ranges, ranges_omitted = head(value["slope_ranges"].items(), 16)
        result["slope_ranges"] = {
            str(key)[:128]: number
            for key, item in ranges
            if (number := public_stat_number(item)) is not None
        }
        if ranges_omitted:
            result["slope_ranges_omitted"] = ranges_omitted
    rows, rows_omitted = head(value.get("comparisons") if isinstance(value.get("comparisons"), list) else [], 8)
    comparisons: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        coefficients = row.get("coefficients")
        terms, terms_omitted = head(coefficients.items() if isinstance(coefficients, dict) else (), 16)
        comparisons.append({
            "threshold": public_positive_int(row.get("threshold")),
            "coefficients": {
                str(key)[:128]: number
                for key, item in terms
                if isinstance(key, str) and (number := public_stat_number(item)) is not None
            } if isinstance(coefficients, dict) else {},
            **({"coefficients_omitted": terms_omitted} if terms_omitted else {}),
        })
    result["comparisons"] = comparisons
    if rows_omitted:
        result["comparisons_omitted"] = rows_omitted
    return result


def _bounded_multinomial_marginal_effects(value: Any) -> Cut:
    if not isinstance(value, list):
        return Cut([])
    numeric_fields = ("dy/dx", "Std. Err.", "z", "Pr(>|z|)", "Conf. Int. Low", "Cont. Int. Hi.")
    shown, omitted = head(value, 16)
    result: list[dict[str, Any]] = []
    for row in shown:
        if not isinstance(row, dict):
            continue
        bounded = bounded_numeric_fields(row, fields=numeric_fields, string_fields=("endog", "exog"))
        result.append(bounded)
    return Cut(result, omitted)


def bounded_probability_map(value: Any, *, limit: int = 8) -> Cut:
    if not isinstance(value, dict):
        return Cut({})
    shown, omitted = head(value.items(), 16)
    result: dict[str, list[int | float]] = {}
    nested = 0
    for key, item in shown:
        if isinstance(key, str) and isinstance(item, list):
            numbers = _bounded_numeric_list(item, limit=limit)
            result[str(key)[:128]] = numbers.value
            nested += numbers.omitted
    return Cut(result, omitted, nested)


def bounded_anova_rows(value: Any, *, limit: int = 24) -> Cut:
    """An ANOVA table, bounded like every other agent-facing projection.

    A factorial design with many levels can produce a long table; the limit
    keeps this a summary rather than a data-export channel.
    """
    if not isinstance(value, list):
        return Cut([])
    shown, omitted = head(value, limit)
    rows: list[dict[str, Any]] = []
    for row in shown:
        if not isinstance(row, dict):
            continue
        rows.append(
            bounded_numeric_fields(
                row,
                fields=("sum_sq", "df", "f", "p_value", "partial_eta_squared"),
                string_fields=("term",),
            )
        )
    return Cut(rows, omitted)


def _bounded_survival_rows(value: Any, *, limit: int) -> Cut:
    if not isinstance(value, list):
        return Cut([])
    shown, omitted = head(value, limit)
    result: list[dict[str, Any]] = []
    for row in shown:
        if not isinstance(row, dict):
            continue
        bounded = bounded_numeric_fields(
            row,
            fields=("time", "survival", "n_at_risk", "at_risk", "events", "censored"),
            string_fields=("group",),
        )
        result.append(bounded)
    return Cut(result, omitted)


def _bounded_schoenfeld(value: Any, *, limit: int = 8) -> Cut:
    if not isinstance(value, list):
        return Cut([])
    shown, omitted = head(value, limit)
    result: list[dict[str, Any]] = []
    for row in shown:
        if not isinstance(row, dict):
            continue
        result.append(bounded_numeric_fields(
            row,
            fields=("time_correlation",),
            string_fields=("variable", "status"),
        ))
    return Cut(result, omitted)


def bounded_quantile_fits(value: Any) -> Cut:
    if not isinstance(value, dict):
        return Cut({})
    result: dict[str, Any] = {}
    numeric_fields = ("estimate", "std_error", "p_value", "log_p_value", "ci_lower", "ci_upper")
    shown, omitted = head(value.items(), 7)
    for quantile, fit in shown:
        if not isinstance(quantile, str) or not isinstance(fit, dict):
            continue
        coefficients = fit.get("coefficients")
        terms, terms_omitted = head(coefficients.items() if isinstance(coefficients, dict) else (), 32)
        result[str(quantile)[:32]] = {
            "quantile": public_stat_number(fit.get("quantile")),
            "coefficients": {
                str(term)[:128]: bounded_numeric_fields(cell, fields=numeric_fields)
                for term, cell in terms
                if isinstance(term, str) and isinstance(cell, dict)
            } if isinstance(coefficients, dict) else {},
            **({"coefficients_omitted": terms_omitted} if terms_omitted else {}),
        }
    return Cut(result, omitted)


def _bounded_quantile_intervals(value: Any) -> Cut:
    if not isinstance(value, dict):
        return Cut({})
    result: dict[str, dict[str, list[int | float]]] = {}
    shown, omitted = head(value.items(), 7)
    nested = 0
    for quantile, terms in shown:
        if not isinstance(quantile, str) or not isinstance(terms, dict):
            continue
        label = str(quantile)[:32]
        result[label] = {}
        listed_terms, terms_omitted = head(terms.items(), 32)
        nested += terms_omitted
        for term, interval in listed_terms:
            if not isinstance(term, str) or not isinstance(interval, list) or len(interval) != 2:
                continue
            numbers = [public_stat_number(item) for item in interval]
            if all(item is not None for item in numbers):
                result[label][str(term)[:128]] = [numbers[0], numbers[1]]  # type: ignore[list-item]
    return Cut(result, omitted, nested)


def _bounded_bootstrap(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    result = bounded_numeric_fields(value, fields=("repetitions", "random_state"))
    successful = value.get("successful_repetitions")
    if isinstance(successful, dict):
        repetitions, repetitions_omitted = head(successful.items(), 7)
        result["successful_repetitions"] = {
            str(key)[:32]: number
            for key, item in repetitions
            if (number := public_positive_int(item)) is not None
        }
        if repetitions_omitted:
            result["successful_repetitions_omitted"] = repetitions_omitted
    intervals = _bounded_quantile_intervals(value.get("intervals"))
    result["intervals"] = intervals.value
    if intervals.omitted:
        result["intervals_omitted"] = intervals.omitted
    if intervals.nested_omitted:
        result["intervals_nested_omitted"] = intervals.nested_omitted
    return result


def _bounded_cross_quantile_comparisons(value: Any, *, limit: int = 32) -> Cut:
    if not isinstance(value, list):
        return Cut([])
    numeric_fields = ("lower_quantile", "upper_quantile", "difference", "std_error", "p_value", "log_p_value")
    shown, omitted = head(value, limit)
    result: list[dict[str, Any]] = []
    for row in shown:
        if not isinstance(row, dict):
            continue
        result.append(bounded_numeric_fields(row, fields=numeric_fields, string_fields=("term",)))
    return Cut(result, omitted)


def _bounded_interval(value: Any) -> list[int | float] | None:
    if not isinstance(value, list) or len(value) != 2:
        return None
    numbers = [public_stat_number(item) for item in value]
    return numbers if all(number is not None for number in numbers) else None  # type: ignore[return-value]


def _bounded_effect_aggregate(value: Any) -> dict[str, Any] | None:
    """An aggregated treatment effect: estimate, standard error, intervals."""
    if not isinstance(value, dict):
        return None
    estimate = public_stat_number(value.get("overall"))
    if estimate is None:
        return None
    result: dict[str, Any] = {
        "estimate": estimate,
        "std_error": public_stat_number(value.get("overall_se")),
    }
    ci = _bounded_interval(value.get("overall_pointwise_ci"))
    if ci is not None:
        result["ci"] = ci
    band = _bounded_interval(value.get("overall_uniform_band"))
    if band is not None:
        result["uniform_band"] = band
    return result


def _bounded_effect_series(value: Any, *, limit: int = 24) -> dict[str, Any] | None:
    """Effects by event time, cohort or period, cut to ``limit`` rows.

    Rows keep their own interval and the simultaneous band, so an Agent asked
    whether pre-treatment effects are zero reads the same numbers the plot shows.
    """
    if not isinstance(value, dict):
        return None
    label_kind = bounded_label(value.get("label_kind")) or "label"
    labels = value.get("event_time") if isinstance(value.get("event_time"), list) else value.get("label")
    estimates = value.get("estimate")
    if not isinstance(labels, list) or not isinstance(estimates, list):
        return None
    errors = value.get("se") if isinstance(value.get("se"), list) else []
    cis = value.get("pointwise_ci") if isinstance(value.get("pointwise_ci"), list) else []
    bands = value.get("uniform_band") if isinstance(value.get("uniform_band"), list) else []
    rows: list[dict[str, Any]] = []
    for position, label in enumerate(labels[:limit]):
        estimate = public_stat_number(estimates[position]) if position < len(estimates) else None
        if estimate is None:
            continue
        row: dict[str, Any] = {
            "source_index": position,
            "label": label if public_stat_number(label) is not None else bounded_label(str(label)),
            "estimate": estimate,
            "std_error": public_stat_number(errors[position]) if position < len(errors) else None,
        }
        ci = _bounded_interval(cis[position]) if position < len(cis) else None
        if ci is not None:
            row["ci"] = ci
        band = _bounded_interval(bands[position]) if position < len(bands) else None
        if band is not None:
            row["uniform_band"] = band
        rows.append(row)
    result: dict[str, Any] = {
        "label_kind": label_kind,
        "rows": rows,
        "rows_omitted": max(len(labels) - limit, 0),
    }
    overall = _bounded_effect_aggregate(value)
    if overall is not None:
        result["overall"] = overall
    return result


def _bounded_effect_point(value: Any) -> dict[str, Any] | None:
    """A headline effect reported as an estimate and a standard error only."""
    if not isinstance(value, dict):
        return None
    estimate = public_stat_number(value.get("estimate"))
    if estimate is None:
        return None
    result: dict[str, Any] = {
        "estimate": estimate,
        "std_error": public_stat_number(value.get("se", value.get("std_error"))),
    }
    if isinstance(value.get("experimental"), bool):
        result["experimental"] = value["experimental"]
    return result


def _bounded_tree(value: Any, *, depth: int = 3, width: int = 16) -> Cut:
    """A nested result cut to finite numbers, short labels and few branches, with what each cut left out."""
    if isinstance(value, bool):
        return Cut(value)
    number = public_stat_number(value)
    if number is not None:
        return Cut(number)
    if isinstance(value, str):
        return Cut(str(value)[:256])
    if depth <= 0:
        return Cut(None)
    if isinstance(value, list):
        shown, omitted = head(value, width)
        parts = [_bounded_tree(item, depth=depth - 1, width=width) for item in shown]
        return Cut([part.value for part in parts], omitted, sum(part.omitted + part.nested_omitted for part in parts))
    if isinstance(value, dict):
        shown, omitted = head(value.items(), width)
        branches = {
            str(key)[:64]: _bounded_tree(item, depth=depth - 1, width=width)
            for key, item in shown
            if not str(key).startswith("_")
        }
        return Cut({key: part.value for key, part in branches.items()}, omitted,
                   sum(part.omitted + part.nested_omitted for part in branches.values()))
    return Cut(None)


def bounded_honest_did(value: Any) -> Cut:
    """Honest-DID sensitivity: each restriction's status and its intervals."""
    if not isinstance(value, dict):
        return Cut(None)
    shown, omitted = head(value.items(), 4)
    tracks = {
        str(track)[:16]: _bounded_tree(block, depth=4, width=12)
        for track, block in shown
        if isinstance(block, dict) and not str(track).startswith("_")
    }
    return Cut({track: part.value for track, part in tracks.items()}, omitted,
               sum(part.omitted + part.nested_omitted for part in tracks.values()))


def _tuple(options: Mapping[str, Any], key: str) -> tuple[str, ...]:
    return tuple(options.get(key, ()))


BOUNDS_BY_KIND: Mapping[str, Callable[[Any, Mapping[str, Any]], Any]] = {
    "label": lambda value, options: bounded_label(value),
    "labels": lambda value, options: bounded_labels(value),
    "positive_int": lambda value, options: public_positive_int(value),
    "number": lambda value, options: public_stat_number(value),
    "boolean": lambda value, options: value if type(value) is bool else None,
    "numeric_records": lambda value, options: _bounded_numeric_records(
        value, limit=int(options["limit"]), fields=_tuple(options, "fields"),
        string_fields=_tuple(options, "string_fields")),
    "numeric_list": lambda value, options: _bounded_numeric_list(value, limit=int(options["limit"])),
    "numeric_map": lambda value, options: _bounded_numeric_map(value, fields=_tuple(options, "fields")),
    "numeric_fields": lambda value, options: bounded_numeric_fields(
        value,
        fields=_tuple(options, "fields"),
        string_fields=_tuple(options, "string_fields"),
        list_fields=_tuple(options, "list_fields"),
    ),
    "anova_rows": lambda value, options: bounded_anova_rows(value, limit=int(options.get("limit", 24))),
    "ordinal_marginal_effects": lambda value, options: _bounded_ordinal_marginal_effects(value),
    "ordinal_probabilities": lambda value, options: bounded_ordinal_probabilities(value),
    "parallel_lines": lambda value, options: _bounded_parallel_lines(value),
    "multinomial_marginal_effects": lambda value, options: _bounded_multinomial_marginal_effects(value),
    "probability_map": lambda value, options: bounded_probability_map(value),
    "survival_rows": lambda value, options: _bounded_survival_rows(value, limit=int(options["limit"])),
    "schoenfeld": lambda value, options: _bounded_schoenfeld(value),
    "quantile_fits": lambda value, options: bounded_quantile_fits(value),
    "quantile_intervals": lambda value, options: _bounded_quantile_intervals(value),
    "bootstrap": lambda value, options: _bounded_bootstrap(value),
    "cross_quantile_comparisons": lambda value, options: _bounded_cross_quantile_comparisons(value),
    "effect_aggregate": lambda value, options: _bounded_effect_aggregate(value),
    "effect_series": lambda value, options: _bounded_effect_series(value),
    "effect_point": lambda value, options: _bounded_effect_point(value),
    "honest_did": lambda value, options: bounded_honest_did(value),
}


def _read_document(run_root: Path, relative: str | None):
    if relative is None:
        return None, None
    path = run_root / relative
    if not path.is_file() or path.resolve() != run_root.resolve() / relative:
        return None, None
    try:
        entries = registered_artifacts_at(run_root, relative)
        if not entries:
            saved = read_json(path)
            return (saved if isinstance(saved, dict) else None), None
        record, = entries
        data = read_workflow_product(run_root, record)
        return data, {key: record.get(key) for key in ("artifact_id", "path", "sha256")}
    except (OSError, ValueError, PinnedRunError, RecursionError):
        return None, None


def _field_value(field: EvidenceField, source: Mapping[str, Any], sidecars: Mapping[str, Mapping[str, Any]]) -> Any:
    origin = sidecars.get(field.sidecar, {}) if field.sidecar else source
    value = origin.get(field.source_key)
    if field.nested_key is not None:
        value = value.get(field.nested_key) if isinstance(value, Mapping) else None
    return value


def project_family_evidence(
    run_root: Path, primary: Mapping[str, Any], declaration: ResultEnvelopeDeclaration
) -> dict[str, Any] | None:
    """Apply a family's declaration to its persisted result, bounded."""
    if not declaration.fields:
        return None
    if declaration.evidence_document is not None:
        source, document_ref = _read_document(run_root, declaration.evidence_document)
        if source is None:
            return None
    else:
        source = dict(primary)
    sidecars = {
        name: _read_document(run_root, relative)[0] or {}
        for name, relative in declaration.sidecars.items()
    }
    projected: dict[str, Any] = {
        "contract": declaration.contract if declaration.contract is not None else source.get("contract"),
        "model_type": primary.get("model_type"),
    }
    validation = source.get("validation")
    if isinstance(validation, Mapping):
        projected["validation"] = bounded_numeric_fields(
            dict(validation), fields=(), string_fields=("level", "external_oracle")
        )
    for field in declaration.fields:
        bounded = BOUNDS_BY_KIND[field.kind](_field_value(field, source, sidecars), field.options)
        if not isinstance(bounded, Cut):
            projected[field.key] = bounded
            continue
        projected[field.key] = bounded.value
        if bounded.omitted:
            projected[f"{field.key}_omitted"] = bounded.omitted
        if bounded.nested_omitted:
            projected[f"{field.key}_nested_omitted"] = bounded.nested_omitted
    model_id = primary.get("model_id")
    if isinstance(model_id, str) and model_id:
        projected["model_id"] = model_id
        projected["evidence_ref"] = {"run_id": run_root.name, "model_id": model_id,
                                     "result_ref": f"model_results:{model_id}"}
        if declaration.evidence_document is not None:
            projected["evidence_ref"].pop("result_ref")
            if document_ref is not None and not any(field.sidecar for field in declaration.fields):
                projected["evidence_ref"].update(document_ref)
    return projected


def bounded_model_family_evidence(run_root: Path, model_results: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The bounded family evidence of a run's primary model, if it declares any."""
    primary = next((item for item in model_results if isinstance(item, dict)), None)
    if primary is None:
        return None
    declaration = declaration_for(primary.get("kernel_family") or primary.get("model_type"))
    if declaration is None:
        return None
    return project_family_evidence(run_root, primary, declaration)


_COLUMN_IDENTITY = ["name", "dtype"]
_SCHEMA_FIELDS = [*_COLUMN_IDENTITY, "distinct_non_null"]


def column_table(schema):
    """Represent ordered column metadata once, with no omitted rows or observation values."""
    columns = schema.get("columns")
    if (not isinstance(columns, list) or not 4 <= len(columns) <= 128
            or not all(isinstance(column, dict) for column in columns)):
        return schema
    fields = _SCHEMA_FIELDS if any("distinct_non_null" in c for c in columns) else _COLUMN_IDENTITY
    allowed = set(fields)
    if any(not {"name", "dtype"} <= c.keys() <= allowed or not isinstance(c["dtype"], str)
           or not isinstance(c["name"], str) or c["name"].lstrip().startswith(("[", "{")) for c in columns):
        return schema
    return {**schema, "column_fields": list(fields), "columns": [[c.get(f) for f in fields] for c in columns]}


def expand_column_table(schema):
    """Restore the same named records for access checks, local consumers and historical receipts."""
    if "column_fields" not in schema:
        return schema
    fields = schema["column_fields"]
    rows = schema.get("columns")
    if fields not in (_SCHEMA_FIELDS, _COLUMN_IDENTITY) or not isinstance(rows, list) or len(rows) > 128:
        return {"available": False, "reason": "Invalid column metadata header"}
    columns = []
    for row in rows:
        if (not isinstance(row, list) or len(row) != len(fields)
                or not isinstance(row[0], str) or not isinstance(row[1], str)
                or (len(row) == 3 and row[2] is not None and (type(row[2]) is not int or not 0 <= row[2] <= 2))):
            return {"available": False, "reason": "Invalid column metadata row"}
        columns.append({key: value for key, value in zip(fields, row) if value is not None})
    return {key: value for key, value in schema.items() if key not in {"columns", "column_fields"}} | {"columns": columns}
