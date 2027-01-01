"""Static descriptors of the Agent's context tools: ids, schemas, budgets and descriptions.

Handlers stay in registration.py; this module only holds what the model reads.
"""

from __future__ import annotations

from typing import Any

from ...research_specifications import EXPORTS


DATA_SCHEMA_BUDGET = 8192


def _reader(tool_id, schema, *, scope=("project", "chain"), max_output_budget=8192, description=None):
    spec = dict(tool_id=tool_id, version="v1", input_schema=schema, side_effect="none",
                scope_requirements=scope, max_output_budget=max_output_budget)
    if description is not None:
        spec["description"] = description
    return spec


def _address():
    return {key: {"type": "string"} for key in ("request_id", "run_id", "node_id", "active_head_run_id")}


def _node_reader(tool_id, **options):
    return _reader(tool_id, _fields(_address(), ["run_id", "node_id"]), **options)


def _names(limit: int, width: int):
    return {"type": "array", "minItems": 1, "maxItems": limit, "uniqueItems": True,
            "items": _text(width)}


def _coefficient_reader(scope: tuple[str, ...]):
    return dict(
        tool_id="inspect_project_model_coefficients",
        description="Read named terms for one or multiple saved runs together, with source IDs, sample sizes, "
                    "coefficients, intervals and model-bound IV diagnostics.",
        version="v1",
        input_schema=_fields({"run_ids": _names(16, 200), "terms": _names(16, 300)}),
        side_effect="none", scope_requirements=scope, max_output_budget=8192,
    )


def _fields(properties, required=None):
    return {"type": "object", "required": list(properties) if required is None else required, "properties": properties,
            "additionalProperties": False}


def _text(limit: int):
    return {"type": "string", "minLength": 1, "maxLength": limit}


def _project_requests(**fields):
    return {"type": "array", "minItems": 1, "maxItems": 4, "items": _fields({"run_id": _text(200), **fields})}


def _project_reader(tool_id: str, properties, *, description: str | None = None):
    return _reader(tool_id, _fields(properties), scope=("project",), description=description)


def _export_specs(disabled):
    from ..export_operations import EXPORT_TOOLS

    budgets = {"export_analysis_script": 16384, "export_dataset": 8192}
    return {
        name: dict(tool_id=name, version="v1", input_schema=EXPORTS[operation].schema(include_source=True),
                   side_effect="artifact", scope_requirements=("project", "chain"), max_output_budget=budget,
                   description=EXPORTS[operation].description)
        for name, budget in budgets.items() if (operation := EXPORT_TOOLS[name]) not in disabled
    }


def _source_specs():
    return {
        "list_project_datasets": _reader(
            "list_project_datasets",
            {"type": "object", "properties": {"detail_for": {"type": "array", "maxItems": 8,
                "items": _fields({"run_id": _text(200), "node_id": _text(300)})}}, "additionalProperties": False},
            max_output_budget=16384,
            description="List real graph-backed dataset run/node/artifact identities. "
                "Use detail_for for at most eight datasets when dtype, unique-count, "
                "and nonzero missing-rate facts are needed.",
        ),
        "inspect_data_schema": _node_reader(
            "inspect_data_schema",
            max_output_budget=DATA_SCHEMA_BUDGET,
        ),
    }


def _workflow_specs():
    return {
        "inspect_completed_operations": _node_reader("inspect_completed_operations"),
        "inspect_notebook_workflow_results": _node_reader("inspect_notebook_workflow_results"),
        "inspect_operation_artifact": _reader(
            "inspect_operation_artifact", _fields({
                "request_id": {"type": "string"},
                "run_id": {"type": "string", "description": "Optional: taken from the operation record."},
                "node_id": {"type": "string", "description": "Optional: taken from the operation record."},
                "active_head_run_id": {"type": "string"},
                "operation_record_id": {
                    "type": "string",
                    "description": "Needed only when more than one operation of this conversation declares "
                                   "artifact_id."},
                "artifact_id": {"type": "string", "minLength": 1},
                "select": {
                    "type": "object",
                    "description": "Read only the list items whose field equals one of values, such as "
                                   "{field: node, values: [GUADAGNI]}; use it when items were omitted for room.",
                    "required": ["field", "values"],
                    "properties": {
                        "field": {"type": "string", "minLength": 1},
                        "values": {"type": "array", "minItems": 1, "maxItems": 16,
                                   "items": {"type": ["string", "number"]}},
                    },
                    "additionalProperties": False,
                },
            }, ["artifact_id"]),
        ),
        "inspect_analysis_loop_context": _reader(
            "inspect_analysis_loop_context", _fields({
                "scope": {"type": "string", "enum": ["inspect", "plan", "validation", "compare"]},
                "source_context": {"type": "object", "additionalProperties": True},
                "plan_diff": {"type": "object"},
                "validation_packet": {"type": "object"},
                "compare_packet": {"type": "object"},
            }, ["scope", "source_context"]),
        ),
        "submit_analysis_loop_intent": _reader(
            "submit_analysis_loop_intent", _fields({"intent": {"type": "object", "additionalProperties": True}}),
        ),
    }


