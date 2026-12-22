"""Workflow input contracts, execution, persisted lineage, recovery and discovery.

The executor must consume the declared producer, persist the same identity in
the graph, recipe, registry and state, and never substitute the root dataset.
Follow both derived and direct reads through publication and a second pass.
The P7 and data-operation suites cover their registered operations separately."""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pandas as pd
import pytest

from tests.test_data_column_cast import _source_project
from tests.workflow_fixtures import workflow_step, dependent_step, model_branch
from workbench.contracts.common.errors import OperationValidationError
from workbench.agent.workflow import (
    PERSISTED_STEP_OUTPUT,
    WorkflowExecutionError,
    WorkflowExecutor,
    WorkflowStepResult,
    WorkflowStepState,
    compile_workflow,
)
from workbench.agent import workflow_contracts
from workbench.agent.workflow_contracts import (
    validate_workflow_steps,
    workflow_step_vocabulary,
)
from workbench.agent.workflow_runtime import build_workflow_step_executor
from workbench.artifacts import read_json, sha256_file, write_json
from workbench.graph_store import GraphStore
from workbench.statistical_exploration import resolve_statistical_source


def _numeric_step(step_id: str, output_name: str) -> dict:
    return workflow_step(step_id, "statistical.derive_numeric", {
        "recipes": [
            {
                "operator": "multiply",
                "input_columns": ["size", "weight"],
                "output_name": output_name,
            }
        ]
    })


def test_step_spec_accepts_a_source_commitment() -> None:
    """A step may declare that its input is another step's output."""

    downstream = _numeric_step("second", "doubled_again")
    downstream["spec"]["source"] = {"from_step": "first", "output": "produced_dataset"}
    steps = [_numeric_step("first", "doubled"), downstream]

    ordered = validate_workflow_steps(steps)

    assert [item["step_id"] for item in ordered] == ["first", "second"]
    assert ordered[1]["spec"]["source"] == {
        "from_step": "first",
        "output": "produced_dataset",
    }


def _step_with_source(source: object) -> list[dict]:
    """One otherwise-valid plan whose single step carries the given source."""

    step = _numeric_step("only", "doubled")
    step["spec"]["source"] = source
    return [step]


def test_explicit_null_source_is_rejected_rather_than_dropped() -> None:
    """A written-out `source: null` is a malformed commitment, not an absent one."""

    with pytest.raises(
        OperationValidationError, match=r"step only source must be an object"
    ):
        validate_workflow_steps(_step_with_source(None))


def test_non_object_source_is_rejected() -> None:
    """A bare step id is not a source commitment."""

    with pytest.raises(
        OperationValidationError, match=r"step only source must be an object"
    ):
        validate_workflow_steps(_step_with_source("first"))


def test_source_with_unknown_field_is_rejected() -> None:
    """Naming the unknown field is what lets the author correct it."""

    with pytest.raises(
        OperationValidationError,
        match=r"step only source contains unknown field\(s\): column",
    ):
        validate_workflow_steps(
            _step_with_source(
                {"from_step": "first", "output": "produced_dataset", "column": "size"}
            )
        )


@pytest.mark.parametrize("from_step", ["", 7, None])
def test_source_without_a_usable_from_step_is_rejected(from_step: object) -> None:
    """from_step must actually name a step."""

    with pytest.raises(
        OperationValidationError,
        match=r"step only source\.from_step must name another step in this plan",
    ):
        validate_workflow_steps(
            _step_with_source({"from_step": from_step, "output": "produced_dataset"})
        )


def test_source_output_outside_the_supported_set_is_rejected() -> None:
    """The output key is a closed set, so a near-miss fails loudly."""

    with pytest.raises(
        OperationValidationError,
        match=r"step only source\.output must be one of: produced_dataset",
    ):
        validate_workflow_steps(
            _step_with_source({"from_step": "first", "output": "produced_data"})
        )


def test_malformed_from_step_is_a_format_error_not_an_unknown_step() -> None:
    with pytest.raises(
        OperationValidationError,
        match=r"step only source\.from_step must name another step in this plan",
    ):
        validate_workflow_steps(
            _step_with_source({"from_step": "not an id!!", "output": "produced_dataset"})
        )


def test_source_commitment_to_an_unknown_step_is_rejected() -> None:
    """A dangling reference is a compile error, not a runtime surprise."""

    downstream = _numeric_step("second", "doubled_again")
    downstream["spec"]["source"] = {"from_step": "absent", "output": "produced_dataset"}

    with pytest.raises(OperationValidationError, match="unknown step"):
        validate_workflow_steps([_numeric_step("first", "doubled"), downstream])


def test_source_commitment_to_itself_is_rejected() -> None:
    """A step cannot be its own input; that is a plan with no starting point."""

    step = _numeric_step("only", "doubled")
    step["spec"]["source"] = {"from_step": "only", "output": "produced_dataset"}

    with pytest.raises(OperationValidationError, match="refers to itself"):
        validate_workflow_steps([step])


def test_source_commitment_to_a_step_that_produces_no_dataset_is_rejected() -> None:
    """Only steps that persist a dataset can be consumed as an input."""

    downstream = _numeric_step("second", "doubled_again")
    downstream["spec"]["source"] = {"from_step": "explored", "output": "produced_dataset"}
    steps = [
        workflow_step("explored", "statistical.explore", {"operation": "corr", "selected_columns": ["size", "outcome"]}),
        downstream,
    ]

    with pytest.raises(OperationValidationError, match="does not produce a dataset"):
        validate_workflow_steps(steps)


def test_source_commitment_implies_a_dependency() -> None:
    """Declaring an input is declaring an ordering; the DAG must reflect it."""

    downstream = _numeric_step("second", "doubled_again")
    downstream["spec"]["source"] = {"from_step": "first", "output": "produced_dataset"}

    ordered = validate_workflow_steps([downstream, _numeric_step("first", "doubled")])

    assert [item["step_id"] for item in ordered] == ["first", "second"]
    assert ordered[1]["depends_on"] == ["first"]


def test_source_commitment_cannot_form_a_cycle() -> None:
    """A reference is a dependency, so the existing cycle refusal covers it."""

    first = _numeric_step("first", "doubled")
    first["spec"]["source"] = {"from_step": "second", "output": "produced_dataset"}
    second = _numeric_step("second", "doubled_again")
    second["spec"]["source"] = {"from_step": "first", "output": "produced_dataset"}

    with pytest.raises(OperationValidationError, match="cycle"):
        validate_workflow_steps([first, second])


def _chain_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "size": [1.0, 2.0, 3.0, 4.0],
            "weight": [3.0, 3.0, 3.0, 3.0],
            "outcome": [2.0, 4.0, 6.0, 8.0],
            "wave": ["a", "a", "b", "b"],
        }
    )


def _compiled_chain(tmp_path: Path, steps: list[dict]):
    frame = _chain_frame()
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    draft = compile_workflow(
        workflow_id="wf_seam",
        target={
            "run_id": run_id,
            "node_ref": "stage:source",
            "artifact_id": artifact_id,
        },
        preconditions={"context_fingerprint": "sha256:fixture"},
        steps=steps,
        available_columns=list(frame.columns),
    )
    return project, draft


def test_a_dataset_producing_step_publishes_a_resolvable_binding(tmp_path: Path) -> None:
    """The output block carries everything a downstream step needs to resolve."""

    project, draft = _compiled_chain(tmp_path, [_numeric_step("first", "doubled")])
    executor = build_workflow_step_executor(project, draft)

    result = executor(draft.steps[0], {})

    produced = result.payload["produced_dataset"]
    assert set(produced) == {
        "schema_version",
        "run_id",
        "node_ref",
        "artifact_id",
        "content_sha256",
        "dataset_kind",
        "result_fingerprint",
    }
    assert produced["schema_version"] == "workflow-produced-dataset.v1"
    assert produced["run_id"] == draft.target["run_id"]
    assert produced["result_fingerprint"] == result.result_fingerprint

    context, published = resolve_statistical_source(
        project,
        source_run_id=produced["run_id"],
        source_node_id=produced["node_ref"],
        source_artifact_id=produced["artifact_id"],
    )

    assert produced["content_sha256"] == context["source_sha256"]
    assert list(published["doubled"]) == [3.0, 6.0, 9.0, 12.0]


