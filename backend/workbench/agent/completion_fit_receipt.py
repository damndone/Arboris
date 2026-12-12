"""Focused estimates verified against a human-confirmed workflow and its registered products."""
from __future__ import annotations

import math
import re

from .initial_plan_facts import _DID_ACTION, _DID_METHOD, two_by_two_did_request
from .context_compiler import read_completion_dataset_source, registered_artifact_records
from .plan_criteria import _human_confirmation, _validated_record
from .playbook_chains import fit_reference
from .task_requirements import FULL_ANALYSIS


_DESIGN = "two_group_two_period"
_ID = r"`?([^\W\d]\w*)`?"
_FORMULA = re.compile(rf"(?:please\s+)?(?:fit|estimate|run)\s+(?:an?\s+)?(?:OLS|ordinary least squares)"
                      rf"(?:\s+(?:model|regression))?\s*[:：]?\s*{_ID}\s*~\s*{_ID}"
                      rf"|(?:请)?(?:用|使用|采用)?(?:普通最小二乘(?:法)?|OLS)(?:回归)?(?:估计|拟合)\s*{_ID}\s*~\s*{_ID}", re.I)
_EXTRA = re.compile(r"\b(?:also|additionally|as well as|confidence|intervals?|uncertainty|weighted|weights?|adjusted|"
                    r"controlling|controls? for|restricted to|only among|conditional on|stratify|stratified|"
                    r"median|significance|significant|p[- ]?values?|standard errors?|robust|bootstrap|diagnos\w*|"
                    r"residuals?|plot|chart|graph|export|report file|sensitivity|heterogeneity|parallel trends|"
                    r"OLS|2SLS|ATT|ATE|ATC|clustered)\b|同时|另外|并且|并(?:估计|计算|检验|展示|报告|给出)|"
                    r"置信|区间|标准误|加权|控制变量|稳健|中位数|画图|绘图|导出|诊断|残差|显著性|异质性|平行趋势", re.I)
_DATA_CONTEXT = re.compile(r"^(?:(?:the|this|our|a|these|those|each|both|one|two)\s+)?"
                           r"(?:data(?:set)?|file|csv|sample|survey|study|variables?|columns?|observations?|groups?|"
                           r"cities|periods?|units?|records?)\b|^(?:数据|样本|变量|两组|两期|研究|其中)", re.I)
_NEW_ACTION = re.compile(r"(?:\b(?:and|then|also)\s+(?:please\s+)?(?:calculate|derive|estimate|find|show|"
                         r"explain|write|give|compare|evaluate|determine|check|create|produce|run|fit|test|analy[sz]e)"
                         r"\b|[?？].+|(?:以及|并)(?:比较|分析|解释|验证|列出|生成))", re.I)


def _request(text):
    from .request_question_text import focused_clauses

    if not isinstance(text, str) or len(text) > 16000 or not re.search(r"OLS|least squares|最小二乘|DiD|difference|差分|双差", text, re.I):
        return None
    clauses = [s.strip(" .?!。！？;；") for s in focused_clauses(text)]
    if len(clauses) == 1 and (m := _FORMULA.fullmatch(clauses[0])):
        y, x = (v for v in m.groups() if v is not None)
        return ("ols", y, x) if y != x else None
    if not two_by_two_did_request(text) or FULL_ANALYSIS.search(text):
        return None
    asks = [c for c in clauses if _DID_METHOD.search(c) and _DID_ACTION.search(c)]
    if len(asks) != 1 or _EXTRA.search(" ".join(clauses)) or any(_NEW_ACTION.search(c) for c in clauses):
        return None
    point = asks[0]
    if not re.search(r"effect|impact|change|increase|decrease|difference|estimate|fit|calculate|compute|DiD|双重差分|双差", point, re.I):
        return None
    for clause in clauses:
        if clause == point or _DATA_CONTEXT.search(clause):
            continue
        if not re.search(r"\b(?:is|are|denotes?|refers?|means?|marks?|indicates?|equals?)\b|(?:表示|代表|为|是)", clause, re.I):
            return None
        if re.match(r"^(?:please|what|how|why|show|find|calculate|use|do|write|explain|give|"
                    r"determine|compare|test|estimate|fit|restrict|exclude|include)\b|^(?:请|计算|估计|比较|检验)", clause, re.I):
            return None
    return (_DESIGN, point, None)


