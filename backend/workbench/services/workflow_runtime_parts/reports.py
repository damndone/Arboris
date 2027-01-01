"""Reports service for workflow execution."""

from __future__ import annotations
from pathlib import Path
import base64
import textwrap
from typing import Any, Mapping
from ...artifacts import read_json, register_artifact, write_json
from ...exports import export_pdf, export_xlsx
from ...reporting import render_html_report
from ..workflow import WorkflowDraft, WorkflowExecutionError, WorkflowStepResult


def _reported_model_ids(products, owner, branch, result):
    from ...contracts.model.family import model_family_contract
    from ...contracts.model.result_collection import ResultCollectionError
    from ..model_evidence import grouped_model_members, primary_result_artifact

    run = branch["run_id"]
    spec = owner.spec
    family = model_family_contract(spec["model_family"])
    if not spec.get("by_group"):
        if branch.get("model_id") != family.expected_artifacts[0]:
            raise WorkflowExecutionError(f"Required model {owner.step_id} differs from the approved family.")
        return (primary_result_artifact(family),)
    key = "by_group_collection"
    collection = products.load({"run_id": run, "artifact_id": key})
    if (branch.get("model_id") is not None or key not in branch["artifact_ids"]
            or f"{run}:{key}" not in result.artifact_ids or not collection or collection.artifact_type != "metadata"):
        raise WorkflowExecutionError(f"Required grouped model {owner.step_id} has no verified collection.")
    try:
        return grouped_model_members(collection.payload, collection.inputs, spec)
    except ResultCollectionError as exc:
        raise WorkflowExecutionError(f"Invalid by-group collection for {owner.step_id}: {exc}") from exc


def _required_result_refs(root, draft, previous, required):
    from ..research_history import ResearchProducts

    products = ResearchProducts(root)

    refs = {}
    target_run = draft.target["run_id"]
    steps = {member.step_id: member for member in draft.steps}
    for step_id in required:
        result = previous.get(step_id)
        if result is None:
            completed = sorted(str(step) for step in previous)
            raise WorkflowExecutionError(
                f"Required report step {step_id} has no completed receipt. A report may reference only steps that "
                f"completed in the workflow that carries it: run {step_id} with the report step after it, or drop "
                f"that reference and cite the steps that did complete"
                f" ({', '.join(completed) or 'none'}).")
        for branch in result.payload.get("branches", []):
            run_id = branch["run_id"]
            for artifact_id in _reported_model_ids(products, steps[step_id], branch, result):
                if artifact_id not in branch["artifact_ids"] or f"{run_id}:{artifact_id}" not in result.artifact_ids:
                    raise WorkflowExecutionError(f"Required model {step_id} differs from its artifact receipt.")
                refs[(run_id, artifact_id)] = {"run_id": run_id, "artifact_id": artifact_id, "role": "model",
                                               "step_id": step_id, "branch_id": branch["branch_id"]}
        if steps[step_id].operation_id == "statistical.explore":
            if not result.artifact_ids:
                raise WorkflowExecutionError(f"Required exploration {step_id} has no result receipt.")
            artifact_id = result.artifact_ids[0]
            refs[(target_run, artifact_id)] = {"run_id": target_run, "artifact_id": artifact_id, "role": "descriptive",
                                                "step_id": step_id, "fingerprint": result.result_fingerprint}
        if steps[step_id].operation_id.startswith("test."):
            for artifact_id in result.artifact_ids:
                refs[(target_run, artifact_id)] = {"run_id": target_run, "artifact_id": artifact_id,
                                                   "role": "diagnostic", "step_id": step_id}
    return list(refs.values())


def _report_ids(workflow):
    return [f"workflow_report_collection_{workflow}", *(f"workflow_report_{workflow}_{ext}" for ext in ("html", "pdf", "xlsx"))]


def _collection_inputs(target, collection):
    inputs = []
    if curve := collection.get("specification_curve"):
        inputs.append(curve["artifact_id"])
    if review := collection.get("research_review"):
        inputs.extend(review["local_artifact_inputs"])
    if "result_sources" in collection:
        inputs.append(target["artifact_id"])
        inputs.extend(ref["artifact_id"] for ref in collection["result_sources"] if ref["run_id"] == target["run_id"])
    return inputs


