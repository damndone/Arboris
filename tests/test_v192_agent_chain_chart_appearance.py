import json

from fastapi.testclient import TestClient
from workbench.agent.session import EntryRef, JsonlSessionRepository
from workbench.app import app


def test_selected_chart_changes_only_appearance_and_rejects_reanalysis(tmp_path):
    repo = JsonlSessionRepository(tmp_path / "workbench")
    charts = []
    for session in ("first", "second"):
        repo.create_session(session, role="chain", chain_id=session)
        for title, variable, value in (("Wages", "USD/hour", 32.75), ("Unemployment", "percent", 3.1)):
            chart = {"title": title, "kind": "line", "x_label": "Year", "y_label": variable,
                     "reference": 0, "points": [{"series": "Survey", "x": 2024, "y": value}]}
            entry = repo.append(session, "message", {"role": "tool", "name": "show_chart",
                "tool_call_id": title, "content": json.dumps({"ok": True, "output": {"chart": chart, "shown": True}})})
            charts.append((entry, chart))

    (entry, original), (other, untouched) = charts[:2]
    path = f"/agent/sessions/first/charts/{entry.entry_id}/appearance"
    params = {"project_root": str(tmp_path)}
    client = TestClient(app, base_url="http://127.0.0.1")
    def edit(body, url=path):
        return client.patch(url, params=params, json={"expected_revision": entry.entry_id, **body})

    payload = {"instruction": "使用色盲友好配色"}
    changed = edit(payload)
    assert changed.status_code == 200, changed.text
    revision = changed.json()["chart_revision"]
    assert revision != entry.entry_id and edit(payload).json() == changed.json()
    assert edit({"appearance": {"size": "large"}}).status_code == 409
    assert edit({"appearance": {"points": [], "y_label": "percent"}}).status_code == 422
    assert edit({"instruction": "使用色盲友好配色，并排除低收入样本"}).status_code == 422
    assert edit({"instruction": "调整一下"}).status_code == 422
    assert edit(payload, path.replace("/first/", "/second/")).status_code == 404
    assert edit({"expected_revision": revision, "appearance": {"size": "large"}}).status_code == 200
    messages = client.get("/agent/sessions/first", params=params).json()["messages"]
    shown = {m["entry_id"]: json.loads(m["content"])["output"] for m in messages}
    assert shown[entry.entry_id]["chart"] == {**original, "appearance": {"palette": "colorblind", "size": "large"}}
    assert shown[other.entry_id]["chart"] == untouched
    assert json.loads(repo.get_entry(EntryRef("first", entry.entry_id)).payload["content"])["output"]["chart"] == original
    assert [e.entry_type for e in repo.get_branch("first")] == ["message", "message", "chart_appearance", "chart_appearance"]
