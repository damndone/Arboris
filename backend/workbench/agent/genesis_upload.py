"""A project Main session may review a first fit on its selected, registered upload."""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..canonical import sha256_canonical
from ..lineage.pipeline_drafts import PipelineDraftStore, compute_executable_draft_hash, validate_draft_for_execution
from ..lineage.upload_store import resolve_upload
from .tools import ToolDefinition, ToolVisibleError


def verified_source(root, ref):
    if (not isinstance(ref, dict) or set(ref) != {"draft_id", "draft_hash"}
            or not isinstance(ref["draft_id"], str) or not isinstance(ref["draft_hash"], str)):
        raise ValueError("Expected the selected Genesis draft_id and draft_hash.")
    stored = PipelineDraftStore(root).get(ref["draft_id"])
    if stored.draft_hash != ref["draft_hash"]:
        raise ValueError("The selected draft changed. Refresh it before requesting a fit.")
    draft = stored.draft
    origin = draft.get("created_from", {})
    nodes = {n["node_id"]: n for n in draft["graph"]["nodes"]}
    upload = nodes.get("source_1", {}).get("upload") or {}
    sha = upload.get("sha256")
    if (origin.get("source_type") != "genesis" or not isinstance(sha, str)
            or not re.fullmatch(r"[0-9a-f]{64}", sha) or origin.get("source_input_fingerprint") != sha
            or draft.get("notebook_provenance") or draft.get("exploration_context")):
        raise ValueError("The current draft is not an uploaded-file Genesis draft.")
    path = resolve_upload(root, sha)
    return nodes, path


def canonical_packet(root, packet):
    ref = packet.get("genesis_draft")
    if "genesis_draft" not in packet:
        return packet
    try:
        verified_source(root, ref)
    except (KeyError, ValueError, OSError) as exc:
        from ..api_errors import WorkbenchAPIError
        raise WorkbenchAPIError(status_code=409, code="AGENT_GENESIS_DRAFT_STALE",
                                message="The selected uploaded draft is stale or unavailable.") from exc
    return {"scope": "global_project", "genesis_draft": dict(ref)}


def selection(repository, session_id):
    metadata = repository.get_metadata(session_id)
    if metadata["role"] != "main" or metadata["chain_id"] != f"project:{repository.root.parent}":
        return None
    for entry in reversed(repository.get_branch(session_id, payload_entry_types=frozenset({"custom_message"}))):
        if entry.entry_type == "custom_message" and entry.payload.get("name") == "workbench_context":
            text = str(entry.payload.get("content") or "").partition("\n")[2]
            try:
                packet = json.loads(text)
            except ValueError:
                return None
            return packet.get("genesis_draft") if isinstance(packet, dict) else None
    return None


def header(root, ref):
    nodes, path = verified_source(root, ref)
    table = nodes["table_1"]["params"]
    if table.get("transpose"):
        raise ValueError("The uploaded sheet is transposed. Configure its fields in the draft editor.")
    filename = nodes["source_1"]["upload"]["filename"]
    if Path(filename).suffix.lower() in {".parquet", ".pq"}:
        import pyarrow.parquet as pq
        return nodes, tuple(pq.read_schema(path).names)
    from ..tabular_io import read_table
    frame = read_table(path, suffix=Path(filename).suffix, nrows=0, sheet_name=table.get("sheet_name"))
    return nodes, tuple(str(name) for name in frame.columns)


def candidate(root, ref, params):
    from ..services.draft_materialization import create_genesis_draft
    nodes, columns = header(root, ref)
    source, table, model = nodes["source_1"], nodes["table_1"], nodes["model_1"]
    previous = model.get("params") or {}
    params = {**(previous if params.get("model_type", previous.get("model_type")) == previous.get("model_type") else {}), **params}
    if not isinstance(params.get("model_type"), str):
        raise ValueError("Choose a model type and its variables before requesting a fit.")
    identity = "draft_" + sha256_canonical([ref, params])[:32]
    prepared = create_genesis_draft(root, upload_sha256=source["upload"]["sha256"],
        filename=source["upload"]["filename"], columns=columns, sheet_names=tuple(source.get("sheet_names") or []),
        model_family=model.get("model_family", "regression"), model_params=params, draft_id=identity, persist=False)
    draft = prepared.draft
    next(node for node in draft["graph"]["nodes"] if node["node_id"] == "table_1")["params"] = table["params"]
    verified = validate_draft_for_execution(draft, execution_mode="genesis")
    if not verified["executable"]:
        raise ValueError(f"The proposed model is invalid: {verified['checks']}. "
                         "Use inspect_uploaded_draft for the selected upload's actual column names.")
    for field in ("y", "x", "iv_endog", "iv_instruments"):
        values = params.get(field, [])
        names = [values] if isinstance(values, str) else values
        if not isinstance(names, list) or any(not isinstance(n, str) or n not in columns for n in names):
            raise ValueError(f"{field} must refer to the selected upload's actual columns.")
    return draft, compute_executable_draft_hash(draft)