def _roles_match(point, design):
    named = re.findall(r"(?:\b(?:effect|impact|estimate|contrast)\s+(?:on|for)|(?:因变量|结局变量)\s*(?:为|是|=|：))"
                       r"\s*`?([a-zA-Z_]\w*)`?(?=\s*(?:$|[,，。！？]))", point, re.I)
    if named and any(name != design["outcome"] for name in named):
        return False
    phrase = re.search(r"\b(?:change|increase|decrease|difference|effect|impact)\s+(?:in|on)\s+(.+?)"
                       r"(?=\s+(?:by|using|under|after|before|per|between|from|in|for|among)\b|[,;]|$)", point, re.I)
    if phrase:
        outcome = re.escape(design["outcome"])
        if not re.search(rf"(?<!\w){outcome}(?!\w)", phrase[1], re.I):
            return False
        if re.search(r"\b(?:and|or|versus|vs)\b|[+&/]", phrase[1], re.I):
            return False
    for role, value in re.findall(r"\b(outcome|group|period|control|treated|pre|post)\s*=\s*`?([\w.-]+)", point, re.I):
        if str(design.get(role.lower())) != value:
            return False
    return True


def _partial(reason, step):
    return {"missing": ["question:fit_" + reason], "evidence": {}, "next_step": step}


def _numeric(value):
    return type(value) in (float, int) and math.isfinite(value)


class _Registered:
    """Follow registered identities only; observation files and full model row arrays stay unopened."""
    def __init__(self, products):
        self.products = products
        self.indices = {}

    def entry(self, run_id, artifact_id):
        run = self.products.runs / run_id
        if run.parent != self.products.runs or run != run.resolve():
            raise ValueError("invalid registered run")
        if run_id not in self.indices:
            index = {}
            for item in registered_artifact_records(run):
                key = item.get("artifact_id")
                index[key] = None if key in index else item
            self.indices[run_id] = index
        value = self.indices[run_id][artifact_id]
        path = run / value["path"]
        if (not path.is_relative_to(run) or path.resolve() != path or not path.is_file()
                or not re.fullmatch("[0-9a-f]{64}", value["sha256"])):
            raise ValueError("invalid registered artifact")
        return value

    def small_json(self, ref, kind):
        item = self.entry(ref["run_id"], ref["artifact_id"])
        path = self.products.runs / ref["run_id"] / item["path"]
        if item["artifact_type"] != kind or path.suffix != ".json" or path.stat().st_size > 1_000_000:
            return None
        return self.products.load(ref)


def _cells(registry, source, design, states):
    cells, refs = [], []
    for period in ("pre", "post"):
        state = states[period]
        ref = {"run_id": source["run_id"], "artifact_id": f"statistical_exploration_{str(state['result_fingerprint'])[:24]}"}
        artifact = registry.small_json(ref, "statistical_exploration")
        if (ref["artifact_id"] not in state["artifact_ids"] or not artifact or
                artifact.artifact_type != "statistical_exploration"):
            return None
        data = artifact.payload
        spec, result = data["spec"], data["result"]
        if (data["fingerprint"] != state["result_fingerprint"] or spec["operation"] != "summarize"
                or data["source_sha256"] != source["sha256"] or data["source_artifact_id"] != source["artifact_id"]
                or spec["selected_columns"] != [design["outcome"]]
                or spec["filters"] != [{"column": design["period"], "operator": "eq", "value": design[period]}]
                or spec["options"] != {"group_by": design["group"], "group_values": [design["control"], design["treated"]]}
                or len(result["groups"]) != 2):
            return None
        groups = {group["value"]: group["variables"][design["outcome"]] for group in result["groups"]}
        for role in ("control", "treated"):
            value = groups[design[role]]
            if not _numeric(value["mean"]) or type(value["obs"]) is not int or value["obs"] <= 0:
                return None
            cells.append({"period": period, "group": role, "mean": value["mean"], "n": value["obs"]})
        refs.append({**ref, "sha256": artifact.sha256})
    return cells, refs


