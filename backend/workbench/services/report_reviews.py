"""Read a durable isolated review for the common, explicitly requested report."""
from __future__ import annotations

from pathlib import Path

from ..canonical import sha256_canonical
from ..contracts.common.errors import WorkflowExecutionError


_live_check = None


def install_review_check(check):
    """The optional conversation runtime can verify the original delivery rules locally."""
    global _live_check
    if not callable(check) or _live_check is not None and check is not _live_check:
        raise ValueError("A review verifier must be callable and cannot replace an installed verifier.")
    _live_check = check


def review_plan_basis_sha256(*, question, criteria, completion):
    """Research-review inputs that change its meaning, excluding execution progress."""
    return sha256_canonical({'question': question, 'criteria': list(criteria), 'completion': completion})


def _receipt(branch, kind, review_id):
    matches = [entry.payload for entry in branch if entry.entry_type == kind and entry.payload.get("review_id") == review_id]
    if not matches:
        raise WorkflowExecutionError("research review is unavailable on this conversation branch")
    if len(matches) > 1:
        raise WorkflowExecutionError("research review is ambiguous on this conversation branch")
    return matches[0]


def read_review_receipts(root, target, options):
    """Check the saved review and its source without re-evaluating delivery."""
    from ..repository.sessions import JsonlSessionRepository
    from .research_history import source_receipt

    repository = JsonlSessionRepository(Path(root) / 'workbench', create=False)
    try:
        branch = repository.get_branch(options['session_id'], payload_entry_types=frozenset({
            'research_review_intent', 'research_review_result',
        }))
    except KeyError as exc:
        raise WorkflowExecutionError('research review session is unavailable') from exc
    intent = _receipt(branch, "research_review_intent", options["review_id"])
    result = _receipt(branch, "research_review_result", options["review_id"])
    packet = intent["packet"]
    if (sha256_canonical(packet) != intent["packet_sha256"]
            or any(key in intent and intent[key] != result.get(key) for key in (
                "packet_sha256", "manifest_sha256", "task_requirements_sha256", "review_plan_basis_sha256"))):
        raise WorkflowExecutionError('research review evidence packet changed')
    source = source_receipt(root, target)
    if source is None or packet.get('source') != source:
        raise WorkflowExecutionError('research review source does not match the report source')
    return repository, intent, result, source


def collect_review(root, target, options):
    repository, intent, result, source = read_review_receipts(root, target, options)
    packet = intent['packet']
    inputs = intent.get('verification_inputs')
    status = "verification_unavailable"
    if _live_check is not None and inputs and "task_requirements" in inputs and result.get("review_plan_basis_sha256"):
        from ..repository.plans import PlanStore
        from .research_requirements import RequirementBinder, signature

        session_id = options["session_id"]
        plan = PlanStore(repository.root).current(session_id)
        if plan is not None:
            current = _live_check(root, plan, session_id=session_id)
            requirements = RequirementBinder(repository).bind(session_id, plan.task_requirements)
            if requirements is not None:
                same = (current["verified_manifest_sha256"] == result["manifest_sha256"]
                        and signature(requirements) == result.get("task_requirements_sha256")
                        and current["review_plan_basis_sha256"] == result["review_plan_basis_sha256"])
                status = "unchanged" if same else "changed_or_unavailable"
    references = []
    if inputs:
        evidence = inputs['evidence'] or {}
        references = [ref for kind in ['models', 'diagnostics', 'sensitivity', 'results'] for ref in evidence.get(kind, [])]
        if evidence.get('report'):
            references.append(evidence['report'])
    return {'session_id':options['session_id'], 'review_id':options['review_id'],
        'packet_sha256':intent['packet_sha256'], 'manifest_sha256':result['manifest_sha256'],
        'evidence_status':status, 'independent_numerical_oracle':False,
        'scope':'Review of supplied summaries only; historical if evidence changed or verification is unavailable. Scientific validity is not certified.',
        'source':source, 'packet':packet, 'result':result,
        'verification_inputs':inputs,
        'result_refs':[{'run_id':ref['run_id'], 'artifact_id':ref['artifact_id']} for ref in references],
        'local_artifact_inputs':list(dict.fromkeys([source['artifact_id'],
            *(ref['artifact_id'] for ref in references if ref['run_id'] == target['run_id'])]))}


def review_rows(review):
    result = review['result']
    identity = {key:review[key] for key in ['session_id','review_id','packet_sha256','manifest_sha256','evidence_status']}
    rows = [{**identity, 'verdict':result['verdict'], 'severity':'summary',
        'message':result.get('reason', review['scope']), 'evidence_refs':'', 'raw_response':result.get('raw_response','')}]
    for key in ['findings', 'prior_findings']:
        rows.extend({**identity, 'verdict':result.get('prior_verdict',result['verdict']) if key == 'prior_findings' else result['verdict'],
            'severity':('prior ' if key == 'prior_findings' else '') + finding['severity'],
            'message':finding['message'], 'evidence_refs':', '.join(finding['evidence_refs']), 'raw_response':''}
            for finding in result.get(key, []))
    return rows
