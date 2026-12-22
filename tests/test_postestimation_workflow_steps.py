"""v1.8.10 step 2d: post-estimation steps run on completed model nodes.

A `postestimation.*` step reads the model's kernel through the workflow
runtime, persists a post-estimation artifact on the run, is classified as an
inferential, read-only step, and refuses with the property that is missing.
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest

from tests.workflow_fixtures import dependent_step, workflow_step, model_branch
from workbench.contracts.common.errors import OperationValidationError
from workbench.agent.read_only_policy import decide
from workbench.agent.workflow import WorkflowExecutionError, compile_workflow
from workbench.agent.workflow_runtime import build_workflow_step_executor, collect_post_estimation_results
from workbench.analysis_ledger import step_category
from workbench.artifacts import read_json
from workbench.contracts.model.inference_kernel import kernel_relative_path
from workbench.orchestrator import run_workflow
from workbench.postestimation import wald_test
from workbench.projects import create_project

DATA = Path(__file__).parent / "fixtures" / "postestimation" / "data.csv"


def _run(root: Path, name: str, **kwargs) -> tuple[Path, str]:
    project = create_project(root, name)
    outcome = run_workflow(project.root, [DATA], mode="auto", **kwargs)
    assert outcome["status"] == "completed", outcome
    return project.root, outcome["run_id"]


@pytest.fixture(scope="module")
def logit_run(tmp_path_factory) -> tuple[Path, str]:
    return _run(tmp_path_factory.mktemp("pe-steps"), "logit", model_type="logit", y="yb", x=["x1", "x2", "x3"])


def _execute(project: Path, run_id: str, steps: list[dict]):
    draft = compile_workflow(
        workflow_id=f"wf-{steps[0]['step_id']}",
        target={"run_id": run_id, "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"},
        preconditions={
            "context_version": "node-operation-context/v1",
            "context_fingerprint": "sha256:postestimation",
            "active_head_run_id": run_id,
            "owner_resolution": "single_candidate",
        },
        steps=steps,
        available_columns=["y", "yb", "yc", "ynb", "x1", "x2", "x3", "yo", "ym"],
    )
    execute = build_workflow_step_executor(project, draft)
    return [execute(step, {}) for step in draft.steps]


JOINT = [{"terms": {"x1": 1}, "value": 0}, {"terms": {"x2": 1}, "value": 0}]


def test_missing_default_model_owner_is_visible_before_execution(logit_run):
    from workbench.agent.postestimation_steps import check_default_model_owners

    root, run_id = logit_run
    step = workflow_step("contrast", "postestimation.lr",
        {"model_ref": "model:logit_1", "restricted_model_ref": "model:logit_2"})
    with pytest.raises(OperationValidationError, match="restricted_model_run_id"):
        check_default_model_owners(root, run_id, [step])
    step["spec"]["restricted_model_ref"] = "step:previous:smaller"
    check_default_model_owners(root, run_id, [step])
    step["spec"] = {"model_ref": "model:logit_1", "model_run_id": run_id}
    check_default_model_owners(root, "different", [step])


@pytest.mark.parametrize(("owner", "cause"), [
    ("../escape", "model_run_id is not a run id"),
    ("20991231_000000_000000_absent00", "run 20991231_000000_000000_absent00 does not exist in this project"),
    (None, "has no saved logit_9 result"),
])
def test_an_unresolvable_model_owner_names_its_cause(logit_run, owner, cause):
    from workbench.agent.postestimation_steps import check_default_model_owners

    root, run_id = logit_run
    step = workflow_step(
            "margins", "postestimation.margins", {"model_ref": "model:logit_9" if owner is None else "model:logit_1",
                     "model_run_id": owner or run_id, "variables": ["x1"]})
    with pytest.raises(OperationValidationError, match=re.escape(cause)):
        check_default_model_owners(root, run_id, [step])


EMPTY_RUN = "20991231_000000_000000_nomodel0"


@pytest.mark.parametrize(("model", "names"), [
    ("model:logit_1", "Runs that saved logit_1: {run_id}. Set model_run_id to the one you mean"),
    ("model:logit_9", "No run of this project saved logit_9. Fit it first, then set model_run_id"),
])
def test_a_run_without_the_model_is_refused_with_the_runs_that_saved_it(logit_run, model, names):
    """Live dev18-ask on 375ebe71f: binary_logit spent six requests learning where its fit was saved."""
    from workbench.agent.postestimation_steps import check_default_model_owners

    root, run_id = logit_run
    (root / "runs" / EMPTY_RUN).mkdir(exist_ok=True)
    step = workflow_step("margins", "postestimation.margins", {"model_ref": model, "variables": ["x1"]})
    with pytest.raises(OperationValidationError, match=re.escape(names.format(run_id=run_id))):
        check_default_model_owners(root, EMPTY_RUN, [step])


def _genesis(step_id: str, branch_id: str = "main") -> dict:
    return dependent_step(
            step_id, "model.genesis", [], {"model_family": "logit", "branches": [model_branch(branch_id, "yb", ["x1"])]})


def _margins(model_ref: str, depends_on: list[str]) -> dict:
    return dependent_step("ame", "postestimation.margins", depends_on, {"model_ref": model_ref, "variables": ["x1"]})


@pytest.mark.parametrize(("case", "steps", "target", "earlier", "spec", "depends_on"), [
    ("model id beside the workflow's model step", [_genesis("fit", "fit"), _margins("logit_1", ["fit"])],
     EMPTY_RUN, {}, {"model_ref": "step:fit:fit"}, ["fit"]),
    ("a different requested model", [_genesis("fit"), _margins("logit_9", ["fit"])],
     EMPTY_RUN, {}, {"model_ref": "logit_9"}, ["fit"]),
    ("a different requested family", [_genesis("fit"), _margins("probit_1", ["fit"])],
     EMPTY_RUN, {}, {"model_ref": "probit_1"}, ["fit"]),
    ("the target saved that model", [_genesis("fit", "fit"), _margins("logit_1", ["fit"])],
     "{run_id}", {}, {"model_ref": "logit_1"}, ["fit"]),
    ("two model steps", [_genesis("fit"), _genesis("other"), _margins("logit_1", ["fit", "other"])],
     EMPTY_RUN, {}, {"model_ref": "logit_1"}, ["fit", "other"]),
    ("a step of an earlier workflow", [_margins("step:old_fit:main", ["old_fit"])],
     EMPTY_RUN, {"old_fit": [{"branch_id": "main", "model_id": "logit_1", "run_id": "{run_id}"}]},
     {"model_ref": "model:logit_1", "model_run_id": "{run_id}"}, []),
    ("an earlier step with another branch", [_margins("step:old_fit:other", ["old_fit"])],
     EMPTY_RUN, {"old_fit": [{"branch_id": "main", "model_id": "logit_1", "run_id": "{run_id}"}]},
     {"model_ref": "step:old_fit:other"}, ["old_fit"]),
    ("a model id after an earlier step", [_margins("logit_1", ["old_fit"])],
     EMPTY_RUN, {"old_fit": [{"branch_id": "main", "model_id": "logit_1", "run_id": "{run_id}"}]},
     {"model_ref": "logit_1", "model_run_id": "{run_id}"}, []),
    ("one earlier fit of that model", [_margins("model:logit_1", [])],
     EMPTY_RUN, {"old_fit": [{"branch_id": "main", "model_id": "logit_1", "run_id": "{run_id}"}]},
     {"model_ref": "model:logit_1", "model_run_id": "{run_id}"}, []),
    ("two earlier fits of that model", [_margins("model:logit_1", [])],
     EMPTY_RUN, {"a": [{"branch_id": "main", "model_id": "logit_1", "run_id": "{run_id}"}],
                 "b": [{"branch_id": "main", "model_id": "logit_1", "run_id": "20991231_000000_000000_another0"}]},
     {"model_ref": "model:logit_1"}, []),
    ("an explicit run", [_margins("model:logit_1", [])] , EMPTY_RUN,
     {"old_fit": [{"branch_id": "main", "model_id": "logit_1", "run_id": "{run_id}"}]},
     {"model_ref": "model:logit_1"}, []),
])
def test_a_model_reference_is_bound_only_to_the_one_fit_it_can_mean(
        logit_run, case, steps, target, earlier, spec, depends_on):
    """Live dev18-ask on 375ebe71f: post-estimation steps named a fit by its model id beside the
    workflow's model step, or by a step of an earlier workflow; each cost requests to refusals."""
    import json

    from workbench.agent.model_ref_binding import bind_model_references

    root, run_id = logit_run
    (root / "runs" / EMPTY_RUN).mkdir(exist_ok=True)
    fill = lambda value: json.loads(json.dumps(value).replace("{run_id}", run_id))
    steps = fill(steps)
    if case == "an explicit run":
        steps[-1]["spec"]["model_run_id"] = EMPTY_RUN
        spec = {**spec, "model_run_id": EMPTY_RUN}

    if case == "two earlier fits of that model":
        from workbench.agent.tools import ToolVisibleError
        from workbench.refusals import refusal_fix

        with pytest.raises(ToolVisibleError, match="MODEL_REFERENCE_AMBIGUOUS") as denied:
            bind_model_references(steps, project_root=root, target_run_id=fill(target), earlier=fill(earlier))
        assert {choice["model_run_id"] for choice in refusal_fix(denied.value)["choices"]} == {
            run_id, "20991231_000000_000000_another0"}
        assert steps[-1]["spec"] == {**fill(spec), "variables": ["x1"]}
        return
    bound = bind_model_references(steps, project_root=root, target_run_id=fill(target), earlier=fill(earlier))

    assert bound[-1]["spec"] == {**fill(spec), "variables": ["x1"]}
    assert bound[-1]["depends_on"] == depends_on
    assert bound[:-1] == steps[:-1]


