"""Versioned output types shared by the active recode and the independent rule matcher."""

from dataclasses import replace
import json

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_series_equal

from workbench.data_operations.common import _recode_into_new_column
from workbench.data_operations.specs import DataColumnCastValidationError, DataTransformSpecV1
from workbench.data_operations.transforms import _execute_data_transform
from workbench.data_v2.rows import recode_column
from workbench.services.workflow import compile_workflow, frozen_workflow, WorkflowExecutionError

WIDE = 2**53 + 1
TOP = 2**64 - 1
COPY = ("else", "copy")
BLANK = ("missing", "copy")


def parameters(rules):
    return {"column": "original", "output": "derived",
            "rules": [{"from": {"low": key[0], "high": key[1]} if isinstance(key, tuple) else key, "to": value}
                      for key, value in rules]}


def product(source, rules):
    frame = source.to_frame()
    child = _recode_into_new_column(frame, parameters(rules))
    assert_series_equal(child["original"], source)
    return child["derived"]


def series(values, kind):
    return pd.Series(values, name="original", dtype=kind)


def check(result, kind, expected):
    assert str(result.dtype) == kind, "Choose the type from used labels and copies, without rounding a wide integer"
    assert result.isna().tolist() == [v is None for v in expected]
    if pd.api.types.is_integer_dtype(result):
        assert [None if pd.isna(v) else int(v) for v in result] == expected
    else:
        assert [None if pd.isna(v) else v for v in result] == expected


CASES = {
    "mixed": ("int64", [3, 7], [(3, "8"), COPY], "float64", [8., 7.]),
    "nullable": ("Int64", [3, 7, None], [(3, "8"), COPY], "float64", [8., 7., None]),
    "unused": ("int64", [3, 3], [(0, "007"), (3, 8), COPY], "int64", [8, 8]),
    "text": ("str", ["3", "8"], [("3", WIDE), COPY], "int64", [WIDE, 8]),
    "integer_label": ("str", ["3", "8", None], [("3", WIDE), BLANK, ("else", "7")], "Int64", [WIDE, 7, None]),
    "signed": ("category", ["-5", "  +7 ", None], [("-5", -(2**63) + 1), COPY], "Int64", [-(2**63) + 1, 7, None]),
    "unsigned": ("string", ["8", "3", None], [("3", TOP), COPY], "UInt64", [8, TOP, None]),
    "truth": ("bool", [True, False], [COPY], "string", ["True", "False"]),
    "truth_mix": ("boolean", [True, False, None], [("True", 1), BLANK, COPY], "string", ["1", "False", None]),
    "truth_labels": ("bool", [False, True], [("True", "yes"), COPY], "string", ["False", "yes"]),
    "visible_truth": ("bool", [True, False], [("true", 1), COPY], "string", ["1", "False"]),
    "visible_blank": ("object", [False, None, True], [("FALSE", 0), COPY], "string", ["0", None, "True"]),
    "visible_rules": ("boolean", [True, False, None], [("TrUE", 1), ("True", 9), ("false", 2)], "float64", [1., 2., None]),
    "truth_as_text": ("string", ["true", "True", "TRUE", "other"], [("true", "a"), COPY], "string",
                      ["a", "True", "TRUE", "other"]),
    "truth_in_values": ("object", ["true", True, False], [("true", "a"), COPY], "string", ["a", "True", "False"]),
    "truth_no_copy": ("bool", [True, False], [("True", 1), ("False", 0), COPY], "int64", [1, 0]),
    "wide_truth": ("boolean", [None, False, True], [("missing", WIDE), COPY], "string", [str(WIDE), "False", "True"]),
    "leading_zero": ("str", ["3", "007", None], [(3, WIDE), COPY], "string", [str(WIDE), "007", None]),
    "long_code": ("str", ["3", str(WIDE)], [(3, WIDE + 2), COPY], "string", [str(WIDE + 2), str(WIDE)]),
    "long_text": ("int64", [3, 7], [(3, str(WIDE)), COPY], "string", [str(WIDE), "7"]),
    "bare_label": ("int64", [3, 7], [(3, WIDE), COPY], "int64", [WIDE, 7]),
    "signed_copy": ("int64", [3, 2**63 - 1], [(3, "8"), COPY], "int64", [8, 2**63 - 1]),
    "unsigned_copy": ("uint64", [3, TOP], [(3, 8), COPY], "uint64", [8, TOP]),
    "missing_only": ("Float64", [None, None], [BLANK, ("else", WIDE)], "float64", [None, None]),
    "exact_limit": ("int64", [2**53, WIDE], [((0, 2.0**53), 1), ("else", 2)], "int64", [1, 2]),
    "origin": ("UInt64", [TOP-1, TOP, None], [(str(TOP), "last"), BLANK, COPY], "string", [str(TOP-1), "last", None]),
    "interval": ("int64", [-2, -1, 0, 1, 2], [((-2, 1), "007"), ((1, 2), WIDE)], "string",
                 ["007", "007", "007", "007", str(WIDE)]),
    "fraction": ("str", ["9", "3"], [("3", "0.123456789012345678"), COPY], "float64", [9., float("0.123456789012345678")]),
    "empty": ("str", [], [("missing", WIDE), COPY], "int64", []),
}


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("recode", [product, recode_column])
def test_the_two_matchers_respect_the_declared_type_and_each_digit(name, recode):
    source_type, values, rules, expected_type, expected = CASES[name]
    source = series(values, source_type)
    original = source.copy(deep=True)
    result = recode(source, rules)
    assert_series_equal(source, original)
    check(result, expected_type, expected)


