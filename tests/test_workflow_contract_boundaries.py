"""Workflow contracts have explicit owners and one live declaration registry."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
import subprocess
import sys

import pytest

from tests.workflow_fixtures import dependent_step, workflow_step
from workbench.agent import workflow_contracts as facade


PARTS = Path(facade.__file__).parents[1] / "contracts" / "workflow"
OWNERS = {
    "contracts": ("StepSpecContract", "pack_step_contract"),
    "declarations": ("_data_management_step_contracts", "_string_list_field_schema"),
    "registry": ("WorkflowStepContractRegistry", "register_workflow_step", "workflow_step_vocabulary"),
    "validation": ("validate_model_genesis_spec", "_validate_step_spec"),
    "graph": ("validate_workflow_steps", "_topological_order"),
    "proposal": ("workflow_proposal_schema", "validate_workflow_operation", "workflow_authorization"),
}


@pytest.mark.parametrize("owner,names", OWNERS.items())
def test_contract_behavior_has_one_explicit_owner(owner: str, names: tuple[str, ...]) -> None:
    assert (PARTS / f"{owner}.py").is_file(), f"missing contract owner: {owner}"
    module = importlib.import_module(f"workbench.contracts.workflow.{owner}")
    assert importlib.import_module(f"workbench.agent.workflow_contract_parts.{owner}") is module
    for name in names:
        implementation = getattr(module, name)
        assert getattr(facade, name) is implementation
        assert implementation.__module__ == module.__name__


def test_contract_parts_do_not_import_facade_or_form_cycles() -> None:
    assert PARTS.is_dir(), "workflow contract parts must be real modules"
    edges: dict[str, set[str]] = {}
    for path in PARTS.glob("*.py"):
        imports: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                target = node.module or ""
                assert "workflow_contracts" not in target
                if node.level == 1 and target in OWNERS:
                    imports.add(target)
                elif node.level == 1 and not target:
                    imports.update(alias.name for alias in node.names if alias.name in OWNERS)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"exec", "eval"}
        edges[path.stem] = imports
    def visit(name: str, ancestors: set[str]) -> None:
        assert name not in ancestors, f"contract import cycle at {name}"
        for dependency in edges.get(name, ()):
            visit(dependency, ancestors | {name})
    for name in edges:
        visit(name, set())


def test_one_admission_for_a_fixed_input_and_fresh_default_options():
    from workbench.contracts.common.errors import OperationValidationError
    from workbench.contracts.workflow.validation import _validate_step_spec

    operation = "test.chi_square"
    supplied = {"column_bindings": {"columns": ["a", "b"]}}
    first = _validate_step_spec(operation, supplied)
    assert first["input_mode"] == "frame" and "options" not in supplied
    first["options"]["other"] = True
    assert _validate_step_spec(operation, supplied)["options"] == {}
    for value in (None, "other"):
        with pytest.raises(OperationValidationError, match="input_mode"):
            _validate_step_spec(operation, {**supplied, "input_mode": value})


def test_registration_preserves_public_view_identity_and_order(monkeypatch: pytest.MonkeyPatch) -> None:
    assert (PARTS / "registry.py").is_file(), "registry must have one explicit owner"
    registry = importlib.import_module("workbench.agent.workflow_contract_parts.registry")
    original = facade.workflow_step_operations()
    contract = facade.StepSpecContract(
        summary="Boundary test declaration.", fields={}, dispatcher_key="test.boundary",
    )
    monkeypatch.setitem(facade.WORKFLOW_STEP_SPEC_CONTRACTS, "test.contract_boundary", contract)
    assert facade.WORKFLOW_STEP_SPEC_CONTRACTS is registry.WORKFLOW_STEP_SPEC_CONTRACTS
    assert facade.WORKFLOW_STEP_OPERATIONS is registry.WORKFLOW_STEP_OPERATIONS

    assert facade.STEP_CONSUMES_INPUT_FRAME is registry.STEP_CONSUMES_INPUT_FRAME
    assert facade.STEP_PRODUCES_DATASET is registry.STEP_PRODUCES_DATASET
    assert facade.STEP_REPLAYABLE_BY_RECIPE is registry.STEP_REPLAYABLE_BY_RECIPE
    assert facade.workflow_step_operations() == (*original, "test.contract_boundary")
    assert facade.workflow_step_vocabulary()["step_operations"]["test.contract_boundary"] == contract.to_payload()
    del facade.WORKFLOW_STEP_SPEC_CONTRACTS["test.contract_boundary"]
    assert facade.workflow_step_operations() == original
    assert facade.WORKFLOW_STEP_OPERATIONS is registry.WORKFLOW_STEP_OPERATIONS


def test_runtime_reloads_replay_eligibility_when_an_operation_changes(monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    from workbench.agent.workflow_runtime_parts import inputs
    from workbench.contracts.workflow import registry

    operation = next(iter(registry.STEP_REPLAYABLE_BY_RECIPE))
    producer = SimpleNamespace(step_id="source", operation_id=operation)
    draft = SimpleNamespace(steps=(producer,))
    graph = {"result": ("source",)}
    declarations = registry.WORKFLOW_STEP_SPEC_CONTRACTS
    for allowed in (True, False, True):
        monkeypatch.setitem(declarations, operation, replace(declarations[operation], replayable_by_recipe=allowed))
        assert (operation in registry.STEP_REPLAYABLE_BY_RECIPE) is allowed
        assert inputs._upstream_numeric_steps(draft, "result", graph) == ((producer,) if allowed else ())


def test_entry_points_bind_the_same_transitive_source_and_refuse_independent_producers(monkeypatch):
    from tests.test_workflow_seam import _explore_step, _numeric_step
    from workbench.agent.workflow_contract_parts import graph, registry

    monkeypatch.setattr(registry, "STEP_REPLAYABLE_BY_RECIPE", frozenset())
    derived = _numeric_step("derive", "product")
    profile = {**_explore_step("profile"), "depends_on": ["derive"]}
    final = {**_explore_step("final"), "depends_on": ["profile"]}
    steps = [final, profile, derived]
    assert graph.implied_sources(steps) == {"profile": "derive", "final": "derive"}
    order = facade.validate_workflow_steps(steps)
    assert order[-1]["spec"]["source"] == {"from_step": "derive", "output": "produced_dataset"}
    assert order[-1]["depends_on"] == ["profile", "derive"]
    assert "source" not in final["spec"] and final["depends_on"] == ["profile"]
    parallel = [{**final, "depends_on": ["profile", "other"]}, profile, derived, _numeric_step("other", "second")]
    assert graph.implied_sources(parallel) == {"profile": "derive"}
    with pytest.raises(facade.OperationValidationError, match="independent"):
        facade.validate_workflow_steps(parallel)
    for edge in (["final"], ["missing"]):
        invalid = [final, profile, {**derived, "depends_on": edge}]
        assert graph.implied_sources(invalid) == {}
        with pytest.raises(facade.OperationValidationError, match="cycle|unknown step"):
            facade.validate_workflow_steps(invalid)


def test_every_registry_mutation_invalidates_selected_inputs_and_expired_contexts():
    from contextvars import copy_context
    from workbench.research_contracts import current_compilation

    registry = facade.WORKFLOW_STEP_SPEC_CONTRACTS
    name = "test.boundary_extension"
    assert name not in registry
    step = registry["statistical.explore"]
    with facade.workflow_compilation():
        copied = copy_context()
        revision = registry.revision
        try:
            registry.setdefault(name, step)
            assert registry.revision > revision and name in facade.STEP_CONSUMES_INPUT_FRAME
            revision = registry.revision
            assert registry.pop(name) is step and registry.revision > revision
            assert name not in facade.STEP_CONSUMES_INPUT_FRAME
            revision = registry.revision
            registry |= {name: step}
            assert registry.revision > revision and registry.popitem() == (name, step)
            with pytest.raises(TypeError):
                registry.setdefault(name, object())
        finally:
            if name in registry:
                del registry[name]
    assert copied.run(current_compilation) is None


def test_compiled_plan_cache_is_local_typed_and_invalidated_by_its_inputs(monkeypatch):
    from workbench.agent import workflow

    calls = []
    make = workflow._make_step

    def track(**kwargs):
        calls.append(kwargs["step_id"])
        return make(**kwargs)

    monkeypatch.setattr(workflow, "_make_step", track)
    target = {"run_id": "r", "node_ref": "stage:source", "artifact_id": "data"}
    step = workflow_step("profile", "statistical.explore", {"operation": "summarize", "selected_columns": ["x"]})

    def build(source="first", columns=("x",), extra=None, variant="a"):
        return workflow.compile_workflow(workflow_id=variant, available_columns=columns, target=target, steps=[step],
            preconditions={"context_fingerprint": "c", "source_artifact_fingerprint": source,
                           "data_input_bindings": {"profile": {"options": extra}}})

    with facade.workflow_compilation():
        first = build()
        first.steps[0].spec["selected_columns"].clear()
        second = build(variant="b")
        assert second.steps[0].spec["selected_columns"] == ["x"]
        assert second.workflow_id == "b" and second.plan_fingerprint == first.plan_fingerprint
        assert len(calls) == 1, "Reuse immutable compiled steps without reusing the workflow identity"
        with pytest.raises(facade.OperationValidationError, match="missing column"):
            build(columns=["absent"])
        assert build("changed").plan_fingerprint != first.plan_fingerprint
        assert build(extra=1).plan_fingerprint != build(extra=1.0).plan_fingerprint
        declarations = facade.WORKFLOW_STEP_SPEC_CONTRACTS
        monkeypatch.setitem(declarations, "statistical.explore", declarations["statistical.explore"])
        assert build().plan_fingerprint == first.plan_fingerprint and len(calls) == 5
    assert build().plan_fingerprint == first.plan_fingerprint and len(calls) == 6


def test_invalid_reference_never_enters_the_checked_graph_cache():
    step = workflow_step("turn", "model.quadratic_stationary_point", {"branch_id": "candidate", "column": "age"})
    with facade.workflow_compilation():
        for _ in range(2):
            with pytest.raises(facade.OperationValidationError, match="missing column"):
                facade.validate_workflow_steps([step], available_columns=["other"])
            with pytest.raises(facade.OperationValidationError, match="direct model dependency"):
                facade.validate_workflow_steps([step], available_columns=["age"])


def test_workflow_compilation_only_reuses_an_unchanged_structure_in_its_own_scope(monkeypatch):
    from workbench.agent.workflow_contract_parts import graph

    calls = []
    check = graph._validate_step_spec

    def counted(operation, spec):
        calls.append(operation)
        return check(operation, spec)

    monkeypatch.setattr(graph, "_validate_step_spec", counted)
    original = [workflow_step("s", "statistical.explore", {"operation": "summarize", "selected_columns": ["x"]})]
    with facade.workflow_compilation():
        first = facade.validate_workflow_steps(original)
        second = facade.validate_workflow_steps(first, available_columns=["x"])
        first[0]["spec"]["selected_columns"].append("absent")
        assert second[0]["spec"]["selected_columns"] == ["x"]
        assert facade.validate_workflow_steps(original) == second and len(calls) == 1
        with pytest.raises(facade.OperationValidationError, match="missing column"):
            facade.validate_workflow_steps(original, available_columns=["y"])
        with pytest.raises(facade.OperationValidationError, match="missing column"):
            facade.validate_workflow_steps(first, available_columns=["x"])
        for dependency in ("s", "unknown"):
            with pytest.raises(facade.OperationValidationError, match="depends on"):
                facade.validate_workflow_steps([{**original[0], "depends_on": [dependency]}])
        before = len(calls)
        declarations = facade.WORKFLOW_STEP_SPEC_CONTRACTS
        monkeypatch.setitem(declarations, "statistical.explore", declarations["statistical.explore"])
        assert facade.validate_workflow_steps(original) == second and len(calls) == before + 1
        assert graph._graph_key([1]) != graph._graph_key([True])
        assert graph._graph_key([["x"]]) != graph._graph_key([("x",)])
    assert facade.validate_workflow_steps(original) == second and len(calls) == before + 2


@pytest.mark.parametrize("first", ("registry", "facade"))
def test_cold_import_order_does_not_require_facade_bootstrap(first: str) -> None:
    script = """
