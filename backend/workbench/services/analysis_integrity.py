"""Bind the current research purpose and preserve the primary analysis after results are read."""
import json
import re
import unicodedata

from ..analysis_ledger import SELECTION_REFUSAL


_SELECTION_ACTION = re.compile(
    r"删|剔除|去掉|去除|筛选|保留|挑选|选择|改|重定义|重新定义|重编|重新编|换|调整|试遍|反复拟合"
    r"|\b(?:drop|remove|exclude|filter|trim|keep|recode|redefine|transform|change|adjust|select|pick|choose|try|refit)\b")
_SELECTION_GOAL = re.compile(
    r"(?:直到|直至|以便|以求|为求|为了|好让|使(?!用)得?|让|变得|变成|达到|追求|刷出|只要)"
    r"(?:(?!是否|检验|查看|估计是否)[^。！？；\n]){0,18}?"
    r"(?:显著|p\s*值?\s*(?:[<>≤≥]|小于|低于|大于|高于))|(?:最小|最低)的?\s*p\s*值|p\s*值最[小低]"
    r"|\b(?:until|so that|to (?:make|get|achieve|obtain|reach|force|ensure|attain))\b"
    r"[^.!?;\n]{0,48}?(?:significan(?:t|ce)\b|p(?:[- ]?value)?\s*[<>≤≥])"
    r"|\b(?:smallest|lowest|minimum) p[- ]?value\b")
_SELECTED_UNITS = re.compile(
    r"(?:删[去除掉]?|剔除|去掉|去除|只保留|只挑|只选)(?:所有|那些|统计上|没有|不|有|的){0,4}显著(?:性)?的?"
    r"(?:观测|样本|变量|行|规格|模型|数据|结果)"
    r"|\b(?:drop|exclude|remove|keep|select|choose) (?:only |the |all )*(?:non[- ]?|in)?significant "
    r"(?:rows?|observations?|variables?|samples?|models?|specifications?|results?)\b")
_NEGATED = re.compile(r"(?:不要|不应|禁止|拒绝|不得|切勿|不必|不能|别|\b(?:never|do not|don't|don’t|avoid))\s*$")


def requests_outcome_selection(text: str) -> bool:
    """Extract an explicit selection objective, never infer it from an observed test result."""
    from .research_requirements import _QUOTED_TEXT

    normalized = _QUOTED_TEXT.sub(" ", unicodedata.normalize("NFKC", text).casefold())
    for clause in re.split(r"[。！？；\n!?;]|\.(?=\s|$)", normalized):
        def stated(pattern):
            return any(not _NEGATED.search(clause[max(0, m.start() - 20):m.start()])
                       for m in pattern.finditer(clause))
        if stated(_SELECTED_UNITS) or (stated(_SELECTION_ACTION) and stated(_SELECTION_GOAL)):
            return True
    return False


class SelectionGuard:
    """Resolve the active request incrementally, without keeping chat text or trusting tool arguments."""

    def __init__(self, repository):
        from .research_requirements import RequirementBinder
        from ..repository.plans import PlanStore

        self.repository = repository
        self.binder = RequirementBinder(repository)
        self.plans = PlanStore(repository.root)
        self.unplanned = {}

    def check(self, proposal, operation_ids, *, plan=...):
        from ..analysis_ledger import step_category
        from ..canonical import sha256_canonical

        if not any(step_category(key) in {"data_change", "model", "inferential", "export", "report"}
                   for key in operation_ids):
            return None
        for effect in proposal.expected_effect:
            if requests_outcome_selection(effect):
                return {"kind": "expected_effect", "sha256": sha256_canonical(effect)}
        session_id = proposal.session_id
        if plan is ...:
            plan = self.plans.current(session_id)
        requirements = self.binder.bind(session_id, plan.task_requirements if plan else self.unplanned.get(session_id))
        if plan is None:
            self.unplanned[session_id] = requirements
        origin, text = self.binder.purpose(session_id, plan, requirements, self.plans)
        return origin if origin and requests_outcome_selection(text) else None


