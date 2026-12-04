from workbench.agent.report_exploration_tables import exploration_table


def test_summary_table_preserves_group_column_and_missing_estimates():
    source = {"run_id": "r", "artifact_id": "summary", "sha256": "a" * 64}
    stats = {"obs": 1, "mean": 2.345678901234567, "std_dev": None, "min": 2.345678901234567, "max": 2.345678901234567}
    table = exploration_table({"operation": "summarize", "group_by": "year", "groups": [
        {"value": 2010, "variables": {"outcome": stats}}]}, source)
    assert table["columns"] == ["year", "Variable", "N", "Mean", "SD", "Min", "Max"]
    assert table["rows"] == [[2010, "outcome", 1, stats["mean"], None, stats["min"], stats["max"]]]
    assert table["source"] == source
    assert exploration_table({"operation": "summarize_detail", "variables": {"x": stats}}, source) is None


def test_grouped_frequency_keeps_missing_and_distinct_denominators():
    table = exploration_table({"operation": "tabulate", "group_by": "group", "groups": [{
        "value": "A", "frequency_weight": "weight", "variables": {"region": {"distinct": 105, "truncated": True}},
        "rows": [{"variable": "region", "value": "North", "count": 3, "percent": 75.0, "valid_percent": 100.0},
                 {"variable": "region", "value": None, "count": 1, "percent": 25.0, "valid_percent": None}]}]}, {})
    assert table["columns"] == ["group", "Variable", "Value", "Frequency", "Percent", "Valid percent"]
    assert table["rows"][-1] == ["A", "region", None, 1, 25.0, None]
    assert "weight" in " ".join(table["notes"]) and "105" in " ".join(table["notes"])


def test_unavailable_or_uncategorized_fields_keep_the_scalar_fallback():
    result = {"operation": "summarize", "variables": {"wage": {"obs": 2, "mean": 5}}}
    assert exploration_table(result, {}) is None
    assert exploration_table({"operation": "tabulate", "variables": {}, "rows": []}, {}) is None
    assert exploration_table({"operation": "misstable", "variables": {"wage": {"missing": 0}}}, {}) is None