def is_bound(proposal):
    return proposal.operation_id == "model.genesis" and isinstance(proposal.preconditions.get("genesis_draft"), dict)


def binding(repository, session_id, proposal):
    ref = selection(repository, session_id)
    if (not ref or ref != proposal.preconditions.get("genesis_draft")
            or proposal.target != {"dataset_source_id": ref["draft_id"]}):
        raise ValueError("The selected upload has changed since this fit was proposed.")
    draft, digest = candidate(repository.root.parent, ref, proposal.changes["model_params"])
    if digest != proposal.preconditions.get("context_fingerprint"):
        raise ValueError("The reviewed first-fit specification no longer matches this draft.")
    return draft


def _nested_option_schema(spec):
    schema = dict(spec)
    if "column_options" in schema:
        schema.pop("column_options")
        if schema.get("type") == "array":
            schema["items"] = {"$ref": "#/$defs/column"}
        else:
            schema["$ref"] = "#/$defs/column"
    if schema.pop("nullable", False) and "type" in schema:
        schema["type"] = [schema["type"], "null"]
    if "properties" in schema:
        schema["properties"] = {k: _nested_option_schema(v) for k, v in schema["properties"].items()}
    return schema


def _control_schema(control):
    kind = control["kind"]
    if kind == "column":
        return {"$ref": "#/$defs/column"}
    if kind == "columns":
        return {"type": "array", "items": {"$ref": "#/$defs/column"}}
    if "schema" in control:
        return _nested_option_schema(control["schema"])
    if control.get("options"):
        options = [v["value"] if isinstance(v, dict) else v for v in control["options"]]
        return {"enum": options}
    types = {"integer": "integer", "number": "number", "slider": "number", "toggle": "boolean",
             "text": "string", "object": "object"}
    return {"type": types[kind]} if kind in types else {}


def _fit_schema(columns, previous):
    from ..services.draft_materialization import _genesis_model_editor_schema

    selector = _genesis_model_editor_schema(None, columns)[1]
    families = next(c["options"] for c in selector if c["key"] == "model_type")
    contracts = {}
    for family in families:
        controls = _genesis_model_editor_schema(family, columns)[1]
        # candidate() overlays edits only for the currently configured family.
        inherited = previous if family == previous.get("model_type") else {}
        properties, required, alternatives = {}, [], []
        for control in controls:
            key = control["key"]
            properties[key] = _control_schema(control)
            if key == "model_type":
                # Validation messages truncate long enums. Keep common first-fit
                # choices visible when a caller sends e.g. "panel".
                common = ("ols", "panel_ols", "did", "cs_did", "sa_did")
                properties[key] = {"enum": sorted(families, key=lambda f: f not in common)}
            choices = [key, *control.get("satisfied_by", [])]
            if control.get("required") and not any(k in inherited for k in choices):
                if len(choices) == 1:
                    required.append(key)
                else:
                    alternatives.append({"anyOf": [{"required": [k]} for k in choices]})
        contracts[family] = (properties, required, alternatives)

    # Publish common controls only once. Keep the remaining declarations conditional
    # so a family cannot inherit another family's options or parameter names.
    groups = {}
    def group(names):
        return groups.setdefault(tuple(names), {})

    keys = sorted({k for props, _, _ in contracts.values() for k in props})
    for key in keys:
        variants = {}
        for family, (props, _, _) in contracts.items():
            if key in props:
                variants.setdefault(json.dumps(props[key], sort_keys=True), []).append(family)
        for definition, names in variants.items():
            group(names).setdefault("properties", {})[key] = json.loads(definition)
        required_in = [name for name, (_, req, _) in contracts.items() if key in req]
        if required_in:
            group(required_in).setdefault("required", []).append(key)
    for family, (_, _, alternatives) in contracts.items():
        if alternatives:
            group([family]).setdefault("allOf", []).extend(alternatives)

    model = {"type": "object", **groups.pop(tuple(families)), "unevaluatedProperties": False, "allOf": []}
    for names, constraints in groups.items():
        match = {"properties": {"model_type": {"enum": list(names)}}}
        if previous.get("model_type") not in names:
            match["required"] = ["model_type"]
        model["allOf"].append({"if": match, "then": constraints})
    if not previous.get("model_type"):
        model.setdefault("required", [])
        if "model_type" not in model["required"]:
            model["required"].append("model_type")
    return {"type": "object", "$defs": {"column": {"type": "string", "description":
            "Use a column name from inspect_uploaded_draft for this upload."}},
            "properties": {"model_params": model}, "required": ["model_params"], "additionalProperties": False}


