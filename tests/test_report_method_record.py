"""Every report entry states the method, sample and limits the fit itself recorded."""
import io
import re
import zipfile

import pytest
from fastapi.testclient import TestClient

from test_study_method_versions import PACKET, _fit
from test_v192_engine_versions import _read
from workbench.api import app
from workbench.artifacts import write_json
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
from workbench.contracts.model.result_versions import VERSIONS_KEY
from workbench.engine.stages.report import _refresh_artifact_checksum
from workbench.report_view_model import build_regression_table, coefficient_export_rows, regression_table_export_rows
from workbench.services.manual_report_text import declared_focus, draft_text, render_values
from workbench.services.manual_reports import build_manual_report_draft


def _rendered(root):
    draft = build_manual_report_draft(root)
    return draft, render_values(draft["text"], {fact["id"]: fact for fact in draft["facts"]})


def _values(draft):
    return {fact["field"]: fact["value"] for fact in draft["facts"] if fact["source"]["node_key"] == "model:sa_did_1"}


def _always_treated(root, count):
    raw = {**_read(root, PACKET), "always_treated_excluded": count}
    write_json(root / PACKET, raw)
    _refresh_artifact_checksum(root, "sa_did_1", root / PACKET)
    return raw


def test_the_written_draft_states_the_recorded_method(tmp_path):
    root = _fit(tmp_path)
    raw = _always_treated(root, 3)
    draft, text = _rendered(root)
    values = _values(draft)
    for field in ("method_version", "method_notice", "nobs", "n_rows", "always_treated_excluded"):
        assert values[f"model/{field}"] == raw[field], field
    assert "Method version 2. Always-treated units excluded: 3. Rows in the fitted table: 105." in text
    assert f"Estimated on {raw['nobs']} units" in text
    assert f"- {raw['method_notice']}" in text
    for warning in raw["warnings"]:
        assert f"- {warning}" in text
    assert text.count("Method version") == 1
    assert "No focal predictor" not in text
    assert "The declared focus is **first_treat**." in text and "focus **first_treat**" in text
    for line in draft["text"].splitlines():
        if line.startswith("Method version"):
            assert not re.search(r"\d", re.sub(r"\[\[v:[^\]]+\]\]|version", "", line))


def test_exports_read_the_same_record(tmp_path):
    root = _fit(tmp_path)
    raw = _always_treated(root, 0)
    table = build_regression_table([("sa_did_1", raw)])
    row, = coefficient_export_rows(table)
    flat, = regression_table_export_rows(table)
    assert row["always_treated_excluded"] == flat["sa_did_1 always_treated_excluded"] == 0
    assert "Always-treated units excluded: 0" in (root / "reports/report.html").read_text()
    draft, text = _rendered(root)
    assert "Always-treated units excluded: 0." in text
    with TestClient(app, base_url="http://127.0.0.1") as client:
        params = {"project_root": str(root.parent.parent)}
        path = f"/runs/{root.name}/manual-reports"
        mine = draft["text"] + "\n\nMy own reading of the result.\n"
        saved = client.post(path, params=params, json={
            "id": "mrpt_method", "source_fingerprint": draft["source_fingerprint"], "title": "T", "text": mine,
            "fact_ids": [fact["id"] for fact in draft["facts"]], "figure_ids": []})
        assert saved.status_code == 200, saved.text
        for form in ("html", "tex", "docx"):
            body = client.get(f"{path}/mrpt_method/export", params={**params, "format": form})
            assert body.status_code == 200
            member = {"docx": "word/document.xml", "tex": "report.tex"}.get(form)
            shown = zipfile.ZipFile(io.BytesIO(body.content)).read(member).decode() if member else body.text
            shown = re.sub(r"<[^>]+>| ?\\wbcite\{[^}]+\}", "", shown)
            assert "Method version 2." in shown and "My own reading of the result." in shown, form
        assert client.get(path, params=params).json()["reports"][0]["text"] == mine


def test_a_result_saved_before_versions_keeps_its_legacy_meaning(tmp_path):
    root = _fit(tmp_path)
    raw = {key: value for key, value in _read(root, PACKET).items()
           if key not in {"method_version", "method_notice", "always_treated_excluded", VERSIONS_KEY}}
    write_json(root / PACKET, raw)
    _refresh_artifact_checksum(root, "sa_did_1", root / PACKET)
    draft, text = _rendered(root)
    assert _values(draft)["model/method_version"] == 1
    assert "Method version 1." in text and "Always-treated" not in text
    assert MODEL_FAMILY_CONTRACTS["sa_did"].legacy_method_notice in text
    assert _read(root, PACKET) == raw


def _fact(field, value, index):
    return {"id": f"fact_{index:04d}", "field": field, "value": value,
            "source": {"node_key": "model:m1", "ref": "model_results:m1", "run_id": "r", "artifact_ids": []}}


def _facts(**fields):
    return [_fact(field.replace("__", "/"), value, index) for index, (field, value) in enumerate(fields.items())]


@pytest.mark.parametrize("fields, present, absent", [
    ({}, [], ["Method version", "Method limits", "Rows in the fitted table"]),
    ({"model__method_version": None, "model__always_treated_excluded": None}, [], ["Method version", "Always-treated"]),
    ({"inference__nobs_basis": "rows", "model__n_rows": 9}, [], ["Rows in the fitted table"]),
    ({"inference__nobs_basis": "units", "model__n_rows": 9}, ["Rows in the fitted table: 9."], []),
    ({f"inference__warnings__{i}": f"note-{i}." for i in range(11)},
     ["- note-0.", "- note-7.", "- 3 further warnings are listed in the evidence."], ["note-8.", "note-10."]),
])
def test_only_recorded_facts_are_written(fields, present, absent):
    facts = _facts(model__id="m1", model__model_type="ols", model__nobs=5, **fields)
    text = render_values(draft_text(facts, []), {fact["id"]: fact for fact in facts})
    assert all(item in text for item in present) and not any(item in text for item in absent), text


def test_a_dropped_role_is_not_the_focus():
    def graph(dropped, role="treatment"):
        return {"param/e:role:arm:treatment/role": {"value": role}, "param/e:role:arm:treatment/dropped": {"value": dropped}}

    assert declared_focus(graph(False)) == ["arm"]
    assert declared_focus(graph(True)) == declared_focus(graph(False, "covariates")) == declared_focus({}) == []
