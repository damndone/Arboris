"""Local graph card presentation for persisted, run-owned evidence."""

from __future__ import annotations

import json
import math
import re
import stat
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from ..estimation_engine import engine_provenance
from ..formula_terms import public_term

_SMALL_JSON_LIMIT = 256 * 1024
_MODEL_JSON_LIMIT = 2 * 1024 * 1024
_MODEL_ID = re.compile(r"[\w.-]{1,128}")
_FAMILY_TITLES = {
    "iv_2sls": "IV (2SLS)",
    "ols": "OLS",
    "panel_ols": "Panel OLS",
    "did": "Difference-in-differences",
    "cox_ph": "Cox proportional hazards",
}
_INTERCEPTS = {"intercept", "(intercept)", "const", "constant"}


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _read_object(run_root: Path, relative: str, limit: int = _SMALL_JSON_LIMIT) -> dict:
    """Read at most one small regular file at its canonical run-owned path."""
    try:
        path = run_root.resolve(strict=True) / relative
        if path.resolve(strict=True) != path:
            return {}
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return {}
        with path.open("rb") as handle:
            payload = handle.read(limit + 1)
        if len(payload) <= limit:
            return _object(json.loads(payload.decode("utf-8")))
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _raw_card(run_root: Path, node: dict, manifest: dict, inputs: dict) -> dict:
    filename = _object(inputs.get("upload")).get("filename")
    summary = _text(node.get("summary"), 80).removeprefix("Raw: ")
    detail = ["Original local path not recorded"]
    if isinstance(filename, str) and filename and Path(filename).name == filename:
        artifact_id = f"raw_{filename}"
        paths = {
            source for entry in _list(manifest.get("lineage"))
            if isinstance(entry, dict) and entry.get("artifact_id") == artifact_id
            and isinstance(source := entry.get("source"), str)
            and Path(source).is_absolute() and Path(source).name == filename
        }
        if len(paths) == 1:
            source = paths.pop()
            parent = Path(source).parent
            if parent == run_root.absolute() / "_uploads":
                detail.insert(0, f"Recorded upload staging path: {_text(source, 512)}")
            else:
                detail = [f"Recorded input path: {_text(source, 512)}"]
        relative = f"raw_snapshot/{filename}"
        for artifact in _list(_read_object(run_root, "artifacts_index.json").get("artifacts")):
            if isinstance(artifact, dict) and artifact.get("artifact_id") == artifact_id and artifact.get("path") == relative:
                detail.append(f"Run snapshot: {_text(relative, 240)}")
                break
    return {
        "title": _text(filename, 100) or "Raw data",
        "lines": [summary] if summary else [],
        "detail": "\n".join(detail),
    }


def _clean_card(run_root: Path, node: dict) -> dict:
    actions = _read_object(run_root, "processed/cleaning_actions.json").get("actions")
    summary = _text(node.get("summary"), 80).removeprefix("Cleaned: ")
    lines = [summary] if summary else []
    if not isinstance(actions, list):
        return {"title": "Cleaned data", "lines": [*lines, "Cleaning log unavailable"]}

    renamed: set[tuple[str, str]] = set()
    numeric: list[str] = []
    dates: list[str] = []
    duplicates = 0
    other = 0
    for action in actions:
        record = _object(action)
        kind = record.get("action")
        if kind == "normalize_column_names":
            renamed.update(
                (before, after) for before, after in _object(record.get("details")).items()
                if isinstance(after, str) and before != after
            )
        elif kind == "deduplicate_column_names":
            for change in _list(record.get("details")):
                before, after = _object(change).get("from"), _object(change).get("to")
                if isinstance(before, str) and isinstance(after, str) and before != after:
                    renamed.add((before, after))
        elif kind == "coerce_to_numeric":
            numeric.append(_text(record.get("column"), 44))
        elif kind == "parse_date_candidate":
            dates.append(_text(record.get("column"), 44))
        elif kind == "duplicate_rows_found" and record.get("kept") is True and type(record.get("rows")) is int:
            duplicates += max(record["rows"], 0)
        else:
            other += 1

    changes = [
        f"{count} {label}" for count, label in (
            (len(renamed), "renamed"), (len(numeric), "numeric"), (len(dates), "date"), (other, "other"),
        ) if count
    ]
    kept = f"{duplicates} duplicate rows kept" if duplicates else ""
    lines.append(" · ".join(changes) if changes else "No recorded changes")
    if kept:
        lines.append(kept)
    detail = [*lines]
    if renamed:
        examples = [f"{_text(before, 32)} → {_text(after, 32)}" for before, after in sorted(renamed)[:3]]
        detail.append("Renamed: " + ", ".join(examples))
    for label, columns in (("Numeric", numeric), ("Date", dates)):
        examples = [column for column in columns if column][:3]
        if examples:
            detail.append(f"{label}: " + ", ".join(examples))
    return {"title": "Cleaned data", "lines": lines, "detail": "\n".join(detail)}