def _chained_step(step_id: str, from_step: str, output_name: str, on_column: str) -> dict:
    """A step that reads another step's output and derives from a column in it."""

    step = _numeric_step(step_id, output_name)
    step["spec"]["source"] = {"from_step": from_step, "output": "produced_dataset"}
    step["spec"]["recipes"] = [
        {
            "operator": "multiply",
            "input_columns": [on_column, "size"],
            "output_name": output_name,
        }
    ]
    return step


def _compiled_scale_chain(tmp_path):
    project, draft = _compiled_chain(
        tmp_path,
        [
            _numeric_step("first", "doubled"),
            _chained_step("second", "first", "scaled", "doubled"),
        ],
    )
    return project, draft


def test_a_chained_plan_runs_end_to_end_with_the_right_numbers(tmp_path: Path) -> None:
    """A weight of three makes both derived columns independently checkable and distinguishable from the inputs."""
    project, draft = _compiled_scale_chain(tmp_path)

    state = WorkflowExecutor(project).execute(
        draft, build_workflow_step_executor(project, draft)
    )

    assert state.steps["second"].status == "completed", state.steps["second"].error
    frame = pd.read_csv(
        _artifact_path(
            project,
            str(draft.target["run_id"]),
            state.steps["second"].artifact_ids[0],
        )
    )
    assert list(frame["doubled"]) == [3.0, 6.0, 9.0, 12.0]
    assert list(frame["scaled"]) == [3.0, 12.0, 27.0, 48.0]


def test_a_chained_step_reads_the_bytes_the_upstream_step_published(
    tmp_path: Path,
) -> None:
    """Reindex the edited output so the current index and bytes agree.
    The original binding must still reject them. Replaying the recipe on the root would hide this mismatch."""
    project, draft = _compiled_scale_chain(tmp_path)
    executor = build_workflow_step_executor(project, draft)
    upstream = executor(draft.steps[0], {})

    produced = upstream.payload["produced_dataset"]
    persisted = _artifact_path(project, produced["run_id"], produced["artifact_id"])
    tampered = pd.read_csv(persisted)
    tampered["doubled"] = [30.0, 60.0, 90.0, 120.0]
    persisted.write_text(tampered.to_csv(index=False), encoding="utf-8")
    _reindex_artifact(project, produced["run_id"], produced["artifact_id"], persisted)

    with pytest.raises(WorkflowExecutionError, match="different content"):
        executor(draft.steps[1], {"first": upstream})


def test_an_unresolved_source_refuses_rather_than_falling_back(tmp_path: Path) -> None:
    """An absent producer and a completed producer missing the promised output need different recovery actions."""
    project, draft = _compiled_scale_chain(tmp_path)
    executor = build_workflow_step_executor(project, draft)

    with pytest.raises(
        WorkflowExecutionError,
        match=r"workflow step second source first has not completed",
    ):
        executor(draft.steps[1], {})


def test_an_upstream_without_the_declared_binding_refuses(tmp_path: Path) -> None:
    project, draft = _compiled_scale_chain(tmp_path)
    executor = build_workflow_step_executor(project, draft)
    upstream = executor(draft.steps[0], {})
    without_binding = WorkflowStepResult(
        artifact_ids=list(upstream.artifact_ids),
        row_counts=dict(upstream.row_counts),
        result_fingerprint=upstream.result_fingerprint,
        payload={
            key: value
            for key, value in upstream.payload.items()
            if key != "produced_dataset"
        },
    )

    with pytest.raises(
        WorkflowExecutionError,
        match=r"workflow step second source first published no 'produced_dataset' binding",
    ):
        executor(draft.steps[1], {"first": without_binding})


def _reindex_artifact(
    project: Path, run_id: str, artifact_id: str, path: Path
) -> None:
    """Re-record an artifact's digest so the run index agrees with its file."""

    index_path = project / "runs" / run_id / "artifacts_index.json"
    index = read_json(index_path)
    for record in index["artifacts"]:
        if record["artifact_id"] == artifact_id:
            record["sha256"] = sha256_file(path)
            write_json(index_path, index)
            return
    raise AssertionError(f"unregistered artifact: {artifact_id}")


def _artifact_path(project: Path, run_id: str, artifact_id: str) -> Path:
    """Locate a registered artifact's file through the run's own index."""

    run_root = project / "runs" / run_id
    index = read_json(run_root / "artifacts_index.json")
    for record in index["artifacts"]:
        if record["artifact_id"] == artifact_id:
            return run_root / record["path"]
    raise AssertionError(f"unregistered artifact: {artifact_id}")


def test_a_second_dataset_producer_alongside_a_source_is_rejected() -> None:
    """Two upstream datasets, one read: refuse rather than discard one silently."""

    downstream = _chained_step("second", "first", "scaled", "doubled")
    downstream["depends_on"] = ["unrelated"]

    with pytest.raises(
        OperationValidationError,
        match=r"step second declares more than one data source",
    ):
        validate_workflow_steps(
            [
                _numeric_step("first", "doubled"),
                _numeric_step("unrelated", "sidelined"),
                downstream,
            ]
        )


def test_the_declared_source_own_ancestors_are_not_a_second_source() -> None:
    """A chain is one source, not three: only strays outside the lineage fail."""

    ordered = validate_workflow_steps(
        [
            _numeric_step("base", "doubled"),
            _chained_step("middle", "base", "scaled", "doubled"),
            _chained_step("last", "middle", "rescaled", "scaled"),
        ]
    )

    assert [item["step_id"] for item in ordered] == ["base", "middle", "last"]


def test_a_step_that_never_receives_the_frame_cannot_declare_a_source() -> None:
    """A step without a frame cannot truthfully record that it used a dataset."""
    report = dependent_step("report", "report.compose", ["first"], {
        "sections": ["descriptives"],
        "source": {"from_step": "first", "output": "produced_dataset"},
    })

    with pytest.raises(
        OperationValidationError,
        match=r"step report operation report\.compose does not read a workflow input frame",
    ):
        validate_workflow_steps([_numeric_step("first", "doubled"), report])