def _delivered_design(entry, record, intents):
    card = entry.payload["proposal"]
    design, source, ref = intents[(entry.idempotency or {})["key"]]
    if (entry.idempotency.get("stage") != "operation_proposal" or card["fingerprint"] != record.proposal_fingerprint
            or card["command_id"] != record.command_id or card["proposal_id"] != record.proposal_id
            or {**record.target, "sha256": record.preconditions["source_artifact_fingerprint"]} != source):
        return None
    address = {"target": {k: source[k] for k in ("run_id", "node_ref")},
               "preconditions": {k: record.preconditions[k] for k in
                                 ("active_head_run_id", "context_version", "context_fingerprint", "owner_resolution")}}
    if fit_reference(session_id=entry.session_id, command_id=record.command_id, source=source,
                     inspected_address=address, playbook_id=_DESIGN) == ref:
        return design
    return None


def _branch_model(registry, source, record, step, state, outcome, predictors, *, derived=None):
    from ..contracts.model.inference_kernel import validate_inference_kernel
    from ..lineage.run_inputs import read_run_inputs

    if step["operation_id"] != "model.genesis" or len(state["model_branches"]) != 1:
        return None
    branch = state["model_branches"][0]
    model_id, run_id = branch["model_id"], branch["run_id"]
    if (step["spec"] != {"model_family": "ols", "branches": [
            {"branch_id": branch["branch_id"], "outcome": outcome, "predictors": predictors}]}
            or branch["branch_spec"] != {"model_family": "ols", "outcome": outcome, "predictors": predictors,
                                         "covariance": "unadjusted", "categorical": [], "polynomials": []}
            or f"{run_id}:{model_id}" not in state["artifact_ids"] or model_id not in branch["artifact_ids"]):
        return None
    model = registry.entry(run_id, model_id)
    kernel_ref = {"run_id": run_id, "artifact_id": "inference_kernel_" + model_id}
    kernel = registry.small_json(kernel_ref, "inference_kernel")
    if (model["artifact_type"] != "model_result" or not kernel or kernel.inputs != (model_id,)
            or kernel.sha256 != branch["inference_kernel_sha256"] or kernel.payload["model_id"] != model_id):
        return None
    validate_inference_kernel(kernel.payload)
    terms = kernel.payload["param_names"]
    if (kernel.payload["model_type"] != "ols" or terms != ["Intercept", *predictors]
            or kernel.payload["weights"] != "none" or not all(_numeric(v) for v in kernel.payload["params"])):
        return None
    run = registry.products.runs / run_id
    lineage = read_completion_dataset_source(run)
    if not lineage:
        return None
    expected = derived or source
    if lineage["source"] != {"run_id": expected["run_id"], "artifact_id": expected["artifact_id"],
                             "sha256": expected["content_sha256"] if derived else expected["sha256"]}:
        return None
    cleaned, = model["inputs"]
    clean = registry.entry(run_id, cleaned)
    raw_id, = clean["inputs"]
    raw = registry.entry(run_id, raw_id)
    facts = read_run_inputs(run)["contract_summary"]
    if (clean["artifact_type"] != "processed_data" or raw["artifact_type"] != "raw_data"
            or raw["sha256"] != lineage["upload_sha256"] or facts["model_type"] != "ols"
            or facts["y"] != outcome or facts["x"] != predictors or facts["covariance"] != "unadjusted"):
        return None
    return ({"run_id": run_id, "artifact_id": model_id, "sha256": model["sha256"]},
            {**kernel_ref, "sha256": kernel.sha256}, kernel.payload["params"][-1], kernel.payload["nobs"])


