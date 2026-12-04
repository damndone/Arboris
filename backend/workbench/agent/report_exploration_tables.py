"""Project registered exploration result rows into report tables."""

from __future__ import annotations


def exploration_table(result, source):
    if not isinstance(result, dict):
        return None
    operation = result.get("operation")
    if operation not in {"summarize", "tabulate"}:
        return None
    group_by = result.get("group_by")
    grouped = group_by is not None
    if grouped and not isinstance(group_by, str):
        return None
    groups = result.get("groups") if grouped else [result]
    if not isinstance(groups, list) or not groups:
        return None
    columns = (["Variable", "N", "Mean", "SD", "Min", "Max"] if operation == "summarize"
               else ["Variable", "Value", "Frequency", "Percent", "Valid percent"])
    if grouped:
        columns.insert(0, group_by if group_by not in columns else f"Group ({group_by})")
    notes, rows = [], []
    for item in result.get("filters") or []:
        if not isinstance(item, dict) or not {"column", "operator", "value"} <= item.keys():
            return None
        notes.append(f"Filter: {item['column']} {item['operator']} {item['value']}")
    if result.get("empty_group_values"):
        notes.append("Groups with no matching observations: " + ", ".join(map(str, result["empty_group_values"])))
    for group in groups:
        if not isinstance(group, dict) or grouped and "value" not in group:
            return None
        variables = group.get("variables")
        if not isinstance(variables, dict):
            return None
        group_key = [group["value"]] if grouped else []
        if operation == "summarize":
            for variable, stats in variables.items():
                fields = ("obs", "mean", "std_dev", "min", "max")
                if not isinstance(stats, dict) or not all(key in stats for key in fields):
                    return None
                rows.append([*group_key, variable, *(stats[key] for key in fields)])
            skipped = group.get("non_numeric_columns")
            if skipped:
                notes.append("Non-numeric columns excluded: " + ", ".join(skipped))
        else:
            fields = ("variable", "value", "count", "percent", "valid_percent")
            for entry in group.get("rows", []):
                if not isinstance(entry, dict) or not all(key in entry for key in fields):
                    return None
                rows.append([*group_key, *(entry[key] for key in fields)])
            if group.get("frequency_weight"):
                notes.append(f"Frequencies use the count weights in {group['frequency_weight']}.")
            for variable, stats in variables.items():
                if not isinstance(stats, dict):
                    return None
                if stats.get("truncated") and "distinct" in stats:
                    scope = f" ({group_by} = {group['value']})" if grouped else ""
                    notes.append(f"The registered frequencies for {variable}{scope} omit some of its {stats['distinct']} distinct values.")
    if not rows:
        return None
    title = "Summary" if operation == "summarize" else "Frequencies"
    return {"title": f"{title} by {group_by}" if grouped else title, "source": source,
            "columns": columns, "rows": rows, "notes": list(dict.fromkeys(notes))}