def test_local_and_persisted_bindings_never_scan_history_or_replace_an_incomplete_fit(logit_run, monkeypatch):
    from workbench.agent import model_ref_binding
    from types import SimpleNamespace
    from workbench.agent.orchestration_tools import OrchestrationTools

    root, run = logit_run
    monkeypatch.setattr(model_ref_binding, "earlier_model_branches",
                        lambda *a, **kw: pytest.fail("Read prior fits only for an unresolved reference"))
    owner = OrchestrationTools()
    owner.context_provider = SimpleNamespace(project_root=root)
    local = [_genesis("fit"), _margins("step:fit:main", ["fit"])]
    saved = [_genesis("fit"), _margins("logit_1", ["fit"])]
    for steps in (local, saved):
        args = {"target": {"run_id": run}, "changes": {"steps": steps}}
        assert owner._bind_model_references(args, session_id="test", chain_id="chain") == args
    partial = "20990101_000000_000000_partial0"
    folder = root / "runs" / partial / "model_results"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "logit_1.json").write_text("{}")
    args["target"]["run_id"] = partial
    assert owner._bind_model_references(args, session_id="test", chain_id="chain") == args


def test_earlier_model_branches_keep_distinct_owned_fits_newest_first_and_reject_reused_step_ids(tmp_path) -> None:
    from types import SimpleNamespace
    from unittest import mock

    from workbench.agent import model_ref_binding

    def record(record_id, updated_at, run_id, *, session="s", status="completed", chain="c"):
        state = {"steps": {"fit": {"status": "completed", "model_branches": [
            {"branch_id": "main", "model_id": "logit_1", "run_id": run_id}]}}}
        changes = {"steps": [workflow_step("fit", "model.genesis", {
            "model_family": "logit", "branches": [model_branch("main", "yb", ["x1"])]})]}
        return SimpleNamespace(record_id=record_id, updated_at=updated_at, status=status, chain_id=chain,
                               operation_id="operation.multi_step", agent_session_id=session,
                               workflow_step_id=None, outputs={"workflow_state": state}, changes=changes)

    records = [record("a", "2026-12-14T01:00:00", "run-old"), record("b", "2026-12-14T02:00:00", "run-new"),
               record("c", "2026-12-14T03:00:00", "run-foreign", session="other"),
               record("d", "2026-12-14T04:00:00", "run-failed", status="failed"),
               record("e", "2026-12-14T05:00:00", "run-elsewhere", chain="other-chain")]
    from workbench.repository.operation_records import OperationRecordStore

    with mock.patch.object(OperationRecordStore, "list_records", return_value=records):
        branches = model_ref_binding.earlier_model_branches(tmp_path, chain_id="c", session_id="s")

    assert branches == {"fit": [{"branch_id": "main", "model_id": "logit_1", "run_id": run, "spec": {
        "model_family": "logit", "source": None, "branch_id": "main", "outcome": "yb", "predictors": ["x1"]}}
        for run in ("run-new", "run-old")]}
    from workbench.agent.tools import ToolVisibleError
    from workbench.refusals import refusal_fix

    submitted = [_margins("step:fit:main", ["fit"])]
    with pytest.raises(ToolVisibleError, match="MODEL_REFERENCE_AMBIGUOUS") as denied:
        model_ref_binding.bind_model_references(submitted, project_root=tmp_path, target_run_id="target", earlier=branches)
    assert [entry["model_run_id"] for entry in refusal_fix(denied.value)["choices"]] == ["run-new", "run-old"]
    assert submitted[0]["depends_on"] == ["fit"]
    local = [_genesis("fit"), *submitted]
    assert model_ref_binding.bind_model_references(local, project_root=tmp_path,
                                                   target_run_id="target", earlier=branches) == local


