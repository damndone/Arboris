import base64
import hashlib
import io
import json
import zipfile
from html.parser import HTMLParser
from xml.etree import ElementTree

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_agent_completion_time_series import products, series
from tests.test_agent_specification_curves import report_curve
from workbench.api_errors import register_error_handlers
from workbench.http import manual_report_routes, runs_routes


class ExportedPage(HTMLParser):
    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("name") == "workbench-evidence-index":
            self.index = json.loads(values["content"])
        if tag == "img" and values["src"].startswith("data:image/svg+xml;base64,"):
            self.svg = base64.b64decode(values["src"].split(",", 1)[1], validate=True)


def test_selected_registered_svg_survives_download_and_report_exports(tmp_path):
    project, _, _ = products(tmp_path, series())
    _, run = report_curve(project, "native-arima", "ar.L1")
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(manual_report_routes.router)
    app.include_router(runs_routes.router)
    params = {"project_root": str(project)}
    route = f"/runs/{run.name}/manual-reports"
    with TestClient(app) as client:
        draft = client.get(route + "/draft", params=params).json()
        svg = next(f for f in draft["figures"] if f["artifact_id"].endswith("_svg"))
        aid = svg["artifact_id"]
        original = client.get(f"/runs/{run.name}/artifacts/{aid}", params=params)
        assert original.status_code == 200
        assert hashlib.sha256(original.content).hexdigest() == svg["sha256"]
        assert ElementTree.fromstring(original.content).find(".//{*}path") is not None
        saved = client.post(route, params=params, json={"id": "mrpt_vector", "title": "Specification curve",
            "text": "Reported estimates across specifications.", "fact_ids": [], "figure_ids": [aid],
            "source_fingerprint": draft["source_fingerprint"]})
        assert saved.status_code == 200, saved.text
        def export(fmt):
            r = client.get(route + "/mrpt_vector/export", params={**params, "format": fmt})
            assert r.status_code == 200, r.text
            return r.content
        html_bytes, tex_bytes = export("html"), export("tex")
    (tmp_path / "vector-report.html").write_bytes(html_bytes)
    (tmp_path / "vector-report.tex.zip").write_bytes(tex_bytes)
    page = ExportedPage()
    page.feed(html_bytes.decode())
    assert page.svg == original.content
    with zipfile.ZipFile(io.BytesIO(tex_bytes)) as bundle:
        assert bundle.read(f"figures/{aid}.svg") == original.content
        manifest = json.loads(bundle.read("evidence-index.json"))
    assert page.index == manifest
    assert manifest["figures"] == {aid: {"source_run_id": run.name, "media_type": "image/svg+xml",
                                         "sha256": svg["sha256"], "bytes": len(original.content)}}
