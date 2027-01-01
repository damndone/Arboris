from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from ...figure_plans import defer_figures
from ..context import ModelingContext, RunEnv
from ...domain import GuardrailIssue, Severity


_V186_FAMILY_TYPES = frozenset(
    {"ordinal_logit", "multinomial_logit", "survival_cox", "quantile_regression"}
)


def _promote_structured_warnings(result, artifact_id, issue_dicts):
    """Expose owner-issued code/message warnings without guessing their family."""
    warnings = result.get("warnings")
    if not isinstance(warnings, list):
        return
    for warning in warnings:
        if not isinstance(warning, dict):
            continue  # Legacy string warnings retain their owner-specific policy.
        code, message = warning.get("code"), warning.get("message")
        if not isinstance(code, str) or not code or not isinstance(message, str) or not message:
            continue
        if any(issue.get("code") == code and issue.get("evidence", {}).get("artifact_id") == artifact_id
               for issue in issue_dicts):
            continue
        issue_dicts.append(GuardrailIssue(Severity.WARNING, code, message, {
            "artifact_id": artifact_id, "model_id": result.get("model_id"),
            "model_type": result.get("model_type"),
        }).to_dict())


def _family_owned_diagnostic(model_type: str, model_id: str) -> dict[str, Any]:
    """Return a typed pointer for families whose diagnostics are not OLS-shaped."""

    return {
        "contract": f"workbench.{model_type}.diagnostics.v1",
        "model_type": model_type,
        "status": "family_owned",
        "source_model_id": model_id,
        "validation": {
            "level": "internal_consistency_only",
            "external_oracle": "not_verified",
        },
    }


def _promote_did_warnings(
    result: dict[str, Any],
    *,
    model_type: str,
    artifact_id: str,
    issue_dicts: list[dict[str, Any]],
) -> None:
    """Expose estimator warnings through the shared diagnostic contract.

    CS/SA-DiD produce their own result artifact during estimation. Keeping the
    raw strings there is useful for detail views, but leaving them there makes
    the diagnostic summary and Agent context falsely look clean. Aggregate by
    stable warning family while retaining every raw warning as evidence.
    """

    raw_warnings = result.get("warnings")
    if not isinstance(raw_warnings, list):
        return
    groups: dict[str, list[str]] = {
        "DID_DYNAMIC_THIN_SUPPORT": [],
        "DID_CELL_OMITTED": [],
        "DID_ESTIMATOR_WARNING": [],
    }
    for warning in raw_warnings:
        text = str(warning)
        lowered = text.lower()
        if "single cohort" in lowered:
            groups["DID_DYNAMIC_THIN_SUPPORT"].append(text)
        elif "omitted" in lowered:
            groups["DID_CELL_OMITTED"].append(text)
        else:
            groups["DID_ESTIMATOR_WARNING"].append(text)

    for code, warnings in groups.items():
        if not warnings:
            continue
        issue_dicts.append(
            GuardrailIssue(
                Severity.WARNING,
                code,
                f"{model_type} diagnostic warning(s): " + " ".join(warnings),
                {
                    "artifact_id": artifact_id,
                    "model_type": model_type,
                    "warnings": warnings,
                },
            ).to_dict()
        )


def _json_safe(obj: Any) -> Any:
    """Recursively coerce an object into JSON-serializable primitives.

    numpy scalars -> ``.item()``; numpy arrays -> nested lists; dicts recurse
    with str keys; list/tuple recurse; python primitives/None pass through.
    Non-finite floats (NaN/Inf) -> ``None``: ``json.dumps`` defaults to
    ``allow_nan=True`` and would emit the bare token ``NaN``/``Infinity``, which
    is invalid JSON and makes the browser's strict ``Response.json()`` throw
    (silently dropping the whole cs_did card). A degenerate honest-DID CI can be
    ``(nan, nan)``; ``None`` renders cleanly as "—" in the frontend.
    Unlike ``graph_store._to_jsonable`` (which RAISES on numpy), this degrades
    numpy types so the supplementary cs_did artifact can be serialized safely.
    """
    if isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, np.ndarray):
        return [_json_safe(x) for x in obj.tolist()]
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(x) for x in obj]
    return obj


