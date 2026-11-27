"""Bind Agent export tool calls to individually confirmed operations."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import re

from jsonschema import Draft202012Validator

from ..contracts.common.errors import OperationValidationError
from ..graph_model import NodeKind
from ..graph_store import GraphStore
from .context_tools_support.tool_specs import chain_tool_specs
from .operation_definitions import OperationDefinition
from .tools import ToolVisibleError

EXPORT_TOOLS = {"export_dataset": "export.dataset", "export_analysis_script": "export.analysis_script"}
EXPORT_OPERATIONS = frozenset(EXPORT_TOOLS.values())


def operation_definitions():
    specs = chain_tool_specs(top_level_operation_ids=[])
    for tool_id, operation in EXPORT_TOOLS.items():
        source = "node_id" if operation == "export.dataset" else "target"
        schema = specs[tool_id]["input_schema"]
        options = {**schema,
            "properties": {k: v for k, v in schema["properties"].items() if k not in {"run_id", source}},
            "required": [k for k in schema["required"] if k not in {"run_id", source}]}
        validator = Draft202012Validator(options)

        def validate(target, preconditions, changes, *, validator=validator):
            error = next(validator.iter_errors(changes), None)
            if error:
                raise OperationValidationError(error.message)
            if not all(target.get(key) for key in ("run_id", "node_ref", "artifact_id")):
                raise OperationValidationError("An export requires its registered source.")
            if not preconditions.get("context_fingerprint") or not preconditions.get("active_head_run_id"):
                raise OperationValidationError("An export requires its source fingerprint and active head.")

        yield OperationDefinition(operation_id=operation, scope_requirements=("project", "chain"), natural_language_enabled=True,
            scope="registered export source", editable_schema=options, contract_owner="operation_registry",
            executor_key=operation, reconciler_key=operation, diff_builder_key="export.options",
            verification_builder_key="export.artifact", ui_description=specs[tool_id]["description"],
            validator=validate)


def export_source(root, operation, run_id, node):
    """Use registered identities and file generations without reading observations."""
    from .context_compiler import registered_artifact_records
    from .plan_preflight import registered_workflow_source
    from ..script_export.builder import script_approval_sources

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}", run_id):
        raise ValueError("Invalid export run identifier.")
    run = Path(root).resolve() / "runs" / run_id
    if run.resolve() != run or not run.is_dir():
        raise ValueError("Export run is unavailable.")
    associated_paths = [run / "run_inputs.json"]
    if operation == "export.dataset":
        source = registered_workflow_source(Path(root), {"run_id": run_id, "node_ref": node})
        artifact_id, digest, path = source.artifact_id, source.sha256, source.path
        associated_paths.append(source.schema_sidecar)
    else:
        kind, _, artifact_id = node.partition(":")
        if kind not in {"model", "artifact"} or not artifact_id:
            raise ValueError("A script export requires a model or post-estimation target.")
        records = registered_artifact_records(run)
        if kind == "model":
            graph = GraphStore(run.parent).read(run_id)
            model = graph.nodes.get(node)
            if (graph.run_id != run_id or graph.legacy or model is None
                    or model.kind != NodeKind.MODEL or not model.payload_ref):
                raise ValueError("Script target must identify a materialized model node.")
            matches = [record for record in records if record.get("path") == model.payload_ref]
        else:
            matches = [record for record in records if record.get("artifact_id") == artifact_id
                       and record.get("artifact_type") == "post_estimation"]
        if len(matches) != 1:
            raise ValueError("Script target must identify one registered artifact.")
        entry = matches[0]
        artifact_id = entry["artifact_id"]
        path, digest = (run / entry["path"]).resolve(), entry.get("sha256")
        if not path.is_relative_to(run) or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Script target has no verified identity.")
        return artifact_id, script_approval_sources(Path(root), run_id, node).fingerprint
    generation = sha256(digest.encode("ascii"))
    for bound_path in [path, *associated_paths]:
        try:
            stat = bound_path.stat()
        except FileNotFoundError:
            if bound_path == path:
                raise
            generation.update(b"/absent")
        else:
            generation.update(f"/{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}".encode())
    return artifact_id, f"export-v1:{generation.hexdigest()}"


def proposal_tool(definition, run_operation, active_head):
    operation = EXPORT_TOOLS.get(definition.tool_id)
    if operation is None:
        return definition

    async def propose(arguments, context):
        from .context_tools import _run_local_node_id
        source = "node_id" if operation == "export.dataset" else "target"
        node = arguments[source]
        if source == "node_id":
            node = _run_local_node_id(node)
        return await run_operation({"operation_id": operation,
            "target": {"run_id": arguments["run_id"], "node_ref": node},
            "preconditions": {"active_head_run_id": active_head()},
            "changes": {k: v for k, v in arguments.items() if k not in {"run_id", source}},
            "evidence_refs": [], "expected_effect": ["Create a local downloadable file."], "risks": []}, context)

    return replace(definition, handler=propose, side_effect="proposal")


def bind_export(root, arguments):
    target = arguments["target"]
    try:
        artifact_id, fingerprint = export_source(root, arguments["operation_id"], target["run_id"], target["node_ref"])
    except (OSError, KeyError, ValueError) as exc:
        raise ToolVisibleError(f"EXPORT_SOURCE_UNAVAILABLE: {exc}") from exc
    return {**arguments, "target": {**target, "artifact_id": artifact_id},
            "preconditions": {**arguments["preconditions"], "context_version": "export-v1",
                              "owner_resolution": "single_candidate", "context_fingerprint": fingerprint}}


def execute_export(root, record):
    from ..services.data_export import export_dataset
    from ..services.script_export import export_analysis_script
    from .execution import OperationEffect

    run_id, node = record.target["run_id"], record.target["node_ref"]
    if record.operation_id == "export.dataset":
        exported = export_dataset(root, run_id, node, record.changes)
        report = exported["report"]
        outputs = {k: exported[k] for k in ("artifact_id", "filename", "download_url")}
        outputs.update({k: report[k] for k in ("rows", "columns", "renamed")})
        outputs.update(notes=report["notes"][:40], notes_omitted=max(0, len(report["notes"]) - 40))
    else:
        exported = export_analysis_script(root, run_id, node, **record.changes,
                                          approved_source_fingerprint=record.preconditions["context_fingerprint"])
        outputs = {k: exported[k] for k in ("artifact_id", "filename", "language", "fully_native", "coverage",
                                             "required_packages", "sha256", "bytes")}
        outputs["download_url"] = f"/runs/{run_id}/artifacts/{exported['artifact_id']}"
    # Persist the metadata before binding the effect, so recovery needs no second export.
    return OperationEffect(outputs=outputs, execution={"export_result": outputs},
                           bindings={"artifact_id": outputs["artifact_id"]}, verification={"passed": True})
