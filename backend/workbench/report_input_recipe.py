"""Narrow report facts for a fitted OLS run's directly materialized input."""
import re

from .services.pinned_run_directory import PinnedRunError, open_pinned_run_directory


def _identifier(value):
    return isinstance(value, str) and len(value) <= 120 and value.isidentifier()


def _recipe_fields(recipe, kind, model, parent_id):
    if kind == "feature_recipe":
        params = recipe.get("parameters") or {}
        outputs = recipe.get("outputs")
        if not isinstance(params, dict) or not isinstance(outputs, list) or len(outputs) != 1:
            return {}
        left, right, product = params.get("left"), params.get("right"), outputs[0]
        terms = (left, right, product)
        if (recipe.get("payload_schema") != "workbench.prediction.feature-recipe"
                or recipe.get("operation_id") != "interaction" or recipe.get("operation_version") != 1
                or not all(_identifier(t) for t in terms) or len(set(terms)) != 3
                or recipe.get("inputs") != [left, right] or set(model["x_columns"]) != set(terms)
                or set(model["coefficients"]) != {"Intercept", *terms} or model.get("intercept") is not True):
            return {}
        # Admit only the two ordinary additive formula encodings. A transformed
        # outcome or a different parameterization changes the slope interpretation.
        y, xs = model.get("y_column"), model["x_columns"]
        if not _identifier(y):
            return {}
        formulas = [y + " ~ " + " + ".join(xs), f"Q('{y}') ~ " + " + ".join(f"Q('{x}')" for x in xs)]
        if model.get("formula") not in formulas:
            return {}
        return {"operation": "interaction", "left": left, "right": right, "product": product, "outcome": y}

    spec, preview = recipe.get("spec"), recipe.get("preview")
    if not isinstance(spec, dict) or not isinstance(preview, dict):
        return {}
    params = spec.get("parameters")
    if (recipe.get("payload_schema") != "workbench.data-operation" or spec.get("operation_id") != "data.subset"
            or spec.get("operation_version") != "v1" or spec.get("source_run_id") != parent_id
            or not isinstance(params, dict) or params != preview.get("parameters")):
        return {}
    filters = params.get("filters")
    if not isinstance(filters, list) or len(filters) != 1 or not isinstance(filters[0], dict):
        return {}
    column, op, value = (filters[0].get(k) for k in ("column", "op", "value"))
    if (not _identifier(column) or op != "ne" or not isinstance(value, str)
            or not re.fullmatch(r"[\w][\w .'-]{0,79}", value)):
        return {}
    return {"operation": "subset", "column": column, "excluded_value": value}


def emit_input_recipe(run, records, models, emit, source_records, registered_snapshot):
    """Emit only the verified recipe of the child run's own registered input."""
    if len(models) != 1 or models[0].get("model_type") not in {"ols", "ols_robust"}:
        return
    model = models[0]
    if not isinstance(model.get("x_columns"), list) or not all(_identifier(x) for x in model["x_columns"]):
        return
    raw = [r for r in records if r.get("artifact_type") == "raw_data"]
    if len(raw) != 1:
        return
    try:
        with open_pinned_run_directory(run.parent, run.name) as child:
            inputs = child.read_run_inputs_snapshot().value
    except PinnedRunError:
        return
    source = inputs.get("dataset_source")
    lineage, upload = inputs.get("source_lineage"), inputs.get("upload")
    if (inputs.get("run_input_schema_version") != 1 or not isinstance(source, dict)
            or not isinstance(lineage, dict) or lineage.get("dataset_source") != source or not isinstance(upload, dict)):
        return
    sha, parent_id, artifact = (source.get(k) for k in ("source_sha256", "source_run_id", "source_artifact_id"))
    if not isinstance(artifact, str):
        return
    match = re.fullmatch(r"(feature_recipe|subset)_(sha256:[0-9a-f]{64}|[0-9a-f]{32})", artifact)
    if (not match or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
            or raw[0].get("sha256") != sha or upload.get("sha256") != sha or parent_id == run.name):
        return
    kind, suffix = match.groups()
    directory, node, step = (("derived/feature_recipe", "feature-recipe", "interaction") if kind == "feature_recipe"
                             else ("derived/data_operations/subset", "data-subset", "data.subset"))
    if source.get("op_node_id") != f"{node}:{suffix}":
        return
    try:
        with open_pinned_run_directory(run.parent, parent_id):
            parent = run.parent / parent_id
            if (parent / "artifacts_index.json").stat().st_size > 1024 * 1024:
                return
            index = source_records(parent)
            data_path = f"{directory}/{suffix}/data.csv"
            data = [r for r in index if r.get("artifact_id") == artifact or r.get("path") == data_path]
            if (len(data) != 1 or data[0].get("path") != data_path or data[0].get("artifact_id") != artifact
                    or data[0].get("artifact_type") != "derived_data" or data[0].get("sha256") != sha or data[0].get("step") != step):
                return
            ref = f"{directory}/{suffix}/recipe.json"
            if (parent / ref).stat().st_size > 64 * 1024:
                return
            snapshot = registered_snapshot(parent, index, ref)
    except (FileNotFoundError, PinnedRunError):
        return
    if not snapshot:
        return
    record, _, recipe = snapshot
    recipe_id = f"{kind}_recipe_{suffix}"
    if (record.get("artifact_id") != recipe_id or record.get("step") != step or record.get("artifact_type") != "metadata"
            or not isinstance(record.get("inputs"), list) or artifact not in record["inputs"] or recipe.get("schema_version") != 1
            or recipe.get("execution_key") != "exec_" + suffix or recipe.get("result") != {"artifact_id": artifact, "path": data_path}):
        return
    fields = _recipe_fields(recipe, kind, model, parent_id)
    if fields:
        emit({**fields, "model_id": model["model_id"], "model_run_id": run.name, "dataset_sha256": sha,
              "recipe_sha256": record["sha256"]}, "input_recipe", node=source["op_node_id"], ref=ref,
             source_run_id=parent_id, artifacts=[recipe_id])