def _earlier(family="ols", **branch):
    return {"old_fit": [{"branch_id": "main", "model_id": f"{family}_1", "run_id": "run-old", "spec": {
        "model_family": family, "source": None, "branch_id": "main", "outcome": "y", "predictors": ["x1", "x2"],
        **branch}}]}


@pytest.mark.parametrize(("step", "earlier", "expected"), [
    (dependent_step("white", "model.white_test", [], {"branch_id": "main"}),
     _earlier(), '"operation_id": "diagnostics.white", "depends_on": [], "spec": {"input_mode": "typed", '
                 '"column_bindings": {"response": "y", "design": ["x1", "x2"]}, "options": {}}'),
    (dependent_step("white", "model.white_test", ["old_fit"], {"branch_id": "main"}),
     _earlier(), "Send this step in its place"),
    (dependent_step("joint", "model.joint_f_test", [], {"branch_id": "main"}),
     _earlier(), 'Send postestimation.wald in its place with spec {"model_ref": "model:ols_1", "model_run_id": "run-old"}'),
    (dependent_step("white", "model.white_test", [], {"branch_id": "main"}),
     _earlier("logit"), None),
    (dependent_step("white", "model.white_test", [], {"branch_id": "main"}),
     _earlier(categorical=["x1"]), None),
    (dependent_step("white", "model.white_test", [], {"branch_id": "other"}),
     _earlier(), None),
])
def test_a_branch_reader_naming_an_earlier_fit_is_told_the_step_that_reads_it(step, earlier, expected):
    """Live dev18 on c47f51679 and 375ebe71f: six White tests named an earlier fit's branch."""
    from workbench.agent.model_ref_binding import refuse_earlier_branch_readers
    from workbench.agent.tools import ToolVisibleError

    if expected is None:
        refuse_earlier_branch_readers([step], earlier)
        return
    with pytest.raises(ToolVisibleError) as refused:
        refuse_earlier_branch_readers([step], earlier)
    assert str(refused.value).startswith("EARLIER_FIT_BRANCH: ") and expected in str(refused.value)


