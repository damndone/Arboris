"""A project Main session may review a first fit on its selected, registered upload."""
from __future__ import annotations

from difflib import SequenceMatcher
import json
import re
from pathlib import Path

from ..canonical import sha256_canonical
from ..services.operation_requests import selected_genesis as selection
from ..operation_approvals import is_uploaded_fit as is_bound
from ..lineage.pipeline_drafts import PipelineDraftStore, compute_executable_draft_hash, validate_draft_for_execution
from ..lineage.upload_store import resolve_upload
from ..refusals import refuse
from .tools import ToolDefinition, ToolVisibleError

_COLUMN_KINDS = ("column", "columns")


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


def header(root, ref):
    nodes, path = verified_source(root, ref)
    table = nodes["table_1"]["params"]
    if table.get("transpose"):
        raise ValueError("The uploaded sheet is transposed. Configure its fields in the draft editor.")
    filename = nodes["source_1"]["upload"]["filename"]
    from ..tabular_io import read_upload
    frame = read_upload(path, suffix=Path(filename).suffix, nrows=0, sheet_name=table.get("sheet_name"))
    return nodes, tuple(str(name) for name in frame.columns)


def effective_params(nodes, params):
    """The edit on top of the saved draft, or alone when it selects another family."""
    previous = nodes["model_1"].get("params") or {}
    kept = previous if params.get("model_type", previous.get("model_type")) == previous.get("model_type") else {}
    return {**kept, **params}


def family_controls(family=None, columns=()):
    from ..lineage.op_contract import genesis_model_editor_schema

    return {item["key"]: item for item in genesis_model_editor_schema(family, tuple(columns))[1]}


def _choices(control):
    return [item["value"] if isinstance(item, dict) else item for item in control.get("options") or ()]


def _is_required(control):
    return control.get("required") is True


def field_guide(family, columns):
    """Every field one family accepts, without repeating the column names in each of them."""
    guide = []
    for key, control in family_controls(family, columns).items():
        named = control["kind"] in _COLUMN_KINDS
        guide.append({"field": key, "kind": control["kind"], "required": _is_required(control),
                      **({"or": control["satisfied_by"]} if control.get("satisfied_by") else {}),
                      **({"options": _choices(control)} if not named and _choices(control) else {}),
                      **({"schema": control["schema"]} if control.get("schema") else {})})
    return guide


def check_fields(params, columns):
    """Refuse a first fit with every field that needs correcting and the one next action."""
    families = _choices(family_controls()["model_type"])
    family = params.get("model_type")
    if family not in families:
        reason = f"model_type {family!r} is not a first-fit family" if family else "model_type is missing"
        near = sorted(families, key=lambda name: -SequenceMatcher(None, str(family or ""), name).ratio())
        raise refuse(ToolVisibleError, f"{reason}. Choose one, then name its variables.",
                     field="model_params.model_type", choices=near if family else families)
    controls = family_controls(family, columns)
    unknown = sorted(set(params) - set(controls))
    missing = [key for key, control in controls.items() if _is_required(control)
               and not any(name in params for name in (key, *control.get("satisfied_by", ())))]
    problems = [f"{family} does not accept {', '.join(unknown)}"] if unknown else []
    if missing:
        problems.append(f"{family} also needs {', '.join(missing)}")
    options, outside = [], False
    for key in sorted(set(params) & set(controls)):
        control, values = controls[key], params[key]
        values = values if isinstance(values, list) else [values]
        if control["kind"] in _COLUMN_KINDS:
            absent = [str(value) for value in values if value and value not in columns]
            if absent:
                outside = True
                problems.append(f"{key} names columns that are not in this upload: {', '.join(absent)}")
        elif _choices(control) and key != "model_options" and any(value not in _choices(control) for value in values):
            options.append(key)
            problems.append(f"{key} must be one of {', '.join(map(str, _choices(control)))}")
    if not problems:
        return
    message = "; ".join(problems) + "."
    if options and len(problems) == 1:
        raise refuse(ToolVisibleError, message, field=f"model_params.{options[0]}", choices=_choices(controls[options[0]]))
    listing = {"tool_id": "inspect_uploaded_draft", "arguments": {"model_type": family}}
    hint = "inspect_uploaded_draft lists the upload's columns" if outside else "inspect_uploaded_draft lists its fields"
    raise refuse(ToolVisibleError, f"{message} {hint}.", next_call=listing)


def fit_fields():
    """Advertise the fields that distinguish one family from another; the rest are read per family."""
    families = _choices(family_controls()["model_type"])
    accepted = {}
    for family in families:
        for key, control in family_controls(family).items():
            accepted.setdefault(key, {})[family] = control
    fields = {"model_type": {"type": "string", "minLength": 1, "description": f"First-fit model family: {', '.join(families)}."}}
    for key, uses in accepted.items():
        shared = len(uses) == len(families)
        if key == "model_type" or shared and not any(map(_is_required, uses.values())):
            continue
        kind = next(iter(uses.values()))["kind"]
        required = [family for family, control in uses.items() if _is_required(control)]
        choices = {}
        for family, control in uses.items():
            if kind not in _COLUMN_KINDS and kind != "object" and _choices(control):
                choices.setdefault(tuple(_choices(control)), []).append(family)
        text = [] if shared else [f"Used by {', '.join(uses)}."]
        if required:
            text.append("Required." if required == list(uses) else f"Required by {', '.join(required)}.")
        text += [f"{', '.join(names)}: {', '.join(map(str, values))}." for values, names in choices.items()]
        column = {"type": "string", "minLength": 1}
        fields[key] = {**({"type": "array", "items": column, "uniqueItems": True} if kind == "columns" else
                          {"type": "object"} if kind == "object" else column), "description": " ".join(text)}
    return fields


