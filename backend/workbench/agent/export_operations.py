"""Bind Agent export tool calls to individually confirmed operations."""
from __future__ import annotations

from dataclasses import replace

from ..contracts.common.errors import OperationValidationError
from ..research_specifications import EXPORTS
from ..services.operation_requests import export_source

EXPORT_TOOLS = {"export_dataset": "export.dataset", "export_analysis_script": "export.analysis_script"}
EXPORT_OPERATIONS = frozenset(EXPORTS)


def export_request(operation, arguments):
    from .context_tools_support.requests import _run_local_node_id

    source = EXPORTS[operation].source
    node = arguments[source]
    if source == "node_id":
        node = _run_local_node_id(node)
    changes = {key: value for key, value in arguments.items() if key not in {"run_id", source}}
    return arguments["run_id"], node, changes


def proposal_tool(definition, run_operation, active_head):
    operation = EXPORT_TOOLS.get(definition.tool_id)
    if operation is None:
        return definition

    async def propose(arguments, context):
        run_id, node, changes = export_request(operation, arguments)
        return await run_operation({"operation_id": operation,
            "target": {"run_id": run_id, "node_ref": node},
            "preconditions": {"active_head_run_id": active_head()}, "changes": changes,
            "evidence_refs": [], "expected_effect": ["Create a local downloadable file."], "risks": []}, context)

    return replace(definition, handler=propose, side_effect="proposal")


def bind_export(root, arguments):
    target = arguments["target"]
    try:
        artifact_id, fingerprint = export_source(root, arguments["operation_id"], target["run_id"], target["node_ref"])
    except (OSError, KeyError, ValueError) as exc:
        from .tools import ToolVisibleError

        raise ToolVisibleError(f"EXPORT_SOURCE_UNAVAILABLE: {exc}") from exc
    return {**arguments, "target": {**target, "artifact_id": artifact_id},
            "preconditions": {**arguments["preconditions"], "context_version": "export-v1",
                              "owner_resolution": "single_candidate", "context_fingerprint": fingerprint}}


def write_export(root, operation, run_id, node, options, *, approved_source_fingerprint, approved_artifact_id=None):
    if operation == "export.dataset":
        from ..services.data_export import export_dataset

        exported = export_dataset(root, run_id, node, options, approved_source_fingerprint=approved_source_fingerprint,
                                  approved_artifact_id=approved_artifact_id)
        report = exported["report"]
        outputs = {k: exported[k] for k in ("artifact_id", "filename", "download_url")}
        outputs.update({k: report[k] for k in ("rows", "columns", "renamed")})
        outputs.update(notes=report["notes"][:40], notes_omitted=max(0, len(report["notes"]) - 40))
    elif operation == "export.analysis_script":
        from ..services.script_export import export_analysis_script

        exported = export_analysis_script(root, run_id, node, **options,
                                          approved_source_fingerprint=approved_source_fingerprint)
        outputs = {k: exported[k] for k in ("artifact_id", "filename", "language", "fully_native", "coverage",
                                             "required_packages", "sha256", "bytes")}
        outputs["download_url"] = f"/runs/{run_id}/artifacts/{exported['artifact_id']}"
    else:
        from ..refusals import refuse

        raise refuse(OperationValidationError, "Unknown export operation",
                     decide="Select a registered dataset or script export and review its source.")
    return outputs


def execute_export(root, record):
    from .execution import OperationEffect

    outputs = write_export(root, record.operation_id, record.target["run_id"], record.target["node_ref"],
                           record.changes, approved_source_fingerprint=record.preconditions["context_fingerprint"],
                           approved_artifact_id=record.target.get("artifact_id"))
    return OperationEffect(outputs=outputs, execution={"export_result": outputs},
                           bindings={"artifact_id": outputs["artifact_id"]}, verification={"passed": True})