@pytest.mark.parametrize("kind", ["int64", "uint64", "Int64", "UInt64"])
def test_overlapping_ranges_and_duplicate_row_names_keep_the_first_match_by_position(kind):
    source = series([3, 7, 8, 9, 7], kind)
    source.index = [8, 3, 3, 1, 1]
    rules = [((3, 7), "8"), ((7, 8), "5"), COPY]
    for recode in (product, recode_column):
        result = recode(source, rules)
        assert result.index.equals(source.index)
        check(result, "float64", [8., 8., 5., 9., 8.])


@pytest.mark.parametrize("rules", [
    [(3, WIDE), ("else", .5)], [(3, TOP), ("else", "-2")], [(3, 2**64), ("else", 1)],
    [(3, -(2**63) - 1), COPY], [(3, WIDE), ("else", "0.125")],
])
def test_no_common_exact_type_refuses_and_names_the_input(rules):
    source = series([3, 7], "int64")
    for recode in (product, recode_column):
        with pytest.raises(ValueError, match="original") as caught:
            recode(source, rules)
        assert "text" in str(caught.value).lower()


@pytest.mark.parametrize("kind,values", [("str", ["red", "blue"]), ("int64", [1, 2]), ("boolean", [True, False])])
def test_unmatched_rows_still_require_an_explicit_decision(kind, values):
    for recode in (product, recode_column):
        with pytest.raises(ValueError, match="original"):
            recode(series(values, kind), [("missing", WIDE)])


def step(rules, **options):
    return DataTransformSpecV1("run", "stage:raw", "raw_sample.csv", "recode", parameters(rules), **options)


def plan(rules):
    return compile_workflow(workflow_id="sample", target={"run_id": "run", "node_ref": "stage:raw", "artifact_id": "raw_sample.csv"},
                            preconditions={"context_fingerprint": "a" * 64}, steps=[
                                {"step_id": "transform", "operation_id": "data.recode", "spec": parameters(rules)}
                            ], available_columns=["original"])


def test_saved_and_current_transforms_choose_different_recorded_rules():
    spec = step([COPY])
    assert spec.to_dict()["operation_version"] == "v2"
    source = series([True, False], "bool").to_frame()
    old = replace(spec, operation_version="v1")
    check(_execute_data_transform(source, old, None)["derived"], "bool", [True, False])
    check(_execute_data_transform(source, spec, None)["derived"], "string", ["True", "False"])
    with pytest.raises(ValueError, match="version"):
        replace(spec, operation_version="v9")
    previous = step([("3", WIDE), COPY], operation_version="v1")
    with pytest.raises(DataColumnCastValidationError, match="would mix decimals"):
        _execute_data_transform(series(["3", "8"], "str").to_frame(), previous, None)


def test_manual_and_frozen_plan_share_the_operation_version_and_protect_its_identity():
    rules = [("True", 1), COPY]
    snapshot = json.loads(json.dumps(plan(rules).to_dict()))
    assert snapshot["steps"][0]["operation_version"] == "v2"
    assert frozen_workflow(snapshot).to_dict() == snapshot
    snapshot["steps"][0]["operation_version"] = "v1"
    with pytest.raises(WorkflowExecutionError, match="identity|identities|changed"):
        frozen_workflow(snapshot)