def _design_inputs(registry, source, design, steps, states, *, descriptive=False):
    parent = None
    cell_source = source
    used = {"pre", "post", "fit", "did_interaction"}
    if "complete_sample" in steps:
        parent = "complete_sample"
        used.add(parent)
        columns = [design[k] for k in ("outcome", "group", "period")]
        step = steps[parent]
        if step["operation_id"] != "data.subset" or step["spec"] != {
                "columns": columns, "filters": [{"column": col, "op": "not_missing"} for col in columns]}:
            return None
        child = states[parent]["produced_dataset"]
        cell_source = {k: child[k] for k in ("run_id", "artifact_id", "node_ref")}
        cell_source["sha256"] = child["content_sha256"]
        item = registry.entry(cell_source["run_id"], cell_source["artifact_id"])
        if item["sha256"] != cell_source["sha256"] or item["inputs"] != [source["artifact_id"]]:
            return None
    for name in ("pre", "post"):
        if steps[name]["operation_id"] != "statistical.explore" or steps[name].get("depends_on", []) != ([parent] if parent else []):
            return None
    if descriptive:
        if set(steps) != used - {"fit", "did_interaction"}:
            return None
        return cell_source, []
    current = cell_source["artifact_id"]
    predictors = []
    for col, levels, name in ((design["group"], [design["control"], design["treated"]], "did_treated"),
                              (design["period"], [design["pre"], design["post"]], "did_post")):
        if name in steps:
            step = steps[name]
            spec = step["spec"]
            mapping = {str(int(v) if isinstance(v, float) and v.is_integer() else v): i for i, v in enumerate(levels)}
            if (step["operation_id"] != "data.feature_recipe" or spec["recipe_operation_id"] != "recode"
                    or spec["inputs"] != [col] or spec["parameters"] != {"input": col, "mapping": mapping}
                    or step.get("depends_on", []) != ([parent] if parent else [])):
                return None
            produced = states[name]["produced_dataset"]
            item = registry.entry(source["run_id"], produced["artifact_id"])
            if item["inputs"] != [current] or item["sha256"] != produced["content_sha256"]:
                return None
            current = produced["artifact_id"]
            used.add(name)
            parent = name
            col = spec["output"]
        elif levels != [0, 1]:
            return None
        predictors.append(col)
    interaction = steps["did_interaction"]
    spec = interaction["spec"]
    if (used != set(steps) or interaction["operation_id"] != "data.feature_recipe"
            or spec["recipe_operation_id"] != "interaction" or spec["inputs"] != predictors
            or spec["parameters"] != {"left": predictors[0], "right": predictors[1]}
            or interaction.get("depends_on", []) != ([parent] if parent else [])
            or steps["fit"]["depends_on"] != ["did_interaction"]):
        return None
    result = states["did_interaction"]["produced_dataset"]
    item = registry.entry(source["run_id"], result["artifact_id"])
    if item["inputs"] != [current] or item["sha256"] != result["content_sha256"]:
        return None
    return cell_source, [*predictors, spec["output"]]


def _fit(registry, source, record, states, request, design):
    steps = {s["step_id"]: s for s in record.changes["steps"]}
    if set(steps) != set(states) or any(s["status"] != "completed" or s.get("error") for s in states.values()):
        return None
    cells, refs = [], []
    if request[0] == "ols":
        if len(steps) != 1:
            return None
        _, outcome, term = request
        step_id = next(iter(steps))
        fitted = _branch_model(registry, source, record, steps[step_id], states[step_id], outcome, [term])
    else:
        if not design or not _roles_match(request[1], design):
            return None
        bound = _design_inputs(registry, source, design, steps, states)
        if not bound:
            return None
        cell_source, predictors = bound
        term = predictors[-1]
        fitted = _branch_model(registry, source, record, steps["fit"], states["fit"], design["outcome"],
                               predictors, derived=states["did_interaction"]["produced_dataset"])
        summaries = _cells(registry, cell_source, design, states)
        if not summaries:
            return None
        cells, refs = summaries
    if not fitted:
        return None
    ref, kernel_ref, estimate, nobs = fitted
    if not _numeric(estimate):
        return None
    if cells:
        c0, t0, c1, t1 = (cell["mean"] for cell in cells)
        if (nobs != sum(cell["n"] for cell in cells)
                or not math.isclose(estimate, (t1 - t0) - (c1 - c0), abs_tol=1e-10, rel_tol=1e-10)):
            return None
    evidence = {"kind": request[0], "estimate": estimate, "term": term, "source": source, "model": ref, "kernel": kernel_ref,
                "operation_record_id": record.record_id}
    if cells:
        evidence.update(cells=cells, cell_sources=refs, roles=design)
    return evidence


