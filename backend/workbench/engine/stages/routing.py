from __future__ import annotations

from ...artifacts import register_artifact, write_json
from ...router import classify_dataset
from ..context import ModelingContext, RunEnv


class RoutingStage:
    """Classify the dataset (cross-section / time-series / panel) and record
    the analysis_router artifact.

    Extracted verbatim from orchestrator._run_workflow (the routing block) as
    part of the V1.5.4 engine decomposition. Behavior must stay byte-identical.
    """

    name = "routing"

    def run(self, ctx: ModelingContext, env: RunEnv) -> ModelingContext:
        # Lazy import to avoid a module-load cycle: orchestrator imports this
        # stage at the top of its module, and _normalized_existing lives there.
        from ...cleaning import cleaned_column
        from ...orchestrator import _normalized_existing

        cleaned = ctx.data.frame
        schema = ctx.artifacts["_schema"]
        run_root = env.run_root

        env.step("routing", "start", "Classifying dataset...")
        time_candidates = _normalized_existing(schema.time_candidates, cleaned)
        id_candidates = _normalized_existing(schema.id_candidates, cleaned)
        entity_col = cleaned_column(ctx.artifacts, ctx.artifacts.get("_entity_col") or "")
        time_col = cleaned_column(ctx.artifacts, ctx.artifacts.get("_time_col") or "")
        declared_entity = entity_col if entity_col and entity_col in cleaned.columns else None
        declared_time = time_col if time_col and time_col in cleaned.columns else None
        if ctx.artifacts.get("_submitted_settings"):
            ctx.artifacts["_missing_roles"] = [
                key for key, found in (("entity_col", declared_entity), ("time_col", declared_time))
                if ctx.artifacts.get("_" + key) and not found
            ]
        if declared_entity:
            id_candidates = [declared_entity]
        if declared_time:
            time_candidates = [declared_time]
        routing = classify_dataset(cleaned, id_candidates, time_candidates)
        env.step("routing", "complete", f"Classified as {routing['kind']}")
        routing_path = run_root / "staged" / "analysis_router.json"
        write_json(routing_path, routing)
        register_artifact(
            run_root,
            "analysis_router",
            routing_path,
            "metadata",
            "analysis_router",
            ["data_profile"],
        )

        ctx.artifacts["_routing"] = routing
        ctx.artifacts["_time_candidates"] = time_candidates
        ctx.artifacts["_id_candidates"] = id_candidates
        # Panel fixed effects follow the declaration: once either panel column
        # is declared, an undeclared one adds no effects (an entity-only request
        # used to get the detected time column's effects too, so one-way and
        # two-way fits came out identical). With neither declared, detection
        # still supplies both, as before.
        if declared_entity or declared_time:
            ctx.artifacts["_panel_effect_columns"] = (declared_entity, declared_time)
        else:
            ctx.artifacts["_panel_effect_columns"] = (
                id_candidates[0] if id_candidates else None, time_candidates[0] if time_candidates else None)
        return ctx
