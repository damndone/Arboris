"""A header that cleaning cannot keep stays readable: as the column's label, in the run, its model runs and the Agent."""
import json

import numpy as np
import pandas as pd
import pytest

from workbench.agent.validation_followups import labelled_column_note
from workbench.cleaning import clean_frame, cleaned_headers
from workbench.projects import create_project
from workbench.services.run_service import _dataset_variable_labels, _imported_labels

FRAME = pd.DataFrame({"亩产": [5.1, 6.2, 7.4], "plot id": [1, 2, 3], "Größe": [2.0, 3.5, 4.1], "灌溉": ["是", "否", "是"]})
NAMES = {"column": "亩产", "gr_e": "Größe", "column_2": "灌溉"}


@pytest.mark.parametrize("kind", ["csv", "xlsx", "parquet"])
def test_an_imported_file_keeps_each_header_it_cannot_use_as_a_label(tmp_path, kind):
    path = tmp_path / f"plots.{kind}"
    {"csv": FRAME.to_csv, "xlsx": FRAME.to_excel}.get(kind, lambda p, index: FRAME.to_parquet(p))(path, index=False)
    labels = _imported_labels(path, path.name)["variable_labels"]
    assert labels == NAMES
    assert set(labels) <= set(clean_frame(FRAME, [])[0].columns)


def test_a_header_in_ascii_adds_no_label():
    assert _imported_labels(b"Total Wage,age\n1,2\n", "a.csv") == {}


@pytest.mark.parametrize("content", [b"", b"\x00\xff\xfe"])
def test_a_file_that_cannot_be_read_is_left_for_the_run_to_report(content):
    assert _imported_labels(content, "a.csv") == {}


def test_two_headers_that_clean_to_one_name_keep_their_own_labels():
    frame = pd.DataFrame([[1, 2]], columns=["收入", "支出"])
    assert cleaned_headers(frame.columns) == dict(zip(["收入", "支出"], clean_frame(frame, [])[0].columns, strict=True))


def source_run(root, labels):
    run = root / "runs" / "source"
    run.mkdir(parents=True)
    (run / "run_inputs.json").write_text(json.dumps({"form": {"labels": labels}}))
    return {"source_run_id": "source"}


def test_a_model_run_calls_its_columns_what_its_dataset_calls_them_and_inherits_nothing_else(tmp_path):
    root = create_project(tmp_path, "names").root
    source = source_run(root, {"variable_labels": {"wage": "时薪", "gone": "旧列"}, "measurement_level": {"wage": "ordinal"},
                               "user_missing_values": {"wage": [9]}})
    inherited = _dataset_variable_labels(root, source)
    assert _imported_labels(b"wage,age\n1,2\n", "a.csv", None, inherited) == {"variable_labels": {"wage": "时薪"}}
    assert _dataset_variable_labels(root, {"source_run_id": "missing"}) == {}
    assert _dataset_variable_labels(root, None) == {}


def test_a_step_that_uses_a_label_is_told_the_column(tmp_path):
    source_run(tmp_path, {"variable_labels": {"column": "亩产", "column_2": "灌溉", "a": "同名", "b": "同名"}})
    refusal = "workflow step m references missing column(s): 亩产, 同名, 不存在. Columns it can read: column, column_2."
    note = labelled_column_note(refusal, tmp_path, {"run_id": "source"})
    assert note == "A step takes the column name, not its label: 亩产 is the label of column."
    assert labelled_column_note(refusal.replace("亩产", "x"), tmp_path, {"run_id": "source"}) is None
    assert labelled_column_note(refusal, tmp_path, {"run_id": "../source"}) is None
    assert labelled_column_note(refusal, None, {"run_id": "source"}) is None


def test_a_label_changes_no_number(tmp_path):
    from workbench.orchestrator import run_workflow

    rng = np.random.default_rng(11)
    x = rng.normal(size=90)
    frame = pd.DataFrame({"产量": 2 + .5 * x + rng.normal(size=90), "施肥": x})
    frame.to_csv(tmp_path / "f.csv", index=False)
    project = create_project(tmp_path, "same")
    options = dict(mode="auto", y="column", x=["column_2"], model_type="ols")
    models = []
    for labels in ({}, _imported_labels(tmp_path / "f.csv", "f.csv")):
        run = project.root / "runs" / run_workflow(project.root, [tmp_path / "f.csv"], labels=labels, **options)["run_id"]
        models.append(json.loads((run / "model_results" / "ols_1.json").read_text())["coefficients"])
    assert models[0] == models[1] and models[0]


@pytest.mark.parametrize("sideways", [False, True])
def test_the_headers_of_a_sideways_file_are_not_taken_for_variables(tmp_path, sideways):
    from workbench.events import get_event_manager
    from workbench.services.run_service import _submit_run

    root = create_project(tmp_path, "sideways").root
    frame = pd.DataFrame({"产量": [1.0, 2.5, 3.1, 4.8, 5.2, 7.0], "施肥": [1, 2, 3, 4, 5, 6]})
    text = frame.T.to_csv(index=True, header=False) if sideways else frame.to_csv(index=False)
    events = get_event_manager()
    assert events.try_acquire_slot()
    run = _submit_run(root, form={"model_type": "ols", "transpose": str(sideways).lower()}, upload_bytes=text.encode(),
                      upload_filename="f.csv", started_at="2026-12-26T00:00:00Z")
    events.executor.submit(int, 0).result(timeout=60)
    labels = json.loads((root / "runs" / run["run_id"] / "run_inputs.json").read_text())["form"].get("labels") or {}
    assert (labels.get("variable_labels") or {}) == ({} if sideways else {"column": "产量", "column_2": "施肥"})