def test_a_branch_fitted_in_this_workflow_is_left_to_the_workflow():
    from workbench.agent.model_ref_binding import refuse_earlier_branch_readers

    fit = dependent_step("fit", "model.genesis", [],
        {"model_family": "ols", "branches": [model_branch("main", "y", ["x1"])]})
    white = dependent_step("white", "model.white_test", [], {"branch_id": "main"})
    refuse_earlier_branch_readers([fit, white], _earlier())


def replace_registered_kernel(run, donor):
    import json
    from workbench.artifacts import sha256_file
    from workbench.postestimation.comparison_data import load_completed_kernel

    model = "logit_1"
    relative = kernel_relative_path(model)
    index = run / "artifacts_index.json"
    entries = read_json(index)
    entry, = [item for item in entries["artifacts"] if item["path"] == relative]
    original = entry["sha256"]
    (run / relative).write_bytes((donor / relative).read_bytes())
    entry["sha256"] = sha256_file(run / relative)
    assert original != entry["sha256"]
    index.write_text(json.dumps(entries))
    assert load_completed_kernel(run, model)["model_id"] == model


@pytest.mark.parametrize("change", ["kernel", "restricted", "touch", "unrelated"])
def test_postestimation_rechecks_the_selected_model_at_publication(tmp_path, monkeypatch, change):
    from workbench.postestimation import workflow_steps

    root, run_id = _run(tmp_path, "bound-fit", model_type="logit", y="yb", x=["x1", "x2", "x3"])
    original = root / "runs" / run_id
    alternate = run_workflow(root, [DATA], mode="auto", model_type="logit", y="yb", x=["x1", "x2"])
    import json

    execute = workflow_steps.execute_postestimation_step
    owner = original
    donor = root / "runs" / alternate["run_id"]
    step = workflow_step("joint", "postestimation.wald", {"model_ref": "model:logit_1", "constraints": JOINT})
    if change == "restricted":
        owner = donor
        donor = original
        step = workflow_step("nested", "postestimation.lr", {
            "model_ref": "model:logit_1", "restricted_model_ref": "model:logit_1", "restricted_model_run_id": owner.name,
        })

    def swap(*args, **kwargs):
        result = execute(*args, **kwargs)
        if change == "touch":
            kernel = owner / kernel_relative_path("logit_1")
            kernel.rename(kernel.with_suffix(".old"))
            kernel.write_bytes(kernel.with_suffix(".old").read_bytes())
        elif change == "unrelated":
            index = owner / "artifacts_index.json"
            index.write_text(json.dumps({**read_json(index), "updated_by": "independent"}))
        else:
            replace_registered_kernel(owner, donor)
        return result

    monkeypatch.setattr(workflow_steps, "execute_postestimation_step", swap)
    if change == "unrelated":
        _execute(root, run_id, [step])
        assert read_json(original / "artifacts_index.json")["updated_by"] == "independent"
        return
    with pytest.raises(WorkflowExecutionError, match="model|fit|kernel"):
        _execute(root, run_id, [step])
    assert not collect_post_estimation_results(root, run_id)


