from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from operator import gt, lt
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Mapping

from filelock import FileLock, Timeout
from pydantic import BaseModel, Field


DRAFT_SCHEMA_VERSION = "pipeline_draft.v1"
EXECUTED_DRAFT_FILENAME = "executed_pipeline_draft.json"

_DRAFT_ID_RE = re.compile(r"^draft_[A-Za-z0-9_-]{6,64}$")


class PipelineDraftError(ValueError):
    code = "PIPELINE_DRAFT_ERROR"


class DraftNotFound(PipelineDraftError):
    code = "DRAFT_NOT_FOUND"


class DraftHashConflict(PipelineDraftError):
    code = "DRAFT_HASH_CONFLICT"


class DraftPathError(PipelineDraftError):
    code = "INVALID_DRAFT_ID"


class DraftLockedForExecution(PipelineDraftError):
    code = "DRAFT_LOCKED_FOR_EXECUTION"


class DraftNodeNotFound(PipelineDraftError):
    code = "DRAFT_NODE_NOT_FOUND"


class DraftNodePatchConflict(PipelineDraftError):
    code = "DRAFT_NODE_PATCH_CONFLICT"


class DraftValidationFailure(PipelineDraftError):
    code = "DRAFT_PARAM_VALIDATION_FAILED"


class SourceRef(BaseModel):
    source_run_id: str
    source_model_node_id: str
    source_op_node_id: str
    source_node_hash: str
    source_context_fingerprint: str


class ModelDraftNode(BaseModel):
    node_id: str
    node_type: Literal["model"]
    model_family: str
    model_type: str
    schema_id: str
    editable_schema: list[dict[str, Any]]
    editable_schema_hash: str
    source_ref: SourceRef
    source_params: dict[str, Any]
    params: dict[str, Any]


class CreatedFrom(BaseModel):
    source_type: Literal["run"]
    source_run_id: str
    source_model_node_id: str
    source_op_node_id: str
    source_node_hash: str
    source_context_fingerprint: str
    source_input_fingerprint: str
    rerun_input_fingerprint: str | None = None
    source_forest_node_key: str | None = None


class GenesisCreatedFrom(BaseModel):
    """v1.6.8: parentless draft born from a standalone upload (no source run)."""

    source_type: Literal["genesis"]
    source_input_fingerprint: str


class PipelineDraftV1(BaseModel):
    draft_id: str
    schema_version: Literal["pipeline_draft.v1"]
    created_at: str
    updated_at: str
    status: str = "draft"
    created_from: (
        Annotated[CreatedFrom | GenesisCreatedFrom, Field(discriminator="source_type")] | None
    ) = None
    graph: dict[str, Any]
    default_execution_mode: Literal["rerun_child", "new_run", "genesis"] = "rerun_child"
    notebook_provenance: dict[str, str] | None = None


@dataclass(frozen=True)
class StoredDraft:
    draft: dict[str, Any]
    draft_hash: str


@dataclass(frozen=True)
class DedupeRecord:
    run_id: str
    executed_draft_hash: str


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_draft_id() -> str:
    return f"draft_{uuid.uuid4().hex}"


def validate_draft_id(draft_id: str) -> None:
    if not _DRAFT_ID_RE.fullmatch(draft_id):
        raise DraftPathError(f"Invalid draft_id: {draft_id!r}")


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def executable_payload(draft: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": draft.get("schema_version"),
        "created_from": draft.get("created_from"),
        "graph": draft.get("graph"),
        "default_execution_mode": draft.get("default_execution_mode"),
    }


def draft_context(draft):
    context = dict(draft.get("exploration_context") or {})
    for key in ("workflow_id", "branch_id"):
        legacy = f"class3_{key}"
        if legacy in context:
            previous = context.pop(legacy)
            if context.setdefault(key, previous) != previous:
                raise DraftHashConflict("Conflicting workflow draft identity")
    return context


def same_draft_origin(left, right):
    return (left.get("notebook_provenance") == right.get("notebook_provenance")
            and canonical_json(draft_context(left)) == canonical_json(draft_context(right)))


