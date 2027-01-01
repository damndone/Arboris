"""Integers beyond 2**53 stay exact or are refused. Each expected value comes from Python integers."""

from __future__ import annotations

import itertools
import operator

import numpy as np
import pandas as pd
import pytest

from workbench.data_operations import DataColumnCastValidationError, _recode_into_new_column
from workbench.data_operations.frames import _convert_strict
from workbench.data_operations.transforms import (
    _execute_append, _execute_fill_missing, _execute_merge, _execute_reshape, _execute_subset,
)
from workbench.data_v2 import integer_arithmetic
from workbench.predictive_research.contracts import ContractError
from workbench.predictive_research.feature_recipe import _computed

WIDE = 2**53 + 1
KINDS = ("int64", "uint64", "Int64", "UInt64")
kinds = pytest.mark.parametrize("kind", KINDS)


def _whole(series: pd.Series) -> list[int | None]:
    assert not pd.api.types.is_float_dtype(series.dtype)
    return [None if pd.isna(value) else int(value) for value in series]


def _ids(kind: str, *values) -> pd.Series:
    return pd.Series(list(values), dtype=kind)


@kinds
@pytest.mark.parametrize("how, expected", [("left", [WIDE, None]), ("outer", [WIDE, None, WIDE + 2]), ("right", [WIDE, WIDE + 2])])
def test_a_merge_keeps_long_integers_beside_blanks(kind, how, expected) -> None:
    right = pd.DataFrame({"k": [1, 3], "id": _ids(kind, WIDE, WIDE + 2)})
    merged = _execute_merge(pd.DataFrame({"k": [1, 2], "id": _ids(kind, 5, 6)}), {"keys": ["k"], "how": how}, right)
    assert _whole(merged["id_right"]) == expected


def test_a_merge_changes_no_type_it_need_not() -> None:
    left = pd.DataFrame({"k": [1, 2], "a": [WIDE, WIDE + 1]})
    merged = _execute_merge(left, {"keys": ["k"], "how": "left"}, pd.DataFrame({"k": [1], "b": [4], "c": [WIDE]}))
    assert merged.dtypes.astype(str).to_dict() == {"k": "int64", "a": "int64", "b": "float64", "c": "Int64"}


@pytest.mark.parametrize("left, right", [("int64", "float64"), ("int64", "uint64"), ("Int64", "float64"), ("uint64", "Int64"),
                                         ("float64", "int64"), ("Int64", "int64")])
def test_a_merge_key_of_another_type_matches_only_an_equal_integer(left, right) -> None:
    first = pd.DataFrame({"k": _ids(left, WIDE if left != "float64" else 2**53, 2**53 + 4)})
    second = pd.DataFrame({"k": _ids(right, 2**53 if left != "float64" else WIDE, 2**53 + 4), "z": ["near", "same"]})
    merged = _execute_merge(first, {"keys": ["k"], "how": "left"}, second)
    assert merged["z"].isna().tolist() == [True, False] and merged["z"][1] == "same"


def test_a_long_merge_key_beside_fractions_is_refused() -> None:
    with pytest.raises(DataColumnCastValidationError, match="merge key: k holds integers"):
        _execute_merge(pd.DataFrame({"k": [WIDE]}), {"keys": ["k"], "how": "left"}, pd.DataFrame({"k": [.5], "z": [1]}))


@kinds
def test_an_appended_table_keeps_long_integers(kind) -> None:
    left, right = pd.DataFrame({"k": [1]}), pd.DataFrame({"k": [2], "id": _ids(kind, WIDE)})
    union = {"schema_policy": "union"}
    assert _whole(_execute_append(left, union, right)["id"]) == [None, WIDE]
    assert _whole(_execute_append(right, union, left)["id"]) == [WIDE, None]
    whole = pd.DataFrame({"id": [3.0, None]})
    assert _whole(_execute_append(right[["id"]], union, whole)["id"]) == [WIDE, 3, None]
    with pytest.raises(DataColumnCastValidationError, match="append: id holds integers"):
        _execute_append(right[["id"]], union, pd.DataFrame({"id": [.5]}))