def test_resuming_a_reviewed_test_verifies_its_unchanged_inputs_before_reusing_results(tmp_path):
    from workbench.services.research_history import bind_data_inputs
    from workbench.services.workflow import execute_workflow

    root, run_id = _run(tmp_path, "resume-verified", model_type="logit", y="yb", x=["x1", "x2", "x3"])
    target = {"run_id": run_id, "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"}
    steps = [workflow_step("joint", "postestimation.wald", {"model_ref": "model:logit_1", "constraints": JOINT})]
    pins = bind_data_inputs(root, target, steps, {"context_fingerprint": "postestimation-review"})
    draft = compile_workflow(workflow_id="reviewed-wald", target=target, steps=steps, preconditions=pins)
    first = execute_workflow(root, draft)
    assert first.status == "completed"
    assert execute_workflow(root, draft) == first
    run = root / "runs" / run_id
    prior = (run / "artifacts_index.json").read_bytes()
    kernel = run / kernel_relative_path("logit_1")
    kernel.write_bytes(kernel.read_bytes() + b" ")
    with pytest.raises(WorkflowExecutionError, match="model|kernel"):
        execute_workflow(root, draft)
    assert (run / "artifacts_index.json").read_bytes() == prior


@pytest.mark.parametrize("change", ["source", "replace", "schema"])
def test_kernel_result_rechecks_owned_file_before_publication(tmp_path, monkeypatch, change):
    from workbench.postestimation import workflow_steps
    from workbench.services.research_history import registered_model_source

    project, run_id = _run(tmp_path, "owned", model_type="logit", y="yb", x=["x1", "x2", "x3"])
    source = registered_model_source(project, run_id, "model:logit_1")
    index = project / "runs" / run_id / "artifacts_index.json"
    before = index.read_bytes()
    execute = workflow_steps.execute_postestimation_step

    def replace(*args, **kwargs):
        result = execute(*args, **kwargs)
        if change == "source":
            import os

            before = source.path.stat()
            with source.path.open("r+b") as stream:
                changed = bytes([stream.read(1)[0] ^ 1])
                stream.seek(0)
                stream.write(changed)
            os.utime(source.path, ns=(before.st_atime_ns, before.st_mtime_ns))
        elif change == "replace":
            import shutil

            shutil.copyfile(source.path, tmp_path / "replacement")
            (tmp_path / "replacement").replace(source.path)
        else:
            source.schema_sidecar.write_text("{}")
        return result

    monkeypatch.setattr(workflow_steps, "execute_postestimation_step", replace)
    with pytest.raises(WorkflowExecutionError, match="source changed"):
        _execute(project, run_id, [workflow_step("joint", "postestimation.wald",
            {"model_ref": "model:logit_1", "constraints": JOINT})])
    assert index.read_bytes() == before, "Check the original generation again while publishing the result"