def test_an_unreplayable_producer_upstream_of_a_sourceless_step_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disable recipe replay to check that one source is inferred and competing sources require a choice."""
    from workbench.agent.workflow_contract_parts import registry

    monkeypatch.setattr(registry, "STEP_REPLAYABLE_BY_RECIPE", frozenset())

    downstream = _numeric_step("second", "scaled")
    downstream["depends_on"] = ["first", "other"]

    with pytest.raises(
        OperationValidationError,
        match=r"step second does not declare a source, so it reads the original table",
    ):
        validate_workflow_steps([_numeric_step("first", "doubled"), _numeric_step("other", "tripled"), downstream])

    downstream["depends_on"] = ["first"]
    ordered = validate_workflow_steps([_numeric_step("first", "doubled"), downstream])
    assert ordered[1]["spec"]["source"] == {"from_step": "first", "output": "produced_dataset"}


def test_a_replayed_producer_keeps_the_sourceless_path() -> None:
    downstream = _numeric_step("second", "scaled")
    downstream["depends_on"] = ["first"]
    ordered = validate_workflow_steps([_numeric_step("first", "doubled"), downstream])
    assert "source" not in ordered[1]["spec"]


def test_a_source_beside_spec_is_read_from_there_and_two_different_ones_are_refused() -> None:
    """QRData 355 and 390 (3f281a47 round) wrote source beside spec."""

    downstream = _numeric_step("second", "scaled")
    downstream["source"] = {"from_step": "first", "output": "produced_dataset"}
    ordered = validate_workflow_steps([_numeric_step("first", "doubled"), downstream])
    assert ordered[1]["spec"]["source"]["from_step"] == "first" and ordered[1]["depends_on"] == ["first"]
    downstream["spec"] = {**downstream["spec"], "source": {"from_step": "other", "output": "produced_dataset"}}
    with pytest.raises(OperationValidationError, match="one source beside spec and a different one inside it"):
        validate_workflow_steps([_numeric_step("first", "doubled"), downstream])


def test_the_replay_path_and_the_compile_rule_read_the_same_declaration() -> None:
    """The compiler and the runtime must agree on which steps can be replayed by recipe."""
    declared = {
        operation_id
        for operation_id, contract in workflow_contracts.WORKFLOW_STEP_SPEC_CONTRACTS.items()
        if contract.replayable_by_recipe
    }

    assert workflow_contracts.STEP_REPLAYABLE_BY_RECIPE == declared
    assert declared <= workflow_contracts.STEP_PRODUCES_DATASET


def _binding_but(tmp_path: Path, **overrides: object):
    """A completed upstream whose published binding has been tampered with."""

    project, draft = _compiled_scale_chain(tmp_path)
    executor = build_workflow_step_executor(project, draft)
    upstream = executor(draft.steps[0], {})
    binding = {**upstream.payload["produced_dataset"], **overrides}
    for key, value in overrides.items():
        if value is None:
            binding.pop(key, None)
    tampered = dataclasses.replace(
        upstream, payload={**upstream.payload, "produced_dataset": binding}
    )
    return draft, executor, {"first": tampered}


@pytest.mark.parametrize("change", ["missing", "extra", "reversed"])
def test_verify_the_dataset_and_companion_as_one_ordered_receipt(tmp_path, change):
    draft, executor, previous = _binding_but(tmp_path)
    first = previous["first"]
    table, recipe = first.artifact_ids
    ids = {"missing": [table], "extra": [table, recipe, recipe], "reversed": [recipe, table]}
    with pytest.raises(WorkflowExecutionError, match="companion"):
        executor(draft.steps[1], {"first": dataclasses.replace(first, artifact_ids=ids[change])})


def test_a_binding_from_an_unknown_schema_version_is_refused(tmp_path: Path) -> None:
    draft, executor, previous = _binding_but(tmp_path, schema_version="workflow-produced-dataset.v2")

    with pytest.raises(WorkflowExecutionError, match=r"published a .* binding, but this runtime reads"):
        executor(draft.steps[1], previous)


def test_a_binding_missing_a_required_field_names_the_field(tmp_path: Path) -> None:
    """A bare KeyError here becomes error="'node_ref'" and tells the reader nothing."""

    draft, executor, previous = _binding_but(tmp_path, node_ref=None)

    with pytest.raises(WorkflowExecutionError, match=r"incomplete binding, missing: node_ref"):
        executor(draft.steps[1], previous)


def test_a_binding_from_another_run_is_refused_rather_than_dangling(
    tmp_path: Path,
) -> None:
    """A parent from a different run would leave a dangling graph edge even if its bytes were identical."""
    draft, executor, previous = _binding_but(tmp_path, run_id="run_elsewhere")

    with pytest.raises(
        WorkflowExecutionError,
        match=r"published a binding on run run_elsewhere, but this workflow runs on run",
    ):
        executor(draft.steps[1], previous)


def _run_chain(tmp_path: Path) -> tuple[Path, object, dict]:
    """Run `first -> second` where `second` declares `first` as its source."""

    project, draft = _compiled_scale_chain(tmp_path)
    executor = build_workflow_step_executor(project, draft)
    upstream = executor(draft.steps[0], {})
    downstream = executor(draft.steps[1], {"first": upstream})
    return project, draft, {"first": upstream, "second": downstream}


def _derived_node_id(result: WorkflowStepResult) -> str:
    return str(result.payload["produced_dataset"]["node_ref"])


def test_a_chained_step_claims_its_upstream_as_its_graph_parent(tmp_path: Path) -> None:
    """Cross-check the graph, recipe and artifact inputs independently, including the original-table case."""
    project, draft, results = _run_chain(tmp_path)

    graph = GraphStore(project / "runs").read(str(draft.target["run_id"]))
    upstream_node = _derived_node_id(results["first"])
    child_node = _derived_node_id(results["second"])

    assert graph.nodes[child_node].parent_stage_id == upstream_node
    assert graph.nodes[upstream_node].parent_stage_id == "stage:source"
    assert graph.edges[f"edge:{child_node}"].source_id == upstream_node
    assert graph.branches[
        graph.nodes[child_node].branch_id
    ].forked_from_node_id == upstream_node


def test_a_chained_step_records_its_upstream_dataset_in_the_recipe(
    tmp_path: Path,
) -> None:
    project, draft, results = _run_chain(tmp_path)

    upstream = results["first"].payload["produced_dataset"]
    recipe_path = _artifact_path(
        project,
        str(draft.target["run_id"]),
        results["second"].artifact_ids[1],
    )
    recipe = read_json(recipe_path)

    assert recipe["source"]["artifact_id"] == upstream["artifact_id"]
    assert recipe["source"]["sha256"] == upstream["content_sha256"]


def test_a_chained_step_registers_its_upstream_artifact_as_its_input(
    tmp_path: Path,
) -> None:
    """The artifacts index is the other lineage record, and must agree."""

    project, draft, results = _run_chain(tmp_path)

    upstream_artifact = results["first"].payload["produced_dataset"]["artifact_id"]
    data_artifact_id, recipe_artifact_id = results["second"].artifact_ids[:2]
    index = read_json(
        project / "runs" / str(draft.target["run_id"]) / "artifacts_index.json"
    )
    records = {item["artifact_id"]: item for item in index["artifacts"]}

    assert records[data_artifact_id]["inputs"] == [upstream_artifact]
    assert records[recipe_artifact_id]["inputs"] == [
        upstream_artifact,
        data_artifact_id,
    ]


def test_a_sourceless_step_still_claims_the_original_table(tmp_path: Path) -> None:
    project, draft = _compiled_chain(tmp_path, [_numeric_step("first", "doubled")])
    executor = build_workflow_step_executor(project, draft)

    result = executor(draft.steps[0], {})

    run_id = str(draft.target["run_id"])
    node_id = _derived_node_id(result)
    graph = GraphStore(project / "runs").read(run_id)
    assert graph.nodes[node_id].parent_stage_id == str(draft.target["node_ref"])
    assert graph.edges[f"edge:{node_id}"].source_id == str(draft.target["node_ref"])

    data_artifact_id, recipe_artifact_id = result.artifact_ids[:2]
    recipe = read_json(_artifact_path(project, run_id, recipe_artifact_id))
    assert recipe["source"]["artifact_id"] == str(draft.target["artifact_id"])
    context, _frame = resolve_statistical_source(
        project,
        source_run_id=run_id,
        source_node_id=str(draft.target["node_ref"]),
        source_artifact_id=str(draft.target["artifact_id"]),
    )
    assert recipe["source"]["sha256"] == context["source_sha256"]

    index = read_json(project / "runs" / run_id / "artifacts_index.json")
    records = {item["artifact_id"]: item for item in index["artifacts"]}
    assert records[data_artifact_id]["inputs"] == [str(draft.target["artifact_id"])]
    assert records[recipe_artifact_id]["inputs"] == [
        str(draft.target["artifact_id"]),
        data_artifact_id,
    ]


def _meta_frame() -> pd.DataFrame:
    """A frame big enough to estimate on, with a column worth deriving."""

    from tests.fixtures.models.ets.known_truth import short_stable_series

    stable = short_stable_series().frame(
        time_column="date", value_column="outcome"
    ).iloc[:48]
    return pd.DataFrame(
        {
            "wave": [1, 2, 3, 4] * 12,
            "time": pd.date_range("2020-01-01", periods=48, freq="D"),
            "date": stable["date"].tolist(),
            "outcome": stable["outcome"].tolist(),
            "rate_a": [float(index % 17) for index in range(48)],
            "rate_b": [float((index * 7) % 13) for index in range(48)],
            "size": [200.0 + index * 7 for index in range(48)],
            "group": ["a" if index % 2 == 0 else "b" for index in range(48)],
            "category": [
                "a" if index % 3 == 0 else "b" if index % 3 == 1 else "c"
                for index in range(48)
            ],
            "binary_category": [
                "majority" if index < 42 else "minority" for index in range(48)
            ],
            "missing_a": [
                None if index in {4, 17} else float(index) for index in range(48)
            ],
            "missing_b": [
                None if index in {3, 20} else float(index * 2)
                for index in range(48)
            ],
        }
    )


def _sourced(step: dict, from_step: str = "first") -> dict:
    step["spec"]["source"] = {"from_step": from_step, "output": "produced_dataset"}
    return step


def _generic_spec(bindings: dict, options: dict | None = None) -> dict:
    return {
        "input_mode": "frame",
        "column_bindings": bindings,
        "options": {} if options is None else options,
    }


def _meta_plan(*, secondary_run_id: str, secondary_artifact_id: str) -> list[dict]:
    """Each consumer must identify the same published dataset even when it uses different columns."""
    first = workflow_step("first", "statistical.derive_numeric", {
        "recipes": [
            {
                "operator": "multiply",
                "input_columns": ["size", "rate_a"],
                "output_name": "scaled",
            }
        ]
    })
    consumers = [
        workflow_step("detail", "statistical.explore", {
            "operation": "summarize_detail",
            "selected_columns": ["size", "scaled"],
        }),
        workflow_step("scatter", "statistical.explore", {
            "operation": "scatter",
            "plots": [{"x_column": "scaled", "y_column": "outcome"}],
        }),
        workflow_step("chained", "statistical.derive_numeric", {
            "recipes": [
                {
                    "operator": "multiply",
                    "input_columns": ["scaled", "size"],
                    "output_name": "rescaled",
                }
            ]
        }),
        dependent_step("split", "statistical.derive_boolean", ["detail"], {
            "recipes": [
                {
                    "source_column": "size",
                    "percentile": 25,
                    "comparison": "lte",
                    "output_name": "small_unit",
                }
            ]
        }),
        dependent_step("compare", "statistical.derived_group_summarize", ["split"], {
            "groups": [
                {
                    "source_column": "size",
                    "percentile": 25,
                    "comparison": "lte",
                    "output_name": "small_unit",
                }
            ],
            "summarize_columns": ["outcome"],
        }),
        workflow_step("models", "model.genesis", {
            "model_family": "ols",
            "covariance": "unadjusted",
            "branches": [
                {
                    "branch_id": "curved",
                    "outcome": "outcome",
                    "predictors": ["scaled", "rate_b"],
                    "polynomials": [{"column": "scaled", "degree": 2}],
                }
            ],
        }),
        dependent_step("joint", "model.joint_f_test", ["models"], {
            "branch_id": "curved",
            "term_selectors": [{"kind": "linear", "column": "rate_b"}],
        }),
        dependent_step("white", "model.white_test", ["models"], {"branch_id": "curved"}),
        dependent_step(
            "stationary", "model.quadratic_stationary_point", ["models"], {"branch_id": "curved", "column": "scaled"}),
        workflow_step("iv_models", "model.genesis", {
            "model_family": "iv_2sls",
            "iv_endog": ["size"],
            "iv_instruments": ["rate_a"],
            "covariance": "robust",
            "branches": [model_branch("iv", "outcome", ["rate_b"])],
        }),
        dependent_step("ar", "iv.ar_confidence", ["iv_models"], {"model_ref": "step:iv_models:iv"}),
        dependent_step("first_stage", "iv.first_stage", ["iv_models"], {"model_ref": "step:iv_models:iv"}),
        *[
            workflow_step(f"named_{name}", f"test.{name}", _generic_spec({"columns": columns}))
            for name, columns in (
                ("correlations", ["size", "rate_a"]),
                ("rank_correlations", ["size", "rate_a"]),
                ("t_tests", ["outcome", "group"]),
                ("anova", ["outcome", "category"]),
                ("nonparametric", ["outcome", "group"]),
                ("chi_square", ["group", "category"]),
                ("fisher_exact", ["group", "binary_category"]),
            )
        ],
        workflow_step("named_evidence", "test.evidence", _generic_spec(
            {"columns": ["outcome", "rate_a", "rate_b"]},
            {
                "reference_means": {"outcome": 20.0},
                "paired_columns": [["rate_a", "rate_b"]],
            },
        )),
        workflow_step("mice", "imputation.mice", _generic_spec(
            {"columns": ["missing_a", "missing_b"]},
            {"max_iter": 2, "random_seed": 7, "max_missing_rate": 0.4},
        )),
        *[
            workflow_step(f"resample_{name}", f"resample.{name}", _generic_spec(
                {"outcome": "wave", "features": ["size", "rate_a"]},
                {"random_seed": 7},
            ))
            for name in ("smote", "oversample", "undersample")
        ],
        *[
            workflow_step(model_type, f"prediction.{model_type}", _generic_spec(
                {"outcome": "outcome", "features": ["size", "rate_a"]},
                {
                    "final_holdout_fraction": 0.2,
                    "cv_folds": 3,
                    "shuffle": True,
                    "random_seed": 7,
                    "data_structure": "iid",
                },
            ))
            for model_type in (
                "prediction_lasso",
                "prediction_ridge",
                "prediction_random_forest",
            )
        ],
        workflow_step("ets", "model.time_series.ets", _generic_spec(
            {"time": "date", "value": "outcome"},
            {
                "time_index_semantics": "regular_calendar",
                "error": "add",
                "trend": "add",
                "seasonal": None,
                "damped_trend": False,
            },
        )),
        workflow_step("arma", "model.time_series.arma_garch", _generic_spec(
            {"time": "date", "value": "outcome"},
            {
                "time_index_semantics": "business_or_trading_observations",
                "transform": "level",
                "transform_confirmed": True,
                "selection_mode": "manual",
                "arma": {"p": 1, "q": 0, "constant_mode": "include"},
                "variance": {"model": "garch", "garch_p": 1, "garch_q": 1},
                "estimation_strategy": "joint",
                "innovation_distribution": "normal",
                "validation": {"validation_n": 4, "refit_every": 2},
                "random_seed": 7,
            },
        )),
        workflow_step("auto", "model.auto", _generic_spec(
            {"outcome": "outcome", "features": ["scaled", "rate_b"]}
        )),
        workflow_step("data_merge", "data.merge", {
            "secondary_run_id": secondary_run_id,
            "secondary_node_id": "stage:source",
            "secondary_artifact_id": secondary_artifact_id,
            "keys": ["outcome"],
            "how": "left",
            "indicator": "merge_status",
        }),
        workflow_step("data_append", "data.append", {
            "secondary_run_id": secondary_run_id,
            "secondary_node_id": "stage:source",
            "secondary_artifact_id": secondary_artifact_id,
            "schema_policy": "union",
        }),
        workflow_step("data_reshape", "data.reshape", {
            "direction": "wide_to_long",
            "id_columns": ["wave", "outcome"],
            "value_columns": ["rate_a", "rate_b"],
            "var_name": "metric",
            "value_name": "metric_value",
        }),
        workflow_step("data_subset", "data.subset", {
            "columns": ["wave", "scaled"],
            "filters": [{"column": "wave", "op": "ge", "value": 1}],
        }),
        workflow_step("data_feature_recipe", "data.feature_recipe", {
            "recipe_id": "meta_interaction",
            "recipe_operation_id": "interaction",
            "inputs": ["rate_a", "rate_b"],
            "output": "rate_interaction",
            "parameters": {"left": "rate_a", "right": "rate_b"},
        }),
        workflow_step("data_dedupe", "data.dedupe", {"columns": ["wave", "outcome"], "keep": "first"}),
        workflow_step("data_rename", "data.rename", {"mapping": {"scaled": "scaled_renamed"}}),
        workflow_step("data_aggregate", "data.aggregate", {
            "group_by": ["wave"],
            "aggregations": [
                {"column": "outcome", "func": "mean", "output": "outcome_mean"}
            ],
        }),
        workflow_step("data_fill_missing", "data.fill_missing", {
            "strategies": [{"column": "rate_a", "strategy": "mean"}],
        }),
        workflow_step("data_tsset", "data.tsset", {"time_column": "time", "frequency": "D"}),
        workflow_step("data_lag", "data.lag", {"columns": ["outcome"], "lags": [1]}),
    ]
    return [first, *map(_sourced, consumers)]


_LINEAGE_META_STEPS: dict[str, tuple[str, ...]] = {
    "statistical.derive_numeric": ("chained",),
    "statistical.explore": ("detail", "scatter"),
    "statistical.derive_boolean": ("split",),
    "statistical.derived_group_summarize": ("compare",),
    "model.genesis": ("models",),
    "model.joint_f_test": ("joint",),
    "model.white_test": ("white",),
    "model.quadratic_stationary_point": ("stationary",),
    "iv.ar_confidence": ("ar",),
    "iv.first_stage": ("first_stage",),
    "data.merge": ("data_merge",),
    "data.append": ("data_append",),
    "data.reshape": ("data_reshape",),
    "data.subset": ("data_subset",),
    "data.feature_recipe": ("data_feature_recipe",),
    "data.dedupe": ("data_dedupe",),
    "data.rename": ("data_rename",),
    "data.aggregate": ("data_aggregate",),
    "data.fill_missing": ("data_fill_missing",),
    "data.tsset": ("data_tsset",),
    "data.lag": ("data_lag",),
    "test.anova": ("named_anova",),
    "test.chi_square": ("named_chi_square",),
    "test.correlations": ("named_correlations",),
    "test.evidence": ("named_evidence",),
    "test.fisher_exact": ("named_fisher_exact",),
    "test.nonparametric": ("named_nonparametric",),
    "test.rank_correlations": ("named_rank_correlations",),
    "test.t_tests": ("named_t_tests",),
    "imputation.mice": ("mice",),
    "resample.smote": ("resample_smote",),
    "resample.oversample": ("resample_oversample",),
    "resample.undersample": ("resample_undersample",),
    "prediction.prediction_lasso": ("prediction_lasso",),
    "prediction.prediction_ridge": ("prediction_ridge",),
    "prediction.prediction_random_forest": ("prediction_random_forest",),
    "model.time_series.arma_garch": ("arma",),
    "model.time_series.ets": ("ets",),
    "model.auto": ("auto",),
}

_LINEAGE_META_UNRECORDED: dict[str, str] = {}


def _meta_project(tmp_path: Path):
    """A project whose source run carries the upload model.genesis re-estimates from."""

    from workbench.lineage.run_inputs import write_run_inputs
    from workbench.lineage.upload_store import store_upload_bytes

    frame = _meta_frame()
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    upload_sha = store_upload_bytes(
        project, frame.to_csv(index=False).encode("utf-8"), filename="fixture.csv"
    )
    write_run_inputs(
        project / "runs" / run_id,
        form={"model_type": "auto", "y": "", "x": ""},
        upload={"sha256": upload_sha, "filename": "fixture.csv"},
        rerun_of=None,
        from_node=None,
        rerun_reason="initial",
        override_hash=None,
        dag_hash="fixture-dag",
    )
    draft = compile_workflow(
        workflow_id="wf_lineage_meta",
        target={"run_id": run_id, "node_ref": "stage:source", "artifact_id": artifact_id},
        preconditions={"context_fingerprint": "sha256:fixture"},
        steps=_meta_plan(
            secondary_run_id=run_id,
            secondary_artifact_id=artifact_id,
        ),
        available_columns=list(frame.columns),
    )
    return project, draft


def _exploration_claims(project: Path, draft, step_id: str, result) -> dict[str, dict[str, str]]:
    """Every persisted exploration record this step wrote, and its named source."""

    run_id = str(draft.target["run_id"])
    claims: dict[str, dict[str, str]] = {}
    for artifact_id in result.artifact_ids:
        path = _artifact_path(project, run_id, artifact_id)
        if path.suffix == ".json":
            payload = read_json(path)
            if not isinstance(payload, dict) or "source_artifact_id" not in payload:
                continue
            claims[f"{step_id}:{artifact_id}"] = {
                "artifact_id": str(payload["source_artifact_id"]),
                "sha256": str(payload["source_sha256"]),
            }
            continue
        if path.suffix != ".txt":
            continue
        lines = dict(
            line.split(": ", 1)
            for line in path.read_text(encoding="utf-8").splitlines()
            if ": " in line
        )
        if "source_artifact_id" not in lines:
            continue
        claims[f"{step_id}:{artifact_id}"] = {
            "artifact_id": lines["source_artifact_id"],
            "sha256": lines["source_sha256"],
        }
    return claims


def _numeric_recipe_claims(project: Path, draft, step_id: str, result) -> dict[str, dict[str, str]]:
    """The replayable recipe plus the graph edge the derived dataset hangs from."""

    run_id = str(draft.target["run_id"])
    recipe = read_json(_artifact_path(project, run_id, result.artifact_ids[1]))
    node_id = str(result.payload["produced_dataset"]["node_ref"])
    graph = GraphStore(project / "runs").read(run_id)
    return {
        f"{step_id}:recipe": {
            "artifact_id": str(recipe["source"]["artifact_id"]),
            "sha256": str(recipe["source"]["sha256"]),
        },
        f"{step_id}:graph": {"node_ref": str(graph.nodes[node_id].parent_stage_id)},
    }


def _post_estimation_claims(project: Path, draft, step_id: str, result) -> dict[str, dict[str, str]]:
    """The `source` block of the persisted test/post-estimation artifact."""

    run_id = str(draft.target["run_id"])
    payload = read_json(_artifact_path(project, run_id, result.artifact_ids[0]))
    source = payload["source"]
    return {
        f"{step_id}:artifact": {
            "artifact_id": str(source["artifact_id"]),
            "node_ref": str(source["node_ref"]),
            "sha256": str(source["sha256"]),
        }
    }


def _genesis_claims(project: Path, draft, step_id: str, result) -> dict[str, dict[str, str]]:
    """The exploration context stored on every Genesis draft this step created."""

    from workbench.lineage.pipeline_drafts import PipelineDraftStore

    store = PipelineDraftStore(project)
    claims: dict[str, dict[str, str]] = {}
    for summary in store.list():
        stored = store.get(summary["draft_id"])
        context = stored.draft.get("exploration_context") or {}
        if context.get("workflow_step_id") != step_id:
            continue
        claims[f"{step_id}:{summary['draft_id']}"] = {
            "artifact_id": str(context["source_artifact_id"]),
            "node_ref": str(context["source_node_id"]),
            "sha256": str(context["source_sha256"]),
        }
    return claims


def _data_management_claims(
    project: Path, draft, step_id: str, result
) -> dict[str, dict[str, str]]:
    """Read data-operation provenance from all three durable records."""

    run_id = str(draft.target["run_id"])
    binding = result.payload["produced_dataset"]
    data_artifact_id = str(binding["artifact_id"])
    recipe_artifact_id = str(result.artifact_ids[1])
    index = read_json(project / "runs" / run_id / "artifacts_index.json")
    records = {item["artifact_id"]: item for item in index["artifacts"]}
    data_record = records[data_artifact_id]
    recipe = read_json(_artifact_path(project, run_id, recipe_artifact_id))
    source_sha = (
        recipe.get("preview", {}).get("source_sha256")
        if isinstance(recipe.get("preview"), dict)
        else recipe.get("source_sha256")
    )
    graph = GraphStore(project / "runs").read(run_id)
    child = graph.nodes[str(binding["node_ref"])]
    return {
        f"{step_id}:artifact-input": {
            "artifact_id": str(data_record["inputs"][0]),
        },
        f"{step_id}:recipe": {
            "sha256": str(source_sha),
        },
        f"{step_id}:graph": {
            "node_ref": str(child.parent_stage_id),
        },
    }


def _p5_lineage_claims(project: Path, draft, step_id: str, result) -> dict[str, dict[str, str]]:
    """Read P5 source claims from the persisted artifact envelopes/index."""

    run_id = str(draft.target["run_id"])
    run_root = project / "runs" / run_id
    index = read_json(run_root / "artifacts_index.json")
    records = {
        str(item["artifact_id"]): item
        for item in index["artifacts"]
        if isinstance(item, dict) and isinstance(item.get("artifact_id"), str)
    }
    claims: dict[str, dict[str, str]] = {}

    def add_claim(where: str, source: object) -> None:
        if not isinstance(source, dict):
            return
        artifact_id = source.get("artifact_id")
        if not isinstance(artifact_id, str) or not artifact_id:
            return
        claim = {"artifact_id": artifact_id}
        for field in ("node_ref", "sha256"):
            value = source.get(field)
            if isinstance(value, str) and value:
                claim[field] = value
        claims[where] = claim

    for artifact_id in result.artifact_ids:
        record = records.get(str(artifact_id))
        if record is None:
            continue
        path = run_root / str(record["path"])
        if path.is_file() and path.suffix == ".json":
            payload = read_json(path)
            if isinstance(payload, dict):
                add_claim(f"{step_id}:{artifact_id}:source", payload.get("source"))
                metadata = payload.get("metadata")
                if isinstance(metadata, dict):
                    add_claim(f"{step_id}:{artifact_id}:metadata", metadata)
                    dataset_ref = metadata.get("dataset_ref")
                    if isinstance(dataset_ref, str) and dataset_ref:
                        claims[f"{step_id}:{artifact_id}:dataset_ref"] = {
                            "artifact_id": dataset_ref
                        }
        if record.get("artifact_type") == "prediction_packet":
            inputs = record.get("inputs")
            if isinstance(inputs, list):
                for index, source_artifact in enumerate(inputs):
                    if isinstance(source_artifact, str) and source_artifact:
                        claims[f"{step_id}:{artifact_id}:input:{index}"] = {
                            "artifact_id": source_artifact
                        }
    return claims

_LINEAGE_META_READERS = {
    "statistical.derive_numeric": _numeric_recipe_claims,
    "statistical.explore": _exploration_claims,
    "statistical.derive_boolean": _exploration_claims,
    "statistical.derived_group_summarize": _exploration_claims,
    "model.genesis": _genesis_claims,
    "model.joint_f_test": _post_estimation_claims,
    "model.white_test": _post_estimation_claims,
    "model.quadratic_stationary_point": _post_estimation_claims,
    "iv.ar_confidence": _post_estimation_claims,
    "iv.first_stage": _post_estimation_claims,
    "data.merge": _data_management_claims,
    "data.append": _data_management_claims,
    "data.reshape": _data_management_claims,
    "data.subset": _data_management_claims,
    "data.feature_recipe": _data_management_claims,
    "data.dedupe": _data_management_claims,
    "data.rename": _data_management_claims,
    "data.aggregate": _data_management_claims,
    "data.fill_missing": _data_management_claims,
    "data.tsset": _data_management_claims,
    "data.lag": _data_management_claims,
    "test.anova": _p5_lineage_claims,
    "test.chi_square": _p5_lineage_claims,
    "test.correlations": _p5_lineage_claims,
    "test.evidence": _p5_lineage_claims,
    "test.fisher_exact": _p5_lineage_claims,
    "test.nonparametric": _p5_lineage_claims,
    "test.rank_correlations": _p5_lineage_claims,
    "test.t_tests": _p5_lineage_claims,
    "imputation.mice": _p5_lineage_claims,
    "resample.smote": _p5_lineage_claims,
    "resample.oversample": _p5_lineage_claims,
    "resample.undersample": _p5_lineage_claims,
    "prediction.prediction_lasso": _p5_lineage_claims,
    "prediction.prediction_ridge": _p5_lineage_claims,
    "prediction.prediction_random_forest": _p5_lineage_claims,
    "model.time_series.arma_garch": _p5_lineage_claims,
    "model.time_series.ets": _p5_lineage_claims,
    "model.auto": _p5_lineage_claims,
}


def test_the_lineage_case_registry_covers_every_consuming_operation() -> None:
    """Require a reader or a stated exception for each frame consumer.
    Generic capabilities share a publisher. P7 and data operations have declaration-wide
    checks in test_p7_workflow_integration.py and test_data_operation_registry.py."""
    from workbench.agent.p7_pack_registry import p7_pack_registry
    from workbench.agent.workflow_capability_registry import (
        declared_workflow_capability_ids,
    )

    generic_consumers = set(declared_workflow_capability_ids()) & set(
        workflow_contracts.STEP_CONSUMES_INPUT_FRAME
    )
    assert generic_consumers

    from workbench.data_operation_registry import data_operation_declarations

    declared_data_operations = {
        declaration.workflow_operation_id for declaration in data_operation_declarations()
    }
    covered = (
        set(_LINEAGE_META_STEPS)
        | set(_LINEAGE_META_UNRECORDED)
        | declared_data_operations
        | (set(p7_pack_registry.operation_ids()) & set(workflow_contracts.STEP_CONSUMES_INPUT_FRAME))
        | generic_consumers
    )

    assert covered == set(workflow_contracts.STEP_CONSUMES_INPUT_FRAME)
    assert not (set(_LINEAGE_META_STEPS) & set(_LINEAGE_META_UNRECORDED))
    assert set(_LINEAGE_META_READERS) == set(_LINEAGE_META_STEPS)


def test_every_consuming_operation_records_the_dataset_it_actually_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compare every persisted source claim with the derived table actually consumed.
    With imblearn unavailable the test supplies a sampler to isolate provenance.
    The transcript is checked alongside structured metadata. CSV and PDF exports carry values only."""
    import importlib.util

    if importlib.util.find_spec("imblearn") is None:
        import workbench.prediction as prediction

        class _LineageSampler:
            def fit_resample(self, features, target):
                return features.reset_index(drop=True), target.reset_index(drop=True)

        monkeypatch.setattr(
            prediction,
            "build_sampler",
            lambda *args, **kwargs: _LineageSampler(),
        )

    project, draft = _meta_project(tmp_path)
    executor = build_workflow_step_executor(project, draft)
    by_id = {step.step_id: step for step in draft.steps}

    results: dict[str, WorkflowStepResult] = {}
    for step in draft.steps:
        results[step.step_id] = executor(step, results)

    binding = results["first"].payload["produced_dataset"]
    expected = {
        "artifact_id": str(binding["artifact_id"]),
        "node_ref": str(binding["node_ref"]),
        "sha256": str(binding["content_sha256"]),
    }
    assert expected["artifact_id"] != str(draft.target["artifact_id"])
    assert expected["node_ref"] != str(draft.target["node_ref"])

    checked: dict[str, dict[str, str]] = {}
    for operation_id, step_ids in _LINEAGE_META_STEPS.items():
        reader = _LINEAGE_META_READERS[operation_id]
        for step_id in step_ids:
            assert by_id[step_id].operation_id == operation_id
            claims = reader(project, draft, step_id, results[step_id])
            assert claims, f"{operation_id} wrote no source reference to read back"
            checked.update(claims)

    assert checked
    lies = [
        f"{where} records {field}={value!r}, but the step read {expected[field]!r}"
        for where, claim in sorted(checked.items())
        for field, value in sorted(claim.items())
        if value != expected[field]
    ]
    assert not lies, "lineage records name a dataset the step never read:\n" + "\n".join(lies)


