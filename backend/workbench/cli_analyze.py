"""`workbench analyze`: every operation of the catalog from the command line.

The same catalog Analyze shows (GET /operations) and the same server-owned
preview / confirm service (POST /operations/run), so a command gives the
results, records and lineage the interface and the Agent give. Parameters are
the operation's JSON spec, inline or @file, which suits do-file style scripts;
`describe` prints the fields and allowed values. Loaded only on first use.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Callable


import typer
import typer.main

from .cli_commands import CommandError


_TERMINAL_FAILURES = {"failed", "stale", "cancelled"}


SourceRun = Annotated[str | None, typer.Option("--run", help="Run holding the source.")]
SourceNode = Annotated[str | None, typer.Option("--node", help="Dataset or model node id.")]
SourceArtifact = Annotated[str | None, typer.Option("--artifact", help="Required for a dataset node.")]
LocalFile = Annotated[Path | None, typer.Option("--file", help="Store a local dataset in this project for review.")]
Upload = Annotated[str | None, typer.Option("--upload", help="SHA256 of an upload in this project.")]
UploadName = Annotated[str | None, typer.Option("--filename", help="Original filename for --upload.")]
Sheet = Annotated[str | None, typer.Option("--sheet", help="Workbook sheet or SQLite table for a file.")]


def _exit_with_operation_error(result: dict[str, Any]) -> None:
    status = result["status"]
    step_error = next((step["error"] for step in result["steps"] if step.get("error")), None)
    message = step_error or (result.get("error") or {}).get("message")
    detail = f": {message}" if message else ""
    typer.echo(f"error: operation {status}{detail}", err=True)
    if status in _TERMINAL_FAILURES:
        typer.echo("To retry, rerun workbench analyze run with a new --request-id, then confirm the new preview.", err=True)
    raise typer.Exit(code=1)


def _endpoint(route):
    from .http.operation_routes import describe_endpoint

    return describe_endpoint(route)


def _find(operation_id: str, *, describe=True, schema=False) -> dict[str, Any]:
    from .services.operation_catalog import operation_guide

    found = operation_guide(operation_id, schema=describe or schema, describe_route=_endpoint if describe else None)
    if found:
        return found[0]
    raise CommandError(f"unknown operation {operation_id!r}; `workbench analyze list` shows them")


def _is_spec_words(spec: str) -> bool:
    return bool(spec.strip()) and spec.lstrip()[:1] not in {"{", "[", "@"}


def _spec_words(spec: str, operation: dict[str, Any]) -> dict[str, Any]:
    """``field=value`` words read with the same typing the Agent's step lines use."""
    from .contracts.common.field_semantics import read_fields, split_fields

    try:
        return read_fields(split_fields(spec), operation.get("spec_schema") or {})
    except ValueError as exc:
        raise CommandError(f"--spec {exc}; `workbench analyze describe {operation['id']}` shows its fields") from exc