def single_capability_result(root, record, step, *, pack_family=None):
    """Return a registered result only for the specified one-step research workflow."""
    from .completion import _Products
    from .plan_preflight import registered_workflow_source

    source = {**record.target, "sha256": record.preconditions["source_artifact_fingerprint"]}
    workflow = record.outputs["workflow_state"]
    key = step["step_id"]
    state = workflow["steps"][key]
    if (record.changes["steps"] != [step] or list(workflow["steps"]) != [key]
            or state["status"] != "completed" or state["result_fingerprint"] != state["fingerprint"]
            or workflow["workflow_id"] != record.outputs["workflow_id"]
            or registered_workflow_source(root, record.target).view() != source):
        raise ValueError("unverified workflow step")
    artifact_id, = state["artifact_ids"]
    ref = {"run_id": source["run_id"], "artifact_id": artifact_id}
    kind = "p7_analysis" if pack_family else "workflow_capability_result"
    artifact = _Registered(_Products(root)).small_json(ref, kind)
    operation = step["operation_id"]
    expected = dict(source, workflow_id=workflow["workflow_id"], workflow_step_id=key,
                    workflow_step_fingerprint=state["fingerprint"], operation_id=operation)
    if pack_family:
        expected["pack_family"] = pack_family
    if (not artifact or artifact.payload["source"] != expected
            or artifact.payload["result"]["operation_id"] != operation):
        raise ValueError("unverified capability result")
    if pack_family:
        if artifact.payload.get("schema_version") != "workbench.workflow.p7-pack/v1":
            raise ValueError("unverified pack schema")
    elif artifact.payload["request"] != dict(step["spec"], operation_id=operation):
        raise ValueError("unverified capability request")
    return artifact.payload["result"], f"{source['run_id']}:{artifact_id}"


def two_period_results(root, record, design):
    """Publish statistics from the confirmed step receipts and their registered artifacts."""
    from .completion import _Products
    from .plan_preflight import registered_workflow_source

    registry = _Registered(_Products(root))
    states = record.outputs["workflow_state"]["steps"]
    source = {**record.target, "sha256": record.preconditions["source_artifact_fingerprint"]}
    if registered_workflow_source(root, record.target).view() != source:
        raise ValueError("unverified source")
    fitted = None
    if "fit" in states:
        fitted = _fit(registry, source, record, states, (_DESIGN, ""), design)
        if not fitted:
            raise ValueError("unverified interaction")
        cells, refs = fitted["cells"], fitted["cell_sources"]
    else:
        steps = {step["step_id"]: step for step in record.changes["steps"]}
        cell_source, _ = _design_inputs(registry, source, design, steps, states, descriptive=True)
        cells, refs = _cells(registry, cell_source, design, states)
    results = []

    def add(label, value, sources):
        if not math.isfinite(value):
            raise ValueError("non-finite result")
        results.append({"label": label, "value": value,
                        "refs": [f"{ref['run_id']}:{ref['artifact_id']}" for ref in sources]})

    for cell, ref in zip(cells, (refs[0], refs[0], refs[1], refs[1]), strict=True):
        add(f"{cell['group'].title()} {cell['period']} mean (n={cell['n']})", cell["mean"], [ref])
    c0, t0, c1, t1 = (cell["mean"] for cell in cells)
    add("Treated change", t1 - t0, refs)
    add("Control change", c1 - c0, refs)
    add("Difference in differences", (t1 - t0) - (c1 - c0), refs)
    if fitted:
        add("OLS interaction", fitted["estimate"], [fitted["model"], fitted["kernel"]])
        kernel = registry.small_json(fitted["kernel"], "inference_kernel").payload
        if kernel["vcov"] is not None:
            add("Unadjusted standard error", math.sqrt(kernel["vcov"][-1][-1]), [fitted["kernel"]])
        else:
            results.append({"label": "Standard error", "value": "No covariance matrix was recorded.", "refs": []})
    return results, min(cell["n"] for cell in cells), fitted is not None