def _report_files(draft, content):
    name = draft.workflow_id
    collection, html, pdf, xlsx = _report_ids(name)
    yield (collection, f"artifacts/statistical_exploration/{name}.json", "report_collection", "report.compose",
           _collection_inputs(draft.target, content))
    yield html, f"reports/{name}.html", "report", "reporting", [collection]
    yield pdf, f"reports/{name}.pdf", "report", "export", [collection]
    yield xlsx, f"exports/{name}.xlsx", "table_export", "export", [collection]
    if curve := content.get("specification_curve"):
        key = f"workflow_specification_curve_{name}"
        base = f"artifacts/specification_curves/{name}"
        yield key, base + ".json", "report_collection", "report.compose", [draft.target["artifact_id"]]
        images = [(key + "_" + ext, base + "." + ext) for ext in ("svg", "png")]
        for i, panel in enumerate(curve["panel_files"]):
            if panel != f"{name}.png":
                if panel != f"{name}.panel-{i}.png":
                    raise ValueError("invalid curve panel")
                images.append((f"{key}_panel_{i}", f"{base}.panel-{i}.png"))
        if key != curve["artifact_id"] or curve["figure_artifact_ids"] != [item[0] for item in images]:
            raise ValueError("invalid curve references")
        for image, path in images:
            yield image, path, "figure", "report.compose", [key]


def report_digest(products, draft, step_id, ids, *, collection=None):
    from ...research_contracts import workflow_fingerprint

    run = draft.target["run_id"]
    def load(key):
        value = products.load({"run_id": run, "artifact_id": key})
        if not value or not value.size_bytes:
            raise ValueError("missing report output")
        return value

    try:
        verify = collection is None
        if verify:
            collection = load(_report_ids(draft.workflow_id)[0]).payload
        if (collection["schema_version"] != "workflow-report-collection.v1"
                or collection["workflow_id"] != draft.workflow_id or collection["status"] != "completed"
                or collection["workflow_plan_fingerprint"] != draft.plan_fingerprint
                or collection["steps"][step_id] != {"status": "completed", "artifact_ids": _report_ids(draft.workflow_id)}):
            raise ValueError("invalid report collection")
        digests = {}
        for key, path, kind, owner, inputs in _report_files(draft, collection):
            row = products.entry(run, key)
            if (row["path"] != path or row["artifact_type"] != kind or row["step"] != owner
                    or row["inputs"] != inputs or verify and row["sha256"] != load(key).sha256):
                raise ValueError("report registration changed")
            digests[key] = row["sha256"]
        if list(digests) != list(ids):
            raise ValueError("incomplete rendering list")
        return workflow_fingerprint(digests).removeprefix("sha256:")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise WorkflowExecutionError("The registered report collection or a rendering changed.") from exc