def test_a_wald_step_reads_the_selected_models_kernel(logit_run) -> None:
    project, run_id = logit_run
    [result] = _execute(project, run_id, [workflow_step("joint", "postestimation.wald",
        {"model_ref": "model:logit_1", "constraints": JOINT})])
    kernel = read_json(project / "runs" / run_id / kernel_relative_path("logit_1"))
    expected = wald_test(kernel, JOINT)
    produced = result.payload["result"]
    assert produced["statistic"] == expected["statistic"]
    assert produced["distribution"] == "chi2" and produced["df_num"] == 2
    assert produced["model_id"] == "logit_1"

    persisted = collect_post_estimation_results(project, run_id, keep_latest=True)
    assert any(item["result"].get("operation") == "wald" for item in persisted), persisted


def test_a_forest_key_names_the_same_model(logit_run) -> None:
    project, run_id = logit_run
    [result] = _execute(project, run_id, [workflow_step("lincom", "postestimation.lincom",
        {"model_ref": "a" * 64 + "::model:logit_1", "terms": {"x1": 1, "x2": 2}})])
    assert result.payload["result"]["operation"] == "lincom"


def test_margins_read_the_estimation_sample_from_lineage(logit_run) -> None:
    project, run_id = logit_run
    [result] = _execute(project, run_id, [workflow_step("ame", "postestimation.margins",
        {"model_ref": "model:logit_1", "variables": ["x1"]})])
    stored = read_json(project / "runs" / run_id / "model_results" / "logit_1.json")["marginal_effects"]
    [effect] = result.payload["result"]["effects"]
    assert effect["estimate"] == pytest.approx(next(r["dy/dx"] for r in stored if r["term"] == "x1"), rel=1e-9)


def test_margins_offer_the_unique_ordered_terms_for_review():
    from workbench.agent.postestimation_steps import validate_postestimation_spec
    from workbench.refusals import refusal_fix

    spec = {"model_ref": "model:logit_1", "variables": ["x2", "x1", "x2"]}
    with pytest.raises(OperationValidationError, match="once") as invalid:
        validate_postestimation_spec("postestimation.margins", spec)
    assert refusal_fix(invalid.value) == {"field": "variables", "choices": [["x2", "x1"]]}
    assert spec["variables"] == ["x2", "x1", "x2"]


