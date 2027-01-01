"""Focused estimates verified against a human-confirmed workflow and its registered products."""
from __future__ import annotations

import re

from .initial_plan_facts import _DID_ACTION, _DID_METHOD, two_by_two_did_request
from ..services.research_history import registered_workflow_source
from ..services.results_service import verified_fit
from ..services.workflow_operations import missing_workflow_step
from .plan_criteria import _human_confirmation, _validated_record
from .playbook_chains import fit_reference
from .task_requirements import FULL_ANALYSIS
from ..tabular_io import TABULAR_SUFFIXES

_DATA_FILE = re.compile(rf"(?<![\w.-])([\w.-]+(?:{'|'.join(map(re.escape, sorted(TABULAR_SUFFIXES)))}))\b", re.I)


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
                absent = missing_workflow_step(project_root, record, workflow)
                if absent:
                    missing = _partial("step_receipt", f"Inspect the execution receipt for workflow step {absent}. "
                                       "Recover its source-bound result before reporting the estimate.")
                    continue
                missing = _partial("registered_result", "Verify that the completed model uses the requested source and "
                                   "specification. Inspect its registered results before answering.")
                source = {**record.target, "sha256": record.preconditions["source_artifact_fingerprint"]}
                if registered_workflow_source(project_root, record.target).view() != source:
                    continue
                files = _DATA_FILE.findall(question_text)
                if files:
                    from ..lineage.run_inputs import read_run_inputs
                    if set(files) != {read_run_inputs(products.runs / source["run_id"])["upload"]["filename"]}:
                        continue
                design = (_delivered_design(proposals[record.proposal_id], record, intents)
                          if request[0] == _DESIGN else None)
                if request[0] == _DESIGN and (not design or not _roles_match(request[1], design)):
                    continue
                binding = {"design": design} if design else {"outcome": request[1], "term": request[2]}
                evidence = verified_fit(products, source, record, workflow["steps"], **binding)
                if evidence:
                    return {"missing": [], "evidence": evidence, "next_step": "Answer using the verified fit and its registered estimate."}
        except (KeyError, IndexError, TypeError, ValueError, OSError, AttributeError):
            continue
    return missing


def is_fit_question(text):
    return _request(text) is not None
