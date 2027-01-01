"""Exercise independent matchers against scalar comparisons on synthetic columns, without timing them."""

from collections import Counter
import itertools
import random
import re
import sys

import numpy as np
import pandas as pd

from reference_tools import new_directory
from test_v192_recode_types import COPY, TOP, WIDE, parameters, series
from workbench.data_operations.common import _recode_into_new_column
from workbench.data_v2.rows import recode_column

CASES = {
    "int64": [3, 7, 0, -1, -2, WIDE, WIDE - 1, 2**63 - 1],
    "uint64": [3, 4, TOP, TOP-1, 0, 2**63 + 3, WIDE, WIDE-1],
    "Int64": [None, WIDE, WIDE+2, 2**63 - 1, -WIDE, 7, -(2**63)],
    "UInt64": [None, 0, TOP-1, 1, TOP, 7],
    "int32": [-1, 0, 1, 2, 3, 7, 9],
    "float32": [0., None, 2.0**24, 2.0**24+2, -1.25, 7.],
    "float64": [0., 1., 2.0**53, -(2.0**53), None, 7.5],
    "boolean": [None, True, False],
    "bool": [True, False, False, True],
    "str": ["3", "7", "-4", "+6", "code", "007", None],
    "string": ["10", "23", "-2", "3", "9", None],
    "category": ["yes", "no", "3", " 8 ", None],
}
LABELS = ["copy", None, -1, 0, 1, .5, 2., "8", "007", "2", "0.125", "yes", WIDE, -WIDE, TOP, str(WIDE)]
TARGETS = [-WIDE, -1, 0, 1, 3, 7, 2**24+1, WIDE, float(2**53), 2**63, TOP, float(2**64)]


def samples(count):
    rng = random.Random(162773)
    for index, kind in enumerate(itertools.islice(itertools.cycle(CASES), count)):
        values = CASES[kind]
        selected = rng.choices(values, k=rng.randint(0, 14))
        data = series(selected, kind)
        if len(data):
            data.index = rng.choices([1, 2, 3, 5, 8], k=len(data))
        present = [v for v in values if v is not None]
        rules = []
        for _ in range(rng.randint(1, 4)):
            if data.dtype.kind in "fiu":
                origin = (tuple(sorted(rng.choices(TARGETS, k=2))) if rng.random() < .4
                          else rng.choice(present + TARGETS))
            else:
                origin = str(rng.choice(present))
            rules.append((origin, rng.choice(LABELS)))
        if rng.random() < .6:
            rules.insert(rng.randrange(len(rules)+1), ("missing", rng.choice(LABELS)))
        if rng.random() < .9:
            rules.append(COPY if rng.random() < .5 else ("else", rng.choice(LABELS)))
        yield index, data, rules


def observed(source, rules, version, engine):
    try:
        if engine:
            value = recode_column(source, rules, version=version)
        else:
            value = _recode_into_new_column(source.to_frame(), parameters(rules), version=version)["derived"]
    except ValueError:
        return None
    return str(value.dtype), [None if pd.isna(x) else x for x in value.tolist()]


def match(x, rules, numeric):
    original = x
    if isinstance(x, np.generic):
        x = x.item()
    for origin, target in rules:
        if pd.isna(x):
            fits = origin == "missing"
        elif origin in ("else", "missing"):
            fits = origin == "else"
        elif isinstance(origin, tuple):
            fits = origin[0] <= x <= origin[1]
        else:
            fits = origin == x if numeric else str(origin) == str(x)
        if fits:
            return original if target == "copy" else target
    if pd.isna(x):
        return None
    raise ValueError("unmatched")


def scalar_check(source, rules, answer):
    try:
        result = [match(v, rules, source.dtype.kind in "fiu") for v in source.array]
    except ValueError:
        return "unmatched" if answer is None else "scalar_mismatch"
    if answer is None:
        present = [x for x in result if not pd.isna(x)]
        if any(isinstance(x, (bool, np.bool_)) or isinstance(x, str)
               and re.fullmatch(r"[+-]?(?:0\d.*|\d{16,})", x.strip()) for x in present):
            return "refusal_mismatch"
        wide = any(isinstance(x, (int, np.integer)) and int(float(x)) != int(x) for x in present)
        if not wide:
            return "refusal_mismatch"
        if any(not re.fullmatch(r"[+-]?\d+", str(x).strip()) for x in present):
            try:
                for x in present:
                    float(x)
            except ValueError:
                return "refusal_mismatch"
            return "mixed_precision"
        numbers = list(map(int, present))
        if min(numbers) < 0 and max(numbers) >= 2**63:
            return "no_common_range"
        return "refusal_mismatch"
    dtype, values = answer
    for expected, found in zip(result, values, strict=True):
        if pd.isna(expected):
            if found is not None:
                return "scalar_mismatch"
        elif found is None:
            return "scalar_mismatch"
        elif dtype == "string":
            if str(expected) != found:
                return "scalar_mismatch"
        elif isinstance(expected, (int, np.integer)):
            if int(expected) != found:
                return "scalar_mismatch"
        elif float(expected) != found:
            return "scalar_mismatch"
    return "agree"


def run(folder, count, version):
    counts = Counter()
    with (folder / "differences.txt").open("x") as errors:
        for i, source, rules in samples(count):
            product, adapter = [observed(source, rules, version, flag) for flag in (False, True)]
            if product != adapter:
                status = "mismatch"
            else:
                status = scalar_check(source, rules, product)
            if status.endswith("mismatch"):
                print(status, i, source.dtype, source.tolist(), rules, product, adapter, file=errors)
            counts[status] += 1
    print(version, sum(counts.values()), dict(counts))
    if version == 2:
        assert not any(name.endswith("mismatch") for name in counts)


if __name__ == "__main__":
    run(new_directory(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]))
