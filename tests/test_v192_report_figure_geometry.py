import io
import zipfile
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from workbench.app import app
from workbench.artifacts import write_json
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