class DiagnosticsStage:
    """Compute per-model econometric diagnostics, run the optional prediction
    model, time-series diagnostics, and create diagnostic figures.

    Extracted verbatim from orchestrator._run_workflow (the block running from
    ``_s("diagnostics", "start")`` through the ``visualization`` complete step,
    i.e. up to — but not including — the ``narrative``/reliability block) as
    part of the V1.5.4 engine decomposition. Behavior stays byte-identical.

    Diagnostic-artifact lineage reads ``model_input_ids`` (= the single working
    handle id ``ctx.data.artifact_id``); the goldens lock this — e.g. the
    imputation golden's ``diagnostics_ols_1 -> ["imputed_dataset"]``.
    """

    name = "diagnostics"

    def run(self, ctx: ModelingContext, env: RunEnv) -> ModelingContext:
        # Import workflow-level callables through the orchestrator module so
        # tests that monkeypatch ``orchestrator.<name>`` still intercept them
        # (these were module-level names in the original inline block).
        from ... import orchestrator as _orch
        from ...orchestrator import (
            _PREDICTION_MODEL_TYPES,
            _check_model_validity,
            _diagnostic_family,
            _model_failure_details,
        )
        from ...artifacts import register_artifact, write_json
        from ...domain import GuardrailIssue, Severity
        from ...econometrics.optional_deps import OptionalDependencyNotInstalled
        from ...predictive_research.contracts import ContractError, SamplingSpecV1
        from ...prediction import run_prediction_model_v186

        compute_diagnostics = _orch.compute_diagnostics
        run_time_series_diagnostics = _orch.run_time_series_diagnostics
        create_figures = _orch.create_figures

        run_root = env.run_root

        modeling_frame = ctx.data.frame
        cleaned = ctx.artifacts["_cleaned"]
        normalized_x = ctx.artifacts["_normalized_x"]
        normalized_y = ctx.artifacts["_normalized_y"]
        exposure_col = ctx.exposure_col
        fitted_models = ctx.artifacts["_fitted_models"]
        model_results = ctx.artifacts["_model_results"]
        issue_dicts = ctx.artifacts["_issue_dicts"]
        model_input_ids = ctx.artifacts["_model_input_ids"]
        model_type = ctx.artifacts["_model_type"]
        config = ctx.artifacts["_config"]
        req_pred_type = ctx.artifacts.get("_prediction_model_type") or ""
        req_pred_folds = ctx.artifacts.get("_prediction_cv_folds") or 0
        req_pred_sampling = ctx.artifacts.get("_prediction_sampling_method") or ""
        req_pred_structure = ctx.artifacts.get("_prediction_data_structure")
        req_pred_entity = ctx.artifacts.get("_prediction_entity_column") or ""
        req_pred_group = ctx.artifacts.get("_prediction_group_column") or ""
        req_pred_time = ctx.artifacts.get("_prediction_time_column") or ""
        req_pred_holdout = ctx.artifacts.get("_prediction_final_holdout_fraction")
        req_pred_shuffle = ctx.artifacts.get("_prediction_shuffle")
        req_frequency_weight = str(ctx.artifacts.get("_frequency_weight") or "").strip()
        req_analysis_weight = str(ctx.artifacts.get("_analysis_weight") or "").strip()
        req_sampling_weight = str(ctx.artifacts.get("_sampling_weight") or "").strip()
        routing = ctx.artifacts["_routing"]
        time_candidates = ctx.artifacts["_time_candidates"]

        env.step("diagnostics", "start", "Running regression diagnostics...")
        for artifact_id, packet in model_results:
            _promote_structured_warnings(packet, artifact_id, issue_dicts)
        write_json(run_root / "errors.json", {"issues": issue_dicts})
        did_event_study: dict | None = None  # v1.6.6 V: TWFE event-study figure
        diag_x = [v for v in normalized_x if v != exposure_col] if exposure_col else normalized_x
        exog = modeling_frame[diag_x] if diag_x else pd.DataFrame(index=modeling_frame.index)
        diagnostic_artifacts: dict[str, dict[str, Any]] = {}
        mi_pooling = ctx.artifacts.get("_mi_pooling")
        if mi_pooling or any(result.get("diagnostics_unavailable") for _, result in model_results):
            # A pooled result has no single fit: residuals, influence and the
            # check library's fit checks belong to one imputed dataset each, and
            # showing imputation 1's would present them as the pooled model's.
            for model_id, result in model_results:
                if not mi_pooling and not result.get("diagnostics_unavailable"):
                    continue
                diag = {
                    "model_id": model_id,
                    "model_type": result.get("model_type", "ols"),
                    "status": "unavailable",
                    "reason_code": "MI_DIAGNOSTIC_NOT_POOLED" if mi_pooling else "SURVEY_DIAGNOSTIC_UNAVAILABLE",
                    "residual_diagnostics_withheld": result.get("diagnostics_unavailable") or (
                        f"This result pools m = {mi_pooling['m']} imputed datasets; residual "
                        "diagnostics, collinearity and fit checks describe a single dataset and "
                        "are not reported for the pooled model."
                    ),
                }
                diag_path = run_root / "model_results" / f"diagnostics_{model_id}.json"
                write_json(diag_path, diag)
                register_artifact(
                    run_root, f"diagnostics_{model_id}", diag_path, "model_diagnostic", "econometrics",
                    model_input_ids,
                )
                diagnostic_artifacts[model_id] = diag
        for model_id, fitted in fitted_models.items():
            result_dict = dict(model_results)
            result = result_dict.get(model_id, {})
            fitted_model_type = result.get("model_type", "ols")
            family = _diagnostic_family(result)
            family_owned = fitted_model_type in _V186_FAMILY_TYPES
            diag = (
                _family_owned_diagnostic(fitted_model_type, model_id)
                if family_owned
                else compute_diagnostics(fitted, exog, model_id, model_family=family)
            )
            diag["model_type"] = fitted_model_type
            diag_path = run_root / "model_results" / f"diagnostics_{model_id}.json"
            write_json(diag_path, diag)
            diagnostic_artifacts[model_id] = diag
            # v1.8.10 check library: checks apply by the family's declared
            # traits, and what they find reaches the run's issues.
            from ...checks.reporting import check_issues, run_model_checks

            check_results = run_model_checks(
                run_root,
                model_id=model_id,
                model_type=fitted_model_type,
                fitted=fitted,
                nobs=result.get("nobs") if isinstance(result.get("nobs"), int) else None,
                inputs=model_input_ids,
                facts={"outcome_type": ctx.artifacts.get("_data_detected_y_type")},
            )
            # The report's VIF table shows the check library's design-level
            # GVIF, so it cannot disagree with the issue raised from it.
            gvif = next((item for item in check_results if item["check_id"] == "collinearity.gvif"), None)
            terms = (gvif or {}).get("evidence", {}).get("terms") if gvif else None
            if isinstance(terms, dict):
                diag["vif"] = {term: values.get("gvif_adjusted", 0) ** 2 for term, values in terms.items()}
                diag["vif_basis"] = "collinearity.gvif: VIF, or GVIF^(1/df) for multi-column terms"
                write_json(diag_path, diag)
            # A degenerate fit (perfect fit, separation) makes residual-based
            # diagnostics noise; they are withdrawn with the reason rather
            # than reported beside a check that calls them not applicable.
            withheld = next((item for item in check_results if item.get("suppresses_inference")), None)
            if withheld is not None:
                for key in ("breusch_pagan", "durbin_watson", "jarque_bera", "cooks_distance", "separation", "overdispersion"):
                    diag.pop(key, None)
                diag["residual_diagnostics_withheld"] = withheld["summary"]
                write_json(diag_path, diag)
            issues_from_checks = check_issues(check_results, model_id)
            if issues_from_checks:
                issue_dicts.extend(issues_from_checks)
                write_json(run_root / "errors.json", {"issues": issue_dicts})
            if not family_owned:
                _check_model_validity(diag, model_id, issue_dicts, run_root)
            # Checks can replace GVIF or withdraw residual diagnostics; register
            # the final bytes once, after all owner updates have been written.
            register_artifact(
                run_root, f"diagnostics_{model_id}", diag_path,
                "model_diagnostic", "econometrics", model_input_ids,
            )
            # Separation and overdispersion are reported by the check library
            # (fit.separation, fit.overdispersion), which applies them by
            # trait and with sourced thresholds; the older logit-only and
            # Poisson-only heuristics no longer raise issues of their own.
        env.step("diagnostics", "complete", f"Diagnostics computed for {len(fitted_models)} model(s)")

        if model_type == "iv_2sls":
            from ..iv_diagnostics import build_iv_diagnostics
            iv_fitted = fitted_models.get("iv_2sls_1")
            if iv_fitted is not None:
                n_endog = len(ctx.artifacts.get("_iv_endog") or [])
                n_instr = len(ctx.artifacts.get("_iv_instruments") or [])
                checks_path = run_root / "model_results" / "checks_iv_2sls_1.json"
                strength = None
                if checks_path.is_file():
                    from ...artifacts import read_json as _read_json

                    strength = next(
                        (item for item in _read_json(checks_path).get("checks", [])
                         if item.get("check_id") == "iv.first_stage_strength"),
                        None,
                    )
                iv_diag = build_iv_diagnostics(iv_fitted, n_endog, n_instr, strength)
                iv_diag_path = run_root / "iv_diagnostics.json"
                write_json(iv_diag_path, iv_diag)
                register_artifact(
                    run_root,
                    "iv_diagnostics",
                    iv_diag_path,
                    "model_diagnostic",
                    "econometrics",
                    model_input_ids,
                )

                from ..completion_evidence import publish_completion_evidence
                from ..iv_diagnostics import iv_point_definition

                native = iv_fitted.model
                primary = dict(model_results)['iv_2sls_1']
                definition = iv_point_definition(native)
                publish_completion_evidence(ctx, env, primary, point_definition=definition,
                    retained_positions=np.flatnonzero(native.notnull),
                    diagnostics={'iv': iv_diag}, diagnostic_artifact_ids=['iv_diagnostics'])

        if model_type == "did":
            from ..did_diagnostics import build_did_diagnostics, prepare_did_att

            did_model_id = "did_1"
            did_fitted = fitted_models.get(did_model_id)
            norm = ctx.artifacts.get("_did_normalized")
            if did_fitted is not None and norm is not None:
                from ..panel_diagnostics import panel_evidence

                covariance, cluster = ctx.artifacts.get("_panel_covariance") or ("clustered", None)
                # Finish the consumers of the ATT fit before allocating the event-study fit.
                del fitted_models[did_model_id]
                del fitted  # The diagnostics loop retains its last fit in a local.
                prepared_att = prepare_did_att(did_fitted, norm, cluster=cluster, controls=normalized_x)
                primary = dict(model_results)[did_model_id]
                try:
                    panel, positions, definition = panel_evidence(
                        did_fitted, primary, norm.frame, y=norm.y, x=["_did_D", *normalized_x],
                        entity=norm.entity, time=norm.time, cluster=cluster,
                    )
                    panel.pop("residuals", None)  # Completion publishes the summary only.
                finally:
                    del did_fitted
                    # Preserve the supplementary artifact even if panel evidence fails.
                    try:
                        did_diag = build_did_diagnostics(
                            None, norm, norm.frame, covariance=covariance, cluster_col=cluster,
                            prepared_att=prepared_att,
                        )
                    except Exception as exc:  # noqa: BLE001 - did_1 already exists
                        did_diag = {"available": False, "error": str(exc)}
                    if isinstance(did_diag, dict):
                        did_event_study = did_diag.get("event_study")
                    did_diag_path = run_root / "did_diagnostics.json"
                    write_json(did_diag_path, did_diag)
                    register_artifact(
                        run_root,
                        "did_diagnostics",
                        did_diag_path,
                        "model_diagnostic",
                        "econometrics",
                        model_input_ids,
                    )
                from ..completion_evidence import publish_completion_evidence

                publish_completion_evidence(ctx, env, primary, point_definition=definition,
                    retained_positions=positions, diagnostics={'panel': panel, 'did': did_diag},
                    diagnostic_artifact_ids=['did_diagnostics'])

        if model_type == "cs_did":
            cs_result = ctx.artifacts.get("_cs_did_result")
            if cs_result is not None:
                # Supplementary artifact: the cs_did estimate already ran in
                # estimation. Serialization must not fail the run — degrade.
                try:
                    cs_artifact = _json_safe(cs_result)
                    cs_artifact.setdefault("available", True)
                except Exception as exc:  # noqa: BLE001 - any failure degrades
                    cs_artifact = {"available": False, "error": str(exc)}
                # v1.6.6 V: event-study figure from the dynamic aggregation
                # (event_time/estimate/se already computed analytically).
                if isinstance(cs_result, dict):
                    did_event_study = cs_result.get("aggregations", {}).get("dynamic")
                cs_path = run_root / "cs_did.json"
                write_json(cs_path, cs_artifact)
                register_artifact(
                    run_root,
                    "cs_did",
                    cs_path,
                    "model_diagnostic",
                    "econometrics",
                    model_input_ids,
                )
                _promote_did_warnings(
                    cs_artifact,
                    model_type=model_type,
                    artifact_id="cs_did",
                    issue_dicts=issue_dicts,
                )
                write_json(run_root / "errors.json", {"issues": issue_dicts})

        if model_type == "sa_did":
            sa_result = ctx.artifacts.get("_sa_did_result")
            if sa_result is not None:
                # Supplementary artifact: the sa_did estimate already ran in
                # estimation. Serialization must not fail the run — degrade.
                try:
                    sa_artifact = _json_safe(sa_result)
                    sa_artifact.setdefault("available", True)
                except Exception as exc:  # noqa: BLE001 - any failure degrades
                    sa_artifact = {"available": False, "error": str(exc)}
                if isinstance(sa_result, dict):
                    did_event_study = sa_result.get("aggregations", {}).get("dynamic")
                sa_path = run_root / "sa_did.json"
                write_json(sa_path, sa_artifact)
                register_artifact(
                    run_root,
                    "sa_did",
                    sa_path,
                    "model_diagnostic",
                    "econometrics",
                    model_input_ids,
                )
                _promote_did_warnings(
                    sa_artifact,
                    model_type=model_type,
                    artifact_id="sa_did",
                    issue_dicts=issue_dicts,
                )
                write_json(run_root / "errors.json", {"issues": issue_dicts})

        if model_type == "dcdh":
            dcdh_result = ctx.artifacts.get("_dcdh_result")
            if dcdh_result is not None:
                # Supplementary artifact: the dcdh estimate already ran in
                # estimation. Serialization must not fail the run — degrade.
                try:
                    dcdh_artifact = _json_safe(dcdh_result)
                    dcdh_artifact.setdefault("available", True)
                except Exception as exc:  # noqa: BLE001 - any failure degrades
                    dcdh_artifact = {"available": False, "error": str(exc)}
                if isinstance(dcdh_result, dict):
                    did_event_study = dcdh_result.get("event_study")
                dcdh_path = run_root / "dcdh.json"
                write_json(dcdh_path, dcdh_artifact)
                register_artifact(
                    run_root,
                    "dcdh",
                    dcdh_path,
                    "model_diagnostic",
                    "econometrics",
                    model_input_ids,
                )

        prediction_model_type = (
            model_type
            if model_type in _PREDICTION_MODEL_TYPES
            else req_pred_type
            or (config.prediction_model_type if config.prediction_enabled else "")
        )
        if prediction_model_type:
            prediction_model_id = f"{prediction_model_type}_1"
            submitted = ctx.artifacts.get("_submitted_settings")
            cv_folds = req_pred_folds or config.prediction_cv_folds
            sampling_method = req_pred_sampling or config.prediction_sampling_method
            try:
                imputation_request = ctx.artifacts.get("_imputation_request")
                imputation_method = (
                    imputation_request.get("method")
                    if isinstance(imputation_request, dict)
                    else getattr(config, "imputation_method", "")
                )
                if not req_pred_structure:
                    message = "new prediction runs require an explicit data structure declaration"
                    if submitted:
                        from ...contracts.model.setting_use import prediction_settings

                        names = ", ".join(prediction_settings(submitted)) or "prediction"
                        message = ("Prediction was not run. Specify prediction_data_structure "
                                   f"for your sample or remove these settings ({names}).")
                    raise ContractError("PREDICTION_DATA_STRUCTURE_UNKNOWN", message)
                if sampling_method:
                    raise ContractError(
                        "PREDICTION_SAMPLING_UNSUPPORTED",
                        "legacy sampling methods are not accepted by the v1.8.6 typed prediction protocol",
                    )
                prediction_inputs = (
                    ["cleaned_dataset"]
                    if imputation_method == "mice"
                    else model_input_ids
                )
                run_prediction_model_v186(
                    cleaned if imputation_method == "mice" else modeling_frame,
                    run_root,
                    y=normalized_y,
                    x=normalized_x,
                    model_type=prediction_model_type,
                    model_id=prediction_model_id,
                    final_holdout_fraction=req_pred_holdout if req_pred_holdout is not None else 0.2,
                    cv_folds=cv_folds,
                    shuffle=req_pred_shuffle if req_pred_shuffle is not None else True,
                    random_seed=config.random_seed,
                    data_structure=str(req_pred_structure),
                    entity_column=req_pred_entity or None,
                    group_column=req_pred_group or None,
                    time_column=req_pred_time or None,
                    sampling=SamplingSpecV1(
                        frequency_weight=req_frequency_weight or None,
                        analysis_weight=req_analysis_weight or None,
                        sampling_weight=req_sampling_weight or None,
                    ),
                    inputs=prediction_inputs,
                    graph_recorder=env.recorder,
                    imputation_method=imputation_method or None,
                    imputation_max_iter=getattr(config, "imputation_max_iter", 10),
                    imputation_max_missing_rate=getattr(config, "max_missing_rate", 0.4),
                )
            except OptionalDependencyNotInstalled as dep_exc:
                # Prediction is supplementary; missing optional deps should
                # not block the econometric workflow.  Write a structured
                # issue and continue.
                details = dep_exc.to_issue_details()
                evidence = _model_failure_details(
                    model_type=prediction_model_type,
                    y=normalized_y,
                    x=normalized_x,
                    root_cause=str(dep_exc),
                    step="prediction",
                )
                evidence.update(details["details"])
                issue_dicts.append(GuardrailIssue(
                    Severity.WARNING,
                    "OPTIONAL_DEPENDENCY_MISSING",
                    str(dep_exc),
                    evidence,
                    is_user_action_required=bool(submitted),
                ).to_dict())
                write_json(run_root / "errors.json", {"issues": issue_dicts})
            except ContractError as exc:
                issue_dicts.append(GuardrailIssue(
                    Severity.WARNING,
                    exc.code,
                    str(exc),
                    _model_failure_details(
                        model_type=prediction_model_type,
                        y=normalized_y,
                        x=normalized_x,
                        root_cause=str(exc),
                        step="prediction",
                    ),
                    is_user_action_required=bool(submitted),
                ).to_dict())
                write_json(run_root / "errors.json", {"issues": issue_dicts})
            except ValueError as exc:
                issue_dicts.append(GuardrailIssue(
                    Severity.WARNING,
                    "PREDICTION_FAILED",
                    str(exc),
                    _model_failure_details(
                        model_type=prediction_model_type,
                        y=normalized_y,
                        x=normalized_x,
                        root_cause=str(exc),
                        step="prediction",
                    ),
                    is_user_action_required=bool(submitted),
                ).to_dict())
                write_json(run_root / "errors.json", {"issues": issue_dicts})

        if routing["kind"] == "time_series" and time_candidates:
            diagnostics = run_time_series_diagnostics(
                cleaned, normalized_y, time_candidates[0]
            )
            diagnostics_path = run_root / "model_results" / "time_series_diagnostics.json"
            write_json(diagnostics_path, diagnostics)
            register_artifact(
                run_root,
                "time_series_diagnostics",
                diagnostics_path,
                "model_diagnostic",
                "econometrics",
                ["cleaned_dataset"],
            )

        if env.on_step:
            primary_result = model_results[0][1] if model_results else {}
            r2 = primary_result.get("r_squared") or primary_result.get("pseudo_r2")
            if r2 is not None:
                kind_label = "pseudo-R²" if primary_result.get("pseudo_r2") is not None else "R²"
                env.step("estimation", "complete", f"Model(s) fitted, {kind_label}={r2:.4f}")
            else:
                env.step("estimation", "complete", "Model(s) fitted")

        numeric_columns = [
            str(column)
            for column in cleaned.select_dtypes(include="number").columns
        ]
        figure_options = dict(
            numeric_columns=numeric_columns,
            time_column=time_candidates[0] if time_candidates else None,
            outcome_column=normalized_y if normalized_y in cleaned.columns else None,
            regressors=normalized_x,
            model_type=model_type,
            entity_column=ctx.artifacts.get("_entity_col") or None,
            iv_endog=ctx.artifacts.get("_iv_endog") or None,
            iv_instruments=ctx.artifacts.get("_iv_instruments") or None,
            did_event_study=did_event_study,
            exposure_column=exposure_col or None,
        )
        # Figures are drawn when first read, from the files this run has written (figure_plans).
        env.step("visualization", "start", "Creating figures...")
        if defer_figures(run_root, model_result_ids=[artifact_id for artifact_id, _ in model_results],
                         **figure_options):
            env.step("visualization", "complete", "Figures are drawn when first opened")
        else:
            create_figures(cleaned, run_root, model_results=model_results, **figure_options)
            env.step("visualization", "complete", "Created diagnostic figures")

        ctx.artifacts["_diagnostic_artifacts"] = diagnostic_artifacts
        return ctx