def test_an_append_of_signed_and_unsigned_integers_is_exact_or_refused() -> None:
    small, large = pd.DataFrame({"v": [-1]}), pd.DataFrame({"v": _ids("uint64", WIDE)})
    union = {"schema_policy": "union"}
    assert _whole(_execute_append(small, union, large)["v"]) == [-1, WIDE]
    top = pd.DataFrame({"v": _ids("uint64", 2**64 - 1)})
    assert _whole(_execute_append(pd.DataFrame({"v": [5]}), union, top)["v"]) == [5, 2**64 - 1]
    with pytest.raises(DataColumnCastValidationError, match="append: v"):
        _execute_append(small, union, top)


@kinds
def test_reshaping_keeps_long_integers(kind) -> None:
    long = pd.DataFrame({"i": [1, 1, 2], "c": ["a", "b", "a"], "v": _ids(kind, WIDE, WIDE + 2, WIDE + 4)})
    wide = _execute_reshape(long, {"direction": "long_to_wide", "index": ["i"], "columns": "c", "values": "v"})
    assert _whole(wide["a"]) == [WIDE, WIDE + 4] and _whole(wide["b"]) == [WIDE + 2, None]
    frame = pd.DataFrame({"i": [1, 2], "a": _ids(kind, WIDE, WIDE + 2), "b": [3.0, None], "c": [.5, 1]})
    back = {"direction": "wide_to_long", "id_columns": ["i"]}
    assert _whole(_execute_reshape(frame, {**back, "value_columns": ["a", "b"]})["value"]) == [WIDE, WIDE + 2, 3, None]
    with pytest.raises(DataColumnCastValidationError, match="wide_to_long: a, c holds integers"):
        _execute_reshape(frame, {**back, "value_columns": ["a", "c"]})


@pytest.mark.parametrize("kind", ["Int64", "UInt64"])
@pytest.mark.parametrize("grouped", [False, True])
def test_a_fill_never_rounds_the_values_that_were_present(kind, grouped) -> None:
    frame = pd.DataFrame({"g": [1, 1, 1], "v": _ids(kind, WIDE, WIDE + 2, None)})

    def fill(strategy):
        parameters = {"strategies": [{"column": "v", **strategy}], **({"group_by": ["g"]} if grouped else {})}
        return _execute_fill_missing(frame, parameters)["v"]

    for strategy in ("mean", "median"):
        with pytest.raises(DataColumnCastValidationError, match=f"its {strategy} would round them"):
            fill({"strategy": strategy})
    assert _whole(fill({"strategy": "mode"})) == [WIDE, WIDE + 2, WIDE]


def test_a_fill_accepts_long_integers_that_have_no_blank() -> None:
    frame = pd.DataFrame({"v": _ids("Int64", WIDE, WIDE + 2)})
    assert _whole(_execute_fill_missing(frame, {"strategies": [{"column": "v", "strategy": "mean"}]})["v"]) == [WIDE, WIDE + 2]


def test_a_decimal_column_refuses_a_constant_it_cannot_hold() -> None:
    frame = pd.DataFrame({"v": [1.5, None]})
    with pytest.raises(DataColumnCastValidationError, match=f"cannot hold {WIDE} exactly"):
        _execute_fill_missing(frame, {"strategies": [{"column": "v", "strategy": "constant", "value": WIDE}]})
    filled = _execute_fill_missing(frame, {"strategies": [{"column": "v", "strategy": "constant", "value": 2**60}]})
    assert filled["v"].tolist() == [1.5, 2.0**60]


@kinds
def test_a_recode_copies_long_integers_exactly(kind) -> None:
    frame = pd.DataFrame({"v": _ids(kind, WIDE, WIDE + 2, 7)})

    def recode(*rules):
        return _recode_into_new_column(frame, {"column": "v", "output": "o", "rules": [*rules, {"from": "else", "to": "copy"}]})["o"]

    assert _whole(recode({"from": 7, "to": None})) == [WIDE, WIDE + 2, None]
    assert _whole(recode({"from": str(WIDE), "to": 1})) == [1, WIDE + 2, 7]
    assert recode({"from": 7, "to": "none"}).tolist() == [str(WIDE), str(WIDE + 2), "none"]
    with pytest.raises(DataColumnCastValidationError, match="would mix decimals with integers of v"):
        recode({"from": 7, "to": .5})


