"""Report figure dimensions and provenance of vector graphics."""

import base64
import hashlib
import io
import json
import zipfile
from html.parser import HTMLParser
from xml.etree import ElementTree as ET, ElementTree

import pytest
from PIL import Image, ImageDraw
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_agent_completion_time_series import products, series
from tests.test_agent_specification_curves import report_curve
from workbench.api_errors import register_error_handlers
from workbench.app import app
from workbench.artifacts import write_json
from workbench.http import manual_report_routes, runs_routes
from workbench.projects import create_project, create_run


@pytest.mark.parametrize("size,extension", [((480, 160), "png"), ((140, 360), "jpg")])
def test_exported_docx_preserves_figure_geometry(tmp_path, size, extension):
    project = create_project(tmp_path, "geometry")
    run = create_run(project.root, mode="auto")
    path = run.root / f"figures/interval.{extension}"
    path.parent.mkdir(exist_ok=True)
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).ellipse((15, 15, 75, 75), outline="black", width=3)
    image.save(path)
    write_json(run.root / "artifacts_index.json", {"schema_version": 1, "artifacts": [
        {"artifact_id": "interval", "artifact_type": "figure", "path": str(path.relative_to(run.root))}
    ]})
    response = TestClient(app).post(
        f"/runs/{run.run_id}/report/export",
        params={"project_root": str(project.root), "format": "docx"},
        json={"markdown": "[[fig:interval]]", "figures": [{"artifact_id": "interval"}]},
    )
    assert response.status_code == 200, response.text
    (tmp_path / "report.docx").write_bytes(response.content)
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.read(f"word/media/image1.{extension}") == path.read_bytes()
        document = ET.fromstring(archive.read("word/document.xml"))
    frame = document.find(".//{*}inline/{*}extent").attrib
    shape = document.find(".//{*}spPr/{*}xfrm/{*}ext").attrib
    assert frame == shape
    cx, cy = int(frame["cx"]), int(frame["cy"])
    assert 0 < cx <= 5486400 and 0 < cy <= 3657600
    assert abs(cx * size[1] - cy * size[0]) <= max(size)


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