def _execute_workflow_report(
    root: Path,
    draft: WorkflowDraft,
    previous: Mapping[str, WorkflowStepResult],
    step: Any | None = None,
    *,
    source_rows: int,
) -> WorkflowStepResult:
    run_root = root / "runs" / str(draft.target["run_id"])
    log_path = root / "workbench" / "exploration" / f"{draft.workflow_id}.jsonl"
    events = []
    if log_path.is_file():
        from ...jsonl_store import read_jsonl

        events = read_jsonl(log_path)
    steps = {
        step_id: {
            "status": "completed",
            "artifact_ids": list(result.artifact_ids),
        }
        for step_id, result in previous.items()
    }
    collection_id, html_id, pdf_id, xlsx_id = _report_ids(draft.workflow_id)
    report_step_id = getattr(step, "step_id", None)
    if not isinstance(report_step_id, str) or not report_step_id:
        report_step_id = next(
            (
                candidate.step_id
                for candidate in draft.steps
                if candidate.operation_id == "report.compose"
            ),
            "report.compose",
        )
    steps[report_step_id] = {
        "status": "completed",
        "artifact_ids": [collection_id, html_id, pdf_id, xlsx_id],
    }
    collection = {
        "schema_version": "workflow-report-collection.v1",
        "workflow_id": draft.workflow_id,
        "workflow_plan_fingerprint": draft.plan_fingerprint,
        "status": "completed",
        "source_rows": source_rows,
        "steps": steps,
        "exploration_log": events,
    }
    selected = None
    regression_table = None
    refs = list(step.spec.get("result_refs", [])) if step else []
    if step and not refs:
        refs = _required_result_refs(root, draft, previous, step.spec.get("required_steps", ()))
    from ...postestimation.workflow_steps import REPORT_EFFECTS

    active_dependencies = {}
    for prior_step in draft.steps:
        if (step is None or prior_step.operation_id not in REPORT_EFFECTS
                or prior_step.step_id not in step.depends_on or prior_step.step_id not in step.spec.get("required_steps", ())):
            continue
        result = previous.get(prior_step.step_id)
        if not result or len(result.artifact_ids) != 1 or not result.result_fingerprint:
            raise WorkflowExecutionError("The selected comparison has no completed result receipt.")
        artifact_id = result.artifact_ids[0]
        run_id = draft.target["run_id"]
        active_dependencies[(run_id, artifact_id)] = (
            draft.workflow_id, draft.plan_fingerprint, prior_step.step_id, result.result_fingerprint)
        if not any(ref["run_id"] == run_id and ref["artifact_id"] == artifact_id for ref in refs):
            refs.append({"run_id": run_id, "artifact_id": artifact_id, "role": "diagnostic", "step_id": prior_step.step_id})
    if refs:
        from ..report_sources import collect_report_sources
        from ...report_view_model import build_regression_table, regression_table_export_rows
        selected = collect_report_sources(root, draft.target, refs, active_dependencies=active_dependencies, structured_explorations=True)
        collection['result_sources'] = selected['references']
        regression_table = build_regression_table(selected['models'])
    curve = None
    review, review_table = None, None
    if step is not None and step.spec.get("specification_curve"):
        from ..specification_curves import publish_curve
        curve = publish_curve(root, draft, step.spec["specification_curve"])
        collection["specification_curve"] = curve
    if step is not None and step.spec.get("research_review"):
        from ..report_reviews import collect_review, review_rows
        review = collect_review(root, draft.target, step.spec["research_review"])
        review_table = review_rows(review)
        collection["research_review"] = review
    from ... import analysis_disclosure, analysis_ledger
    from ...repository.operation_records import OperationRecordStore
    record = next((item for item in OperationRecordStore(root / "workbench", create=False).list_records()
                   if item.execution.get("workflow_id") == draft.workflow_id), None)
    proof = record.execution.get("research_specification", {}) if record else {}
    current = []
    for member in draft.steps:
        if member.step_id not in previous or analysis_ledger.step_category(member.operation_id) not in {"model", "inferential", "descriptive", "data_change"}:
            continue
        current.append({"record_id": record.record_id if record else None, "run_id": draft.target["run_id"],
            "step_id": member.step_id, "operation_id": member.operation_id, "status": "completed",
            "question_id": proof.get("question_id"), "specification_status": proof.get("specification_status", "exploratory"),
            "verification": proof.get("verification", "unverified"), "reason": proof.get("reason", "no_pre_execution_evidence"),
            "at": None, "specification_event_id": proof.get("specification_event_id")})
    prior = analysis_disclosure.disclosure(root, draft.target["run_id"])["research_specifications"]
    sections = {key: [row for row in prior[key] if not record or row["record_id"] != record.record_id]
                + [row for row in current if row["specification_status"] == key]
                for key in ("pre_specified", "exploratory")}
    collection["research_specifications"] = sections
    collection_path = run_root / "artifacts" / "statistical_exploration" / f"{draft.workflow_id}.json"
    collection_path.parent.mkdir(parents=True, exist_ok=True)
    if collection_path.exists() and read_json(collection_path) != collection:
        raise WorkflowExecutionError("workflow report collection path is occupied")
    if not collection_path.exists():
        write_json(collection_path, collection)
    register_artifact(run_root, collection_id, collection_path, "report_collection", "report.compose",
                      _collection_inputs(draft.target, collection))
    curve_view = None
    if curve:
        folder = run_root / "artifacts/specification_curves"
        curve_view = {**read_json(folder / f"{draft.workflow_id}.json"),
            "images": ["data:image/png;base64," + base64.b64encode((folder / name).read_bytes()).decode("ascii")
                       for name in curve["panel_files"]]}
    view_model = {
        "title": "Statistical workflow report",
        "facts": [
            f"Steps completed in this workflow, including report generation: {len(steps)}.",
            f"Workflow id: {draft.workflow_id}",
            f"Source rows: {source_rows}",
        ],
        "claims": [],
        "warnings": [],
        "descriptive_stats": [],
        "research_specifications": sections,
        **({"specification_curve": curve_view} if curve_view else {}),
        **({"research_review": review, "research_review_rows": review_table} if review else {}),
    }
    if selected:
        if len(selected['references']) > 24:
            view_model['facts'].append('The completion checker verifies collections with at most 24 result sources.')
        view_model['regression_table'] = regression_table
        view_model['observed_probability_changes'] = selected['observed_probability_changes']
        facts = view_model['facts']
        result_count = len({(ref['run_id'], ref['artifact_id']) for ref in selected['references']})
        facts.append(f'Verified result artifacts cited: {result_count}.')
        facts.append('Selected existing results are source-verified; identification, inference validity and report completeness are not certified by provenance.')
        if selected['models']:
            facts.append('Coefficients retain the native model scale.')
        if any(model.get('hazard_ratios') for _, model in selected['models']):
            facts.append('Cox coefficients are on the log hazard scale.')
        if selected['has_ar_certification']:
            facts.append('AR global certification concerns the confidence-set inversion; instrument validity and sampling coverage remain assumptions.')
        if selected['omitted_diagnostic_fields']:
            facts.append(f"Omitted diagnostic scalar fields: {selected['omitted_diagnostic_fields']}. Refer to the pinned artifacts for complete details.")
        for row in selected['diagnostic_rows']:
            owner = row.get('step_id') or f"{row['run_id']}:{row['artifact_id']}"
            facts.append(f"{owner} / {row['field']}: {row['value']}")
    pdf_view = view_model
    exploration_sheets = {}
    if selected and selected['exploration_tables']:
        tables = selected['exploration_tables']
        view_model['exploration'] = {'tables': tables}
        pdf_rows = []
        index = []
        for number, table in enumerate(tables, 1):
            marginal = table.get("kind") == "margins"
            sheet = f"Marginal effects {number}" if marginal else f"Exploration {number}"
            source = table['source']
            fit = {"model_" + k: v for k, v in table.get("model_source", {}).items()}
            index.append({'Worksheet': sheet, 'Title': table['title'], **source, **fit, 'Notes': ' '.join(table['notes'])})
            pdf_rows.append(f"{table['title']} ({source.get('step_id') or source['artifact_id']})")
            pdf_rows.extend(line for note in table['notes'] for line in textwrap.wrap(note, width=75, break_on_hyphens=False))
            columns = table['columns']
            exploration_sheets[sheet] = []
            for row in table['rows']:
                values = [format(value, ".6g") if marginal and isinstance(value, float) else value for value in row]
                pdf_rows.extend(textwrap.wrap(' | '.join(f"{key}: {value if value is not None else 'Unavailable'}"
                                                        for key, value in zip(columns, values)), width=75, break_on_hyphens=False))
                exploration_sheets[sheet].append({_sheet_text(key): _sheet_text(value) for key, value in zip(columns, row)})
        exploration_sheets['Exploration sources'] = index
        pdf_view = {**view_model, 'descriptive_stats': pdf_rows,
                    'results_heading': "Analysis results" if any(t.get("kind") in ("margins", "tests") for t in tables)
                    else "Descriptive statistics"}
    render_html_report(view_model, run_root, filename=f"{draft.workflow_id}.html", artifact_id=html_id, inputs=[collection_id])
    export_pdf(pdf_view, run_root, filename=f"{draft.workflow_id}.pdf", artifact_id=pdf_id, inputs=[collection_id])
    export_xlsx(
        {
            **sections,
            **exploration_sheets,
            **({'regression_table': regression_table_export_rows(regression_table),
                'diagnostics': selected['diagnostic_rows'], 'result_sources': selected['references']} if selected else {}),
            **({"specification_curve": curve_view["rows"]} if curve_view else {}),
            **({"research_review": review_table} if review else {}),
            "workflow_steps": [
                {
                    "step_id": key,
                    "status": value["status"],
                    "artifact_ids": ", ".join(value["artifact_ids"]),
                }
                for key, value in steps.items()
            ]
        },
        run_root,
        filename=f"{draft.workflow_id}.xlsx",
        artifact_id=xlsx_id,
        inputs=[collection_id],
    )
    from ..research_history import ResearchProducts

    ids = _report_ids(draft.workflow_id) + ([curve["artifact_id"], *curve["figure_artifact_ids"]] if curve else [])
    return WorkflowStepResult(
        artifact_ids=ids, product_sha256=report_digest(ResearchProducts(root), draft, report_step_id, ids, collection=collection),
        row_counts={"steps": len(steps)},
        payload={"collection_id": collection_id},
    )


def _sheet_text(value):
    return "'" + value if isinstance(value, str) and value.startswith("=") else value