def test_a_recode_writes_a_copied_integer_as_the_integer() -> None:
    rules = [{"from": 2, "to": "two"}, {"from": "else", "to": "copy"}]
    made = _recode_into_new_column(pd.DataFrame({"v": [1, 2, 30]}), {"column": "v", "output": "o", "rules": rules})
    assert made["o"].tolist() == ["1", "two", "30"]


@pytest.mark.parametrize("text, expected", [
    ([str(WIDE), None, "4"], [WIDE, None, 4]), ([str(2**64 - 1), None], [2**64 - 1, None]), ([str(-WIDE), "3"], [-WIDE, 3]),
])
def test_a_conversion_to_numbers_keeps_every_digit(text, expected) -> None:
    converted, failures = _convert_strict(pd.Series(text, dtype="str"), "numeric")
    assert _whole(converted) == expected and not failures.any()


def test_a_conversion_still_reports_what_it_cannot_read() -> None:
    converted, failures = _convert_strict(pd.Series([str(WIDE), "x", None]), "numeric")
    assert failures.tolist() == [False, True, False]


OPERATIONS = {"add": operator.add, "subtract": operator.sub, "multiply": operator.mul}
EDGES = {"int8": [-128, -1, 0, 127], "uint8": [0, 1, 200, 255], "int64": [-(2**63), -1, 0, WIDE, 2**63 - 1],
         "uint64": [0, 1, WIDE, 2**64 - 1], "Int64": [-(2**63), 3, None, 2**63 - 1], "UInt64": [0, None, 2**64 - 1]}


@pytest.mark.parametrize("name", OPERATIONS)
@pytest.mark.parametrize("left, right", list(itertools.product(EDGES, repeat=2)))
def test_a_computed_integer_column_is_exact_or_refused(name, left, right) -> None:
    for a, b in itertools.product(EDGES[left], EDGES[right]):
        columns = pd.Series([a, 1], dtype=left), pd.Series([b, 1], dtype=right)
        truth = None if a is None or b is None else OPERATIONS[name](a, b)
        other = OPERATIONS[name](1, 1)
        known = [value for value in (truth, other) if value is not None]
        try:
            result = integer_arithmetic(*columns, OPERATIONS[name])
        except ValueError:
            assert min(known) < -(2**63) or max(known) >= 2**64 or min(known) < 0 and max(known) >= 2**63
            continue
        assert [None if pd.isna(value) else int(value) for value in result] == [truth, other]


def test_a_computed_column_keeps_its_usual_type_and_names_a_refusal() -> None:
    frame = pd.DataFrame({"a": [1, 2], "b": [3, 4], "c": [.5, None], "d": [2**62, 2**63 - 1]})
    assert _computed(frame, "a", "b", operator.mul).dtype == "int64"
    pd.testing.assert_series_equal(_computed(frame, "a", "c", operator.add), frame["a"] + frame["c"])
    with pytest.raises(ContractError, match="a and d: .*beyond the 64-bit integer range"):
        _computed(pd.concat([frame, frame]).assign(a=[9, 9, 9, 9]), "a", "d", operator.mul)
    assert _computed(frame.iloc[:0], "a", "b", operator.sub).dtype == "int64"


@kinds
def test_a_filter_compares_an_integer_column_with_the_exact_value(kind) -> None:
    values = [WIDE - 2, WIDE - 1, WIDE, WIDE + 1, 2**62 + 1]
    frame = pd.DataFrame({"v": _ids(kind, *values)})
    tests = {"eq": operator.eq, "gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le}
    for name, compare in tests.items():
        for bound in (WIDE, WIDE - 1, 2**62 + 1):
            for written in (bound, str(bound), *([float(bound)] if float(bound) == bound else [])):
                kept = _execute_subset(frame, {"filters": [{"column": "v", "op": name, "value": written}]})["v"]
                assert _whole(kept) == [value for value in values if compare(value, bound)]
    several = {"filters": [{"column": "v", "op": "in", "value": [str(WIDE), float(WIDE - 1)]}]}
    assert _whole(_execute_subset(frame, several)["v"]) == [WIDE - 1, WIDE]


def test_a_short_number_written_as_text_is_still_refused_on_a_numeric_column() -> None:
    with pytest.raises(DataColumnCastValidationError):
        _execute_subset(pd.DataFrame({"v": np.arange(4)}), {"filters": [{"column": "v", "op": "eq", "value": "2"}]})