def test_a_frozen_workflow_saved_before_the_change_is_read_verbatim():
    from pathlib import Path

    saved = json.loads((Path(__file__).parent / "fixtures/recode_v1_workflow.json").read_text())
    prior = frozen_workflow(saved)
    assert prior.to_dict() == saved
    assert prior.steps[0].operation_version == "v1"
    assert plan([("True", 1), COPY]).plan_fingerprint != prior.plan_fingerprint


@pytest.mark.parametrize("kind,values,bound", [
    ("int64", [2**53, WIDE], float(2**53)), ("Int64", [-WIDE, -(2**53)], float(-(2**53))),
    ("uint64", [2**63, 2**63+1, TOP], float(2**63)), ("UInt64", [TOP], float(2**64)),
    ("float64", [2.0**53, 2.0**53+2], WIDE), ("Float64", [-2.0**53-2, -2.0**53], -WIDE),
    ("float32", [2.0**24, 2.0**24+2], 2**24+1),
])
def test_membership_at_mixed_integer_and_float_boundaries_is_decided_without_rounding(kind, values, bound):
    source = series(values, kind)
    for key, expected in (
        (bound, [int(x == bound) for x in values]),
        ((bound, 2**64), [int(bound <= x <= 2**64) for x in values]),
        ((-(2**63), bound), [int(-(2**63) <= x <= bound) for x in values]),
    ):
        for recode in (product, recode_column):
            check(recode(source, [(key, 1), ("else", 0)]), "int64", expected)


def test_preview_confirmation_and_storage_obey_the_version(tmp_path):
    from test_data_column_cast import _source_project
    from workbench.data_operations import preview_data_transform, confirm_data_transform, StaleDataPreview
    from workbench.tabular_io import read_table

    project, run, raw = _source_project(tmp_path, pd.DataFrame({"original": [True, False, True]}))
    spec = DataTransformSpecV1(run, "stage:source", raw, "recode", parameters([("True", 1), COPY]))
    old = replace(spec, operation_version="v1")
    old_preview = preview_data_transform(project, old)
    preview = preview_data_transform(project, spec)
    assert preview.to_dict()["operation_version"] == "v2"
    assert old_preview.fingerprint != preview.fingerprint
    with pytest.raises(StaleDataPreview):
        confirm_data_transform(project, spec, old_preview.fingerprint)
    for request, fingerprint, expected in ((old, old_preview.fingerprint, [1, 0, 1]),
                                           (spec, preview.fingerprint, ["1", "False", "1"])):
        _, result = confirm_data_transform(project, request, fingerprint)
        root = project / "runs" / run
        saved = json.loads((root / result.recipe_path).read_text())
        assert saved["spec"]["operation_version"] == request.operation_version
        assert read_table(root / result.artifact_path)["derived"].tolist() == expected


def test_copied_single_precision_numbers_keep_the_source_display_when_a_label_forces_text():
    source = series([np.float32(0.1), np.float32(2**24), 0], "float32")
    rules = [(0, "zero"), COPY]
    expected = source.astype("string").tolist()
    expected[-1] = "zero"
    for recode in (product, recode_column):
        check(recode(source, rules), "string", expected)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_ranges_never_accept_nonfinite_or_missing_endpoints(bad):
    source = series([1.0, 2.5, None], "float64")
    for recode in (product, recode_column):
        with pytest.raises(ValueError, match="finite"):
            recode(source, [((bad, 4), 3), COPY])


@pytest.mark.parametrize("version", [None, False, True, 0, "v2", 3])
def test_unknown_recode_versions_cannot_silently_select_a_rule(version):
    data = series([True, False], "bool")
    with pytest.raises(ValueError, match="version"):
        _recode_into_new_column(data.to_frame(), parameters([COPY]), version=version)
    with pytest.raises(ValueError, match="version"):
        recode_column(data, [COPY], version=version)


