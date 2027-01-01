"""One reading rule for CSV files: values stay under their names, one type per column, and the nearest decimal.

Measured on ed0ec21c2: a trailing comma on each line moved every column by one place, a large file gave one column
the number 5 and the text 5, 0.0000000000000000123 read as 0, about a third of 17-digit decimals differed in the last
digit, and a saved table read 2**63 back as -2**63 when its column was declared Int64.
"""

from __future__ import annotations

import csv
import io
import itertools
import json
import random
import re

import numpy as np
import pandas as pd
import pytest

from test_script_export_data_oracles import execute, fresh_directory
from workbench.code_execution import CodeExecuteSpecV1, _run_code
from workbench.column_types import CURRENT, LOSSY, applying
from workbench.data_operations import DataColumnCastValidationError
from workbench.data_operations.frames import _read_frame, read_typed
from workbench.data_v2 import numbers_from_text
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.script_export.builder import build_script_plan
from workbench.script_export.render import export_script
from workbench import tabular_io
from workbench.tabular_io import read_table, read_upload
from workbench.upload_preview import preview_table

TINY = "0.0000000000000000123"
WIDER = "CSV_ROW_WIDER_THAN_HEADER"


def _file(tmp_path, text: str):
    path = tmp_path / "t.csv"
    path.write_text(text)
    return path


@pytest.mark.parametrize("text, row", [
    ("a,b\n1,2,3\n4,5,6\n", 1), ("a,b\n0,2,3\n1,5,6\n", 1), ("a,b\n1,2,\n4,5,6\n", 2), ("x\n1,5\n2,5\n", 1),
    ("a,b\n1,2,3,4\n", 1), ('a,b\n"x\ny",2,\n1,2,\n1,2,z\n', 3), ("a,b\n\n1,2,,\n1,2,,9\n", 2),
])
def test_a_row_wider_than_the_header_is_refused_by_every_reader(tmp_path, text, row) -> None:
    path = _file(tmp_path, text)
    for read in (read_upload, read_table, lambda source: read_table(source, usecols=["b" if "b" in text else "x"]),
                 lambda source: read_table(source, nrows=1), lambda source: read_table(io.BytesIO(source.read_bytes()), suffix=".csv"),
                 lambda source: preview_table(source, row_limit=1, max_rows=100, max_sheets=5, sheet_name=None, transpose=False)):
        with pytest.raises(ValueError, match=f"{WIDER}.*data row {row} has a value"):
            read(path)


@pytest.mark.parametrize("commas", [1, 2, 3])
def test_blank_values_after_the_last_column_move_nothing(tmp_path, commas) -> None:
    path = _file(tmp_path, "id,wage,zip\n" + "".join(f"{i},{i * 10},0050{i}{',' * commas}\n" for i in range(4)))
    expected = pd.DataFrame({"id": range(4), "wage": [0, 10, 20, 30], "zip": ["00500", "00501", "00502", "00503"]})
    pd.testing.assert_frame_equal(read_upload(path), expected, check_column_type=False)
    assert read_table(path, usecols=["wage"])["wage"].tolist() == [0, 10, 20, 30]
    shown = preview_table(path, row_limit=2, max_rows=100, max_sheets=5, sheet_name=None, transpose=False)
    assert shown["total_rows"] == 4 and shown["rows"][1] == {"id": 1, "wage": 10, "zip": "00501"}


