"""Exercise the same transformations with a registered typed source node."""
from __future__ import annotations

import pandas as pd
import pytest

from tests import test_data_operations_v186 as data_checks
from tests.test_data_column_cast import _register_source_node_identity, _source_project
from workbench.predictive_research.contracts import FeatureRecipeV1


def _indexed_source(tmp_path, frame):
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    _register_source_node_identity(project, run_id)
    return project, run_id, artifact_id


def _recipe(operation_id: str, *, inputs: tuple[str, ...], output: str, parameters: dict) -> FeatureRecipeV1:
    return FeatureRecipeV1(
        recipe_id=f"recipe_{operation_id}",
        operation_id=operation_id,
        operation_version=1,
        inputs=inputs,
        outputs=(output,),
        output_types=("numeric",),
        parameters=parameters,
        fit_scope="stateless",
        source_artifact="source_data",
        lineage_parent="stage:source",
    )


def test_feature_recipe_preview_and_apply_persist_typed_child_and_graph_identity(tmp_path):
    data_checks.check_feature_lineage(_indexed_source, tmp_path)


@data_checks.recipe_cases
def test_feature_recipe_all_registered_operations_are_previewable(tmp_path, operation_id, inputs, output, parameters):
    data_checks.check_recipe_preview(_indexed_source, tmp_path, operation_id, inputs, output, parameters)


def test_feature_recipe_fail_closed_on_unmapped_recode(tmp_path):
    data_checks.check_unmapped_recode(_indexed_source, tmp_path)


def test_data_transform_reshape_then_subset_is_persisted_and_traceable(tmp_path):
    data_checks.check_reshape_lineage(_indexed_source, tmp_path)


def test_recode_mapping_from_json_names_numeric_values_by_their_string_form() -> None:
    """QRData 355 (6af0a0da round): {"12": 1} on int64 educ matched nothing and the default filled every row."""
    from workbench.predictive_research.contracts import ContractError
    from workbench.predictive_research.feature_recipe import apply_feature_recipe

    def recode(values, mapping, default=0):
        recipe = _recipe("recode", inputs=("educ",), output="grad", parameters={"input": "educ", "mapping": mapping, "default": default})
        return apply_feature_recipe(pd.DataFrame({"educ": values}), recipe)["grad"].tolist()

    assert recode([10, 12, 16], {"12": 1, "16": 1}) == recode([10, 12, 16], {12: 1, 16: 1}) == [0, 1, 1]
    assert recode([12.0, 12.5], {"12": 1, "12.5": 2}) == [1, 2]
    with pytest.raises(ContractError, match="names one value twice with different results: 12, 12.0"):
        recode([12.0], {"12": 1, "12.0": 2})
    with pytest.raises(ContractError, match="matched no value of educ; its keys are values of educ, e.g. '10', '12'"):
        recode([10, 12], {"99": 1})
