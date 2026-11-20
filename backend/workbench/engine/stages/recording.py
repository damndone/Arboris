from __future__ import annotations

from typing import Any

from ..context import ModelingContext, RunEnv


def _model_result_payload(primary_result: dict[str, Any]) -> dict[str, Any]:
    """Return the typed model result carried by a persisted result envelope.

    Built-in regression results historically expose ``model_type`` at the
    outer level.  Pack results persist a standard envelope whose authoritative
    type and summary fields live under ``result``.  Lineage must use that
    authoritative payload rather than silently displaying the OLS fallback.
    """

    nested = primary_result.get("result")
    if isinstance(nested, dict) and isinstance(nested.get("model_type"), str):
        return nested
    return primary_result


def _primary_payload_ref(model_id: str, primary_result: dict[str, Any]) -> str:
    """Point each graph model node at its single authoritative result file."""

    if _model_result_payload(primary_result).get("model_type") == "linear_mixed_effects":
        return f"artifacts/model_results/{model_id}.result.json"
    return f"model_results/{model_id}.json"


class RecordingStage:
    """Compute dropped-variable DecisionPoints and record the lineage graph
    nodes (cleaned stage, per-variable nodes, primary model, report).

    Extracted verbatim from orchestrator._run_workflow (the block that runs
    immediately after model estimation: ``primary_type``/``dropped_vars``
    computation through the ``_recorder.record_*`` calls) as part of the
    V1.5.4 engine decomposition. Behavior must stay byte-identical.

    All ``inputs=``/lineage in this block reference the same working modeling
    handle ids (``model_input_ids`` etc.) the original code used; the goldens
    lock these.
    """

    name = "recording"

    def run(self, ctx: ModelingContext, env: RunEnv) -> ModelingContext:
        from ...orchestrator import (
            _check_dropped_variables,
            _model_summary,
            _variable_summary,
        )
        from ... import graph_decision_factory as dpf
        from ...graph_model import Stage

        run_root = env.run_root
        _recorder = env.recorder

        cleaned = ctx.data.frame
        model_results = ctx.artifacts["_model_results"]
        fitted_models = ctx.artifacts["_fitted_models"]
        issue_dicts = ctx.artifacts["_issue_dicts"]
        poisson_x = ctx.artifacts["_poisson_x"]
        normalized_x = ctx.artifacts["_normalized_x"]
        normalized_y = ctx.artifacts["_normalized_y"]
        categorical_vars = ctx.artifacts["_categorical_vars"]
        exposure_col = ctx.exposure_col
        raw_row_count = ctx.artifacts["_raw_row_count"]
        actions = ctx.artifacts["_actions"]
        _missing_values_dp = ctx.artifacts["_missing_values_dp"]
        _categorical_dummy_dps = ctx.artifacts["_categorical_dummy_dps"]
        _coerce_dps = ctx.artifacts["_coerce_dps"]
        _model_type_dp = ctx.artifacts["_model_type_dp"]
        _robust_se_dp = ctx.artifacts["_robust_se_dp"]

        primary_type = (
            _model_result_payload(model_results[0][1]).get("model_type", "ols")
            if model_results
            else "ols"
        )
        drop_check_x = poisson_x if primary_type == "poisson_rate" else normalized_x
        declared_model_variables: set[str] = set()
        if primary_type in {"cs_did", "sa_did"}:
            did_result = ctx.artifacts.get(f"_{primary_type}_result")
            metadata = did_result.get("metadata", {}) if isinstance(did_result, dict) else {}
            declared_model_variables = {
                str(value) for value in metadata.get("covariates", [])
                if isinstance(value, str)
            }
        primary_payload = _model_result_payload(model_results[0][1]) if model_results else {}
        if primary_payload.get("primary_target_id"):
            # A result that publishes one target estimand (the LMM recipe) does
            # not list its other fixed effects; its inference kernel names every
            # term the fit estimated, so absence from the table is not a drop.
            from ..inference_kernels import recorded_inference_kernel

            kernel = recorded_inference_kernel(ctx, model_results[0][0]) or {}
            declared_model_variables |= {str(name) for name in kernel.get("param_names") or []}
        dropped_vars = _check_dropped_variables(
            drop_check_x,
            model_results,
            cleaned,
            issue_dicts,
            run_root,
            categorical_vars=categorical_vars,
            model_declared_variables=declared_model_variables,
        )

        _dropped_dps: dict[str, Any] = {}
        _dropped_reason_display: dict[str, str] = {}
        for entry in dropped_vars:
            _dropped_dps[entry["variable"]] = dpf.variable_silently_dropped(
                variable=entry["variable"],
                drop_reason=entry["reason"],
            )
            _dropped_reason_display[entry["variable"]] = entry["reason_display"]

        # -- Record lineage graph nodes with accumulated DecisionPoints ----------
        _dropped_count = raw_row_count - len(cleaned)
        _recorder.record_stage(
            node_id="stage:cleaned",
            display_label="Cleaned data",
            payload_ref="processed/cleaned_dataset.parquet",
            decision_points=(_missing_values_dp,) if _missing_values_dp else (),
            summary=(
                f"Cleaned: {len(cleaned)} rows ({_dropped_count} dropped)"
                if _dropped_count > 0 else f"Cleaned: {len(cleaned)} rows"
            ),
            stage=Stage.CLEAN,
        )
        _recorder.record_edge(
            edge_id="e:raw-cleaned",
            source_id="stage:raw",
            target_id="stage:cleaned",
            op="clean_frame",
            params={"cleaning_actions_count": len(actions)},
        )

        for var in [normalized_y, *normalized_x]:
            _cat_dp = _categorical_dummy_dps.get(var)
            _coer_dp = _coerce_dps.get(var)
            if _cat_dp is not None and _coer_dp is not None:
                import warnings as _warnings
                _warnings.warn(
                    f"Variable {var!r} has both categorical_dummy and auto_coerce "
                    f"DecisionPoints. Recording both; summary prefers categorical_dummy. "
                    f"This is unexpected — a column should not be both categorical "
                    f"and coerced-to-numeric.",
                    UserWarning, stacklevel=2,
                )
            _dps_for_var = tuple(dp for dp in (_cat_dp, _coer_dp) if dp is not None)
            _recorder.record_variable(
                node_id=f"var:{var}:cleaned",
                display_label=f"{var} (cleaned)",
                parent_stage_id="stage:cleaned",
                decision_points=_dps_for_var,
                summary=_variable_summary(_cat_dp, _coer_dp),
                stage=Stage.TRANSFORM,
            )

        for var_name, dropped_dp in _dropped_dps.items():
            _recorder.record_variable(
                node_id=f"var:{var_name}:dropped",
                display_label=f"{var_name} (dropped)",
                parent_stage_id="stage:cleaned",
                decision_points=(dropped_dp,),
                summary=f"Dropped: {_dropped_reason_display.get(var_name, 'unknown')}",
                stage=Stage.TRANSFORM,
            )

        if model_results:
            primary_model_id = model_results[0][0]
            primary_result = model_results[0][1]
            primary_result_payload = _model_result_payload(primary_result)
            primary_model_type = primary_result_payload.get("model_type", "ols")
            _dps_for_model = tuple(dp for dp in (_model_type_dp, _robust_se_dp) if dp is not None)
            _recorder.record_model(
                node_id=f"model:{primary_model_id}",
                display_label=f"{primary_model_type} (primary)",
                payload_ref=_primary_payload_ref(primary_model_id, primary_result),
                decision_points=_dps_for_model,
                summary=_model_summary(
                    primary_model_type,
                    primary_result_payload,
                    robust_se_dp=_robust_se_dp,
                    exposure_col=exposure_col,
                    fallback_n=len(cleaned),
                ) or f"{primary_model_type} (n={len(cleaned)})",
                stage=Stage.MODEL,
            )
            primary_parent_node_id = ctx.artifacts.get(
                "_primary_model_parent_node_id", "stage:cleaned"
            )
            if not isinstance(primary_parent_node_id, str) or not primary_parent_node_id:
                raise ValueError(
                    "_primary_model_parent_node_id must be a non-empty string"
                )
            _recorder.record_edge(
                edge_id=(
                    "e:cleaned-model-primary"
                    if primary_parent_node_id == "stage:cleaned"
                    else "e:pack-model-primary"
                ),
                source_id=primary_parent_node_id,
                target_id=f"model:{primary_model_id}",
                op=f"{primary_model_type}.fit",
            )

            _recorder.record_report(
                node_id="report:html",
                display_label="HTML report",
                payload_ref="reports/report.html",
                summary="HTML report",
                stage=Stage.REPORT,
            )
            _recorder.record_edge(
                edge_id="e:model-report",
                source_id=f"model:{primary_model_id}",
                target_id="report:html",
                op="render_report",
            )

            # -- v1.6.5 role layer: variables as role-bearing inputs to the model --
            # Additive lineage decoration; it must NEVER fail a run that estimated
            # fine, so the whole block degrades-not-fails (a genuine role conflict
            # surfaces as a skipped decoration here, while derive_roles still fails
            # loudly when called as a pure function / in tests).
            try:
                from ...lineage.role_layer import (
                    RoleAssignment, canonicalize_focal_x, derive_roles,
                )
                from ...lineage.role_inputs_from_ctx import build_resolved_inputs

                if "_focal_x" not in ctx.artifacts:
                    focal_raw = ""
                    try:
                        from ...lineage.run_inputs import read_run_inputs
                        focal_raw = (read_run_inputs(run_root).get("form") or {}).get("focal_x", "")
                    except Exception:
                        focal_raw = ""
                    ctx.artifacts["_focal_x"] = canonicalize_focal_x(focal_raw, normalized_x)

                assignments = derive_roles(build_resolved_inputs(ctx))
                _dropped_cols = {entry["variable"] for entry in dropped_vars}
                if _dropped_cols:
                    assignments = [
                        a if a.column not in _dropped_cols else RoleAssignment(
                            column=a.column, role=a.role, source=a.source,
                            estimator_family=a.estimator_family,
                            estimator_key=a.estimator_key, dropped=True)
                        for a in assignments
                    ]

                primary_model_node = f"model:{primary_model_id}"
                # Record identity nodes for role columns the cleaned-stage block did
                # not already record (the previously-invisible Unit / Time / Treatment
                # / Instruments / Cluster). They attach to stage:cleaned via
                # parent_stage_id, matching the existing variable-node convention.
                for a in assignments:
                    var_id = f"var:{a.column}:cleaned"
                    if var_id not in _recorder._nodes:
                        _recorder.record_variable(
                            node_id=var_id, display_label=a.column,
                            parent_stage_id="stage:cleaned", stage=Stage.TRANSFORM,
                        )
                for a in assignments:
                    _recorder.record_edge(
                        edge_id=f"e:role:{a.column}:{a.role.value}",
                        source_id=f"var:{a.column}:cleaned",
                        target_id=primary_model_node,
                        op=a.edge_op,
                        params={"role": a.role.value, "source": a.source,
                                "estimator_family": a.estimator_family,
                                "dropped": a.dropped},
                    )
            except Exception as _role_exc:  # noqa: BLE001 - decoration must not fail the run
                import warnings as _w
                _w.warn(
                    f"v1.6.5 role layer skipped (degrade-not-fail): {_role_exc!r}",
                    RuntimeWarning, stacklevel=2,
                )

        ctx.primary_type = primary_type
        ctx.artifacts["_dropped_vars"] = dropped_vars

        # 2A.7 bridge: when the incremental cache is active, write node_index.json
        # (graph node_id -> stage-output node_hash). graph.json is untouched
        # (decorate-only) so golden stays 0-drift with the flag off.
        _node_hashes = ctx.artifacts.get("_node_hashes")
        if _node_hashes:
            from ...lineage.node_index import write_node_index
            from ..estimation_identity import model_node_hashes
            write_node_index(
                run_root, model_node_hashes(_node_hashes, ctx.artifacts.get("_model_versions", {})),
                normalized_y=normalized_y, normalized_x=normalized_x,
                model_results=model_results,
                upload_hash=ctx.artifacts.get("_upload_hash", ""),
                extra_entries=ctx.artifacts.get("_pack_node_index_entries"),
            )

        return ctx