def test_random_tables_read_cell_for_cell_as_their_text(tmp_path) -> None:
    rng = random.Random(20261228)
    make = {
        "decimal": lambda: repr(rng.gauss(0, 1) * 10.0 ** rng.randint(-30, 30)),
        "plain": lambda: f"{rng.random() * 10.0 ** rng.randint(-12, 3):.{rng.randint(1, 25)}f}",
        "whole": lambda: str(rng.randint(-10**6, 10**6)), "wide": lambda: str(rng.randint(2**53, 2**64 - 1)),
        "text": lambda: rng.choice(["5", "abc", "a,b", 'say "hi"', "line\nbreak"]),
        "edge": lambda: rng.choice([str(-(2**63)), str(2**63 - 1), "5", "-7"]),
        "beyond": lambda: rng.choice([str(2**64), str(-(2**63) - 1), str(2**63), "5", "abc", "-7"]),
    }
    for _ in range(300):
        kinds = [rng.choice(list(make)) for _ in range(rng.randint(1, 5))]
        rows = [["" if rng.random() < .2 else make[kind]() for kind in kinds] for _ in range(rng.randint(1, 25))]
        rows = [row for row in rows if any(row)] or [["1"] * len(kinds)]
        text = io.StringIO()
        writer = csv.writer(text, lineterminator="\n")
        writer.writerow([f"c{at}" for at in range(len(kinds))])
        writer.writerows([*row, *[""] * tail] for tail in [rng.choice([0, 0, 1, 2])] for row in rows)
        frame = read_upload(_file(tmp_path, text.getvalue()))
        assert frame.shape == (len(rows), len(kinds))
        for at, name in enumerate(frame.columns):
            for value, cell in zip(frame[name], (row[at] for row in rows), strict=True):
                if cell == "":
                    assert pd.isna(value)
                elif isinstance(value, str):
                    assert value == cell
                elif isinstance(value, (int, np.integer)):
                    assert int(value) == int(cell)
                else:
                    assert value == float(cell)


@pytest.mark.parametrize("cells", [
    [str(-(2**63)), "", "5"], [str(2**64), "x", ""], [str(2**64), "", "-7"], [str(2**63), "", "5"], [str(-(2**63) - 1), "1.5", ""],
])
def test_a_long_whole_number_beside_a_blank_keeps_both_for_a_code_step(tmp_path, cells) -> None:
    text = "n,k\n" + "".join(f"{cell},{at}\n" for at, cell in enumerate(cells))
    read = read_upload(_file(tmp_path, text))
    spec = CodeExecuteSpecV1(source_run_id="r", source_node_id="stage:raw", source_artifact_id="raw_t.csv", code="result = df")
    path = tmp_path / "raw_snapshot" / "t.csv"
    path.parent.mkdir()
    path.write_text(text)
    outcome = _run_code(path, spec)
    assert outcome.ok, outcome.error
    for frame in (read, outcome.frame):
        for value, cell in zip(frame["n"], cells, strict=True):
            assert pd.isna(value) if cell == "" else (value == float(cell) if isinstance(value, float) else str(value) == cell)


@pytest.mark.parametrize("beside, kind", [("1_000", str), ("abc", str), ("inf", float), ("-Infinity", float), ("1e3", float),
                                          ("1.5", float), ("-1", int), ("7", int)])
def test_the_type_beside_a_number_beyond_64_bits_does_not_depend_on_the_order(tmp_path, beside, kind) -> None:
    for cells in ([str(2**64), beside], [beside, str(2**64)]):
        read = read_upload(_file(tmp_path, "n,k\n" + "".join(f"{cell},1\n" for cell in cells)))["n"].tolist()
        assert read == [kind(cell) for cell in cells] and {type(value) for value in read} == {kind}


@pytest.mark.parametrize("text", ["a,b\r 1,2\r3,4\r", "a,b\r\t1,2\r3,4\r", "a,b\r1,2\r\r,4\r5,6\r", "a,b\r1,2\r\r,\r5,6\r",
                                  "a,b\n1,2\n \r,4\n", 'a,b\r"x",2\r 3,4\r'])
def test_line_endings_that_pandas_misreads_are_refused_by_every_reader(tmp_path, text) -> None:
    path = tmp_path / "t.csv"
    path.write_bytes(text.encode())
    for read in (read_upload, read_table, lambda source: read_table(io.BytesIO(source.read_bytes()), suffix=".csv"),
                 lambda source: preview_table(source, row_limit=1, max_rows=100, max_sheets=5, sheet_name=None, transpose=False)):
        with pytest.raises(ValueError, match="CSV_LINE_ENDINGS: .*Save the file with standard line endings"):
            read(path)