def _model_id(node_id: str, node: dict) -> str | None:
    model_id = node_id.removeprefix("model:")
    if (
        node.get("kind") == "model"
        and model_id != node_id
        and _MODEL_ID.fullmatch(model_id)
        and node.get("payload_ref") == f"model_results/{model_id}.json"
    ):
        return model_id
    return None


def _family_title(model: dict, fallback: str) -> str:
    family = _text(model.get("model_type"), 80)
    return _FAMILY_TITLES.get(family, family.replace("_", " ").capitalize() or fallback)


def _model_card(run_root: Path, node: dict, manifest: dict, model_id: str | None, model: dict) -> dict:
    title = _family_title(model, _text(node.get("display_label"), 80) or "Model")
    if not model:
        summary = _text(node.get("summary"), 80)
        return {"title": title, "lines": [line for line in (summary, "Model evidence unavailable") if line]}
    nobs = model.get("nobs")
    sample = f"n={nobs:,}" if type(nobs) is int and 0 < nobs < 10**15 else "n unavailable"
    outcome = _text(model.get("y_column"), 28)
    routing = _object(manifest.get("model_routing"))
    if not outcome and model_id and routing.get("effective_model_id") == model_id:
        outcome = _text(routing.get("current_y") or manifest.get("y"), 28)
    covariance = _text(model.get("covariance_estimator"), 42)
    if model_id and model and not covariance:
        kernel = _read_object(run_root, f"model_results/inference_kernels/{model_id}.json", _MODEL_JSON_LIMIT)
        if kernel.get("model_id") == model_id:
            covariance = _text(kernel.get("covariance_estimator"), 42)
    receipt = engine_provenance(model) or {}
    engine = _text(model.get("engine") or receipt.get("used"), 32)
    fallback = receipt.get("requested") == "fast" and receipt.get("used") == "reference"
    lines = [
        f"{sample} · y={outcome}" if outcome else f"{sample} · outcome unavailable",
        f"Covariance: {covariance}" if covariance else "Covariance unavailable",
        (engine + (" · fallback" if fallback else "")) if engine else "Engine unavailable",
    ]
    detail = [*lines]
    if fallback:
        detail.append("Fast requested; reference used.")
        if reason := _text(receipt.get("reason"), 340):
            detail.append(reason)
    return {"title": title, "lines": lines, "detail": "\n".join(detail)}


