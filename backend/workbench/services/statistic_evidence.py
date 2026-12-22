"""Address bounded, published statistics without reading data or copying the result."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass

from .manual_report_text import short_id

VERSION = "statistic.v1"
PUBLIC_STATISTICS = (("statistical.explore", "statistical_exploration"), ("test.evidence", "workflow_capability_result"))


def claims_enabled():
    return os.getenv("WORKBENCH_STATISTIC_CLAIMS", "1") != "0"


ALIASES = {"std dev": "standard deviation", "std error": "standard error", "obs": "observations",
           "min": "minimum", "max": "maximum", "p50": "median", "p25": "first quartile",
           "p75": "third quartile", "coef": "estimate", "coefficient": "estimate", "se": "standard error",
           "sd": "standard deviation", "df": "degrees of freedom", "p-value": "p value",
           "均值": "mean", "中位数": "median", "标准差": "standard deviation", "标准误": "standard error",
           "方差": "variance", "系数": "estimate", "有效样本量": "valid", "缺失数": "missing"}
COUNTS = {"valid", "missing", "distinct", "observations", "count", "nobs", "sample size"}
RATES = {"rate", "proportion", "probability", "relative change", "growth rate", "complement"}


def role_name(key):
    key = key.replace("_", " ").lower()
    return ALIASES.get(key, key)


@dataclass(frozen=True)
class Statistic:
    id: str
    field: str
    role: str
    value: int | float
    path: str
    source: dict


def weighted_source_total(table):
    """Accept legacy unscoped tables only with the same complete, unfiltered source evidence."""
    rows, total = table.get("frequencies"), table.get("weighted_count")
    legacy = "weighted_count_scope" not in table and table.get("schema_version") == "statistical-exploration.v1"
    if (not (legacy or table.get("weighted_count_scope") == "source") or not table.get("frequency_weight")
            or table.get("filters") != [] or table.get("operation") != "tabulate" or "groups" in table
            or type(total) is not int or not 0 < total <= 2**53 or not isinstance(rows, list) or not rows
            or table.get("_omitted_item_count") or type(table.get("source_row_count")) is not int
            or table["source_row_count"] <= 0 or table["source_row_count"] != table.get("filtered_row_count")):
        return
    variables = table.get("variables")
    if not isinstance(variables, dict) or len(variables) != 1:
        return
    column, info = next(iter(variables.items()))
    if (not isinstance(info, dict) or info.get("truncated") is not False or info.get("obs") != total
            or info.get("missing") != 0 or info.get("valid") != total or info.get("distinct") != len(rows)
            or any(not isinstance(r, dict) or r.get("variable") != column or type(r.get("count")) is not int
                   or "value" not in r or type(r.get("percent")) not in (int, float)
                   or not 0 <= r["count"] <= total
                   or r.get("share_of_weighted_source", r["count"]/total) != r["count"]/total
                   or r["percent"] != 100.0 * r["count"] / total for r in rows)
            or len({str(r["value"]) for r in rows}) != len(rows) or sum(r["count"] for r in rows) != total):
        return
    return total


def statistics(ref, result):
    """Only address direct aggregates with explicit row ownership. An omitted cell stays unavailable."""
    if not isinstance(result, dict) or result.get("_omitted_item_count") or result.get("status","completed") not in ("ok","completed"):
        return
    digest = ref.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        return
    source = {k:result.get(k) for k in ("dataset_source", "filters", "frequency_weight", "missing_policy",
                                        "operation", "operation_id", "quantile_method", "unit", "scale")}
    source.update(schema=VERSION, receipt=ref)
    groups = result.get("variables", {})
    rows = result.get("results", [])
    if not isinstance(groups, dict) or not isinstance(rows, list) or len(groups)+len(rows)>128:
        return
    entries = [("variables/" + field, field, row) for field,row in groups.items() if isinstance(field,str)]
    entries.extend((f"results/{i}", row.get("outcome") or row.get("term") or row.get("variable"), row)
                   for i,row in enumerate(rows) if isinstance(row,dict))
    for path, field, row in entries:
        if (not isinstance(row,dict) or not isinstance(field,str) or not 0<len(field)<=128
                or row.get("_omitted_item_count") or row.get("truncated") or row.get("error")
                or row.get("status","completed") not in ("ok","completed")):
            continue
        origin = {**source, **{k:row.get(k) for k in ("method","alternative","level","reference","group_by","difference")}}
        for section, values in (("", row), ("percentiles/", row.get("percentiles"))):
            if not isinstance(values, dict):
                continue
            for key,value in values.items():
                if (type(value) not in (int,float) or not math.isfinite(value) or key.startswith("_")
                        or len(key)>80 or key in ("rank","index","id","version","level","code","seed")):
                    continue
                pointer = f"{path}/{section}{key}"
                address = json.dumps([VERSION,ref["operation_record_id"],ref["artifact_id"],digest,pointer])
                yield Statistic("f_"+hashlib.sha256(address.encode()).hexdigest(), field, role_name(key),
                                value, pointer, origin)


def value_refs(ref, result):
    """Bound model declarations independently of evidence used by local verification."""
    refs = {}
    if not claims_enabled():
        return refs
    for fact in statistics(ref,result):
        if len(refs) == 12:
            break
        if len(fact.path) <= 96:
            refs[fact.path] = f"[[v:{short_id(fact.id)}]]"
    return refs


def profile_counts(total, rate):
    """Reconstruct a registered binary64 missing fraction only on a unique integer round trip."""
    if type(total) is int and 0 < total <= 2**52 and type(rate) in (int,float) and 0 <= rate <= 1:
        missing = round(total * rate)
        if missing / total == rate:
            return missing, total-missing


def reverse_interval(lower, upper, *, scale, sides):
    if sides == 2 and lower <= upper:
        if scale == "difference":
            return -upper, -lower
        if scale == "ratio" and lower > 0:
            return 1/upper, 1/lower
