"""Inspect stored variation at the original address without exporting observations."""
import json

import numpy as np
import pandas as pd
import pytest

from tests.test_agent_data_cast_proposal import _seed_node_index
from tests.test_data_column_cast import _source_project
from tests.test_v192_agent_request_projection import append_result, setup
from workbench.agent.context_tools import InspectDataSchemaRequest, NodeOperationContextProvider
from workbench.agent.context_tools_support import datasets
from workbench.agent.context_tools_support.registration import inspected_address
from workbench.agent.context_tools_support.requests import ListProjectDatasetsRequest
from workbench.agent.context_tools_support.tool_specs import DATA_SCHEMA_BUDGET
from workbench.agent.tools import _json_size
from workbench.data_v2 import bitmaps
from workbench.egress import EgressPolicy, save_policy


def source(tmp_path, frame):
    root, run, _ = _source_project(tmp_path, frame)
    _seed_node_index(root, run)
    return root, run, NodeOperationContextProvider(root)


def inspect(provider, run):
    return provider.inspect_data_schema(InspectDataSchemaRequest(
        request_id="read", owner_run_id=run, op_node_id="stage:source", active_head_run_id=run,
    ))


def test_schema_exposes_only_exact_stored_counts_without_reopening_the_source(tmp_path, monkeypatch):
    frame = pd.DataFrame({"none": [np.nan] * 3, "one": [0., -0., np.nan], "two": [11, 12, 11],
                          "many": [11, 12, 13], "label": ["x", "y", "z"]})
    root, run, provider = source(tmp_path, frame)
    from workbench.data_operations import casts

    reads = []
    original = casts._read_frame

    def read(*args, **kwargs):
        reads.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(casts, "_read_frame", read)
    output = inspect(provider, run)
    assert reads == [root / "runs" / run / "data.csv"]
    assert "source_data" not in str(output)
    columns = output["data_schema"]["columns"]
    assert [c.get("distinct_non_null") for c in columns] == [0, 1, 2, None, None]
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert inspect(provider, run) == output


def test_wide_schema_keeps_names_ahead_of_optional_counts(tmp_path):
    _, run, provider = source(tmp_path, pd.DataFrame({f"indicator_{i:03}": [1] for i in range(124)}))
    result = inspect(provider, run)
    assert _json_size({**result, "inspected_address": inspected_address(result)}) <= DATA_SCHEMA_BUDGET
    columns = result["data_schema"]["columns"]
    assert len(columns) == 124 and columns[-1]["name"] == "indicator_123"
    assert all("distinct_non_null" not in c for c in columns)


def test_decline_unbounded_fallback_for_optional_schema_hints(tmp_path, monkeypatch):
    _, run, provider = source(tmp_path, pd.DataFrame({"key": np.arange(4097)}))
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    monkeypatch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("Avoid whole-column hash tables"))
    assert "distinct_non_null" not in inspect(provider, run)["data_schema"]["columns"][0]


def test_wire_preserves_the_full_read_then_groups_by_count_and_redacts_on_policy_change(tmp_path, monkeypatch):
    frame = pd.DataFrame({f"indicator_{i}": [i, i, i] for i in range(32)} | {"choice": [1, 2, 1], "dose": [0, 1, 2]})
    root, run, provider = source(tmp_path, frame)
    output = inspect(provider, run)
    repo, _, ask = setup(root, monkeypatch)
    append_result(repo, "chain", "inspect_data_schema", "schema", output)

    def receipt(**args):
        request = ask("Which variables vary?", **args)
        return json.loads(next(m["content"] for m in request["messages"] if m.get("tool_call_id") == "schema"))

    assert receipt(answered=False)["output"] == output
    compact = receipt()
    groups = compact["output"]["column_names_by_distinct_non_null"]
    assert groups == {"1": list(frame)[:32], "2": ["choice"], "unspecified": ["dose"]}
    assert compact["result_ref"] and len(json.dumps(compact)) < len(json.dumps(output))
    save_policy(root, EgressPolicy(columns={"choice": "restricted"}))
    guarded = receipt()["output"]
    assert "column_names_by_distinct_non_null" not in guarded
    protected = next(c for c in guarded["data_schema"]["columns"] if c["name"] == "choice")
    assert protected["values_withheld"] is True and "distinct_non_null" not in protected


def test_dataset_listing_reuses_detail_counts_and_stops_after_the_first_omission(tmp_path, monkeypatch):
    frame = pd.DataFrame({"missing": [1., np.nan]} | {f"item_{i}": [i, i] for i in range(100)})
    root, run, provider = source(tmp_path, frame)
    calls = []
    original = datasets.missing_count

    def count(series):
        calls.append(series.name)
        return original(series)

    monkeypatch.setattr(datasets, "missing_count", count)
    listing = provider.list_project_datasets(ListProjectDatasetsRequest(
        detail_for=({"run_id": run, "node_id": "stage:source"},)))
    entry, = listing["datasets"]
    assert calls == ["item_63", "item_64"]
    assert entry["columns_without_missing"] == list(frame)[1:65]
    assert len(entry["column_details"]) == 64
    assert entry["column_details"][0]["missing_rate"] == 0.5
    assert entry["column_details"][0]["unique_count"] == 1
    assert f"{run}:stage:source:columns_without_missing" in listing["omitted_sections"]
    (root / "runs" / run / "data.csv").write_text("new\n9\n")
    changed = provider.list_project_datasets(ListProjectDatasetsRequest())
    assert changed["datasets"] == [] and changed["unavailable"][0]["reason"] == "dataset_artifact_hash_mismatch"
    assert not inspect(provider, run)["data_schema"]["available"]


def test_listing_rejects_source_changed_during_verified_read(tmp_path, monkeypatch):
    from workbench.data_operations import casts

    root, run, provider = source(tmp_path, pd.DataFrame({"original": [0, 1]}))
    path = root / "runs" / run / "data.csv"
    original = casts._read_frame

    def swap(source_path, *, stream):
        other = path.with_name("new.csv")
        other.write_text("different\n2\n3\n")
        other.replace(source_path)
        assert list(original(source_path, stream=stream)) == ["original"]
        return pd.DataFrame({"unexpected": [1]})

    monkeypatch.setattr(casts, "_read_frame", swap)
    result = provider.list_project_datasets(ListProjectDatasetsRequest())
    assert not result["datasets"]
    assert result["unavailable"][0]["reason"] == "dataset_artifact_hash_mismatch"