def candidate(root, ref, params):
    from ..services.draft_materialization import create_genesis_draft
    nodes, columns = header(root, ref)
    source, table, model = nodes["source_1"], nodes["table_1"], nodes["model_1"]
    params = effective_params(nodes, params)
    if not isinstance(params.get("model_type"), str):
        raise ValueError("Choose a model type and its variables before requesting a fit.")
    identity = "draft_" + str(sha256_canonical([ref, params]))[:32]
    prepared = create_genesis_draft(root, upload_sha256=source["upload"]["sha256"],
        filename=source["upload"]["filename"], columns=columns, sheet_names=tuple(source.get("sheet_names") or []),
        model_family=model.get("model_family", "regression"), model_params=params, draft_id=identity, persist=False)
    draft = prepared.draft
    next(node for node in draft["graph"]["nodes"] if node["node_id"] == "table_1")["params"] = table["params"]
    verified = validate_draft_for_execution(draft, execution_mode="genesis")
    if not verified["executable"]:
        raise ValueError("The proposed model is invalid: " + "; ".join(item["message"] for item in verified["checks"]))
    for field in ("y", "x", "iv_endog", "iv_instruments"):
        values = params.get(field, [])
        names = [values] if isinstance(values, str) else values
        if not isinstance(names, list) or any(not isinstance(n, str) or n not in columns for n in names):
            raise ValueError(f"{field} must refer to the selected upload's actual columns.")
    return draft, compute_executable_draft_hash(draft)


def binding(repository, session_id, proposal):
    ref = selection(repository, session_id)
    if (not ref or ref != proposal.preconditions.get("genesis_draft")
            or proposal.target != {"dataset_source_id": ref["draft_id"]}):
        raise ValueError("The selected upload has changed since this fit was proposed.")
    draft, digest = candidate(repository.root.parent, ref, proposal.changes["model_params"])
    if digest != proposal.preconditions.get("context_fingerprint"):
        raise ValueError("The reviewed first-fit specification no longer matches this draft.")
    return draft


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
                "fit_status": "draft", "model_type": nodes["model_1"].get("params", {}).get("model_type"),
                **({"model_fields": {"model_type": arguments["model_type"], "fields": field_guide(arguments["model_type"], ())}}
                   if arguments.get("model_type") else {})}

    def propose_fit(arguments, context):
        from .operation_requests import OperationRequest
        from .proposals import ProposalInvocation
        if context.session_id != session_id or selection(repository, session_id) != ref or orchestrator.operation_denied("model.genesis"):
            raise ToolVisibleError("The selected draft is unavailable or this project's policy denies model.genesis.")
        allowed = context.metadata.get("allowed_operations")
        if allowed is not None and "model.genesis" not in allowed:
            raise ToolVisibleError("model.genesis is outside this command's allowed operations.")
        params = arguments["model_params"]
        family = None
        try:
            nodes, columns = header(root, ref)
            requested = effective_params(nodes, params)
            check_fields(requested, columns)
            family = requested["model_type"]
            draft, digest = candidate(root, ref, params)
        except ToolVisibleError:
            raise
        except (OSError, KeyError, ValueError) as exc:
            raise refuse(ToolVisibleError, str(exc), next_call={
                "tool_id": "inspect_uploaded_draft", "arguments": {"model_type": family} if family else {}}) from exc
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
        return orchestrator.confirmed_fit_receipt(receipt.proposal, upload=draft) or {"requires_confirmation": True, "proposal": receipt.proposal.to_dict()}

    fields = fit_fields()
    model_schema = {"type": "object", "properties": fields}
    return (ToolDefinition(tool_id="inspect_uploaded_draft", version="v1", input_schema={"type": "object", "properties": {
                               "model_type": fields["model_type"]}, "additionalProperties": False},
                           side_effect="none", handler=inspect_upload,
                           description="Read the selected uploaded draft's actual column names before its first fit. "
                                       "Name a model_type to also list every field it accepts, its options and which are required."),
            ToolDefinition(tool_id="propose_uploaded_fit", version="v1", input_schema={"type": "object", "properties": {"model_params": model_schema},
                           "required": ["model_params"], "additionalProperties": False}, side_effect="proposal", handler=propose_fit,
                           description="Request user approval to fit the selected upload. Set model_type and the fields that family uses, "
                                       "with the upload's own column names."))


def execute_fit(root, record, draft, key):
    from ..services.draft_service import execute_genesis_draft
    from .workflow_runtime_parts.models import _wait_for_run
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
    return fit_receipt(root, record, draft, key, run)


def fit_receipt(root, record, draft, key, run):
    from ..services.server_run_artifacts import verify_draft_execution
    from .execution import OperationEffect

    digest = compute_executable_draft_hash(draft)
    if not isinstance(run, str) or record.preconditions["context_fingerprint"] != digest:
        raise ValueError("The approved fit has no matching execution record.")
    verify_draft_execution(PipelineDraftStore(root), draft["draft_id"], key, digest, "genesis", completed_run=run)
    return OperationEffect(outputs={"run_id": run, "target_run_id": run, "draft_id": draft["draft_id"],
                           "selected_draft_id": record.target["dataset_source_id"], "executed_draft_hash": digest},
                           bindings={"run_id": run}, verification={"passed": True, "status": "completed"})
