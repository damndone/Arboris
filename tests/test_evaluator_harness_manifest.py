"""The reviewed WO-D harness inventory still matches the exact committed lane tree.

Only Git objects are read. The lane's files and the manifest's test commands are never
imported, copied or run.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "backend/workbench/evaluator_harness_manifest_v1.json"
MANIFEST_SHA256 = "c61f468d36941f3fcaf8f35fd254e954c618be648e71cf0b0cdaf25ff6fb5231"
INTEGRATION_BASE_SHA = "0251f0a30d984bdbb2cfab404e6c646deab60cae"
LANE_PATHS = ("scripts/collect_v173_lmm_evidence.py", "tests/evaluation/linear_mixed_effects")


def _git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=True).stdout


def test_harness_inventory_matches_the_committed_lane_tree() -> None:
    raw = MANIFEST.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == MANIFEST_SHA256
    manifest = json.loads(raw)
    assert manifest["integration_base_sha"] == INTEGRATION_BASE_SHA
    assert manifest["migration_allowed"] is False
    assert manifest["assembled_integration_sha"] is None
    lane = manifest["lane_commit_sha"]
    assert _git("rev-parse", f"{lane}^{{tree}}").decode().strip() == manifest["lane_tree_sha"]
    paths = [entry["path"] for entry in manifest["files"]]
    assert len(paths) == 16
    assert _git("ls-tree", "-r", "--name-only", lane, "--", *LANE_PATHS).decode().split() == paths
    for entry in manifest["files"]:
        assert entry["owner"] == "WO-D evaluation"
        assert hashlib.sha256(_git("show", f"{lane}:{entry['path']}")).hexdigest() == entry["sha256"], entry["path"]