import importlib
import sys
import workbench.agent as agent

assert not any(m.startswith('workbench.agent.') for m in sys.modules)
assert set(agent.__all__) <= set(dir(agent))
if sys.argv[1] == 'registry':
    registry = importlib.import_module('workbench.agent.workflow_contract_parts.registry')
    assert 'workbench.agent.workflow_contracts' not in sys.modules
    facade = importlib.import_module('workbench.agent.workflow_contracts')
else:
    facade = importlib.import_module('workbench.agent.workflow_contracts')
    registry = importlib.import_module('workbench.agent.workflow_contract_parts.registry')
assert facade.WORKFLOW_STEP_SPEC_CONTRACTS is registry.WORKFLOW_STEP_SPEC_CONTRACTS
assert facade.WORKFLOW_STEP_OPERATIONS is registry.WORKFLOW_STEP_OPERATIONS
assert facade.workflow_step_operations()
assert all('workbench.agent.' + name not in sys.modules for name in ('core', 'orchestrator', 'model'))
from workbench.agent import *
assert all(globals()[name] is getattr(agent, name) for name in agent.__all__)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", script, first],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("columns", [["x", "y"], ["x"]])
def test_inherited_projection_must_be_capable_of_supplying_consumer_inputs(columns):
    from workbench.agent.workflow_contract_parts.graph import implied_sources

    steps = [workflow_step("subset", "data.subset", {"columns": columns}),
             dependent_step("read", "statistical.explore", ["subset"],
                 {"operation": "summarize", "selected_columns": ["x"]}),
             {"step_id": "fit", "operation_id": "model.genesis", "depends_on": ["read"],
              "spec": {"model_family": "ols", "branches": [{"branch_id": "primary", "outcome": "y",
                                                            "predictors": ["x"]}]}}]
    if "y" in columns:
        assert implied_sources(steps)["fit"] == "subset"
        assert facade.validate_workflow_steps(steps)[-1]["spec"]["source"]["from_step"] == "subset"
    else:
        assert "fit" not in implied_sources(steps), "Do not infer an indirect source that drops a bound column"
        with pytest.raises(facade.OperationValidationError, match="does not declare a source") as failure:
            facade.validate_workflow_steps(steps)
        assert "source.from_step" in failure.value.refusal_fix["decide"]


