"""Runtime services have real owners behind the stable workflow entry point."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest


@pytest.fixture(params=["agent", "services"])
def runtime_parts(request):
    return Path(__file__).parents[1] / "backend/workbench" / request.param / "workflow_runtime_parts"


def test_runtime_services_are_owned_by_dependency_directed_modules():
    from workbench.services import workflow_runtime as owner
    from workbench.agent import workflow_runtime
    from workbench.agent.workflow_runtime_parts import inputs, models, projection

    assert owner is workflow_runtime
    assert workflow_runtime._workflow_input_frame is inputs._workflow_input_frame
    assert workflow_runtime._execute_model_genesis_branches is models._execute_model_genesis_branches
    assert workflow_runtime.collect_post_estimation_results is projection.collect_post_estimation_results
    assert inputs._workflow_input_frame.__module__ == inputs.__name__
    assert models._execute_model_genesis_branches.__module__ == models.__name__


@pytest.mark.parametrize("operation", ["model.joint_f_test", "model.white_test", "model.quadratic_stationary_point"])
@pytest.mark.parametrize("family", ["logit", None, "unknown"])
def test_restored_branch_obeys_the_consuming_contract(operation, family):
    from workbench.agent.workflow_runtime_parts.models import _dependent_model_branch
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.services.workflow_state import WorkflowStep, WorkflowStepResult

    step = WorkflowStep("check", operation, "v1", ("fit",), {"branch_id": "b"}, (), "bound")
    branch = {"branch_id": "b", "term_groups": {}, "branch_spec": {"model_family": family}}
    result = WorkflowStepResult(payload={"branches": [branch]}, restored_from_state=True)
    with pytest.raises(WorkflowExecutionError, match="incompatible"):
        _dependent_model_branch(step, {"fit": result})
    branch["branch_spec"]["model_family"] = "ols"
    assert _dependent_model_branch(step, {"fit": result}) == branch, "Verify the saved family before a refit"


def test_runtime_services_do_not_import_the_facade(runtime_parts):
    root = runtime_parts
    assert root.is_dir()
    for path in root.glob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                assert node.module != 'workflow_runtime', path
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {'exec', 'eval'}, path


def test_runtime_services_and_context_compiler_share_the_registered_index_reader(runtime_parts):
    from workbench.agent import context_compiler
    from workbench.services import research_history

    assert context_compiler.read_workflow_artifact_index is research_history.read_workflow_artifact_index
    root = runtime_parts
    repository_readers = {"_read_artifacts_index", "_read_artifact_records", "read_artifacts_index"}
    managed_files = {"artifacts_index.json", "graph.json", "data_profile.json"}
    violations = []
    for path in sorted(root.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                imports = {alias.name for alias in node.names}
                names = imports & repository_readers
                if "read_workflow_artifact_index" in imports:
                    assert (node.level, node.module) == (3, "services.research_history")
            elif isinstance(node, ast.Attribute) and node.attr in repository_readers:
                names = {node.attr}
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                names = {Path(node.value).name} & managed_files
            else:
                continue
            if names:
                violations.append(f"{path.name}:{node.lineno}: {', '.join(sorted(names))}")
    assert not violations, (
        "Read workflow artifact indexes through services.research_history.read_workflow_artifact_index "
        "and use context compiler accessors for other managed run files.\n"
        + "\n".join(violations)
    )


def test_runtime_registration_only_reuses_the_same_path_operation_and_inputs(tmp_path):
    from workbench.services.workflow_runtime_parts.artifacts import register_workflow_artifact
    from workbench.contracts.common.errors import WorkflowExecutionError

    index = tmp_path / "artifacts_index.json"
    index.write_text('{"artifacts":[]}')
    path = tmp_path / "output.csv"
    other = tmp_path / "other.csv"
    for target in (path, other):
        target.write_bytes(b"x\n1\n")
    request = dict(artifact_id="child", path=path, artifact_type="derived_data", step="data.subset", inputs=["data"])
    digest = register_workflow_artifact(tmp_path, **request)
    saved = index.read_bytes()
    assert register_workflow_artifact(tmp_path, **request) == digest
    for key, value in dict(artifact_id="alias", path=other, artifact_type="raw_data", step="data.append", inputs=[]).items():
        with pytest.raises(WorkflowExecutionError):
            register_workflow_artifact(tmp_path, **{**request, key: value})
    assert index.read_bytes() == saved, "Reject a second identity instead of silently rebinding an existing product"


@pytest.mark.parametrize("damage", ['"artifacts":[{}]', '"value":1e999'])
def test_runtime_registration_cannot_repair_or_overwrite_ambiguous_indexes(tmp_path, damage):
    from workbench.services.workflow_runtime_parts.artifacts import register_workflow_artifact
    from workbench.contracts.common.errors import WorkflowExecutionError

    index = tmp_path / "artifacts_index.json"
    original = "{" + damage + ',"artifacts":[]}'
    index.write_text(original)
    path = tmp_path / "output.csv"
    path.write_bytes(b"x\n1\n")
    with pytest.raises(WorkflowExecutionError):
        register_workflow_artifact(tmp_path, artifact_id="child", path=path,
                                   artifact_type="derived_data", step="data.subset", inputs=["data"])
    assert index.read_text() == original, "Reject ambiguous registry metadata before the first write"


def test_workflow_artifact_index_preserves_missing_and_legacy_indexes(tmp_path):
    from workbench.agent import context_compiler

    read_index = getattr(context_compiler, "read_workflow_artifact_index", None)
    assert callable(read_index), "the context compiler must expose the workflow artifact-index reader"
    assert read_index(tmp_path) == {"artifacts": []}
    index = {"artifacts": [{"artifact_id": "output"}], "owner": "runtime"}
    (tmp_path / "artifacts_index.json").write_text(json.dumps(index), encoding="utf-8")
    assert read_index(tmp_path) == index


@pytest.mark.parametrize(
    ("schema_version", "code"),
    [(True, "REGISTRY_VERSION_INVALID"), (0, "REGISTRY_VERSION_INVALID"),
     (2, "REGISTRY_VERSION_UNSUPPORTED")],
)
def test_workflow_artifact_index_preserves_registry_validation(tmp_path, schema_version, code):
    from workbench.agent import context_compiler
    from workbench.api_errors import WorkbenchAPIError

    read_index = getattr(context_compiler, "read_workflow_artifact_index", None)
    assert callable(read_index), "the context compiler must expose the workflow artifact-index reader"
    index = {"schema_version": schema_version, "artifacts": []}
    (tmp_path / "artifacts_index.json").write_text(json.dumps(index), encoding="utf-8")
    with pytest.raises(WorkbenchAPIError) as error:
        read_index(tmp_path)
    assert error.value.code == code


def test_runtime_service_dependencies_are_acyclic(runtime_parts):
    root = runtime_parts
    graph = {}
    for path in root.glob('*.py'):
        graph[path.stem] = {
            node.module for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module
        }

    def visit(name, ancestors):
        assert name not in ancestors, ' -> '.join([*ancestors, name])
        for dependency in graph.get(name, ()):
            visit(dependency, [*ancestors, name])

    for name in graph:
        visit(name, [])


def test_branch_receipt_cannot_be_reassigned_after_its_old_draft_disappears(tmp_path):
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.lineage.pipeline_drafts import PipelineDraftStore
    from workbench.services.workflow_runtime_parts.models import _branch_owners
    from workbench.services.workflow_state import WorkflowStateStore

    store = PipelineDraftStore(tmp_path)
    state = WorkflowStateStore(tmp_path, "wf")
    branches = [{"branch_id": "base"}]
    store.record_dedupe("draft_legacy", "other:fit:base", run_id="unrelated", executed_draft_hash="b" * 64)
    expected = _branch_owners(store, "wf", "fit", branches)
    with state.execution():
        assert _branch_owners(store, "wf", "fit", branches) == expected
    store.record_dedupe("draft_legacy", "wf:fit:base", run_id="prior", executed_draft_hash="a" * 64)
    with pytest.raises(WorkflowExecutionError, match="receipt"):
        _branch_owners(store, "wf", "fit", branches)
    with state.execution(), pytest.raises(WorkflowExecutionError, match="receipt"):
        _branch_owners(store, "wf", "fit", branches)


def test_notebook_projects_literal_dataset_ids_in_the_workflow_source(tmp_path):
    from types import SimpleNamespace
    from tests.test_workflow_runtime import _frame, _compile, _uploaded_source
    from tests.workflow_fixtures import workflow_step
    from workbench.services.workflow import execute_workflow
    from workbench.notebook.execution_results import workflow_produced_artifacts

    frame = _frame()
    root, run, data, _ = _uploaded_source(tmp_path, frame)
    plan = _compile((run, data), frame, workflow_id="source-ids", steps=[
        workflow_step("slice", "data.subset", {"columns": ["wave", "outcome"],
            "filters": [{"column": "wave", "op": "ge", "value": 1}]}),
        workflow_step("product", "data.feature_recipe", {"recipe_id": "pair", "recipe_operation_id": "interaction",
            "inputs": ["rate_a", "rate_b"], "output": "interaction", "parameters": {"left": "rate_a", "right": "rate_b"}}),
    ])
    state = execute_workflow(root, plan)
    assert state.status == "completed", state.to_dict()
    keys = {key for item in state.steps.values() for key in item.artifact_ids}
    assert any(":" in key for key in keys)
    projected = workflow_produced_artifacts(root, plan, state, SimpleNamespace(expected=[]))
    assert {item["artifact_id"] for item in projected} == keys, "Only split run-qualified model branch references"


def test_reuse_verifies_producers_without_downstream_tests(tmp_path):
    import hashlib
    from dataclasses import replace
    from workbench.services.research_history import verify_workflow_reuse
    from tests.test_workflow_runtime import _frame, _compile, _uploaded_source
    from tests.workflow_fixtures import workflow_step, model_branch
    from workbench.contracts.common.errors import WorkflowExecutionError
    from workbench.services.workflow import execute_workflow

    frame = _frame(72)
    frame["size"] = range(len(frame))
    root, run, data, _ = _uploaded_source(tmp_path, frame)
    plan = _compile((run, data), frame, workflow_id="resume-standalone", steps=[
        workflow_step("fit", "model.genesis", {"model_family": "ols", "covariance": "hac",
            "model_options": {"time_order": "size", "hac_lags": 2}, "branches": [
            model_branch("a", "outcome", ["rate_a"])]}),
    ])
    state = execute_workflow(root, plan)
    assert state.status == "completed", state.to_dict()
    assert execute_workflow(root, plan).to_dict() == state.to_dict()
    [branch] = state.steps["fit"].model_branches

    runs = set((root / "runs").iterdir())
    owner = root / "runs" / branch["run_id"]
    execution = owner / "executed_pipeline_draft.json"
    original = execution.read_bytes()
    saved = json.loads(original)
    prior = json.loads(json.dumps(branch))
    prior.pop("result_sha256")
    prior["branch_spec"].pop("model_options")
    legacy = replace(state, steps={"fit": replace(state.steps["fit"], model_branches=[prior])})
    with pytest.raises(WorkflowExecutionError, match="specification"):
        verify_workflow_reuse(root, plan, legacy)
    for key in ("run_id", "receipt"):
        saved.pop(key)
    execution.write_text(json.dumps(saved))
    verify_workflow_reuse(root, plan, legacy)
    step = plan.steps[0]
    changed = replace(step, spec={**step.spec, "model_options": {**step.spec["model_options"], "hac_lags": 4}})
    with pytest.raises(WorkflowExecutionError, match="specification"):
        verify_workflow_reuse(root, replace(plan, steps=(changed,)), legacy)
    execution.write_bytes(original)
    path = owner / "model_results" / (branch["model_id"] + ".json")
    value = json.loads(path.read_bytes())
    next(iter(value["coefficients"].values()))["estimate"] = 123.5
    path.write_text(json.dumps(value))
    with pytest.raises(WorkflowExecutionError, match="evidence|changed"):
        execute_workflow(root, plan)

    index = path.parent.parent / "artifacts_index.json"
    entries = json.loads(index.read_bytes())
    record = next(e for e in entries["artifacts"] if e["artifact_id"] == branch["model_id"])
    record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    index.write_text(json.dumps(entries))
    with pytest.raises(WorkflowExecutionError, match="changed"):
        execute_workflow(root, plan)
    assert runs == set((root / "runs").iterdir()), "Do not refit when verified results changed"


def test_rerun_respects_original_executed_controls_without_redispatch(tmp_path, monkeypatch):
    from tests.test_workflow_runtime import _frame, _compile, _uploaded_source
    from tests.workflow_fixtures import workflow_step, model_branch
    from workbench.lineage import op_contract
    from workbench.services.workflow_runtime_parts.models import _execute_model_genesis_branches

    frame = _frame(72)
    root, run, data, sha = _uploaded_source(tmp_path, frame)
    draft = _compile((run, data), frame, workflow_id="prior-editor", steps=[
        workflow_step("fit", "model.genesis", {"model_family": "ols", "branches": [
            model_branch("a", "outcome", ["rate_a"])]}),
    ])
    source = {"artifact_id": data, "node_ref": "stage:source", "sha256": sha}
    original = op_contract.genesis_model_editor_schema

    def prior_editor(family, columns):
        version, schema = original(family, columns)
        options = next(item for item in schema if item["key"] == "model_options")
        options["schema"]["properties"].pop("cluster")
        return version, schema

    with monkeypatch.context() as patch:
        patch.setattr(op_contract, "genesis_model_editor_schema", prior_editor)
        first = _execute_model_genesis_branches(root, draft, source, frame, draft.steps[0])
    runs = set((root / "runs").iterdir())
    second = _execute_model_genesis_branches(root, draft, source, frame, draft.steps[0])
    assert first.payload == second.payload
    assert runs == set((root / "runs").iterdir()), "New optional controls cannot cause a second fit"
