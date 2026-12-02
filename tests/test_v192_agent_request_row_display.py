"""The compact provider declaration explains the user-facing row table."""
from tests.test_v192_agent_request_projection import offered, setup


def test_first_http_request_names_the_audience_and_possible_display_receipt(tmp_path, monkeypatch):
    _, registry, ask = setup(tmp_path, monkeypatch)
    brief = offered(ask("Estimate the requested effect."))["show_dataset_rows"]["description"]
    first = brief.partition(". ")[0]
    assert len(first) < 150
    assert "User row table" in first and "receipt if private" in first
    full = next(t["description"] for t in registry.descriptors() if t["tool_id"] == "show_dataset_rows")
    assert "stage:raw, stage:cleaned" in full and "derived dataset" in full
    assert "when the user asks to see records" in full and "only a summary" in full