def test_margins_at_means_require_the_recorded_scope_and_interval(logit_run):
    from copy import deepcopy
    from workbench.services.results_service import valid_marginal_effects

    project, run_id = logit_run
    spec = {"model_ref": "model:logit_1", "variables": ["x1", "x2"], "at": "means", "level": 0.9}
    [result] = _execute(project, run_id, [workflow_step("means", "postestimation.margins", spec)])
    values = result.payload["result"]
    assert valid_marginal_effects(spec, values)
    for mismatch in ({"scale": "link"}, {"at": "average"}, {"level": 0.95}, {"df": 0},
                     {"effects": values["effects"][:1]}, {"effects": values["effects"][::-1]}):
        assert not valid_marginal_effects(spec, {**values, **mismatch})
    for row in ({"ci": [1, -1]}, {"estimate": float("inf")}, {"std_error": -1}, {"p_value": 1.1}):
        broken = deepcopy(values)
        broken["effects"][0].update(row)
        assert not valid_marginal_effects(spec, broken)


def test_lr_compares_models_in_two_runs(tmp_path, logit_run) -> None:
    project, run_id = logit_run
    restricted = run_workflow(project, [DATA], mode="auto", model_type="logit", y="yb", x=["x1"])
    [result] = _execute(project, run_id, [workflow_step("lr", "postestimation.lr", {
        "model_ref": "model:logit_1", "restricted_model_ref": "model:logit_1",
        "restricted_model_run_id": restricted["run_id"],
    })])
    assert result.payload["result"]["df"] == 2


def test_a_refusal_reaches_the_agent_with_its_reason(logit_run) -> None:
    project, run_id = logit_run
    restricted = run_workflow(project, [DATA], mode="auto", model_type="logit", y="yb", x=["x1"])
    with pytest.raises(WorkflowExecutionError, match="strict subset"):
        _execute(project, run_id, [workflow_step("reversed", "postestimation.lr", {
            "model_ref": "model:logit_1", "model_run_id": restricted["run_id"],
            "restricted_model_ref": "model:logit_1", "restricted_model_run_id": run_id,
        })])
    with pytest.raises(WorkflowExecutionError, match="does not exist"):
        _execute(project, run_id, [workflow_step(
            "missing", "postestimation.wald", {"model_ref": "model:logit_1", "constraints": JOINT,
                     "model_run_id": "20990101_000000_000000_deadbeef"})])


def test_a_model_ref_that_is_not_a_model_is_refused_at_plan_time(logit_run) -> None:
    project, run_id = logit_run
    with pytest.raises(OperationValidationError, match="model node"):
        _execute(project, run_id, [workflow_step("bad", "postestimation.wald",
            {"model_ref": "stage:cleaned", "constraints": JOINT})])


def test_post_estimation_is_inferential_and_runs_without_confirmation() -> None:
    assert step_category("postestimation.wald") == "inferential"
    decision = decide(
        "operation.multi_step",
        {"steps": [{"operation_id": "postestimation.wald", "spec": {}}]},
        prior_inferential_steps=0,
    )
    assert decision.allowed and decision.inferential_steps == 1


def test_the_step_an_earlier_fit_refusal_offers_is_a_valid_workflow_step():
    import json

    from workbench.agent.model_ref_binding import refuse_earlier_branch_readers
    from workbench.agent.tools import ToolVisibleError
    from workbench.agent.workflow_contract_parts.graph import validate_workflow_steps

    white = dependent_step("white", "model.white_test", [], {"branch_id": "main"})
    with pytest.raises(ToolVisibleError) as refused:
        refuse_earlier_branch_readers([white], _earlier())
    message = str(refused.value)
    offered = json.loads(message[message.index("{"):message.rindex("}") + 1])
    assert validate_workflow_steps([offered], available_columns=["y", "x1", "x2"])[0]["operation_id"] == "diagnostics.white"