def _missing_step(project, record, workflow):
    from dataclasses import replace
    from .operation_records import OperationRecordStore
    from .proposals import ProposalConfirmation

    store = OperationRecordStore(project / "workbench", create=False)
    parent = ProposalConfirmation.from_dict(record.confirmation)
    workflow_id = record.execution["workflow_id"]
    if (workflow["workflow_id"] != workflow_id or workflow["plan_fingerprint"] != record.execution["workflow_plan_fingerprint"]
            or not 1 <= len(record.changes["steps"]) <= 8):
        return "workflow"
    for step in record.changes["steps"]:
        name = step["step_id"]
        state = workflow["steps"][name]
        pin = replace(parent, proposal_id=f"{workflow_id}_{name}", operation_id=step["operation_id"],
                      revision=1, fingerprint=state["fingerprint"], preconditions={})
        try:
            child = store.get(store._record_id(pin, command_id=record.command_id))
        except (KeyError, OSError, ValueError):
            return name
        compiled = child.changes.get("compiled_spec", {})
        if (child.workflow_step_id != name or child.workflow_id != workflow_id or child.operation_id != step["operation_id"]
                or child.workflow_plan_fingerprint != workflow["plan_fingerprint"] or child.proposal_fingerprint != state["fingerprint"]
                or child.command_id != record.command_id or child.agent_session_id != record.agent_session_id
                or child.chain_id != record.chain_id or child.workflow_confirmation_id != "confirmation_" + record.record_id
                or child.target != {**record.target, "workflow_step_id": name}
                or child.status != "completed" or child.error or child.verification.get("passed") is not True
                or child.outputs.get("workflow_step_status") != "completed" or child.outputs.get("artifact_ids") != state["artifact_ids"]
                or child.outputs.get("row_counts") != state["row_counts"]
                or any(compiled.get(key) != value for key, value in step["spec"].items())
                or compiled.get("source_artifact_fingerprint") != record.preconditions["source_artifact_fingerprint"]):
            return name
    return None


def fit_delivery(project_root, question_text, entries, products):
    request = _request(question_text)
    if not request:
        return None
    missing = _partial("source_and_design", "Bind the selected source and requested model to a reviewed fit. "
                       "Clarify ambiguous roles or record a scoped plan.")
    command = None
    advice = {}
    intents, proposals = {}, {}
    for entry in entries:
        p = entry.payload
        kind = entry.entry_type
        if kind == "message" and p.get("role") == "user" and p.get("content") == question_text:
            command = p.get("command_id")
        if not command:
            continue
        try:
            if kind == "design_advice_delivered":
                advice = p
            elif kind == "tool_intent" and p.get("command_id") == command and p["tool_call"]["tool_id"] == "run_operation":
                args = p["tool_call"]["arguments"]
                design = args.get("playbook", {})
                if (design.get("id") == _DESIGN and advice["advice"]["playbook_id"] == _DESIGN
                        and args["fit_ref"] == advice["fit_ref"]):
                    intents[p["invocation_id"]] = (design, advice["advice"]["source"], args["fit_ref"])
            elif kind == "custom_message" and p.get("message_type") == "operation_proposal":
                card = p["proposal"]
                if card["command_id"] == command:
                    proposals[card["proposal_id"]] = entry
                    missing = _partial("completed_operation", "Inspect the current proposal and its confirmation or "
                                       "completed operation before reporting an estimate.")
            elif kind == "custom_message" and p.get("message_type") == "operation_result":
                receipt = p["operation_result"]
                if receipt["status"] != "completed" or receipt["operation_id"] != "operation.multi_step":
                    continue
                record, workflow, _ = _validated_record(project_root, receipt["record_id"])
                if record.command_id != command or record.agent_session_id != entry.session_id or not _human_confirmation(record):
                    continue
                absent = _missing_step(project_root, record, workflow)
                if absent:
                    missing = _partial("step_receipt", f"Inspect the execution receipt for workflow step {absent}. "
                                       "Recover its source-bound result before reporting the estimate.")
                    continue
                missing = _partial("registered_result", "Verify that the completed model uses the requested source and "
                                   "specification. Inspect its registered results before answering.")
                source = {**record.target, "sha256": record.preconditions["source_artifact_fingerprint"]}
                from .plan_preflight import registered_workflow_source
                registry = _Registered(products)
                if registered_workflow_source(project_root, record.target).view() != source:
                    continue
                files = re.findall(r"(?<![\w.-])([\w.-]+\.(?:csv|parquet|dta|xlsx))\b", question_text, re.I)
                if files:
                    from ..lineage.run_inputs import read_run_inputs
                    if set(files) != {read_run_inputs(products.runs / source["run_id"])["upload"]["filename"]}:
                        continue
                design = (_delivered_design(proposals[record.proposal_id], record, intents)
                          if request[0] == _DESIGN else None)
                evidence = _fit(registry, source, record, workflow["steps"], request, design)
                if evidence:
                    return {"missing": [], "evidence": evidence, "next_step": "Answer using the verified fit and its registered estimate."}
        except (KeyError, IndexError, TypeError, ValueError, OSError, AttributeError):
            continue
    return missing


def is_fit_question(text):
    return _request(text) is not None
