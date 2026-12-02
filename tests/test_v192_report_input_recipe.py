from pathlib import Path
import hashlib

import pytest

from workbench.artifacts import register_artifact, write_json
from workbench.report_input_recipe import emit_input_recipe
from workbench.report_research import research_draft
from workbench.services.manual_reports import _registered_snapshot, _source_records
from workbench.services.manual_report_text import render_values


@pytest.mark.parametrize("kind", ["interaction", "subset"])
def test_report_projects_only_the_fitted_dataset_recipe(tmp_path, kind):
    runs = tmp_path / "runs"
    parent = runs / "20261202_161112_236604_a05f0e26"
    child = runs / "20261202_161113_002547_92eb7b5a"
    digest = "sha256:" + "a" * 64
    interaction = kind == "interaction"
    prefix = "feature_recipe" if interaction else "subset"
    step = "interaction" if interaction else "data.subset"
    node = ("feature-recipe:" if interaction else "data-subset:") + digest
    directory = Path("derived/feature_recipe" if interaction else "derived/data_operations/subset") / digest
    source_id = prefix + "_" + digest
    recipe_id = prefix + "_recipe_" + digest
    data = parent / directory / "data.csv"
    data.parent.mkdir(parents=True)
    data.write_bytes(b"registered source")
    raw = child / "raw_snapshot/data.csv"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(data.read_bytes())
    for run in (parent, child):
        write_json(run / "artifacts_index.json", {"artifacts": []})
    register_artifact(child, "raw_data.csv", raw, "raw_data", "import", [])
    register_artifact(parent, source_id, data, "derived_data", step, ["cleaned_dataset"])
    recipe = {"schema_version": 1, "execution_key": "exec_" + digest,
              "result": {"artifact_id": source_id, "path": (directory / "data.csv").as_posix()}}
    if interaction:
        recipe.update(payload_schema="workbench.prediction.feature-recipe", operation_id=step, operation_version=1,
                      inputs=["group", "period"], outputs=["product"], parameters={"left": "group", "right": "period"})
    else:
        params = {"filters": [{"column": "county", "op": "ne", "value": "PalmBeach"}]}
        spec = {"operation_id": step, "operation_version": "v1", "source_run_id": parent.name, "parameters": params}
        recipe.update(payload_schema="workbench.data-operation", spec=spec,
                      preview={**spec, "row_count_before": 67, "row_count_after": 66})
    path = parent / directory / "recipe.json"
    write_json(path, recipe)
    register_artifact(parent, recipe_id, path, "metadata", step, ["cleaned_dataset", source_id])
    sha = hashlib.sha256(data.read_bytes()).hexdigest()
    source = {"source_run_id": parent.name, "source_artifact_id": source_id, "op_node_id": node, "source_sha256": sha}
    inputs = {"run_input_schema_version": 1, "dataset_source": source, "upload": {"sha256": sha},
              "source_lineage": {"dataset_source": source}}
    write_json(child / "run_inputs.json", inputs)
    terms = ["group", "period", "product"] if interaction else ["votes"]
    model = {"model_id": "ols_1", "model_type": "ols", "nobs": 66, "intercept": True, "y_column": "y",
             "x_columns": terms, "formula": "y ~ " + " + ".join(terms),
             "coefficients": {t: {"estimate": i} for i, t in enumerate(["Intercept", *terms])}}

    def project():
        projected = []
        def capture(value, field, **kwargs):
            projected.append((value, field, kwargs))
        emit_input_recipe(child, _source_records(child), [model], capture, _source_records, _registered_snapshot)
        return projected

    (fields, field, owner), = project()
    assert owner["source_run_id"] == parent.name and owner["artifacts"] == [recipe_id]
    facts = []
    def add(key, val, node, ref, run, artifacts):
        facts.append({"id": f"f_{len(facts):010x}", "field": key, "value": val,
                      "source": {"node_key": node, "result_ref": ref, "run_id": run, "artifact_ids": artifacts}})
    for key, value in fields.items():
        add(field + "/" + key, value, owner["node"], owner["ref"], parent.name, [recipe_id])
    for key, value in {"model/id": "ols_1", "model/model_type": "ols", "model/nobs": 66,
                       "model/r_squared": .85116745853, **({"coefficient/product/estimate": 6.525,
                       "coefficient/product/ci_lower": -4.706, "coefficient/product/ci_upper": 17.76,
                       "coefficient/product/p_value": .255} if interaction else {})}.items():
        add(key, value, "model:ols_1", "model_results:ols_1", child.name, [])
    text = render_values(research_draft(facts, [], []), {f["id"]: f for f in facts}).split("## Research question")[0]
    if interaction:
        assert all(word in text for word in ["group", "period", "product", "6.525", "-4.706", "17.76", "0.255", "zero"])
        assert "caused" not in text and "difference-in-differences" not in text
    else:
        assert all(word in text for word in ["county", "PalmBeach", "66", "0.8512"])
    # A valid recipe from a different dataset is not evidence about this fit.
    write_json(child / "run_inputs.json", {**inputs, "upload": {"sha256": "b" * 64}})
    assert not project()
    # Dereferencing either observation file would fail, even for the valid case.
    data.unlink()
    raw.unlink()
    write_json(child / "run_inputs.json", inputs)
    assert project()