def _contract_specs(top_level_operation_ids):
    return {
        "inspect_node_context": _node_reader("inspect_node_context"),
        "inspect_operation_contract": _reader(
            "inspect_operation_contract", _fields({
                **_address(),
                "operation_id": {
                    "type": "string",
                    "enum": top_level_operation_ids,
                },
                "operation_version": {"type": "string"},
                "include_data_schema": {
                    "type": "boolean",
                    "description": "Also read inspect_data_schema for this target if column facts are missing.",
                },
                "research_capability": {
                    "type": "string", "minLength": 1,
                    "description": "operation.multi_step only. One intent design, step ID or model.<family>. Omit step_operation_ids.",
                },
                "step_operation_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 12,
                    "description": (
                        "operation.multi_step only: the step operations you will use. Their full "
                        "specifications are returned; without this you get a one-line index of every step."
                    ),
                },
            }, ["run_id", "node_id", "operation_id"]),
            max_output_budget=65536,
            description="Read the schema before constructing a proposal. Always supply run_id, node_id and "
                        "operation_id. For workflow specs set operation_id to operation.multi_step and list the "
                        "desired steps in step_operation_ids.",
        ),
    }


def _result_specs():
    return {
        "inspect_diagnostics": _node_reader("inspect_diagnostics"),
        "inspect_design_advisories": _node_reader(
            "inspect_design_advisories",
            description="Read what this run assumed and could not verify: measurement "
                "levels that were never declared (an integer rating analysed as "
                "a count) -- split into `measurement_advisories`, which the "
                "evidence supports declaring, and `measurement_uncertain`, "
                "which you must ask about rather than declare. Also columns "
                "that look like an undeclared sampling design, "
                "the design effect and effective sample size, and extreme "
                "sampling weights. Every figure here was computed by the engine "
                "-- quote these values rather than deriving your own, and present "
                "them as observations and questions, never as a verdict on the "
                "user's conclusions.",
        ),
        "inspect_statistical_evidence": _node_reader(
            "inspect_statistical_evidence",
            description="Read the run's statistical evidence packet: ANOVA post-hoc "
                "comparisons with their correction method (Tukey, Bonferroni), "
                "Cohen's d, eta squared, omega squared, and the Levene, Bartlett "
                "and Shapiro-Wilk assumption checks. Call this for any question "
                "about statistical tests, effect sizes, post-hoc multiple "
                "comparisons or assumption checks on a completed run.",
        ),
        "inspect_result_summary": _node_reader(
            "inspect_result_summary",
            description="Read the persisted result summary for one model node: model "
                "identity, fit metrics, coefficient rows, the regression table, "
                "model-family evidence, and the run's statistical evidence packet "
                "(ANOVA post-hoc comparisons and their correction method, Cohen's d, "
                "eta squared, omega squared, Levene, Bartlett and Shapiro-Wilk). "
                "Use this whenever the question is about statistical tests, effect "
                "sizes, post-hoc comparisons or assumption checks for a completed run.",
        ),
    }


def _artifact_specs():
    return {
        "inspect_time_series_summary": _node_reader(
            "inspect_time_series_summary",
            max_output_budget=12288,
        ),
        "inspect_repeated_measures_recipe": _node_reader("inspect_repeated_measures_recipe"),
        "inspect_artifact_preview": _node_reader("inspect_artifact_preview"),
    }


def chain_tool_specs(*, top_level_operation_ids: list[str], scope="chain", disabled_exports=()):
    """Build only the enabled descriptors that supplement the current scope."""
    if scope not in {"project", "focused", "chain"}:
        raise ValueError("Invalid tool scope")
    specs = {} if scope == "project" else _export_specs(disabled_exports)
    specs.update(_source_specs())
    if scope != "project":
        specs.update(_workflow_specs())
    specs.update(_contract_specs(top_level_operation_ids))
    if scope != "project":
        specs.update(_result_specs())
        if scope == "chain":
            specs["inspect_project_model_coefficients"] = _coefficient_reader(("project", "chain"))
        specs.update(_artifact_specs())
    return specs


def global_tool_specs() -> dict[str, dict[str, Any]]:
    """Static fields of each global tool, by tool id, in list order."""
    return {
        "inspect_project_model_coefficients": _coefficient_reader(("project",)),
        "inspect_project_dataset_schema": _project_reader("inspect_project_dataset_schema", {"run_id": _text(200)}),
        "inspect_project_numeric_summary": _project_reader(
            "inspect_project_numeric_summary", {"run_id": _text(200), "columns": _names(8, 300)}
        ),
        "inspect_project_model_figure_evidence": _project_reader(
            "inspect_project_model_figure_evidence", {"figures": _project_requests(artifact_id=_text(300))},
            description="Read the numbers a saved figure was drawn from, such as histograms, a "
                "correlation heatmap, a coefficient plot, or residual and QQ plots. "
                "numeric_source_incomplete marks a figure whose numbers were cut to fit.",
        ),
        "inspect_project_linear_interaction_effects": _project_reader(
            "inspect_project_linear_interaction_effects",
            {"effects": _project_requests(focal_term=_text(300), interaction_term=_text(300), moderator_column=_text(300))},
        ),
        "inspect_project_coefficient_transforms": _project_reader(
            "inspect_project_coefficient_transforms",
            {"transforms": _project_requests(term=_text(300), transform={"type": "string", "enum": ["scale_0_01", "expm1_percent"]})},
        ),
        "inspect_project_notebook_workflow_results": _project_reader(
            "inspect_project_notebook_workflow_results", {"run_ids": _names(16, 200)}
        ),
        "inspect_project_statistical_evidence": _project_reader(
            "inspect_project_statistical_evidence", {"run_ids": _names(16, 200)},
            description="Read the persisted statistical evidence packet for the named runs: "
                "ANOVA post-hoc multiple comparisons with their correction method "
                "(Tukey, Bonferroni), Cohen's d, eta squared, omega squared, and the "
                "Levene, Bartlett and Shapiro-Wilk assumption checks. Call this for "
                "any question about statistical tests, effect sizes, post-hoc "
                "comparisons or assumption checks — these are produced by every "
                "ordinary run and do not require a Notebook workflow receipt.",
        ),
    }