@pytest.mark.parametrize("text, rows", [
    ("a,b\r1,2\r3,4\r", [["1", "2"], ["3", "4"]]), ("a,b\r,2\r3,\r", [[None, "2"], ["3", None]]),
    ("a,b\r\n 1,2\r\n\r\n,4\r\n", [[" 1", "2"], [None, "4"]]), ('a,b\r"x\r y",2\r3,4\r', [["x\r y", "2"], ["3", "4"]]),
    ('a,b\n"x\r ""y""\r\r,z",2\n', [['x\r "y"\r\r,z', "2"]]),
])
def test_other_carriage_returns_are_read_as_line_endings_or_kept_inside_quotes(tmp_path, text, rows) -> None:
    path = tmp_path / "t.csv"
    path.write_bytes(text.encode())
    frame = read_table(path, column_dtypes={"a": "str", "b": "str"})
    assert [[None if pd.isna(value) else value for value in row] for row in frame.values.tolist()] == rows
    read_upload(path)


def test_no_misread_carriage_return_file_is_accepted() -> None:
    accepted = 0
    for body in itertools.product("1, \r\n", repeat=5):
        text = "a,b\r" + "".join(body)
        lines = [line for line in re.split("\r\n|\r|\n", text) if line.strip(" \t")][1:]
        if any(line.count(",") > 1 for line in lines):
            continue
        try:
            read = read_table(io.BytesIO(text.encode()), suffix=".csv", column_dtypes={"a": "str", "b": "str"})
        except ValueError as error:
            assert "CSV_LINE_ENDINGS" in str(error)
            continue
        accepted += 1
        assert read.fillna("").values.tolist() == [(line.split(",") + [""])[:2] for line in lines]
    assert accepted > 500


@pytest.mark.parametrize("text, row", [
    ("a,b\n1,2\n3,4,9\n", 2), ("a,b\n1,2\n3,4,,9\n5,6\n", 2), ("a,b\n1,2,\n3,4,,\n5,6,,,9\n", 3),
    ('a,b\n1,"x\ny"\n"p,q",4,z\n', 2), ("a,b\r\n1,2\r\n\r\n3,4,,,,9\r\n", 2), ('a,b\n5",2\n3,4,9\n', 2),
])
def test_a_value_past_the_last_column_of_a_later_row_is_refused_by_every_full_or_partial_read(tmp_path, text, row) -> None:
    path = _file(tmp_path, text)
    for read in (read_upload, read_table, lambda source: read_table(source, usecols=["b"]), lambda source: read_table(source, usecols=[0]),
                 lambda source: read_table(io.BytesIO(source.read_bytes()), suffix=".csv", usecols=["a"]),
                 lambda source: preview_table(source, row_limit=1, max_rows=100, max_sheets=5, sheet_name=None, transpose=False)):
        with pytest.raises(ValueError, match=f"{WIDER}.*data row {row} has a value"):
            read(path)


def _uneven(rng: random.Random, columns: int, blank: bool) -> tuple[str, list[list[str]]]:
    cells = ["1", "2.5", "", "x", "a,b", 'say "hi"', "l\nm", '5"', "\r\n"]
    rows = [[rng.choice(cells) for _ in range(columns - 1)] + ["end"] for _ in range(rng.randint(1, 8))]
    text = io.StringIO()
    writer = csv.writer(text, lineterminator=rng.choice(["\n", "\r\n"]))
    writer.writerow([f"c{at}" for at in range(columns)])
    for row in rows:
        writer.writerow([*row, *[""] * rng.choice([0, 0, 1, 3])])
    if not blank:
        writer.writerow([*rows[0], *[""] * rng.choice([0, 1, 4]), "over"])
    return text.getvalue(), rows