def _number(value: Any) -> float | None:
    if type(value) not in (float, int):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _report_card(
    report_id: str, nodes: dict, edges: list, load_model: Callable[[str], tuple[str | None, dict]],
) -> dict:
    unavailable = {"title": "Report", "lines": ["Effect evidence unavailable"]}
    bindings = [edge.get("source_id") for edge in edges
                if edge.get("target_id") == report_id and edge.get("op") == "render_report"]
    if len(bindings) != 1 or not isinstance(bindings[0], str):
        return {**unavailable, "detail": "No unique model is linked to this report in this run."}
    model_key = bindings[0]
    model = load_model(model_key)[1]
    if not model:
        return {**unavailable, "detail": "The linked model result is unavailable in this run."}
    title = f"{_family_title(model, 'Model')} results"
    coefficients = _object(model.get("coefficients"))
    terms = [term for term in coefficients if term.casefold() not in _INTERCEPTS]
    endog = {
        source.removeprefix("var:").removesuffix(":cleaned")
        for edge in edges if edge.get("target_id") == model_key and edge.get("op") == "enters_as_focal"
        and isinstance(source := edge.get("source_id"), str)
        and source.startswith("var:") and source.endswith(":cleaned")
        and _object(nodes.get(source)).get("kind") == "variable"
        and _object(edge.get("params")).get("source") == "_iv_endog"
        and _object(edge.get("params")).get("dropped") is not True
    } if model.get("model_type") == "iv_2sls" else set()
    preferred = [term for term in terms if public_term(term) in endog]
    if not terms:
        return {**unavailable, "title": title, "detail": "The linked model has no saved non-intercept coefficient."}
    term = (preferred or terms)[0]
    value = _object(coefficients[term])
    estimate = _number(value.get("estimate"))
    lower = _number(value.get("ci_lower"))
    upper = _number(value.get("ci_upper"))
    pvalue = _number(value.get("p_value"))
    # Common regression serializers store p to six decimals.
    near_threshold = pvalue is not None and abs(pvalue - 0.05) <= 0.0000005
    if pvalue is None or not 0 <= pvalue <= 1:
        significance = "p unavailable"
    elif near_threshold:
        significance = "p≈.05"
    else:
        significance = "Significant" if pvalue < 0.05 else "Not significant"
    label = _text(public_term(term), 12)
    effect = f"{estimate:.4g}" if estimate is not None else "unavailable"
    # Both Workbench IV producers serialize conf_int() at its 95% default.
    ci_label = "95% CI" if model.get("model_type") == "iv_2sls" and model.get("engine") in {
        "linearmodels", "arboris-engine",
    } else "CI"
    interval = f"{ci_label} [{lower:.4g}, {upper:.4g}]" if lower is not None and upper is not None and lower <= upper else "CI unavailable"
    selection = "First saved endogenous coefficient" if preferred else "First saved non-intercept coefficient"
    detail = (
        f"{selection}: {_text(public_term(term), 96)}. "
        f"Showing one of {len(terms)} non-intercept terms. Significance uses the saved p at the 5% level for this coefficient only."
    )
    if near_threshold:
        detail += " Saved p is at the threshold and may be rounded."
    elif significance == "Not significant":
        detail += " This does not establish that the association is zero."
    return {"title": title, "lines": [f"{label} {effect} · {significance}", interval], "detail": detail}


def build_card_previews(
    run_root: Path, graph: dict, manifest: dict, inputs: dict, node_ids: Iterable[str],
) -> dict[str, dict]:
    """Build presentation-only summaries for the requested run-local graph nodes."""
    nodes = _object(graph.get("nodes"))
    edges = [edge for edge in _object(graph.get("edges")).values() if isinstance(edge, dict)]
    models: dict[str, tuple[str | None, dict]] = {}

    def load_model(node_id: str) -> tuple[str | None, dict]:
        if node_id not in models:
            model_id = _model_id(node_id, _object(nodes.get(node_id)))
            result = _read_object(run_root, f"model_results/{model_id}.json", _MODEL_JSON_LIMIT) if model_id else {}
            models[node_id] = model_id, result if result.get("model_id") == model_id else {}
        return models[node_id]

    previews = {}
    for node_id in dict.fromkeys(node_ids):
        node = _object(nodes.get(node_id))
        kind = node.get("kind")
        if kind == "dataset_stage" and node_id in {"stage:raw", "stage:source"}:
            previews[node_id] = _raw_card(run_root, node, manifest, inputs)
        elif kind == "dataset_stage" and node_id == "stage:cleaned":
            previews[node_id] = _clean_card(run_root, node)
        elif kind == "model":
            previews[node_id] = _model_card(run_root, node, manifest, *load_model(node_id))
        elif kind == "report":
            previews[node_id] = _report_card(node_id, nodes, edges, load_model)
    return previews