def compute_executable_draft_hash(draft: dict[str, Any]) -> str:
    payload = canonical_json(executable_payload(draft)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def schema_hash(editable_schema: list[dict[str, Any]]) -> str:
    payload = canonical_json(editable_schema).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class PipelineDraftStore:
    def __init__(self, project_root: Path):
        self.root = project_root
        self.drafts_dir = project_root / "data" / "pipeline_drafts"

    def _check_parent(self):
        if self.drafts_dir.parent.is_symlink() or self.drafts_dir.is_symlink():
            raise DraftPathError("Invalid draft directory")

    def _path(self, draft_id: str) -> Path:
        validate_draft_id(draft_id)
        return self.drafts_dir / f"{draft_id}.json"

    def execution_lock(self, draft_id: str) -> FileLock:
        validate_draft_id(draft_id)
        self._check_parent()
        path = self.drafts_dir / f".{draft_id}.lock"
        try:
            state = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(state.st_mode) or state.st_nlink != 1 or state.st_size:
                raise DraftPathError("Invalid draft lock")
        return FileLock(str(path), mode=0o600)

    @contextmanager
    def _editing(self, draft_id, params):
        if "model_options_binding" in params:
            raise DraftValidationFailure("MODEL_OPTIONS_BINDING_CLIENT_MANAGED")
        lock = self.execution_lock(draft_id)
        try:
            lock.acquire(blocking=False)
        except Timeout as error:
            raise DraftLockedForExecution("draft is locked for execution") from error
        try:
            yield self.get(draft_id)
        finally:
            lock.release()

    def _save_edit(self, draft_id, draft):
        draft.update(updated_at=utc_now(), status="draft")
        for key in ("executed_at", "executed_draft_hash", "executed_run_id"):
            draft.pop(key, None)
        PipelineDraftV1(**draft)
        self._write_atomic(self._path(draft_id), draft)
        return StoredDraft(draft=draft, draft_hash=compute_executable_draft_hash(draft))

    def _write_atomic(self, path: Path, payload: dict[str, Any]) -> None:
        from ..artifacts import durable_file

        self._check_parent()
        with durable_file(path) as fh:
            os.fchmod(fh.fileno(), 0o600)
            json.dump(payload, fh, sort_keys=True, indent=2, ensure_ascii=False)
            fh.write("\n")

    def _read(self, path):
        self._check_parent()
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fh:
            info = os.fstat(fh.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise DraftPathError("Invalid draft file")
            data = json.load(fh)
            after = os.fstat(fh.fileno())
            if (after.st_nlink != 1 or after.st_mtime_ns != info.st_mtime_ns or after.st_size != info.st_size
                    or not os.path.samestat(after, path.lstat())):
                raise DraftPathError("Draft changed during read")
            return data

    def create(self, draft: dict[str, Any]) -> StoredDraft:
        PipelineDraftV1(**draft)
        path = self._path(str(draft["draft_id"]))
        lock = self.execution_lock(str(draft["draft_id"]))
        with lock:
            draft_hash = compute_executable_draft_hash(draft)
            if path.exists():
                existing = self.get(str(draft["draft_id"]))
                if (
                    existing.draft_hash == draft_hash
                    and executable_payload(existing.draft) == executable_payload(draft)
                    and same_draft_origin(existing.draft, draft)
                ):
                    return existing
                raise DraftHashConflict("draft already exists with different identity")
            self._write_atomic(path, draft)
            return StoredDraft(draft=draft, draft_hash=draft_hash)

    def get(self, draft_id: str) -> StoredDraft:
        path = self._path(draft_id)
        try:
            draft = self._read(path)
        except FileNotFoundError as exc:
            raise DraftNotFound(draft_id) from exc
        PipelineDraftV1(**draft)
        if draft["draft_id"] != draft_id:
            raise DraftPathError("Draft identity changed")
        return StoredDraft(draft=draft, draft_hash=compute_executable_draft_hash(draft))

    def stored_drafts(self):
        """Yield readable drafts in stable order without reopening each summary."""
        self._check_parent()
        for path in sorted(self.drafts_dir.glob("*.json")):
            if path.name.endswith(".execution.json"):
                continue
            try:
                yield self.get(path.stem)
            except (OSError, KeyError, TypeError, ValueError, DraftNotFound):
                continue

    def list(self) -> list[dict[str, Any]]:
        summaries = []
        for stored in self.stored_drafts():
            draft = stored.draft
            created_from = draft.get("created_from") or {}
            model = next(iter(_nodes_by_type(draft, "model")), {})
            summaries.append({
                "draft_id": draft["draft_id"], "status": draft.get("status", "draft"),
                "model_type": model.get("model_type"),
                **{key: created_from.get(key) for key in (
                    "source_run_id", "source_model_node_id", "source_op_node_id", "source_node_hash"
                )},
                "draft_hash": stored.draft_hash, "updated_at": draft.get("updated_at"),
            })
        return summaries

    def delete(self, draft_id: str) -> None:
        """Delete a draft json plus its execution/dedupe sidecar files.

        Idempotent: deleting a non-existent draft is a no-op (safe under
        concurrent discard). draft_id is validated to stay inside the store dir.
        """
        validate_draft_id(draft_id)
        lock = self.execution_lock(draft_id)
        with lock:
            path = self._path(draft_id)
            if path.exists():
                path.unlink()
            for sidecar in self.drafts_dir.glob(f"{draft_id}.*.execution.json"):
                try:
                    sidecar.unlink()
                except OSError:
                    pass

    def update_params(
        self,
        draft_id: str,
        *,
        model_node_id: str,
        base_draft_hash: str,
        params: dict[str, Any],
    ) -> StoredDraft:
        with self._editing(draft_id, params) as stored:
            if stored.draft_hash != base_draft_hash:
                raise DraftHashConflict("base_draft_hash does not match current draft")
            draft = stored.draft
            model_node = next((n for n in _nodes_by_type(draft, "model") if n.get("node_id") == model_node_id), None)
            if model_node is None:
                raise ValueError("MISSING_MODEL_NODE")
            if _is_genesis(draft):
                table = next(iter(_nodes_by_type(draft, "table")), {})
                _edit_model(model_node, params, draft, replace=True)
                _refresh_editor(draft, model_node, table, model_node["model_type"], validate=True)
                model_node["status"] = "configured"
            else:
                apply_model_params(model_node, params)
            return self._save_edit(draft_id, draft)

    _PATCHABLE: ClassVar[frozenset[str]] = frozenset({"table", "model"})

    def update_node_params(
        self,
        draft_id: str,
        node_id: str,
        params: dict[str, Any],
        *,
        columns: list[str] | None = None,
    ) -> StoredDraft:
        """Merge explicit fields. Selecting a different model resets family-specific parameters."""
        with self._editing(draft_id, params) as stored:
            draft = stored.draft
            if not _is_genesis(draft):
                raise DraftNodePatchConflict("NODE_PATCH_GENESIS_ONLY")
            node = next(
                (n for n in draft["graph"]["nodes"] if n.get("node_id") == node_id),
                None,
            )
            if node is None:
                raise DraftNodeNotFound(f"node {node_id}")
            if node.get("node_type") not in self._PATCHABLE:
                raise DraftNodePatchConflict("NODE_NOT_PATCHABLE")
            if columns is not None and node["node_type"] == "table":
                if any(not isinstance(column, str) or not column for column in columns):
                    raise DraftValidationFailure("GENESIS_COLUMNS_INVALID")
                node["columns"] = list(dict.fromkeys(columns))
            nodes = draft["graph"]["nodes"]
            if node["node_type"] == "model":
                selection_only = _edit_model(node, params, draft)
                table = next((n for n in nodes if n.get("node_id") == "table_1"), {})
                _refresh_editor(draft, node, table, node["model_type"], validate=not selection_only)
                node["status"] = "pending" if selection_only else "configured"
            else:
                node["params"] = {**node.get("params", {}), **params}
                node["status"] = "configured"
                model = next((n for n in nodes if n.get("node_id") == "model_1"), None)
                if model is not None:
                    configured = model.get("params") or {}
                    _refresh_editor(
                        draft, model, node, _draft_model_type(model) if configured else None,
                        validate=bool(configured) and set(configured) != {"model_type"},
                    )
            return self._save_edit(draft_id, draft)

    @staticmethod
    def _receipt_name(key):
        return hashlib.sha256(key.encode("utf-8")).hexdigest() + ".execution.json"

    def dedupe_path(self, draft_id: str, key: str) -> Path:
        validate_draft_id(draft_id)
        return self.drafts_dir / f"{draft_id}.{self._receipt_name(key)}"

    def receipt_owners(self, requests):
        """Locate older, randomly named drafts by their original execution keys."""
        self._check_parent()
        keys = {self._receipt_name(value): branch for branch, value in requests.items()}
        for path in self.drafts_dir.glob("*.execution.json"):
            owner, _, receipt = path.name.partition(".")
            if receipt in keys:
                yield keys[receipt], owner

    def get_dedupe(self, draft_id: str, key: str) -> DedupeRecord | None:
        path = self.dedupe_path(draft_id, key)
        try:
            payload = self._read(path)
        except FileNotFoundError:
            return None
        return DedupeRecord(payload["run_id"], payload["executed_draft_hash"])

    def record_dedupe(
        self,
        draft_id: str,
        key: str,
        *,
        run_id: str,
        executed_draft_hash: str,
    ) -> None:
        self._write_atomic(
            self.dedupe_path(draft_id, key),
            {"run_id": run_id, "executed_draft_hash": executed_draft_hash},
        )

    def record_execution_locked(
        self,
        draft_id: str,
        *,
        run_id: str,
        executed_draft_hash: str,
    ) -> StoredDraft:
        """While the caller holds the lock, update only metadata outside the executable payload."""
        stored = self.get(draft_id)
        if stored.draft_hash != executed_draft_hash:
            raise DraftHashConflict("executed_draft_hash does not match current draft")
        draft = stored.draft
        now = utc_now()
        draft.update(status="executed", executed_at=now, executed_run_id=run_id,
                     executed_draft_hash=executed_draft_hash, updated_at=now)
        PipelineDraftV1(**draft)
        self._write_atomic(self._path(draft_id), draft)
        return stored


def check(
    code: str,
    message: str,
    *,
    node_id: str | None = None,
    level: str = "error",
    blocking: bool = True,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "code": code,
        "level": level,
        "message": message,
        "blocking": blocking,
    }
    if node_id is not None:
        out["node_id"] = node_id
    return out


def _nodes_by_type(draft: dict[str, Any], node_type: str) -> list[dict[str, Any]]:
    return [
        node
        for node in draft.get("graph", {}).get("nodes", [])
        if node.get("node_type") == node_type
    ]


_GENESIS_CHAIN = ["input.upload", "table", "model"]
_GENESIS_NODE_IDS = ["source_1", "table_1", "model_1"]


def _validate_genesis_shape(draft: dict[str, Any]) -> list[dict[str, Any]]:
    graph = draft.get("graph", {})
    nodes = graph.get("nodes", [])
    types = [node.get("node_type") for node in nodes]
    if types != _GENESIS_CHAIN:
        return [check("GENESIS_CHAIN_SHAPE", f"Genesis chain must be {_GENESIS_CHAIN}, got {types}.")]
    ids = [node.get("node_id") for node in nodes]
    if ids != _GENESIS_NODE_IDS:
        return [check("GENESIS_CHAIN_SHAPE", f"Genesis chain node_ids must be {_GENESIS_NODE_IDS}, got {ids}.")]
    expected_edges = [{"from": start, "to": end} for start, end in zip(ids, ids[1:])]
    if graph.get("edges") != expected_edges:
        return [check("GENESIS_CHAIN_EDGES", "Genesis edges must chain source -> table -> model.")]
    return []


def _validate_graph_shape(draft: dict[str, Any]) -> list[dict[str, Any]]:
    if (draft.get("created_from") or {}).get("source_type") == "genesis":
        return _validate_genesis_shape(draft)
    checks: list[dict[str, Any]] = []
    inputs = _nodes_by_type(draft, "input.dataset")
    models = _nodes_by_type(draft, "model")
    edges = draft.get("graph", {}).get("edges", [])

    if len(inputs) != 1:
        checks.append(check("MISSING_INPUT_NODE", "Draft must contain exactly one input.dataset node."))
    if len(models) != 1:
        checks.append(check("MISSING_MODEL_NODE", "Draft must contain exactly one model node."))

    if (
        len(edges) != 1
        or len(inputs) != 1
        or len(models) != 1
        or edges[0].get("from") != inputs[0].get("node_id")
        or edges[0].get("to") != models[0].get("node_id")
    ):
        checks.append(check("INVALID_DRAFT_GRAPH_SHAPE", "v1.6.4 supports only InputNode -> ModelNode."))

    for node in draft.get("graph", {}).get("nodes", []):
        if node.get("node_type") not in {"input.dataset", "model"}:
            checks.append(
                check(
                    "UNKNOWN_DRAFT_NODE_TYPE",
                    f"Unsupported draft node_type {node.get('node_type')!r}.",
                    node_id=node.get("node_id"),
                )
            )
    return checks


def bind_genesis_editor(model, model_type, columns, *, gateway=False):
    """A custom gateway owns its provenance envelope and cannot acquire editable controls."""
    from .op_contract import genesis_model_editor_schema

    schema_id, schema = ("custom.gateway@v1", []) if gateway else genesis_model_editor_schema(model_type, columns)
    model.update(schema_id=schema_id, editable_schema=schema, editable_schema_hash=schema_hash(schema))


def _draft_model_type(model):
    return str(model.get("params", {}).get("model_type") or model.get("model_type") or "auto")


def _is_genesis(draft):
    return (draft.get("created_from") or {}).get("source_type") == "genesis"


def _edit_model(model, params, draft, *, replace=False):
    """Merge a partial edit, or replace every field with the full editor's values."""
    from .op_contract import bind_genesis_recipe_server_owned_options

    current = _draft_model_type(model)
    selected = str(params.get("model_type") or current)
    changed = selected != current
    merged = {"model_type": selected, **params} if replace else (
        dict(params) if changed else {**model.get("params", {}), **params})
    if "model_options" in merged:
        try:
            merged["model_options"] = bind_genesis_recipe_server_owned_options(
                selected, merged["model_options"], upload_sha256=_genesis_upload_digest(draft),
            )
        except ValueError as exc:
            raise DraftValidationFailure(str(exc)) from exc
    model.update(params=merged, model_type=selected)
    return changed and set(params) == {"model_type"}


def _table_columns(table):
    return tuple(str(name) for name in table.get("columns") or () if isinstance(name, str) and name)


def _refresh_editor(draft, model, table, selected, *, validate):
    from ..run_request import DESIGN_FIELDS

    columns = _table_columns(table)
    bind_genesis_editor(model, selected, columns)
    if validate:
        checks = _validate_genesis_model_params(
            model, server_owned_values=_genesis_server_owned_values(draft),
        )
        if checks:
            reasons = [
                item["message"] if item["code"].startswith("ESTIMATION_ENGINE_") else item["code"]
                for item in checks
            ]
            unsupported = set(DESIGN_FIELDS).intersection(model["params"]).difference(_editable_controls(model))
            if unsupported:
                reasons.append(f"Remove {', '.join(sorted(unsupported))} or choose a model supporting those settings.")
            raise DraftValidationFailure(", ".join(reasons))


def _editable_controls(model):
    return {str(item["key"]): item for item in model.get("editable_schema") or ()
            if isinstance(item, Mapping) and item.get("key")}


def _schema_checks(model, node_id):
    if model.get("editable_schema_hash") == schema_hash(model.get("editable_schema") or []):
        return []
    return [check("EDITABLE_SCHEMA_HASH_MISMATCH", "editable_schema_hash must match editable_schema.", node_id=node_id)]


def _binding_check(node_id):
    return check("MODEL_OPTIONS_BINDING_CLIENT_MANAGED", "model_options_binding is generated only by the server.",
                 node_id=node_id)


def _validate_control_value(key, value, control, *, node_id):
    from .op_contract import control_problem

    problem = control_problem(key, value, control)
    return [check(*problem, node_id=node_id)] if problem else []


def _nullable(schema):
    choices = schema.get("enum")
    return bool(schema.get("nullable")) or (isinstance(choices, list) and None in choices)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _value_type_matches(value, kind):
    if kind in ("integer", "number"):
        return _number(value) and (kind == "number" or isinstance(value, int))
    if kind is None:
        return True
    expected = {"string": str, "boolean": bool, "array": list}.get(kind) if isinstance(kind, str) else None
    return expected is not None and isinstance(value, expected)


def _outside_columns(values, options):
    return isinstance(options, list) and any(item not in options for item in values)


class _OptionChecks:
    def __init__(self, node_id):
        self.node_id = node_id
        self.errors = []

    def reject(self, code, message):
        self.errors.append(check(code, message, node_id=self.node_id))

    def value(self, path, value, schema):
        if value is None and _nullable(schema):
            return
        kind = schema.get("type")
        if kind == "object":
            self.fields(path, value, schema)
            return
        if not _value_type_matches(value, kind):
            self.reject("INVALID_PARAM_TYPE", f"Param {path} has the wrong type.")
            return
        options = schema.get("enum")
        if isinstance(options, list) and value not in options:
            self.reject("INVALID_PARAM_OPTION", f"Param {path} is outside the server-owned options.")
        values = value if isinstance(value, list) else (value,)
        if _outside_columns(values, schema.get("column_options")):
            self.reject("INVALID_PARAM_OPTION", f"Param {path} is not a column in the bound table.")
        if _number(value):
            for bound, code, compare in (("minimum", "PARAM_BELOW_MIN", lt), ("maximum", "PARAM_ABOVE_MAX", gt)):
                limit = schema.get(bound)
                if _number(limit) and compare(value, limit):
                    self.reject(code, f"Param {path} is outside the declared {bound}.")
        items = schema.get("items")
        if isinstance(items, Mapping) and isinstance(value, list):
            for index, item in enumerate(value):
                self.value(f"{path}[{index}]", item, items)

    def fields(self, path, value, schema, bindings=None):
        if not isinstance(value, dict):
            self.reject("INVALID_PARAM_TYPE", f"Param {path} must be an object.")
            return
        properties = schema.get("properties")
        properties = properties if isinstance(properties, Mapping) else {}
        unknown = set(value) - set(properties)
        if unknown:
            self.reject("INVALID_PARAM_FIELD", f"Param {path!r} contains undeclared nested field(s): "
                        + ", ".join(sorted(map(str, unknown))))
        required = schema.get("required")
        if isinstance(required, list):
            missing = [
                str(key) for key in required
                if key not in value or value[key] in ("", [])
                or (value[key] is None and not _nullable(properties.get(key, {})))
            ]
            if missing:
                self.reject("MISSING_EDITABLE_PARAM", f"Param {path!r} is missing nested field(s): "
                            + ", ".join(sorted(missing)))
        for key, nested in properties.items():
            if key not in value or not isinstance(nested, Mapping):
                continue
            field_path = f"{path}.{key}"
            expected = bindings.get(key) if isinstance(bindings, Mapping) else None
            if nested.get("server_owned") and expected is not None and value[key] != expected:
                self.reject("SERVER_OWNED_PARAM_MISMATCH",
                            f"Param {field_path} does not match the server-owned source binding.")
            self.value(field_path, value[key], nested)


def _validate_genesis_object_value(
    key: str,
    value: Any,
    control: Mapping[str, Any],
    *,
    node_id: str,
    server_owned_values: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            value = None
    if not isinstance(value, dict):
        return [check("INVALID_PARAM_TYPE", f"Param {key!r} must be an object.", node_id=node_id)]
    schema = control.get("schema") or {}
    review = _OptionChecks(node_id)
    if isinstance(schema, Mapping):
        review.fields(key, value, schema, server_owned_values)
    return review.errors


def _genesis_upload_digest(draft):
    nodes = (draft.get("graph") or {}).get("nodes") or []
    upload = next((node.get("upload") for node in nodes
                   if isinstance(node, Mapping) and node.get("node_type") == "input.upload"), None)
    return upload.get("sha256") if isinstance(upload, Mapping) else None


def _genesis_server_owned_values(draft: Mapping[str, Any]) -> dict[str, str]:
    sha256 = _genesis_upload_digest(draft)
    return {"dataset_ref": f"upload:{sha256}"} if isinstance(sha256, str) and sha256 else {}


def _genesis_control_checks(key, control, params, node_id, bindings):
    issue = partial(check, node_id=node_id)
    if key not in params:
        aliases = control.get("satisfied_by")
        if control.get("required") is not True or (isinstance(aliases, list) and any(a in params for a in aliases)):
            return []
        return [issue("GENESIS_MODEL_INCOMPLETE",
                      f"Genesis model node is missing {key!r} (configure the wizard model step).")]
    value = params[key]
    if key == "model_options":
        return _validate_genesis_object_value(key, value, control, node_id=node_id, server_owned_values=bindings)
    kind = control.get("kind")
    options = control.get("options")
    if kind == "column":
        if not isinstance(value, str):
            return [issue("INVALID_PARAM_TYPE", f"Param {key!r} must be one column name.")]
        if value and _outside_columns((value,), options):
            return [issue("INVALID_PARAM_OPTION", f"Param {key!r} is not a column in the bound table.")]
    elif kind == "columns":
        if not isinstance(value, list):
            return [issue("INVALID_PARAM_TYPE", f"Param {key!r} must be a list of column names.")]
        if _outside_columns(value, options):
            return [issue("INVALID_PARAM_OPTION", f"Param {key!r} contains columns outside the bound table.")]
    else:
        return _validate_control_value(key, value, control, node_id=node_id)
    return []


def _validate_genesis_model_params(model, *, server_owned_values):
    node_id = str(model.get("node_id") or "model_1")
    issue = partial(check, node_id=node_id)
    controls = _editable_controls(model)
    checks = _schema_checks(model, node_id)
    params = model.get("params") or {}
    if not isinstance(params, Mapping):
        return checks + [issue("INVALID_PARAM_TYPE", "Genesis model params must be an object.")]
    unknown = set(params) - set(controls)
    if unknown:
        checks.append(issue("NON_EDITABLE_PARAM", "Params are not declared in the server-owned Genesis schema: "
                            + ", ".join(sorted(map(str, unknown)))))
    elif "estimation_engine" in params:
        from ..estimation_engine import EstimationEngineError, validate_genesis_estimation_engine

        try:
            validate_genesis_estimation_engine(params)
        except EstimationEngineError as exc:
            checks.append(issue(str(exc).split(":", 1)[0], str(exc)))
    for key, control in controls.items():
        checks.extend(_genesis_control_checks(key, control, params, node_id, server_owned_values))
    return checks


def apply_model_params(model, params):
    candidate = {**model, "params": params}
    if checks := _validate_params(candidate):
        raise DraftValidationFailure(", ".join(item["code"] for item in checks))
    model["params"] = params


def _validate_params(model: dict[str, Any]) -> list[dict[str, Any]]:
    """Recheck changed fields only. Unmodified and omitted fields inherit the executed source."""
    from ..research_contracts import same_request

    node_id = model.get("node_id")
    issue = partial(check, node_id=node_id)
    controls = _editable_controls(model)
    params = model.get("params", {})
    source = model.get("source_params") or {}
    checks = [_binding_check(node_id)] if "model_options_binding" in params else []
    checks.extend(_schema_checks(model, node_id))
    for key, value in params.items():
        if key == "model_options_binding":
            continue
        if key not in controls:
            checks.append(issue("NON_EDITABLE_PARAM", f"Param {key!r} is not declared in editable_schema."))
        elif key not in source or not same_request(value, source[key]):
            checks.extend(_validate_control_value(key, value, controls[key], node_id=node_id))
    for key in set(controls):
        if key not in params and key not in source:
            checks.append(issue("MISSING_EDITABLE_PARAM", f"Param {key!r} is required by editable_schema."))
    return checks


def _validate_source_reference(created_from, model, checks):
    source = model.get("source_ref") or {}
    fields = ("source_run_id", "source_model_node_id", "source_op_node_id",
              "source_node_hash", "source_context_fingerprint")
    if created_from and any(source.get(field) != created_from.get(field) for field in fields):
        checks.append(check("MODEL_SOURCE_REF_MISMATCH", "Model source_ref must match PipelineDraft.created_from.",
                            node_id=model.get("node_id")))


def _rerun_execution(draft, mode, checks):
    if mode == "new_run":
        checks.append(check("NEW_RUN_EXECUTION_NOT_ENABLED", "new_run execution is reserved but disabled in v1.6.4."))
    elif mode != "rerun_child":
        checks.append(check("INVALID_EXECUTION_MODE", f"Unsupported execution_mode {mode!r}."))
    checks.extend(_validate_graph_shape(draft))
    source = draft.get("created_from")
    models = _nodes_by_type(draft, "model")
    if len(models) == 1:
        _validate_source_reference(source, models[0], checks)
        checks.extend(_validate_params(models[0]))
    if mode == "rerun_child" and not source:
        checks.append(check("CREATED_FROM_REQUIRED_FOR_RERUN_CHILD",
                            "rerun_child execution requires PipelineDraft.created_from."))
    inputs = _nodes_by_type(draft, "input.dataset")
    comparable = bool(mode == "rerun_child" and source and len(inputs) == 1)
    if comparable:
        node = inputs[0]
        issue = partial(check, node_id=node.get("node_id"))
        if node.get("source_type") != "run_input":
            checks.append(issue("INPUT_BINDING_NOT_SUPPORTED",
                                "v1.6.4 rerun_child execution supports only run_input bindings."))
        if node.get("input_fingerprint") != source.get("source_input_fingerprint"):
            checks.append(issue("SOURCE_INPUT_FINGERPRINT_MISMATCH",
                                "InputNode fingerprint must match PipelineDraft.created_from."))
    resolved = {"execution_mode": str(mode), "compare_source_available": comparable}
    if source:
        resolved.update(
            rerun_from_run_id=source.get("source_run_id"),
            rerun_from_model_node_id=source.get("source_model_node_id"),
            rerun_from_op_node_id=source.get("source_op_node_id"),
        )
    return resolved


def _genesis_model_requires_predictors(model_type, recipe):
    """Legacy types without a family contract retain the historical predictor requirement."""
    from ..contracts.model.family import model_family_contract
    from ..contracts.common.errors import OperationValidationError

    if recipe is not None:
        return recipe.requires_nonempty_predictors
    try:
        return model_family_contract(model_type).requires_nonempty_predictors
    except OperationValidationError:
        return True


def _check_genesis_requirements(model, table, checks):
    from ..contracts.workflow.recipes import RecipeValidationError, recipe_contract_for_model_type

    params = model.get("params") or {}
    if not isinstance(params, Mapping):
        if not model.get("editable_schema"):
            checks.append(check("INVALID_PARAM_TYPE", "Genesis model params must be an object.", node_id="model_1"))
        return
    if "model_options_binding" in params:
        checks.append(_binding_check("model_1"))
    model_type = params.get("model_type") or model.get("model_type")
    recipe = recipe_contract_for_model_type(model_type)
    required = {"model_type": model_type}
    if recipe is None:
        required["y"] = params.get("y")
    else:
        try:
            recipe.validate_genesis_params(params, columns=_table_columns(table))
        except RecipeValidationError as exc:
            checks.append(check("GENESIS_RECIPE_INVALID", str(exc), node_id="model_1"))
    if _genesis_model_requires_predictors(model_type, recipe):
        required["x"] = params.get("x")
    missing = [key for key, value in required.items() if not value]
    if missing:
        checks.append(check("GENESIS_MODEL_INCOMPLETE",
                            f"Genesis model node is missing {missing} (configure the wizard model step).",
                            node_id="model_1"))
    if "model_options" in params:
        checks.extend(_validate_control_value("model_options", params["model_options"],
                                              {"key": "model_options", "kind": "object"}, node_id="model_1"))


def _genesis_execution(draft, mode, checks):
    """Validate structure and references without reading upload bytes."""
    checks.extend(_validate_genesis_shape(draft))
    if mode != "genesis":
        checks.append(check("GENESIS_MODE_REQUIRED",
                            f"Genesis drafts execute only with execution_mode 'genesis', got {mode!r}."))
    nodes = {node.get("node_id"): node for node in draft.get("graph", {}).get("nodes", [])}
    source = nodes.get("source_1") or {}
    table = nodes.get("table_1") or {}
    model = nodes.get("model_1") or {}
    if not (source.get("upload") or {}).get("sha256"):
        checks.append(check("GENESIS_SOURCE_UNBOUND", "Genesis source node must be bound to an upload (sha256).",
                            node_id="source_1"))
    if len(source.get("sheet_names") or []) > 1 and not (table.get("params") or {}).get("sheet_name"):
        checks.append(check("GENESIS_SHEET_REQUIRED", "Multi-sheet upload requires table params.sheet_name.",
                            node_id="table_1"))
    if model.get("editable_schema"):
        checks.extend(_validate_genesis_model_params(model, server_owned_values=_genesis_server_owned_values(draft)))
    _check_genesis_requirements(model, table, checks)
    return {"execution_mode": str(mode), "compare_source_available": False, "genesis": True}


def validate_draft_for_execution(
    draft: dict[str, Any],
    *,
    execution_mode: Literal["rerun_child", "new_run", "genesis"] | None = None,
) -> dict[str, Any]:
    genesis = (draft.get("created_from") or {}).get("source_type") == "genesis"
    required = "genesis" if genesis else "rerun_child"
    mode = execution_mode or draft.get("default_execution_mode", required)
    checks: list[dict[str, Any]] = []
    try:
        PipelineDraftV1(**draft)
    except Exception as exc:
        checks.append(check("INVALID_PIPELINE_DRAFT", str(exc)))
    resolve = _genesis_execution if genesis else _rerun_execution
    resolved = resolve(draft, mode, checks)
    blocking = {item["code"] for item in checks if item.get("blocking", True)}
    executable = not blocking and mode == required
    status = "valid" if executable else "invalid"
    if "NEW_RUN_EXECUTION_NOT_ENABLED" in blocking:
        status = "blocked"
    result: dict[str, Any] = {
        "ok": executable,
        "status": status,
        "executable": executable,
        "checks": checks,
        "resolved_execution": resolved,
        "validated_at": utc_now(),
    }
    if executable:
        result["validated_execution_mode"] = mode
        result["validated_draft_hash"] = compute_executable_draft_hash(draft)
    return result
