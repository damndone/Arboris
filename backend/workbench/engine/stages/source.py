from __future__ import annotations

from pathlib import Path

from ...graph_model import Stage as DomainStage
from ...ingestion import ingest_files
from ...metadata import infer_schema
from ..context import DataHandle, ModelingContext, RunEnv


class SourceStage:
    """Ingest input files, infer schema, and record the raw-input graph node.

    Extracted verbatim from orchestrator._run_workflow (the ~396-412 block) as
    the first stage of the V1.5.4 engine decomposition. Behavior must stay
    byte-identical.
    """

    name = "source"

    def run(self, ctx: ModelingContext, env: RunEnv) -> ModelingContext:
        input_files = ctx.artifacts["_input_files"]
        config = ctx.artifacts["_config"]
        sheet_name = ctx.artifacts["_sheet_name"]
        transpose = ctx.artifacts["_transpose"]
        if sheet_name and ctx.artifacts.get("_submitted_settings"):
            from ...tabular_io import MULTI_TABLE_SUFFIXES
            if any(Path(path).suffix.lower() not in MULTI_TABLE_SUFFIXES for path in input_files):
                raise ValueError("sheet_name requires an Excel workbook or SQLite database. Clear it for this file.")

        env.step("ingestion", "start", "Ingesting files...")
        from ...contracts.model.result_versions import fit_policy
        from ..packs.builtin_declarations import literal_input

        frames = ingest_files(
            [Path(path) for path in input_files],
            env.run_root,
            config,
            sheet_name,
            transpose,
            expected_upload_sha=ctx.artifacts.get("_upload_hash") or None,
            **literal_input(ctx.requested_model_type, ctx.artifacts.get("_model_options"), fit_policy()),
        )
        env.step("ingestion", "complete", f"Ingested {len(frames)} file(s)")

        labels = ctx.artifacts.get("_labels", {})
        declared_missing = (
            labels.get("user_missing_values") if isinstance(labels, dict) else None
        )
        if declared_missing:
            from ...artifacts import write_json
            from ...user_missing import apply_user_missing

            records = []
            for key, source_frame in list(frames.items()):
                converted_frame, record = apply_user_missing(source_frame, declared_missing)
                converted_frame.attrs.update(source_frame.attrs)
                frames[key] = converted_frame
                records.append(record)
            applied = records[0] if len(records) == 1 else {"schema_version": 1, "files": records}
            write_json(env.run_root / "measurement" / "user_missing.json", applied)
            ctx.artifacts["_user_missing_applied"] = applied

        env.step("schema", "start", "Inferring schema...")
        schema = infer_schema("dataset_1", frames, env.run_root)
        env.step(
            "schema", "complete", f"Inferred schema with {len(schema.columns)} columns"
        )
        frame = next(iter(frames.values()))
        labels = ctx.artifacts.get("_labels", {})
        if isinstance(labels, dict):
            variable_labels = labels.get("variable_labels", {})
            value_labels = labels.get("value_labels", {})
            for source_frame in frames.values():
                source_frame.attrs["variable_labels"] = dict(variable_labels)
                source_frame.attrs["value_labels"] = {
                    str(column): dict(mapping)
                    for column, mapping in value_labels.items()
                }
        raw_row_count = len(frame)
        raw_col_count = len(frame.columns)
        env.recorder.record_stage(
            node_id="stage:raw",
            display_label="Raw input data",
            payload_ref=None,
            summary=f"Raw: {raw_row_count} rows × {raw_col_count} cols",
            stage=DomainStage.SOURCE,
        )

        ctx = ctx.with_data(
            DataHandle.of(
                frame,
                artifact_id="raw",
                provenance=tuple(f"raw_{p.name}" for p in input_files),
            )
        )
        ctx.artifacts["_frames"] = frames
        ctx.artifacts["_schema"] = schema
        ctx.artifacts["_raw_row_count"] = raw_row_count
        ctx.artifacts["_raw_col_count"] = raw_col_count
        return ctx
