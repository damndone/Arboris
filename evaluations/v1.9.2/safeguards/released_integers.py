"""Exercise local release-tag code on synthetic IDs with the installed readers and writers."""
import hashlib
import json
import subprocess
import sys
from types import ModuleType

import openpyxl
import pandas as pd
import pyreadstat

from references import directory
from workbench.column_types import applying


def prior(tag, module):
    path = "backend/workbench/" + module + ".py"
    source = subprocess.check_output(["git", "show", f"{tag}:{path}"])
    package = "workbench." + module + "_history"
    loaded = sys.modules[package] = ModuleType(package)
    loaded.__file__ = path
    loaded.__package__ = "workbench.data_v2" if "/" in module else "workbench"
    exec(compile(source, f"{tag}:{path}", "exec"), loaded.__dict__)
    return loaded, hashlib.sha256(source).hexdigest()


def read(path):
    if path.suffix == ".xlsx":
        return openpyxl.load_workbook(path).active["A2"].value
    if path.suffix == ".parquet":
        return pd.read_parquet(path).token.iloc[0]
    if path.suffix == ".csv":
        return pd.read_csv(path).token.iloc[0]
    reader = pyreadstat.read_dta if path.suffix == ".dta" else pyreadstat.read_sav
    return reader(str(path))[0].token.iloc[0]


def check(out):
    rows = []
    for tag in ("v1.8.9", "v1.8.10", "v1.8.11", "v1.8.12", "v1.8.13", "v1.9.0", "v1.9.1", "v1.9.2.1"):
        m, digest = prior(tag, "user_missing")
        t, digest_io = prior(tag, "tabular_io")
        t.code_mask = m.code_mask
        n = 2**53 + 1
        data = pd.DataFrame({"token": [n-1, n, 0]})
        affected = m.code_mask(data.token, [str(n)]).tolist()
        assert affected == [True, True, False]
        errors = {}
        formats = ["csv", "dta", "sav", "zsav", "xlsx"]
        if tag == "v1.9.2.1":
            formats.append("parquet")
        for fmt in formats:
            path = out / f"{tag}.{fmt}"
            labels = {"user_missing_values": {"token": [0]}} if fmt in ("csv", "parquet") else {}
            result = t.prepare_export(data.iloc[1:].reset_index(drop=True), labels, fmt)
            t.write_prepared(result, path)
            errors[fmt] = int(read(path)) - n
        wrong_keys = {}
        for fmt in ("sav", "zsav", "dta"):
            labels = {"value_labels": {"token": {str(n): "unused"}}}
            before = t.prepare_export(data.iloc[::2].copy(), labels, fmt)
            wrong_keys[fmt], = before.options["variable_value_labels"]["token"]
        assert all(k == n-1 for k in wrong_keys.values())
        print(tag, "matching rows", sum(affected), "exported integer changes", errors,
              "wrong label keys before writing", len(wrong_keys))
        rows.append(dict(tag=tag, masks=digest, writers=digest_io, matches=affected, change=errors, labels=wrong_keys))
    kernel, digest = prior("v1.9.2.1", "data_v2/__init__")
    import numpy as np
    for kind in ("int64", "uint64"):
        high = int(np.iinfo(kind).max)
        array = np.array([high, 1, 0, 1], dtype=kind)[::2]
        failed = kernel.first_inexact_integer(pd.Series(array, copy=False), pd.Series([False, True])) is None
        print("v1.9.2.1", kind, "missed retained endpoint in fallback", failed)
        rows.append(dict(tag="v1.9.2.1", kernel=digest, dtype=kind, missed=failed))
    (out / "history.json").write_text(json.dumps(rows, indent=2))


if __name__ == "__main__":
    with applying(2):
        check(directory(sys.argv[1]))