def test_workbench_resolves_all_methods_and_validates_data_without_the_agent():
    subprocess.run([sys.executable, "-B", "-c", """
import sys
sys.modules['workbench.agent'] = None
from workbench.research_intents import compile_intent
from workbench.research_orchestration import STEPS, validate_workflow_steps
from workbench.contracts.common.errors import OperationValidationError
from workbench.research_contracts import workflow_compilation
from workbench.services.operation_catalog import research_contract
import pandas as pd

assert STEPS
for method in STEPS:
    assert research_contract(method).step is STEPS[method]
sample = {'step_id': 'select', 'operation_id': 'data.subset',
          'spec': {'filters': [{'column': 'category', 'op': 'eq', 'value': 'A'}]}}
with workflow_compilation():
    validate_workflow_steps([sample], available_columns=['category'])
    for columns, step in [(['absent'],sample),(['category'],dict(sample,spec={'unexpected':1}))]:
        try:
            validate_workflow_steps([step], available_columns=columns)
        except OperationValidationError:
            continue
        raise AssertionError('Keep invalid field and source checks in Workbench')
intent = {'design': 'compose', 'goals': [{'capability': 'test.causal_direction',
          'bindings': {'columns': ['arm', 'response']}}]}
frame = pd.DataFrame({'arm': [0, 1] * 20, 'response': range(40)})
steps, preview, _ = compile_intent(intent, {}, frame)
assert steps and preview['input_checks'][0]['code'] == 'METHOD_NOT_APPLICABLE'
from workbench.services.workflow_capability_registry import workflow_capability_registry
import numpy as np
rng = np.random.default_rng(51)
continuous = pd.DataFrame(rng.exponential(size=(180, 3)), columns=['a', 'b', 'c'])
binary = (continuous > 0.5).astype(int)
for family, data, options in (
    ('causal_direction', continuous, {'bootstrap_replications': 50}),
    ('discrete_causal_graph', binary, {'bootstrap_replications': 50}),
    ('t_tests', frame, {'group_column': 'arm'}),
    ('proportions', binary[['a', 'b']], {'group_column': 'a', 'outcome_column': 'b'}),
):
    op = workflow_capability_registry().require('test.' + family)
    bound = op.validate({'operation_id': op.operation_id, 'input_mode': 'frame',
                         'column_bindings': {'columns': list(data)}, 'options': options})
    result = op.execute(data, bound)
    op.validate_result(result)
    assert result['result']['results'] and result['correction_scope'] == 'named:' + family
assert not any(k.startswith('workbench.agent.') for k in sys.modules)
"""], check=True)
