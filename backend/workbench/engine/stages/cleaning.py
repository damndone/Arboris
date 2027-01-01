from __future__ import annotations

from contextlib import suppress

from ...artifacts import register_artifact, write_json
from ...cleaning import clean_frame, cleaned_column, numbers_to_fit
from ..context import DataHandle, ModelingContext, RunEnv


class CleaningStage:
    """Clean the raw frame and promote the result to a DataHandle.

    Extracted verbatim from orchestrator._run_workflow (the cleaning block) as
    part of the V1.5.4 engine decomposition. Behavior must stay byte-identical.
    """

    name = "cleaning"

    def run(self, ctx: ModelingContext, env: RunEnv) -> ModelingContext:
        frame = ctx.data.frame
        schema = ctx.artifacts["_schema"]
        input_files = ctx.artifacts["_input_files"]
        run_root = env.run_root

        env.step("cleaning", "start", "Cleaning data...")
        cleaned, actions = clean_frame(frame, list(schema.time_candidates))
        labels = ctx.artifacts.get("_labels", {})
        if isinstance(labels, dict):
            cleaned.attrs["variable_labels"] = dict(labels.get("variable_labels", {}))
            cleaned.attrs["value_labels"] = {
                str(column): dict(mapping)
                for column, mapping in labels.get("value_labels", {}).items()
            }
        env.step("cleaning", "complete", f"Applied {len(actions)} cleaning actions")
        raw_inputs = [f"raw_{path.name}" for path in input_files]
        cleaning_path = run_root / "processed" / "cleaning_actions.json"
        write_json(cleaning_path, {"actions": actions})
        register_artifact(
            run_root,
            "cleaning_actions",
            cleaning_path,
            "metadata",
            "cleaning",
            raw_inputs,
        )
        cleaned_path = run_root / "processed" / "cleaned_dataset.parquet"
        cleaned.to_parquet(cleaned_path, index=False)
        register_artifact(
            run_root,
            "cleaned_dataset",
            cleaned_path,
            "processed_data",
            "cleaning",
            raw_inputs,
        )

        measured = []
        for name in (ctx.y_col, *ctx.x_cols, *(ctx.artifacts.get("_iv_endog") or ()), *(ctx.artifacts.get("_iv_instruments") or ())):
            with suppress(ValueError):
                measured.append(cleaned_column({"_actions": actions}, name))
        attributes = dict(cleaned.attrs)
        cleaned = numbers_to_fit(cleaned, measured)
        cleaned.attrs.update(attributes)
        ctx = ctx.with_data(
            DataHandle.of(
                cleaned,
                artifact_id="cleaned_dataset",
                provenance=tuple(raw_inputs),
            )
        )
        ctx.artifacts["_actions"] = actions
        for role in ("_iv_endog", "_iv_instruments"):
            if ctx.artifacts.get(role):
                ctx.artifacts[role] = [cleaned_column(ctx.artifacts, column) for column in ctx.artifacts[role]]
        for role in ("_did_cohort_col", "_did_treat_col", "_did_post_col", "_did_status_col",
                     "_dcdh_treatment_col", "_cs_cluster_var"):
            if ctx.artifacts.get(role):
                ctx.artifacts[role] = cleaned_column(ctx.artifacts, ctx.artifacts[role])
        ctx.artifacts["_raw_inputs"] = raw_inputs
        # Stash the cleaned frame separately so post-imputation stages
        # (diagnostics, reliability, report) can read it even after
        # ImputationStage swaps ``ctx.data`` to the imputed handle.
        ctx.artifacts["_cleaned"] = cleaned
        return ctx
