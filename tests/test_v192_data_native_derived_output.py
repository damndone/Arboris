import json

import pandas as pd

from tests.test_data_column_cast import _source_project
from workbench.artifacts import sha256_file
from workbench.statistical_exploration import (
    ExplorationSpec, FilterSpec, execute_exploration, exploration_fingerprint, persist_exploration,
)


def test_filtered_percentile_marks_all_source_rows_without_overwriting_inputs(tmp_path):
    source = pd.DataFrame(
        {"x": [10., 15., 20., None, 90., 100.], "keep": [1, 0, 1, 1, 0, 0]},
        index=[2, 2, 7, 1, 0, 6],
    )
    original = source.copy()
    project, run, artifact = _source_project(tmp_path, source)
    root = project / "runs" / run
    digest = sha256_file(root / "data.csv")
    spec = ExplorationSpec(
        operation="derive_boolean",
        selected_columns=("x",),
        filters=(FilterSpec(column="keep", operator="eq", value=1),),
        options={"output_name": "x", "percentile": 50, "comparison": "gte"},
    )
    result = execute_exploration(source, spec)
    derived = persist_exploration(
        project, source_run_id=run, source_node_id="stage:source", source_artifact_id=artifact,
        source_sha256=digest, spec=spec, result=result, fingerprint=exploration_fingerprint(digest, spec),
        source_frame=source,
    )["derived"]
    assert derived["threshold"] == 15.
    assert json.loads((root / derived["recipe_path"]).read_text())["definition"] == result["derived"]
    expected = original.reset_index(drop=True)
    expected["x"] = pd.array([False, True, True, None, True, True], dtype="boolean")
    assert (root / derived["artifact_path"]).read_text() == expected.to_csv(index=False)
    pd.testing.assert_frame_equal(source, original)