def test_rows_of_any_width_read_cell_for_cell_unless_a_value_lies_past_the_last_column(monkeypatch) -> None:
    rng = random.Random(20261229)
    for block in (5, 1 << 18):
        monkeypatch.setattr(tabular_io, "_SCAN_BYTES", block)
        for _ in range(250):
            columns, blank = rng.randint(1, 4), rng.random() < .7
            text, rows = _uneven(rng, columns, blank)
            at = rng.randrange(columns)
            for wanted in (None, [f"c{at}"]):
                def read():
                    names = wanted or [f"c{each}" for each in range(columns)]
                    return read_table(io.BytesIO(text.encode()), suffix=".csv", usecols=wanted, column_dtypes=dict.fromkeys(names, "str"))
                if not blank:
                    with pytest.raises(ValueError, match=f"{WIDER}.*data row {len(rows) + 1} has a value"):
                        read()
                    continue
                assert read().fillna("").values.tolist() == [[row[at]] if wanted else row for row in rows]


@pytest.mark.parametrize("first", ["1,2", "1,2" + "," * 20_000], ids=["later row", "first row"])
def test_a_stray_run_of_commas_is_refused_before_it_fills_the_memory(tmp_path, first) -> None:
    rows = 30_000
    path = _file(tmp_path, "a,b\n" + first + "\n" + "3,4\n" * rows + "1,2" + "," * 20_000 + "\n")
    with pytest.raises(ValueError, match=f"{WIDER}.*a data row holds 20002 values. Remove the values or commas after the last column"):
        read_table(path)


def test_blank_values_in_every_row_are_read_however_many_there_are(tmp_path) -> None:
    path = _file(tmp_path, "a,b\n" + ("1,2" + "," * 2_000 + "\n") * 500)
    assert read_table(path).to_numpy().tolist() == [[1, 2]] * 500


def test_one_column_has_one_type_however_large_the_file(tmp_path) -> None:
    rows = 400_000
    frame = read_upload(_file(tmp_path, "id,m\n" + "".join(f"{i},5\n" for i in range(rows)) + f"{rows},abc\n"))
    assert frame["m"].nunique() == 2 and set(frame["m"].map(type)) == {str}


@pytest.mark.parametrize("spelling", [TINY, "1.23e-17", " 0.30000000000000004", "2.2250738585072014e-308", "123456789.12345678"])
def test_text_converted_later_is_the_same_nearest_number(spelling) -> None:
    text = pd.Series([spelling, None, "7."])
    assert numbers_from_text(text).tolist()[::2] == [float(spelling), 7.0]
    with applying(LOSSY):
        pd.testing.assert_series_equal(numbers_from_text(text), pd.to_numeric(text))
    assert numbers_from_text(pd.Series(["1.5E 3", "x"])).tolist()[0] == 1500


def test_the_first_rule_reads_as_pandas_does_by_default(tmp_path) -> None:
    for text in ("a,b\n1,2,3\n4,5,6\n", f"a,b\n{TINY},0.30000000000000004\n", f"a,b\n{2**63},1\n,2\n"):
        path = _file(tmp_path, text)
        with applying(LOSSY):
            pd.testing.assert_frame_equal(read_upload(path), pd.read_csv(path))


@pytest.mark.parametrize("kind, value", [("Int64", 2**63), ("Int64", -(2**63) - 1), ("UInt64", -1), ("UInt64", 2**64),
                                         ("int64", 2**63), ("int8", 300), ("uint8", -1), ("int64", 0.5)])
def test_a_value_outside_its_declared_integer_type_is_refused(kind, value) -> None:
    with pytest.raises(DataColumnCastValidationError, match=f"'n' is declared as {kind}, which cannot hold its value"):
        read_typed(io.BytesIO(f"n,x\n1,1\n{value},2\n".encode()), ".csv", {"n": kind})


@pytest.mark.parametrize("kind, values", [("Int64", [-(2**63), None, 2**63 - 1]), ("UInt64", [0, None, 2**64 - 1]),
                                          ("int64", [-(2**63), 2**63 - 1]), ("uint64", [0, 2**64 - 1]), ("Int64", [None, None])])