@pytest.fixture(scope="module", params=["truth", "wide", "code", "labels", "typed", "visible", "visible_blank"])
def completed_recode(tmp_path_factory, request):
    from fastapi.testclient import TestClient
    from test_script_export_lineage_builder import finished
    from workbench.api import app
    from workbench.data_operations import apply_data_transform, preview_data_transform
    from workbench.data_operations.frames import _read_frame
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    sample, rules, dtype, expected = {
        "truth": ([True, False, False, True], [("True", 1), COPY], "string", ["1", "False", "False", "1"]),
        "visible": ([True, False, False, True], [("true", 1), COPY], "string", ["1", "False", "False", "1"]),
        "visible_blank": ([True, False, None, True], [("FALSE", 0), COPY], "string", ["True", "0", None, "True"]),
        "wide": (["A", "8", None, "-3"], [("A", WIDE), COPY], "Int64", [WIDE, 8, None, -3]),
        "typed": (["A", "8", None, "1"], [("A", {"integer": str(TOP)}), COPY], "UInt64", [TOP, 8, None, 1]),
        "code": ([3, 8, 5, 4], [(3, "007"), COPY], "string", ["007", "8", "5", "4"]),
        "labels": ([3, 8, 5, 4], [(3, "8"), COPY], "float64", [8., 8., 5., 4.]),
    }[request.param]
    tmp = tmp_path_factory.mktemp("recode")
    root = create_project(tmp, "SyntheticRecode").root
    ids = np.arange(96)
    data = pd.DataFrame({"original": sample*24, "x": np.sin(ids), "y": np.cos(ids)+np.sin(ids)})
    source = tmp / "sample.csv"
    data.to_csv(source, index=False)
    run = run_workflow(root, [source], mode="auto", model_type="ols", y="y", x=["x"])
    assert run["status"] == "completed"
    spec = DataTransformSpecV1(run["run_id"], "stage:raw", "raw_sample.csv", "recode", parameters(rules))
    result = apply_data_transform(root, spec, preview_data_transform(root, spec))
    stored = _read_frame(root / "runs" / spec.source_run_id / result.artifact_path)
    check(stored["derived"], dtype, expected*24)
    with TestClient(app) as client:
        response = client.post("/data-operations/model-run", params={"project_root": str(root)}, json={
            "source_run_id": spec.source_run_id, "source_node_id": result.child_node_id,
            "source_artifact_id": result.artifact_id, "model_type": "ols", "y": "y", "x": ["x"]})
        assert response.status_code == 200, response.status_code
        child = response.json()["run_id"]
        finished(client, root, child)
    return root, child, dtype, expected*24


@pytest.mark.parametrize("language", ["python", "r", "stata"])
def test_a_newly_exported_recode_keeps_the_saved_values_and_type(completed_recode, language):
    from test_script_export_data_oracles import execute, fresh_directory
    from workbench.script_export.plan import ScriptPlan, ScriptExportRefusal
    from workbench.script_export.render import export_script
    from workbench.services.script_export import _prepare

    root, run_id, dtype, expected = completed_recode
    if dtype in {"Int64", "UInt64"} and language != "python":
        with pytest.raises(ScriptExportRefusal, match="derived.*Python"):
            _prepare(root, run_id, "model:ols_1", language, False)
        return
    files, _, _ = _prepare(root, run_id, "model:ols_1", language, False)
    plan = ScriptPlan.from_dict(json.loads(files["plan.json"]))
    export = export_script(plan, language)
    assert files[export.filename] == export.text.encode()
    directory = fresh_directory()
    for name, raw in files.items():
        (directory / name).write_bytes(raw)
    step = next(s for s in plan.steps if s.operation == "data.recode")
    index = plan.steps.index(step) + 1
    tail = {
        "python": f"assert str(data[{step.step_id!r}].derived.dtype) == {dtype!r}\n"
                  f"data[{step.step_id!r}].to_csv('values.csv',index=False)",
        "r": f'write.csv(data[["{step.step_id}"]], "values.csv", row.names=FALSE, na="")',
        "stata": f'frame wb{index}: export delimited using "values.csv", replace',
    }
    status, _ = execute(replace(export, text=export.text + tail[language] + "\n"), directory, plan)
    assert status == 0, f"Inspect the synthetic {language} execution in {directory}"
    actual = pd.read_csv(directory / "values.csv", dtype=str, keep_default_na=False)["derived"]
    if dtype == "float64":
        assert actual.astype(float).tolist() == expected
    else:
        assert actual.tolist() == [str(x) if x is not None else "" for x in expected]
    assert step.expected["operation_version"] == "v2"
    assert "Recode v2" in export.text