def build_analyze_group(json_value: Callable, fail: Callable) -> Any:
    group = typer.Typer(name="analyze")

    @group.callback()
    def analyze() -> None:
        """Run any catalog operation: list, describe, preview with run, then confirm."""

    @group.command("list")
    def list_operations(
        group_name: str | None = typer.Option(None, "--group", help="Only this group (its key or label)."),
        search: str | None = typer.Option(None, "--search", help="Words to look for in titles and descriptions."),
        as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
    ) -> None:
        """The operations, grouped in the order a study moves in."""
        from .services.operation_catalog import operation_guide

        operations = sorted(operation_guide(), key=lambda op: (op.get("group_order", 99), op["name"]))
        if group_name:
            wanted = group_name.lower()
            operations = [op for op in operations if wanted in {str(op.get("group", "")).lower(), str(op.get("group_label", "")).lower()}]
        if search:
            words = search.lower().split()
            operations = [op for op in operations if all(word in f"{op['name']} {op.get('blurb', '')} {op['id']}".lower() for word in words)]
        if as_json:
            typer.echo(json.dumps([{key: op.get(key) for key in ("id", "name", "blurb", "group", "group_label")} | {"runs_here": op["execution"]["kind"] == "workflow"} for op in operations], ensure_ascii=False, indent=2))
            return
        current = None
        for op in operations:
            if op.get("group_label") != current:
                current = op.get("group_label")
                typer.echo(f"\n{current}")
            note = "" if op["execution"]["kind"] == "workflow" else f"  [{op['execution'].get('surface') or op['execution']['kind']}]"
            typer.echo(f"  {op['id']:<44} {op['name']}{note}")

    @group.command("describe")
    def describe(operation_id: str = typer.Argument(help="Operation id, e.g. nonparametric.mann_whitney.")) -> None:
        """Fields, required ones and allowed values of an operation's spec."""
        try:
            op = _find(operation_id)
        except CommandError as exc:
            fail(exc)
            return
        typer.echo(json.dumps({key: op.get(key) for key in ("id", "name", "blurb", "group_label", "summary", "target_requirements", "execution", "spec_schema")}, ensure_ascii=False, indent=2))

    @group.command("run")
    def run(
        operation_id: str = typer.Argument(help="Operation id (see `analyze list`)."),
        project_root: Path = typer.Argument(help="Workbench project directory."),
        run_id: SourceRun = None, node: SourceNode = None, artifact: SourceArtifact = None,
        file: LocalFile = None, upload: Upload = None, filename: UploadName = None, sheet: Sheet = None,
        spec: str = typer.Option("{}", "--spec", help="The operation's parameters as JSON, inline or @file, or as field=value words typed by its spec schema (lists comma-separated, nested fields dotted)."),
        request_id: str | None = typer.Option(None, "--request-id", help="Override the deterministic request id to request a new operation."),
    ) -> None:
        """Preview an operation; confirm the printed plan with `analyze confirm`."""
        from .cli_commands import analysis_target, preview_operation

        try:
            words = _is_spec_words(spec)
            op = _find(operation_id, describe=False, schema=words)
            if op["execution"]["kind"] != "workflow":
                where = op["execution"].get("surface") or "its own view"
                raise CommandError(f"{operation_id} has its own entry ({where}); it is not run through `analyze`")
            parameters = _spec_words(spec, op) if words else json_value(spec, "--spec")
            if not isinstance(parameters, dict):
                raise CommandError("--spec must be a JSON object")
            target = analysis_target(project_root, run_id, node, artifact, file, upload, filename, sheet)
            result = preview_operation(project_root, target, operation_id, parameters, request_id=request_id)
        except Exception as exc:  # noqa: BLE001 - shared command refusal handling
            fail(exc)
            return
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] in _TERMINAL_FAILURES:
            _exit_with_operation_error(result)

    @group.command("research")
    def research(
        project_root: Path = typer.Argument(help="Workbench project directory."),
        run_id: SourceRun = None, node: SourceNode = None, artifact: SourceArtifact = None,
        file: LocalFile = None, upload: Upload = None, filename: UploadName = None, sheet: Sheet = None,
        intent: str = typer.Option(..., "--intent", help="Research design or composition as JSON or @file."),
        request_id: str | None = typer.Option(None, "--request-id", help="Request a new preview with a distinct id."),
    ) -> None:
        """Preview a research design offline. Run the reviewed steps with `analyze confirm`."""
        from .cli_commands import preview_research

        try:
            design = json_value(intent, "--intent", strict=True)
            if not isinstance(design, dict):
                raise CommandError("--intent must be a JSON object")
            result = preview_research(project_root, run_id, node, artifact, design, request_id=request_id,
                                      file=file, upload=upload, filename=filename, sheet=sheet)
        except Exception as exc:
            fail(exc)
            return
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] in _TERMINAL_FAILURES:
            _exit_with_operation_error(result)

    @group.command("confirm")
    def confirm(
        project_root: Path = typer.Argument(help="Workbench project directory."),
        request_id: str = typer.Option(..., "--request-id", help="Request id returned by run."),
        preview_id: str = typer.Option(..., "--preview-id", help="Server preview id."),
        fingerprint: str = typer.Option(..., "--fingerprint", help="Exact server preview fingerprint."),
    ) -> None:
        """Run exactly the previewed plan; the server supplies its target and parameters."""
        from .cli_commands import confirm_data_operation

        try:
            result = confirm_data_operation(project_root, request_id, preview_id, fingerprint)
        except Exception as exc:  # noqa: BLE001
            fail(exc)
            return
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] != "completed":
            _exit_with_operation_error(result)

    return typer.main.get_command(group)
