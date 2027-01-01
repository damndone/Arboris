"""A persisted child dataset cannot replace the sampled data of an already fitted model."""
import pytest

from tests.test_script_export_lineage_builder import build, data_path
from workbench.data_operations import DataTransformSpecV1, apply_data_transform, preview_data_transform
from workbench.graph_store import GraphStore
from workbench.data_operations.graph import downstream_models
from workbench.script_export.plan import ScriptExportRefusal


def test_table_forks_leave_saved_fit_exportable_and_changed_input_is_refused(data_path):
    project, run, *_ = data_path
    spec = DataTransformSpecV1(source_run_id=run, source_node_id="stage:cleaned",
        source_artifact_id="cleaned_dataset", operation="aggregate",
        parameters={"group_by": ["g"], "aggregations": [{"column": "y", "func": "mean", "output": "avg_y"}]})
    preview = preview_data_transform(project, spec)
    result = apply_data_transform(project, spec, preview)
    graph = GraphStore(project / "runs").read(run)
    assert result.child_node_id in graph.nodes
    assert "model:ols_1" in downstream_models(graph, "stage:cleaned")
    assert not downstream_models(graph, result.child_node_id)
    assert not preview.downstream_invalidation
    assert not any(a.get("rerun_required") for a in graph.nodes["model:ols_1"].annotations)
    assert [step.operation for step in build(data_path).plan.steps] == ["data.cleaning", "model.ols"]
    original = project / "runs" / run / "raw_snapshot/public.dta"
    before = original.read_bytes()
    try:
        original.write_bytes(before + b" ")
        with pytest.raises(ScriptExportRefusal, match="hash|SHA|changed|fingerprint"):
            build(data_path)
    finally:
        original.write_bytes(before)