@pytest.mark.parametrize("changes", [
    {"operation_version": "v9"}, {"operation_version": "v1"}, {"input_types": None},
    {"input_types": {"other": "float64"}}, {"output_types": {"derived": "object"}},
    {"input_types": {"original": "bool", "undeclared": "str"}},
    {"output_types": {"derived": "int64", "unrelated": "int64"}},
])
def test_a_script_cannot_silently_ignore_an_unknown_rule_or_column(changes, tmp_path):
    from test_v192_export_integers import _steps
    from workbench.script_export.plan import ScriptExportRefusal
    from workbench.script_export.render import export_script

    frame = series([3, 8], "int64").to_frame()
    plan, _ = _steps(tmp_path, "recode", parameters([(3, "8"), COPY]), frame)
    expected = {**plan.steps[0].expected, "operation_version": "v2", "input_types": {"original": "int64"},
                "output_types": {"derived": "float64"}, **changes}
    invalid = replace(plan, steps=(replace(plan.steps[0], expected=expected),))
    for language in ("python", "r", "stata"):
        with pytest.raises(ScriptExportRefusal):
            export_script(invalid, language)


@pytest.mark.parametrize("token", [str(WIDE), str(-WIDE), str(TOP), str(-(2**63))])
def test_a_numeric_label_from_a_browser_has_an_unambiguous_lossless_spelling(token):
    from workbench.data_operations.common import with_exact_targets

    original = series(["convert", "8", None], "string")
    rules = [("convert", {"integer": token}), COPY]
    for recode in (product, recode_column):
        actual = recode(original, rules)
        check(actual, "UInt64" if int(token) > 2**63 - 1 else "Int64", [int(token), 8, None])
        check(recode(original, [("convert", token), COPY]), "string", [token, "8", None])
    assert with_exact_targets(original.to_frame(), parameters(rules))["rules"][0]["to"] == int(token)
    assert step(rules).to_dict()["parameters"]["rules"][0]["to"] == {"integer": token}
    with pytest.raises(ValueError, match="version|finite"):
        _execute_data_transform(original.to_frame(), step(rules, operation_version="v1"), None)


@pytest.mark.parametrize("bad", [
    {"integer": "007"}, {"integer": "1.0"}, {"integer": "1e19"}, {"integer": str(TOP+1)}, {"integer": ""},
    {"integer": 7}, {"integer": None}, {"integer": True}, {"integer": "1", "extra": 2}, {"unknown": "1"},
])
def test_only_explicit_whole_numbers_in_range_can_be_entered_as_integer_labels(bad):
    for recode in (product, recode_column):
        with pytest.raises(ValueError, match="integer|whole number"):
            recode(series(["first"], "string"), [("else", bad)])


@pytest.mark.parametrize("values,dtype,expected", [
    ([WIDE, "5", None], "Int64", [WIDE, 5, None]),
    ([str(WIDE), "5", None], "string", [str(WIDE), "5", None]),
    ([TOP, "5", None], "UInt64", [TOP, 5, None]),
    ([True, False, None], "string", ["True", "False", None]),
    ([True, "5", None], "string", ["True", "5", None]),
    ([1, True, None], "string", ["1", "True", None]),
    ([np.uint64(TOP), "text", 5], "string", [str(TOP), "text", "5"]),
    ([None, None], "float64", [None, None]),
])
def test_actual_copied_types_are_preserved_in_mixed_columns(values, dtype, expected):
    for recode in (product, recode_column):
        check(recode(series(values, "object"), [COPY]), dtype, expected)


def test_unselected_mixed_values_cannot_force_a_type_or_hide_a_loss():
    for recode in (product, recode_column):
        check(recode(series([True, "5", "6"], "object"), [("True", 1), COPY]), "int64", [1, 5, 6])
        with pytest.raises(ValueError, match="original.*text"):
            recode(series([WIDE, "5.2", None], "object"), [COPY])


def test_plan_description_distinguishes_integer_and_text_labels_without_internal_json():
    from workbench.data_operation_registry import get_data_operation

    declaration = get_data_operation("recode")
    rules = [("t", {"integer": str(WIDE)}), COPY]
    summary = declaration.sentence(parameters(rules))
    assert "{" not in summary and str(WIDE) in summary
    assert summary != declaration.sentence(parameters([("t", str(WIDE)), COPY]))
    assert frozen_workflow(plan(rules).to_dict()).steps[0].operation_version == "v2"