def tools_for(orchestrator, session_id):
    repository = orchestrator.repository
    ref = selection(repository, session_id)
    if not ref:
        return ()
    root = repository.root.parent
    def inspect_upload(arguments, context):
        if context.session_id != session_id or selection(repository, session_id) != ref:
            raise ToolVisibleError("The selected upload changed.")
        nodes, columns = header(root, ref)
        return {"draft": ref, "filename": nodes["source_1"]["upload"]["filename"],
                "upload_sha256": nodes["source_1"]["upload"]["sha256"], "column_count": len(columns),
                "columns": list(columns[:100]), "columns_omitted": max(0, len(columns)-100),
                "fit_status": "draft", "model_type": nodes["model_1"].get("params", {}).get("model_type")}

    def propose_fit(arguments, context):
        from .operation_requests import OperationRequest
        from .proposals import ProposalInvocation
        if context.session_id != session_id or selection(repository, session_id) != ref or orchestrator.operation_denied("model.genesis"):
            raise ToolVisibleError("The selected draft is unavailable or this project's policy denies model.genesis.")
        allowed = context.metadata.get("allowed_operations")
        if allowed is not None and "model.genesis" not in allowed:
            raise ToolVisibleError("model.genesis is outside this command's allowed operations.")
        params = arguments["model_params"]
        try:
            draft, digest = candidate(root, ref, params)
        except (OSError, KeyError, ValueError) as exc:
            raise ToolVisibleError(str(exc)) from exc
        effective = next(n["params"] for n in draft["graph"]["nodes"] if n["node_id"] == "model_1")
        pre = {"context_version": "uploaded-model/v1", "context_fingerprint": digest,
               "owner_resolution": "selected_project_draft", "genesis_draft": ref}
        request = OperationRequest("model.genesis", {"dataset_source_id": ref["draft_id"]}, pre,
                                   {"model_params": effective}, [], ["Fit the reviewed model on the selected upload."], [])
        meta = context.metadata
        invocation = (ProposalInvocation(meta["invocation_id"], meta["provider_step"], meta["tool_call_id"])
                      if meta.get("invocation_id") else None)
        receipt = orchestrator.admit_operation_request(request, session_id=session_id, chain_id=f"project:{root}",
                                                     command_id=meta.get("command_id"), invocation=invocation, allowed_operations=allowed)
        return orchestrator.confirmed_fit_receipt(receipt.proposal) or {"requires_confirmation": True, "proposal": receipt.proposal.to_dict()}

    try:
        stored = PipelineDraftStore(root).get(ref["draft_id"])
        model = next(n for n in stored.draft["graph"]["nodes"] if n["node_id"] == "model_1")
        previous = model.get("params") or {}
    except (OSError, KeyError, ValueError):
        previous = {}
    # Columns are late-bound by header() at proposal time. Keep upload data out
    # of provider declarations (inspect_uploaded_draft discloses bounded names).
    schema = _fit_schema((), previous)
    # The compact request projection preserves compound declarations. Keep this
    # upload-specific contract visible even before the first tool error.
    visible = {"type": "object", "$defs": schema["$defs"],
               "allOf": [{k: v for k, v in schema.items() if k != "$defs"}]}
    return (ToolDefinition(tool_id="inspect_uploaded_draft", version="v1", input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                           side_effect="none", handler=inspect_upload, description="Read the selected uploaded draft's actual column names before its first fit."),
            ToolDefinition(tool_id="propose_uploaded_fit", version="v1", input_schema=schema, model_schema=visible,
                           side_effect="proposal", handler=propose_fit,
                           description="Request approval to fit the selected upload using the editable parameters for its model_type."))


def execute_fit(root, record, draft, key):
    from ..services.draft_service import execute_genesis_draft
    from .workflow_runtime_parts.models import _wait_for_run
    from .execution import OperationEffect
    store = PipelineDraftStore(root)
    ref = record.preconditions["genesis_draft"]
    with store.execution_lock(ref["draft_id"]):
        if store.get(ref["draft_id"]).draft_hash != ref["draft_hash"]:
            raise ValueError("The selected upload changed before first-fit execution.")
        prepared = store.create(draft)
        result = execute_genesis_draft(draft["draft_id"], root, store, prepared,
                                       validated_draft_hash=prepared.draft_hash,
                                       execution_mode="genesis", idempotency_key=key)
    run = result["run_id"]
    _wait_for_run(root, run)
    manifest = json.loads((root / "runs" / run / "run_manifest.json").read_bytes())
    if manifest["status"] != "completed":
        raise ValueError(f"The approved fit {run} ended with status {manifest['status']}.")
    return OperationEffect(status="completed", outputs={"run_id": run, "target_run_id": run, "draft_id": draft["draft_id"],
                           "selected_draft_id": record.target["dataset_source_id"], "executed_draft_hash": prepared.draft_hash},
                           bindings={"run_id": run}, verification={"passed": True, "status": "completed"})
