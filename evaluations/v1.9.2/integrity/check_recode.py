"""Compare exact recodes with independent code in R and Stata, including bounds and missing entries."""

import sys

import pandas as pd

from reference_tools import new_directory, references
from test_v192_recode_types import COPY, TOP, WIDE, product, recode_column, series

INPUTS = {
    "x": ("Int64", [-4, 3, 7, 9, None]),
    "token": ("string", ["A", "8", "107", "-1", None]),
    "positive": ("string", ["A", "8", "107", "+1", None]),
    "flag": ("boolean", [True, False, True, False, None]),
    "code": ("string", ["007", "7", "A", "9", None]),
    "tick": ("Int64", [WIDE-2, WIDE-1, WIDE, WIDE+1, None]),
    "negative": ("Int64", [-WIDE-1, -WIDE, -WIDE+1, -WIDE+2, None]),
    "maximum": ("UInt64", [TOP, TOP-1, TOP-2, 4, None]),
    "compound": ("object", [WIDE, "8", 4, "-1", None]),
    "logical": ("object", [False, "8", True, 1, None]),
}
OPERATIONS = {
    "mixed": ("x", [(3, "8"), COPY], "float64"),
    "range": ("x", [((-4, 3), "007"), ((3, 7), "other"), COPY], "string"),
    "unused": ("x", [(99, "007"), ("missing", 4), ("else", 8)], "int64"),
    "blanks": ("x", [((3, 7), None), ("missing", 5), COPY], "float64"),
    "words": ("flag", [COPY], "string"),
    "labeled": ("flag", [("True", 1), COPY], "string"),
    "displayed": ("flag", [("true", 1), COPY], "string"),
    "upper": ("flag", [("FALSE", 0), COPY], "string"),
    "logic": ("flag", [("False", 0), ("True", 1), ("missing", 2)], "int64"),
    "wide": ("token", [("A", WIDE), COPY], "Int64"),
    "labels": ("token", [("A", WIDE), ("else", "-2")], "Int64"),
    "unsigned": ("positive", [("A", TOP), COPY], "UInt64"),
    "codes": ("code", [("A", WIDE), COPY], "string"),
    "leftlimit": ("tick", [((0, float(2**53)), 1), ("else", 2)], "float64"),
    "rightlimit": ("negative", [((-float(2**53), 0), 1), ("else", 2)], "float64"),
    "split": ("maximum", [(str(TOP), "top"), ("missing", "empty"), COPY], "string"),
    "high": ("maximum", [(4, "8"), COPY], "UInt64"),
    "entered": ("positive", [("A", {"integer": str(TOP)}), COPY], "UInt64"),
    "wholecopy": ("compound", [COPY], "Int64"),
    "truthcopy": ("logical", [COPY], "string"),
}
REFUSALS = {"fraction": ("token", [("A", WIDE), ("else", .5)]),
            "sign": ("token", [("A", TOP), COPY]), "coverage": ("x", [((-4, 7), 1)])}


def spell(value):
    if pd.isna(value):
        return "_"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def main(folder):
    data = {name: series(values, kind) for name, (kind, values) in INPUTS.items()}
    pd.DataFrame(data).to_csv(folder / "recode.csv", index=False)
    actual = {}
    for name, (key, rules, dtype) in OPERATIONS.items():
        for operation in (product, recode_column):
            result = operation(data[key], rules)
            assert str(result.dtype) == dtype, (name, str(result.dtype), dtype)
            tokens = list(map(spell, result.tolist()))
            assert actual.setdefault(name, tokens) == tokens
    for name, (key, rules) in REFUSALS.items():
        for operation in (product, recode_column):
            try:
                operation(data[key], rules)
            except ValueError as exc:
                assert "original" in str(exc)
            else:
                raise AssertionError(f"Expected a refusal for {name}")
        actual[name] = ["refuse"]
    with (folder / "actual.txt").open("x") as file:
        for key, values in actual.items():
            print(key, *values, file=file)
    for language, lines in references(folder, "recode"):
        their = {name: row for name, *row in map(str.split, lines)}
        assert len(their) == len(lines) and set(their) == set(actual)
        for key, values in actual.items():
            assert their[key] == values, (language, key, values, their[key])
        print(language, len(OPERATIONS), "vectors,", len(OPERATIONS)*len(data["x"]),
              "values exact including blanks,", len(REFUSALS), "refusal conditions confirmed")


if __name__ == "__main__":
    main(new_directory(sys.argv[1]))
