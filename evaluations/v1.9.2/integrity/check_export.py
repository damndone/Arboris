"""Compare product and standalone Python scripts with R and Stata using exact decimal strings."""

import sys

import pandas as pd

from reference_tools import new_directory, references
from test_v192_export_integers import _compare, _whole


def main(folder):
    power = 2**53
    inputs = {
        "left": {"k": range(1, 8)},
        "right": {"k": [1, 3, 4, 5, 6, 7], "a": [power-1, power+1, -power-3, 2**63-1, -2**63, 2**54+7],
                  "b": [2**64-1, 2**63+1, 2**63+3, 3, 1, 2**63]},
        "keys": {"k": [power+1, power+2]},
        "matches": {"k": [float(power), float(power+2)], "b": [2**63+1, 2**64-1]},
        "long": {"k": [1, 1, 2, 3, 3], "period": ["x", "y", "x", "x", "y"], "a": [1, -power-1, 3, 4, 2**63-1]},
        "pair": {"k": [1, 2], "a": [power+1, 2**63-1], "b": [2., None]},
        "series": {"number": [18446744073708999999, 18446744073709000001, 18446744073708999998, 2**64-1, 2**64-3]},
    }
    tables = {}
    for name, columns in inputs.items():
        table = tables[name] = pd.DataFrame(columns)
        table.to_csv(folder / (name + ".csv"), index=False, float_format="%.0f")
    observed = {}

    def compare(name, operation, settings, left, right=None):
        dest = folder / name
        dest.mkdir()
        frames, _ = _compare(dest, operation, settings, tables[left], tables.get(right))
        return frames["changed"]

    joined = compare("join", "merge", {"keys": ["k"]}, "left", "right")
    stacked = compare("append", "append", {"schema_policy": "union"}, "left", "right")
    inner = compare("inner", "merge", {"keys": ["k"], "how": "inner"}, "keys", "matches")
    for key in ("a", "b"):
        observed["join_" + key] = joined[key]
        observed["append_" + key] = stacked[key]
    observed["inner_k"] = inner.k
    observed["inner_b"] = inner.b
    observed["pivot_y"] = compare("pivot", "reshape", {"direction": "long_to_wide", "columns": "period",
                                 "index": ["k"], "values": "a"}, "long")["y"]
    observed["melt_n"] = compare("melt", "reshape", {"direction": "wide_to_long", "id_columns": ["k"],
                                "value_columns": ["a", "b"]}, "pair")["value"]
    for name, diff in (("lag", 0), ("delta", 1)):
        observed[name] = compare(name, "lag", {"columns": ["number"], "lags": [1], "difference": diff},
                                 "series")["number_lag1"]
    actual = {k: ["." if v is None else str(v) for v in _whole(col)] for k, col in observed.items()}
    for language, rows in references(folder, "export"):
        expected = {k: values for k, *values in map(str.split, rows)}
        assert len(rows) == len(actual) and set(actual) == set(expected)
        for key in actual:
            assert actual[key] == expected[key], (language, key, actual[key], expected[key])
        print(language, len(rows), "vectors,", sum(map(len, actual.values())), "cells, exact including missing values")


if __name__ == "__main__":
    main(new_directory(sys.argv[1]))
