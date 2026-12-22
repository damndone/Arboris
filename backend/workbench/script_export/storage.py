"""FD-bound publication of immutable script artifacts within an admitted owner."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .. import __version__
from ..artifact_index import artifact_owner, export_file, export_record, verify_export_file
from ..data_operations import schema_sidecar_path
from ..domain import ArtifactRecord
from ..graph_model import NodeKind
from ..graph_store import GraphStore, graph_from_json
from ..services.pinned_run_directory import PinnedRunError
from ..services.server_run_artifacts import indexed_records, read_workflow_index
from .plan import ScriptExportRefusal


def publish_script_bundle(project, run_id, artifact_id, raw, digest, *, verify=None):
    """Hold the project admission and owner lock through file/index publication."""
    try:
        with artifact_owner(project, run_id) as owner, owner.transaction() as records:
            folder = owner.directory(owner.fd, "exports", create=True)
            scripts = owner.directory(folder, "scripts", create=True)
            name = artifact_id + ".zip"
            relative = "exports/scripts/" + name
            if verify:
                verify()
            record = export_record(records, artifact_id, relative, "script_export", "export.analysis_script")
            if record:
                with export_file(scripts, name) as stream:
                    if record.get("sha256") != digest or record.get("inputs") != [] or stream.read(len(raw) + 1) != raw:
                        raise ScriptExportRefusal("EXPORT_ARTIFACT_CHANGED", "Existing artifact owner or bytes changed")
                return
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=scripts)
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
                published = os.fstat(stream.fileno())
            os.fsync(scripts)
            verify_export_file(scripts, name, published)
            records.append(ArtifactRecord(artifact_id, relative, "script_export", "export.analysis_script",
                                          digest, code_version=__version__).to_dict())
    except ScriptExportRefusal:
        raise
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ScriptExportRefusal('INVALID_EXPORT_PATH', 'Owner-bound script publication failed') from exc


def refuse(message):
    raise ScriptExportRefusal("EXPORT_PROVENANCE_UNAVAILABLE", message)


class ScriptSourceReview:
    """Retain a single graph, inputs and index per owner for a script proposal."""

    def __init__(self):
        self.owners = {}
        self.generations = {}
        self.digests = {}

    @staticmethod
    def owned(path):
        if path.resolve() != path:
            refuse("Script approval source must remain within its registered owner.")
        return path

    def document(self, key, path):
        path = self.owned(path)
        if path.exists():
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                refuse("Script approval metadata must be a regular file.")
            if path.name == "graph.json" and info.st_size > GraphStore.MAX_GRAPH_BYTES:
                refuse("Script approval graph exceeds its size limit.")
            self.generations[key] = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
            raw = path.read_bytes()
        else:
            raw = None
        self.digests[key] = hashlib.sha256(raw).hexdigest() if raw is not None else None
        return raw

    def owner(self, root):
        owner = root.name
        if owner not in self.owners:
            if len(self.owners) >= 64:
                refuse("Excessive script approval owner count.")
            self.document((owner, "run_manifest.json"), root / "run_manifest.json")
            graph = json.loads(self.document((owner, "graph.json"), root / "graph.json") or b"{}")
            inputs = json.loads(self.document((owner, "run_inputs.json"), root / "run_inputs.json") or b"{}")
            try:
                records = read_workflow_index(root)["artifacts"]
            except (PinnedRunError, OSError, ValueError, KeyError) as exc:
                raise ScriptExportRefusal("EXPORT_PROVENANCE_UNAVAILABLE", "Invalid script owner index.") from exc
            if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
                refuse("Invalid script owner index.")
            if not isinstance(graph, dict) or not isinstance(graph.get("nodes", {}), dict) or not isinstance(inputs, dict):
                refuse("Invalid script owner metadata.")
            self.owners[owner] = graph, inputs, records
        return self.owners[owner]

    def target(self, root, node_id):
        graph, _, records = self.owner(root)
        kind, _, key = node_id.partition(":")
        by_id = indexed_records(records)
        if kind == "model" and key:
            parsed = graph_from_json(graph)
            node = parsed.nodes.get(node_id)
            if (parsed.run_id != root.name or parsed.legacy or not node or node.id != node_id
                    or node.kind != NodeKind.MODEL or not node.payload_ref):
                refuse("Script target must identify a materialized model node.")
            entry = next((item for item in by_id.values() if item and item.get("path") == node.payload_ref), None)
        elif kind == "artifact" and key:
            entry = by_id.get(key)
            if not entry or entry.get("artifact_type") != "post_estimation":
                refuse("Select a registered post-estimation artifact.")
        else:
            refuse("A script export requires a model or post-estimation target.")
        if not entry or not isinstance(entry.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", entry["sha256"]):
            refuse("Script target has no verified identity.")
        return entry["artifact_id"]

    def select(self, root, records, *, path=None, artifact_id=None, tabular=False):
        matches = [r for r in records if (path is None or r.get("path") == path)
                   and (artifact_id is None or r.get("artifact_id") == artifact_id)]
        if not matches:
            return None
        if len(matches) != 1:
            refuse("Ambiguous script approval artifact.")
        entry = matches[0]
        relative = entry["path"]
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute() or ".." in Path(relative).parts:
            refuse("Invalid script approval artifact path.")
        file = self.owned(root / relative)
        key = (root.name, entry["artifact_id"], relative)
        info = file.stat()
        self.digests[key] = entry["sha256"]
        self.generations[key] = [entry, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
        if tabular:
            sidecar = schema_sidecar_path(file)
            self.document((root.name, sidecar.relative_to(root).as_posix()), sidecar)
        return file