def test_a_declared_integer_keeps_every_value_in_range(kind, values) -> None:
    column = pd.Series(pd.array(values, dtype=kind), name="n")
    text = pd.DataFrame({"n": column, "x": 1}).to_csv(index=False).encode()
    pd.testing.assert_series_equal(read_typed(io.BytesIO(text), ".csv", {"n": kind})["n"], column)


def _numbers(rows: int = 80) -> pd.DataFrame:
    noise = np.random.default_rng(5).normal(size=(rows, 2)) * [1, 1e-9]
    return pd.DataFrame({"x": noise[:, 0], "z": noise[:, 1], "y": noise.sum(axis=1) + np.arange(rows) % 3})


@pytest.fixture(scope="module", params=["every row", "a later row"])
def fitted(tmp_path_factory, request):
    folder = tmp_path_factory.mktemp("csv")
    source = folder / "u.csv"
    header, *lines = _numbers().to_csv(index=False).splitlines()
    wide = range(len(lines)) if request.param == "every row" else [57]
    source.write_text("\n".join([header, *(line + ",," * (at in wide) for at, line in enumerate(lines))]) + "\n")
    root = create_project(folder, "p").root
    outcome = run_workflow(root, [source], mode="auto", model_type="ols", y="y", x=["x", "z"])
    assert outcome["status"] == "completed", outcome
    return root, root / "runs" / outcome["run_id"]


def test_the_analysis_fits_every_digit_the_file_holds(fitted) -> None:
    _, run = fitted
    pd.testing.assert_frame_equal(pd.read_parquet(run / "processed" / "cleaned_dataset.parquet"), _numbers(), check_exact=True)
    pd.testing.assert_frame_equal(_read_frame(next((run / "raw_snapshot").glob("*.csv"))), _numbers(), check_exact=True)


def test_a_code_step_receives_and_returns_every_digit(fitted) -> None:
    _, run = fitted
    spec = CodeExecuteSpecV1(source_run_id=run.name, source_node_id="stage:raw", source_artifact_id="raw_u.csv", code="result = df")
    outcome = _run_code(next((run / "raw_snapshot").glob("*.csv")), spec)
    assert outcome.ok, outcome.error
    pd.testing.assert_frame_equal(outcome.frame, _numbers(), check_exact=True)


@pytest.mark.parametrize("language", ["python", "r"])
def test_an_exported_script_reads_the_values_the_analysis_read(fitted, language) -> None:
    root, run = fitted
    built = build_script_plan(root, run.name, "model:ols_1")
    export = export_script(built.plan, language, require_native=True)
    directory = fresh_directory()
    for name, raw in built.files.items():
        (directory / name).write_bytes(raw)
    code, output = execute(export, directory, built.plan)
    assert code == 0, output
    if language == "python":
        assert "float_precision" in export.text and "round_trip" in export.text


def test_a_stata_script_drops_the_blank_columns(fitted) -> None:
    root, run = fitted
    text = export_script(build_script_plan(root, run.name, "model:ols_1").plan, "stata", require_native=True).text
    assert "(x z y wb_blank_1 wb_blank_2)" in text and "drop wb_blank_1 wb_blank_2" in text


def test_a_table_is_read_under_the_rule_of_the_run_that_wrote_it(tmp_path) -> None:
    old = tmp_path / "runs" / "old"
    (old / "data").mkdir(parents=True)
    _numbers().to_csv(old / "data" / "made.csv", index=False)
    for version, options in ((LOSSY, {}), (CURRENT, {"float_precision": "round_trip"})):
        (old / "run_inputs.json").write_text(json.dumps({"form": {"column_types_version": version}}))
        pd.testing.assert_frame_equal(_read_frame(old / "data" / "made.csv"),
                                      pd.read_csv(old / "data" / "made.csv", **options), check_exact=True)