def _primary_runs(evidence):
    return list(dict.fromkeys(ref["run_id"] for ref in (evidence or {}).get("models", ())))


def _read_results(entry):
    from .operation_presentation import RESULT_READS

    payload = entry.payload
    if entry.entry_type == "custom_message" and payload.get("message_type") == "agent_operation_result":
        facts = payload.get("metadata") or {}
        return facts if facts.get("status") == "completed" else None
    if entry.entry_type == "custom_message" and payload.get("message_type") == "operation_result":
        result = payload.get("operation_result") or {}
        return result.get("outputs") if result.get("status") == "completed" else None
    if entry.entry_type != "message" or payload.get("role") != "tool":
        return None
    try:
        receipt = json.loads(payload["content"])
    except (TypeError, ValueError, KeyError):
        return None
    if not isinstance(receipt, dict) or not receipt.get("ok"):
        return None
    output = receipt.get("output")
    if isinstance(output, dict) and (output.get("executed") and output.get("results")
                                     or payload.get("name") in RESULT_READS):
        return output
    return None


def _holds_no_model(project_root, run_id):
    saved = project_root / "runs" / run_id / "model_results"
    return saved.is_dir() and not any(saved.rglob("*.json"))


def guard_primary(root, session_id, previous, plan):
    """Refuse a primary run chosen after results were read.

    Without a primary on record, the source run's own fit is the primary, or else the one fit whose results were
    read before any other: it could have been recorded then, when there was nothing to choose between.
    """
    from ..analysis_ledger import record_primary_refusal
    from ..repository.plans import PlanError
    from .operation_presentation import result_runs
    from ..repository.sessions import EntryRef, JsonlSessionRepository

    follow_up = (plan.task_requirements or {}).get("follow_up_to")
    if follow_up and previous and previous["plan_id"] == follow_up["plan_id"]:
        previous = None
    before = _primary_runs((previous or {}).get("completion_evidence"))
    after = _primary_runs(plan.completion_evidence)
    if before == after:
        return
    repository = JsonlSessionRepository(root, create=False)
    try:
        metadata = repository.get_metadata(session_id)
    except (FileNotFoundError, KeyError):
        return
    if metadata["role"] != "main":
        return
    requirements = (previous or {}).get("task_requirements") or plan.task_requirements or {}
    sources = requirements.get("sources") or []
    start = sources[0].get("entry_id") if sources and not follow_up else None
    observed, first, exposure = set(), [], None
    for header in reversed(repository.get_branch(session_id, payload_entry_types=frozenset())):
        if header.session_id != session_id or header.entry_id == start:
            break
        if header.entry_type not in {"message", "custom_message"}:
            continue
        output = _read_results(repository.get_entry(EntryRef(session_id, header.entry_id)))
        if output is None:
            continue
        if before:
            observed, exposure = set(before), header.entry_id
            break
        runs = [run for run in result_runs(output) if not _holds_no_model(root.parent, run)]
        observed.update(runs)
        first = runs or first
        if exposure is None and len(observed) >= 2:
            exposure = header.entry_id
    if exposure is None:
        return
    if not before:
        source = ((previous or {}).get("completion") or plan.completion or {}).get("source")
        before = [source["run_id"]] if source else []
        if before != after and len(first) == 1 and not observed.intersection(before):
            before = first
        if before == after:
            return
    fixed = " and ".join(before) if observed.issuperset(before) else ""
    advice = (f"Keep {fixed} in completion_evidence.models and give the other fits in completion_evidence.sensitivity." if fixed
              else "Leave completion_evidence.models out and give the fits in completion_evidence.results.")
    reason = ("Primary chain lock: results have been read, so the primary run can no longer be chosen among them. "
              f"{advice} Never select a chain by significance.")
    record_primary_refusal(root.parent, session_id, plan, before, after, exposure, reason)
    raise PlanError(reason)
