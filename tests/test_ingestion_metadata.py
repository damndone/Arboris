from pathlib import Path

import pandas as pd
import pytest

from workbench.artifacts import read_json
from workbench.config import WorkbenchConfig
from workbench.ingestion import ingest_files
from workbench.metadata import infer_schema
from workbench.projects import create_project, create_run


def test_ingest_csv_copies_raw_snapshot_and_registers_schema(tmp_path: Path):
    source = tmp_path / "source.csv"
    pd.DataFrame(
        {"firm_id": [1, 2], "year": [2020, 2021], "sales": [10.0, 12.5]}
    ).to_csv(source, index=False)
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    frames = ingest_files([source], run.root, WorkbenchConfig())
    assert list(frames.keys()) == ["source.csv"]
    assert (run.root / "raw_snapshot" / "source.csv").exists()

    schema = infer_schema("dataset_1", frames, run.root)
    assert "year" in schema.time_candidates
    assert "firm_id" in schema.id_candidates
    roles = {column.name: column.semantic_role for column in schema.columns}
    assert roles["sales"] == "numeric_measure"


def test_unsupported_file_is_not_copied_or_registered(tmp_path: Path):
    source = tmp_path / "source.txt"
    source.write_text("not,data", encoding="utf-8")
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    with pytest.raises(ValueError, match="unsupported file type"):
        ingest_files([source], run.root, WorkbenchConfig())
    assert not (run.root / "raw_snapshot" / "source.txt").exists()
    assert read_json(run.root / "artifacts_index.json") == {"schema_version": 1, "artifacts": []}


def test_duplicate_basenames_are_rejected_before_copy(tmp_path: Path):
    left_dir = tmp_path / "left"
    right_dir = tmp_path / "right"
    left_dir.mkdir()
    right_dir.mkdir()
    left = left_dir / "source.csv"
    right = right_dir / "source.csv"
    pd.DataFrame({"x": [1]}).to_csv(left, index=False)
    pd.DataFrame({"x": [2]}).to_csv(right, index=False)
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    with pytest.raises(ValueError, match="duplicate input filenames"):
        ingest_files([left, right], run.root, WorkbenchConfig())
    assert not (run.root / "raw_snapshot" / "source.csv").exists()


def test_row_limit_is_checked_before_registration(tmp_path: Path):
    source = tmp_path / "source.csv"
    pd.DataFrame({"x": [1, 2]}).to_csv(source, index=False)
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    with pytest.raises(ValueError, match="row count exceeds limit"):
        ingest_files([source], run.root, WorkbenchConfig(max_rows=1))
    assert not (run.root / "raw_snapshot" / "source.csv").exists()
    assert read_json(run.root / "artifacts_index.json") == {"schema_version": 1, "artifacts": []}


def test_excel_sheet_limit_is_checked_before_registration(tmp_path: Path):
    source = tmp_path / "source.xlsx"
    with pd.ExcelWriter(source) as writer:
        pd.DataFrame({"x": [1]}).to_excel(writer, sheet_name="one", index=False)
        pd.DataFrame({"x": [2]}).to_excel(writer, sheet_name="two", index=False)
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    with pytest.raises(ValueError, match="excel sheet count exceeds limit"):
        ingest_files([source], run.root, WorkbenchConfig(max_excel_sheets=1))
    assert not (run.root / "raw_snapshot" / "source.xlsx").exists()
    assert read_json(run.root / "artifacts_index.json") == {"schema_version": 1, "artifacts": []}


def test_metadata_candidates_are_deduplicated_across_files(tmp_path: Path):
    frames = {
        "left.csv": pd.DataFrame({"firm_id": [1, 2], "year": [2020, 2021]}),
        "right.csv": pd.DataFrame({"firm_id": [3, 4], "year": [2020, 2021]}),
    }
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    schema = infer_schema("dataset_1", frames, run.root)
    assert schema.id_candidates == ("firm_id",)
    assert schema.time_candidates == ("year",)


def test_metadata_role_precedence_is_explicit(tmp_path: Path):
    frames = {
        "source.csv": pd.DataFrame(
            {
                "year": [2020, 2021],
                "firm_id": [1, 2],
                "year_id": [202001, 202102],
            }
        )
    }
    project = create_project(tmp_path, "demo")
    run = create_run(project.root, mode="auto")
    schema = infer_schema("dataset_1", frames, run.root)
    roles = {column.name: column.semantic_role for column in schema.columns}
    assert roles == {"year": "time", "firm_id": "entity_id", "year_id": "entity_id"}


def test_only_the_first_column_rule_turns_dates_with_numeric_names_into_numbers():
    from workbench.column_types import LOSSY, applying
    from workbench.ingestion import _coerce_datetime_to_numeric

    frame = pd.DataFrame({
        "policy_years": pd.to_datetime(["1900-01-01", "1900-01-02", "1900-01-03"]),
        "exposure_months": pd.to_datetime(["1900-01-01", "1900-02-01", "1900-03-01"]),
        "label": pd.to_datetime(["2020-01-01", "2021-06-15", "2022-12-31"]),
    })
    _coerce_datetime_to_numeric(frame)
    assert all(pd.api.types.is_datetime64_any_dtype(dtype) for dtype in frame.dtypes)
    with applying(LOSSY):
        _coerce_datetime_to_numeric(frame)

    # Columns with numeric hints should be coerced to numeric
    assert pd.api.types.is_numeric_dtype(frame["policy_years"])
    assert pd.api.types.is_numeric_dtype(frame["exposure_months"])
    # Column without numeric hint should stay datetime
    assert pd.api.types.is_datetime64_any_dtype(frame["label"])


def test_ingestion_rejects_snapshot_that_differs_from_registered_input(tmp_path):
    from workbench.lineage.upload_store import UploadHashMismatch, store_upload_file, verify_upload

    source = tmp_path / "measure.csv"
    source.write_bytes(b"x\n1\n")
    project = create_project(tmp_path, "demo")
    digest = store_upload_file(project.root, source)
    run = create_run(project.root, mode="auto")
    source.write_bytes(b"x\n2\n")
    with pytest.raises(UploadHashMismatch, match="measure.csv"):
        ingest_files([source], run.root, WorkbenchConfig(), expected_upload_sha=digest)
    source.write_bytes(b"changed")
    assert (run.root / "raw_snapshot" / source.name).read_bytes() == b"x\n2\n"
    assert verify_upload(project.root, digest).read_bytes() == b"x\n1\n"
