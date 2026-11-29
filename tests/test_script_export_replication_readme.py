import hashlib
import io
import json
import subprocess
import sys
import zipfile

from fastapi.testclient import TestClient

from test_script_export_discrete_change import binary_fit
from workbench.app import app


def test_downloaded_logit_package_documents_and_runs_cleanly(binary_fit, tmp_path):
    project, run_id = binary_fit
    with TestClient(app) as client:
        response = client.post(f"/runs/{run_id}/script-export", params={"project_root": str(project)},
                               json={"target": "model:logit_1", "language": "python", "require_native": True})
        assert response.status_code == 200, response.text
        download = client.get(response.json()["download_url"])
        assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        readme = archive.read("README.md")
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["files"]["README.md"] == hashlib.sha256(readme).hexdigest()
        assert "python3 analysis.py" in readme.decode()
        assert "| model.logit | native |" in readme.decode()
        assert "statsmodels" in readme.decode()
        archive.extractall(tmp_path)
    subprocess.run([sys.executable, "-I", "analysis.py"], cwd=tmp_path, check=True, timeout=60)


def test_instructions_distinguish_native_and_snapshot_replay():
    from workbench.script_export.plan import CoverageEntry, ScriptExport, ScriptPlan
    from workbench.script_export.replication_readme import replication_readme

    plan = ScriptPlan("project", "run", (), (), "1.9.2", "a" * 64)
    coverage = (CoverageEntry("step", "model.cs_did", "snapshot", "Requires the Workbench estimator."),)
    for language, command in [("r", "Rscript analysis.R"), ("stata", "do analysis.do")]:
        exported = ScriptExport(language, command.split()[-1], "", coverage, ("step",), ("workbench",))
        readme = replication_readme(plan, exported).decode()
        assert command in readme
        assert "| model.cs_did | snapshot |" in readme
        assert "load verified Workbench outputs" in readme