def test_mixed_columns_keep_the_old_rule_on_the_saved_operation():
    original = series([WIDE, "5", None], "object")
    old = _execute_data_transform(original.to_frame(), step([COPY], operation_version="v1"), None)
    assert old["derived"].iloc[0] == float(WIDE)
    check(_execute_data_transform(original.to_frame(), step([COPY]), None)["derived"], "Int64", [WIDE, 5, None])


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_execution_of_a_saved_workflow_uses_its_version_in_the_dataset_and_receipt(tmp_path, version):
    from test_data_column_cast import _source_project
    from test_workflow_seam import _artifact_path
    from workbench.data_operations.frames import _read_frame
    from workbench.services.workflow import _make_step, _plan_fingerprint
    from workbench.services.workflow_runtime import build_workflow_step_executor

    project, run, artifact = _source_project(tmp_path, series([True, False, True], "bool").to_frame())
    rules = [("True", 1), COPY]
    draft = compile_workflow(
        workflow_id="truth", target={"run_id": run, "node_ref": "stage:source", "artifact_id": artifact},
        preconditions={"context_fingerprint": "sha256:fixture"},
        steps=[{"step_id": "flag", "operation_id": "data.recode", "spec": parameters(rules)}],
        available_columns=["original"],
    )
    current, = draft.steps
    saved = _make_step(step_id=current.step_id, operation_id=current.operation_id, operation_version=version,
                       depends_on=(), spec=current.spec, expected_artifacts=current.expected_artifacts)
    fingerprint = _plan_fingerprint(draft.workflow_template, draft.target, (saved,))
    prior = frozen_workflow(replace(draft, steps=(saved,), plan_fingerprint=fingerprint).to_dict())
    result = build_workflow_step_executor(project, prior)(prior.steps[0], {})
    recipe = json.loads(_artifact_path(project, run, result.artifact_ids[1]).read_text())
    assert recipe["spec"]["operation_version"] == version
    stored = _read_frame(_artifact_path(project, run, result.payload["produced_dataset"]["artifact_id"]))
    if version == "v1":
        check(stored.derived, "int64", [1, 0, 1])
    else:
        check(stored.derived, "string", ["1", "False", "1"])


def test_the_spelling_shown_in_the_grid_only_changes_new_logical_operations():
    source = series([False, True], "bool")
    rules = [("true", 1), COPY]
    legacy = _recode_into_new_column(source.to_frame(), parameters(rules), version=1)
    check(legacy["derived"], "bool", [False, True])
    check(product(source, rules), "string", ["False", "1"])


@pytest.mark.parametrize("version", ["absent", "v1", "v2", "v9", None, "latest"])
def test_workflow_steps_without_a_version_keep_the_original_rule(tmp_path, version):
    from types import SimpleNamespace
    from test_data_column_cast import _source_project
    from test_workflow_seam import _artifact_path
    from workbench.data_operations.frames import _read_frame
    from workbench.artifacts import sha256_file
    from workbench.services.workflow_runtime_parts.operations import _persist_data_management_step

    project, run, artifact = _source_project(tmp_path, series([True, False, True], "bool").to_frame())
    root = project / "runs" / run
    step = SimpleNamespace(operation_id="data.recode", spec=parameters([("True", 1), COPY]), fingerprint="b" * 64)
    if version != "absent":
        step.operation_version = version
    args = dict(root=project, draft=SimpleNamespace(target={"run_id": run}), step=step,
                lineage={"node_ref": "stage:source", "artifact_id": artifact, "sha256": sha256_file(root / "data.csv")})
    if version in ("v9", None, "latest"):
        with pytest.raises(ValueError, match="version"):
            _persist_data_management_step(**args)
        assert not (root / "derived").exists()
        return
    result = _persist_data_management_step(**args)

    receipt = json.loads(_artifact_path(project, run, result.artifact_ids[1]).read_text())
    assert receipt["spec"]["operation_version"] == ("v1" if version == "absent" else version)
    stored = _read_frame(_artifact_path(project, run, result.artifact_ids[0]))
    if version == "v2":
        check(stored.derived, "string", ["1", "False", "1"])
    else:
        check(stored.derived, "int64", [1, 0, 1])