def _state_path(project: Path, workflow_id: str = "wf_seam") -> Path:
    return project / "workbench" / "workflows" / f"{workflow_id}.jsonl"


def _state_records(project: Path, workflow_id: str = "wf_seam") -> list[dict]:
    return [
        json.loads(line)
        for line in _state_path(project, workflow_id).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _interrupted_chain(tmp_path: Path):
    """Simulate an interruption after publication and resume from disk with a fresh executor."""
    project, draft = _compiled_scale_chain(tmp_path)
    real = build_workflow_step_executor(project, draft)

    def interrupted(step, previous):
        if step.step_id == "second":
            raise WorkflowExecutionError("simulated interruption")
        return real(step, previous)

    first_pass = WorkflowExecutor(project).execute(draft, interrupted)
    assert first_pass.status == "failed"
    assert first_pass.steps["first"].status == "completed"
    assert first_pass.steps["second"].status == "failed"
    return project, draft, real


def test_a_resumed_chain_can_still_resolve_the_upstream_binding(tmp_path: Path) -> None:
    project, draft, real = _interrupted_chain(tmp_path)

    resumed = WorkflowExecutor(project).execute(draft, real)

    assert resumed.steps["second"].status == "completed", resumed.steps["second"].error
    assert resumed.status == "completed"


def test_the_published_binding_reaches_the_persisted_state_file(tmp_path: Path) -> None:
    project, draft, _ = _interrupted_chain(tmp_path)

    completed = [
        record
        for record in _state_records(project)
        if record["steps"]["first"]["status"] == "completed"
    ]
    assert completed, "the first step never reached a completed state record"
    binding = completed[-1]["steps"]["first"]["produced_dataset"]

    assert binding["schema_version"] == "workflow-produced-dataset.v1"
    assert binding["run_id"] == draft.target["run_id"]
    assert binding["artifact_id"] != str(draft.target["artifact_id"])
    assert binding["node_ref"] != str(draft.target["node_ref"])
    _, published = resolve_statistical_source(
        project,
        source_run_id=str(binding["run_id"]),
        source_node_id=str(binding["node_ref"]),
        source_artifact_id=str(binding["artifact_id"]),
    )
    assert list(published["doubled"]) == [3.0, 6.0, 9.0, 12.0]


def test_only_the_declared_output_binding_is_persisted(tmp_path: Path) -> None:
    """Persist the versioned binding. Leave the potentially large output_columns in the live response."""
    project, _, _ = _interrupted_chain(tmp_path)

    completed = [
        record
        for record in _state_records(project)
        if record["steps"]["first"]["status"] == "completed"
    ][-1]["steps"]["first"]

    assert "output_columns" not in completed
    assert "payload" not in completed


def test_the_persisted_output_key_is_the_whole_supported_set() -> None:
    """Adding a source output requires a corresponding persistence and restore path."""
    assert workflow_contracts.SUPPORTED_STEP_OUTPUTS == {PERSISTED_STEP_OUTPUT}


def test_a_state_record_without_a_binding_still_loads(tmp_path: Path) -> None:
    """State written before binding persistence must not break on read."""

    legacy = WorkflowStepState.from_dict(
        {
            "step_id": "first",
            "fingerprint": "sha256:legacy",
            "status": "completed",
            "artifact_ids": ["workflow_derived_numeric_legacy"],
            "row_counts": {"doubled": 4},
            "error": None,
            "result_fingerprint": "sha256:legacy",
        }
    )

    assert legacy.produced_dataset is None
    assert legacy.model_branches is None
    assert legacy.status == "completed"


def test_non_list_persisted_model_branches_are_refused_rather_than_read() -> None:
    """A corrupt branch record must not be rebound to post-estimation."""

    with pytest.raises(WorkflowExecutionError, match=r"model_branches.*list of objects"):
        WorkflowStepState.from_dict(
            {
                "step_id": "estimate",
                "fingerprint": "sha256:legacy",
                "status": "completed",
                "model_branches": {"branch_id": "curved"},
            }
        )


def test_a_non_object_persisted_binding_is_refused_rather_than_read(tmp_path: Path) -> None:
    """A corrupt binding in the state file is not a binding with missing keys."""

    with pytest.raises(WorkflowExecutionError, match=r"produced_dataset.*must be an object"):
        WorkflowStepState.from_dict(
            {
                "step_id": "first",
                "fingerprint": "sha256:legacy",
                "status": "completed",
                "produced_dataset": "workflow_derived_numeric_legacy",
            }
        )


def test_a_binding_lost_across_resume_names_the_persistence_gap(tmp_path: Path) -> None:
    """Recovery must distinguish old state with no stored binding from a producer that never published one."""
    project, draft, real = _interrupted_chain(tmp_path)

    stripped = []
    for record in _state_records(project):
        for step_state in record["steps"].values():
            step_state.pop(PERSISTED_STEP_OUTPUT, None)
        stripped.append(json.dumps(record, ensure_ascii=False))
    _state_path(project).write_text("\n".join(stripped) + "\n", encoding="utf-8")

    resumed = WorkflowExecutor(project).execute(draft, real)

    assert resumed.steps["second"].status == "failed"
    error = resumed.steps["second"].error or ""
    assert "did not survive" in error, error
    assert "persisted workflow state" in error, error
    assert "published no" not in error, error
    assert "re-running the plan from the start" in error, error
    assert "without publishing the binding" in error, error


def test_a_step_publishing_an_unstorable_binding_fails_rather_than_losing_it(
    tmp_path: Path,
) -> None:
    """Reject a malformed binding at publication while the producer and cause are still identifiable."""
    project, draft = _compiled_scale_chain(tmp_path)
    real = build_workflow_step_executor(project, draft)

    def publishes_a_list(step, previous):
        result = real(step, previous)
        if step.step_id != "first":
            return result
        return dataclasses.replace(
            result,
            payload={**result.payload, "produced_dataset": ["not", "an", "object"]},
        )

    state = WorkflowExecutor(project).execute(draft, publishes_a_list)

    assert state.steps["first"].status == "failed"
    error = state.steps["first"].error or ""
    assert "produced_dataset that must be an object, got list" in error, error
    assert state.steps["first"].produced_dataset is None
    assert state.steps["second"].status == "blocked"


def _head_variant(input_columns: list[str]) -> list[dict]:
    """Keep the target and downstream spec fixed to isolate the effect of changing the upstream recipe."""
    first = _numeric_step("first", "doubled")
    first["spec"]["recipes"][0]["input_columns"] = input_columns
    return [first, _chained_step("second", "first", "scaled", "doubled")]


def _two_plans_on_one_project(tmp_path: Path, plan_a: list[dict], plan_b: list[dict]):
    frame = _chain_frame()
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    target = {"run_id": run_id, "node_ref": "stage:source", "artifact_id": artifact_id}

    def build(steps: list[dict]):
        return compile_workflow(
            workflow_id="wf_seam",
            target=dict(target),
            preconditions={"context_fingerprint": "sha256:fixture"},
            steps=steps,
            available_columns=list(frame.columns),
        )

    return build(plan_a), build(plan_b)


def test_changing_the_chain_head_reidentifies_every_step_below_it(
    tmp_path: Path,
) -> None:
    baseline, altered = _two_plans_on_one_project(
        tmp_path,
        _head_variant(["size", "weight"]),
        _head_variant(["size", "outcome"]),
    )

    assert baseline.steps[1].spec == altered.steps[1].spec
    assert baseline.steps[1].step_id == altered.steps[1].step_id
    assert baseline.steps[1].depends_on == altered.steps[1].depends_on
    assert baseline.target == altered.target

    assert baseline.steps[0].fingerprint != altered.steps[0].fingerprint
    assert baseline.steps[1].fingerprint != altered.steps[1].fingerprint
    assert baseline.plan_fingerprint != altered.plan_fingerprint


def test_a_failed_chain_head_blocks_the_step_below_it(tmp_path: Path) -> None:
    """A blocked consumer must leave no output, even when the original dataset could satisfy its columns."""
    project, draft = _compiled_chain(
        tmp_path,
        [
            _numeric_step("first", "doubled"),
            _chained_step("second", "first", "scaled", "weight"),
        ],
    )
    real = build_workflow_step_executor(project, draft)

    def head_fails(step, previous):
        if step.step_id == "first":
            raise WorkflowExecutionError("simulated head failure")
        return real(step, previous)

    state = WorkflowExecutor(project).execute(draft, head_fails)

    assert state.steps["first"].status == "failed"
    assert state.steps["second"].status == "blocked", state.steps["second"].error
    assert state.steps["second"].artifact_ids == ()
    assert state.steps["second"].produced_dataset is None
    assert state.status == "failed"

    run_root = project / "runs" / str(draft.target["run_id"])
    for path in sorted(run_root.rglob("*.csv")):
        assert "scaled" not in pd.read_csv(path).columns, path


def _explore_step(step_id: str) -> dict:
    """One exploration declaration, reused verbatim on both sides."""

    return {
        "step_id": step_id,
        "operation_id": "statistical.explore",
        "spec": {
            "operation": "summarize_detail",
            "selected_columns": ["size", "weight"],
        },
    }


def test_the_same_exploration_on_a_derived_table_is_a_different_identity(
    tmp_path: Path,
) -> None:
    """The same spec on two tables needs separate storage. Inspect the source digests before publication."""
    from workbench.agent.workflow_runtime import _exploration_spec, _lineage_source

    project, draft = _compiled_chain(
        tmp_path,
        [
            _numeric_step("first", "doubled"),
            _explore_step("direct"),
            _sourced(_explore_step("derived"), "first"),
        ],
    )
    by_id = {step.step_id: step for step in draft.steps}

    assert _exploration_spec(by_id["direct"].spec) == _exploration_spec(
        by_id["derived"].spec
    )

    executor = build_workflow_step_executor(project, draft)
    upstream = executor(by_id["first"], {})
    direct = executor(by_id["direct"], {})

    source_context, _ = resolve_statistical_source(
        project,
        source_run_id=str(draft.target["run_id"]),
        source_node_id=str(draft.target["node_ref"]),
        source_artifact_id=str(draft.target["artifact_id"]),
    )
    published = str(upstream.payload["produced_dataset"]["content_sha256"])
    direct_sha = _lineage_source(draft, by_id["direct"], source_context, {})["sha256"]
    derived_sha = _lineage_source(
        draft, by_id["derived"], source_context, {"first": upstream}
    )["sha256"]

    assert direct_sha == str(source_context["source_sha256"])
    assert derived_sha == published, derived_sha
    assert derived_sha != direct_sha

    derived = executor(by_id["derived"], {"first": upstream})

    assert direct.result_fingerprint != derived.result_fingerprint
    assert set(direct.artifact_ids).isdisjoint(derived.artifact_ids)


def test_the_vocabulary_publishes_the_source_field() -> None:
    """The planning agent's only route to the composition seam."""

    source = workflow_step_vocabulary()["source"]

    assert set(source["shape"]) == {"from_step", "output"}
    assert source["purpose"]
    assert source["semantics"]


def test_the_published_source_sets_are_the_declared_ones() -> None:
    source = workflow_step_vocabulary()["source"]

    assert set(source["outputs"]) == set(workflow_contracts.SUPPORTED_STEP_OUTPUTS)
    assert set(source["produced_by"]) == set(workflow_contracts.STEP_PRODUCES_DATASET)
    assert set(source["declarable_by"]) == set(workflow_contracts.STEP_CONSUMES_INPUT_FRAME)


def test_the_published_sets_track_the_declarations_they_are_read_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Change a declaration at runtime to detect a vocabulary copied into a second registry."""
    from workbench.agent.workflow_contract_parts import registry

    monkeypatch.setattr(
        registry,
        "STEP_PRODUCES_DATASET",
        frozenset({*workflow_contracts.STEP_PRODUCES_DATASET, "data.future_reshape"}),
    )
    monkeypatch.setattr(
        registry,
        "STEP_CONSUMES_INPUT_FRAME",
        frozenset({*workflow_contracts.STEP_CONSUMES_INPUT_FRAME, "data.future_reshape"}),
    )
    monkeypatch.setattr(
        registry,
        "SUPPORTED_STEP_OUTPUTS",
        frozenset({*workflow_contracts.SUPPORTED_STEP_OUTPUTS, "produced_summary"}),
    )

    source = workflow_step_vocabulary()["source"]

    assert "data.future_reshape" in source["produced_by"]
    assert "data.future_reshape" in source["declarable_by"]
    assert "produced_summary" in source["outputs"]


def test_the_source_sets_are_derived_from_the_step_contracts() -> None:
    """The other half of the chain: constants are never hand-kept lists."""

    contracts = workflow_contracts.WORKFLOW_STEP_SPEC_CONTRACTS

    assert workflow_contracts.STEP_PRODUCES_DATASET == {
        operation_id
        for operation_id, contract in contracts.items()
        if contract.produces_dataset
    }
    assert workflow_contracts.STEP_CONSUMES_INPUT_FRAME == {
        operation_id
        for operation_id, contract in contracts.items()
        if contract.consumes_input_frame
    }


def test_the_agent_protocol_text_carries_the_source_field() -> None:
    """Check the rendered protocol as well as its underlying vocabulary."""
    from workbench.http.agent_routes import _step_vocabulary_lines

    rendered = _step_vocabulary_lines()

    assert "source" in rendered
    assert "from_step" in rendered
    for operation_id in workflow_contracts.STEP_PRODUCES_DATASET:
        assert operation_id in rendered


@pytest.mark.parametrize("model_ref,error", [
    ("step:missing:base", "unknown step"),
    ("step:fit:missing", "does not declare model branch"),
    ("step:recode:base", "does not produce model branches"),
])
def test_model_dependencies_reject_unbound_producers(model_ref, error):
    steps = [
        workflow_step("recode", "data.recode", {
        "column": "x", "output": "g", "rules": [{"from": "else", "to": 1}]}),
        workflow_step("fit", "model.genesis", {
        "model_family": "ols", "branches": [model_branch("base", "y", ["x"])],
        "source": {"from_step": "recode", "output": "produced_dataset"}}),
        workflow_step("test", "postestimation.wald", {
        "model_ref": model_ref, "constraints": [{"terms": {"x": 1}, "value": 0}]})
    ]
    with pytest.raises(OperationValidationError, match=error):
        validate_workflow_steps(steps)
