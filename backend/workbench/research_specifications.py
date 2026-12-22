"""Workbench operation inputs, identities and before-results specifications."""
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
import re
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from .contracts.common.errors import OperationValidationError, WorkflowExecutionError

MAX_STEPS = 40
POSTESTIMATION_PREFIX = "postestimation."
POSTESTIMATION_DISPATCHER = "workbench.agent.workflow_runtime.postestimation"
FAMILY_STEP_TARGET = "model.genesis"
FROZEN_STEP_FIELDS = frozenset({"model_family", "covariance", "by_group", "model_options"})
FROZEN_BRANCH_FIELDS = frozenset({"outcome", "predictors", "categorical", "polynomials", "covariance"})


MODEL_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_MODEL_ID = re.compile(r"^[a-z][a-z0-9_]*_\d+$")
_FOREST_KEY = re.compile(r"^[0-9a-f]{64}::")
_STEP_MODEL_REF = re.compile(r"^step:([A-Za-z0-9][A-Za-z0-9_.-]{0,63}):([A-Za-z0-9][A-Za-z0-9_.-]{0,63})$")


@dataclass(frozen=True)
class ExportDeclaration:
    source: str
    required: str
    options: Mapping[str, Any]
    description: str
    source_description: str = ""

    def schema(self, *, include_source: bool = False):
        properties = {}
        required = []
        if include_source:
            properties["run_id"] = {"type": "string", "minLength": 1, "maxLength": 200}
            properties[self.source] = {"type": "string", "minLength": 1, "maxLength": 300}
            if self.source_description:
                properties[self.source]["description"] = self.source_description
            required.extend(properties)
        return {"type": "object", "required": [*required, self.required],
                "properties": {**properties, **deepcopy(self.options)}, "additionalProperties": False}


EXPORTS = {
    "export.analysis_script": ExportDeclaration(
        "target", "language", {
            "language": {"type": "string", "enum": ["stata", "r", "python"]},
            "require_native": {"type": "boolean", "default": False},
        },
        description="Propose a script export in Ask or Auto (requires_confirmation), with the bundle written only after confirmation. "
            "Generate Stata, R or Python code for the completed path with source data, snapshots and numeric self-checks. "
            "require_native refuses if any step needs a snapshot. Report download metadata and every snapshot coverage "
            "reason from the completed export. Keep the bundle local.",
        source_description="Completed model node model:<artifact_id> or recorded post-estimation artifact:<artifact_id>.",
    ),
    "export.dataset": ExportDeclaration(
        "node_id", "format", {
            "format": {"type": "string", "enum": ["sav", "zsav", "dta", "csv", "xlsx"]},
            "columns": {
                "type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1,
                "description": "Variables to export, in this order; all when omitted.",
            },
            "filters": {
                "type": "array", "maxItems": 20, "items": {"type": "object"},
                "description": "Rows to keep, in data.subset filter form {column, op, value}.",
            },
            "dta_version": {
                "type": "integer", "enum": [13, 14, 15],
                "description": "13 = Stata 13; 14 = Stata 14-18 (default); 15 = over 32,767 variables.",
            },
            "value_labels": {
                "type": "string", "enum": ["labels", "strings", "none"],
                "description": "labels: codes with label sets; strings: label text instead of codes; none: codes only.",
            },
            "missing_codes": {
                "type": "string", "enum": ["as_missing", "keep_codes"],
                "description": "as_missing: declared missing codes become missing; keep_codes: keep them as values.",
            },
            "filename": {"type": "string", "minLength": 1, "maxLength": 120},
        },
        description="Propose a dataset export in Ask or Auto (requires_confirmation), with the file written only after confirmation. "
            "Export a raw, cleaned or derived dataset as SPSS, Stata, CSV or Excel. Choose variables, rows, Stata "
            "version, label and missing-code handling, and filename as requested. Report the download and every "
            "item in notes from the completed export, including labels or missing codes the format could not hold.",
    ),
}


@dataclass(frozen=True)
class StandaloneOperation:
    """Metadata for discovery. A proposal still requires an executable definition."""

    scope_requirements: tuple[str, ...]
    scope: str
    ui_description: str
    natural_language_enabled: bool = False
    risk_level: str = "mutating"
    confirmation_policy: str = "required"


STANDALONE_OPERATIONS = MappingProxyType({
    "model.rerun": StandaloneOperation(
        ("chain", "active_head"), "model node",
        "Change the current model parameters and rerun.",
        natural_language_enabled=True,
    ),
    "metadata.edit": StandaloneOperation(
        ("chain", "active_head"), "run variable metadata",
        "Declare or change variable labels, value labels, measurement levels or missing-value codes for any "
        "column. Never changes which variables are in the model; the run is re-estimated, or re-imported when "
        "it has no model, with the new metadata (missing codes change the sample).",
        natural_language_enabled=True,
    ),
    "model.genesis": StandaloneOperation(
        ("dataset",), "dataset source",
        "Create a first-run model Draft from a verified dataset source.",
    ),
    "model.custom": StandaloneOperation(
        ("dataset",), "dataset source",
        "Run one explicitly admitted custom capability through the Proposal/Risk and containment gates.",
        risk_level="high",
    ),
    "graph.fork": StandaloneOperation(
        ("chain", "active_head"), "current chain/node",
        "Create a new Chain branch from the current verified node.",
        natural_language_enabled=True,
    ),
    "data.column.cast": StandaloneOperation(
        ("data_node", "active_head"), "dataset node",
        "Cast one existing column in the current dataset node to a supported target type.",
    ),
    "data.columns.cast": StandaloneOperation(
        ("chain", "data_node", "active_head"), "dataset node",
        "Cast multiple existing columns in the current dataset node in one operation, producing one child "
        "dataset node.",
        natural_language_enabled=True,
    ),
    "code.execute": StandaloneOperation(
        ("data_node", "active_head"), "dataset node",
        "Run a Python transformation in the sandbox against the current dataset node (read df and produce "
        "result), creating a child dataset node; the source is read-only, network access is disabled, and "
        "resources are limited.",
        risk_level="high",
    ),
    "operation.multi_step": StandaloneOperation(
        ("chain", "active_head"), "dataset workflow",
        "Compile and execute a multi-step statistical workflow with one confirmation and auditable per-step "
        "artifacts.",
        natural_language_enabled=True,
    ),
    **{name: StandaloneOperation(("project", "chain"), "registered export source", spec.description,
                                 natural_language_enabled=True) for name, spec in EXPORTS.items()},
})


def model_step_reference(ref: Any) -> tuple[str, str] | None:
    """Parse an explicit plan-local reference, preserving existing model refs."""
    if not isinstance(ref, str) or not ref.startswith("step:"):
        return None
    matched = _STEP_MODEL_REF.fullmatch(ref)
    if matched is None:
        raise WorkflowExecutionError("model_ref step binding must be step:<step_id>:<branch_id>")
    return matched.group(1), matched.group(2)


def model_id_from_ref(ref: Any) -> str:
    """`logit_1` from `model:logit_1`, `<hash>::model:logit_1` or `logit_1`."""
    if not isinstance(ref, str) or not ref.strip():
        raise WorkflowExecutionError("model_ref must name a model node")
    text = _FOREST_KEY.sub("", ref.strip())
    text = text.removeprefix("model:")
    if not _MODEL_ID.fullmatch(text):
        raise WorkflowExecutionError(f"model_ref {ref!r} does not name a model node such as model:logit_1")
    return text


def percentile_producer(sources, inputs, contract, spec, *, contracts, bind=False):
    """Resolve the same unambiguous transitive evidence for goals and direct workflows."""
    requested = {r["source_column"] for r in spec[contract.percentile_inputs]}
    pending = list(inputs)
    seen = set()
    eligible = []
    while pending:
        item = pending.pop()
        if item["step_id"] in seen:
            continue
        seen.add(item["step_id"])
        candidate = item["spec"]
        output = contracts[item["operation_id"]].percentile_output
        if output and candidate.get("operation") == output:
            eligible.append(item)
        pending.extend(sources[key] for key in item["depends_on"])
    if len(eligible) != 1:
        raise OperationValidationError("Select one detailed summary with percentile evidence using from.")
    source, = eligible
    selected = source["spec"].get("selected_columns")
    if bind and "source" in source["spec"] and "source" not in spec:
        spec["source"] = dict(source["spec"]["source"])
    if (selected and not requested.issubset(selected) or spec.get("threshold_source", source["step_id"]) != source["step_id"]
            or source["spec"].get("source") != spec.get("source")):
        raise OperationValidationError("Bind the requested percentiles to a matching summary and dataset.")
    return source


def branch_covariance(step_spec: Mapping[str, Any], branch: Mapping[str, Any], family_contract) -> str:
    value = branch.get("covariance")
    if value is None:
        value = step_spec.get("covariance")
    return family_contract.default_covariance if value is None else value


def frozen_branch_spec(step_spec: Mapping[str, Any], branch: Mapping[str, Any], family_contract) -> dict[str, Any]:
    """What a fitted branch records of its specification: everything that changes the fit, nothing else."""

    by_group = step_spec.get("by_group")
    return {
        "model_family": str(step_spec["model_family"]),
        "covariance": branch_covariance(step_spec, branch, family_contract),
        **({"by_group": str(by_group)} if by_group else {}),
        **{field_name: step_spec.get(field_name) for field_name in family_contract.context_spec_fields},
        "outcome": str(branch["outcome"]),
        "predictors": [str(item) for item in branch["predictors"]],
        "categorical": [str(item) for item in branch.get("categorical", []) or []],
        "polynomials": [dict(item) for item in branch.get("polynomials", []) or []],
        **({"model_options": dict(step_spec["model_options"])} if step_spec.get("model_options") else {}),
    }


def recorded_fields(family_contract) -> tuple[frozenset[str], frozenset[str]]:
    """The step and branch fields the frozen form reads; a declared field outside them is not recorded."""

    return FROZEN_STEP_FIELDS | frozenset(family_contract.context_spec_fields), FROZEN_BRANCH_FIELDS


def _steps(record):
    return record.changes['steps'] if record.operation_id == 'operation.multi_step' else [
        {'step_id':record.operation_id,'operation_id':record.operation_id}]


def _exploratory(record, reason):
    return {'specification_status':'exploratory','verification':'unverified','reason':reason,
            'question_id':None,'step_ids':[s['step_id'] for s in _steps(record)]}


def _specification_proof(record, key, criteria, source, reason):
    from .canonical import sha256_canonical

    snapshot = criteria['plan_snapshot']
    exact = {'operation_id': record.operation_id, 'operation_version': record.operation_version,
             'target': record.target, 'preconditions': record.preconditions, 'changes': record.changes,
             'question': snapshot['question'], 'criteria': snapshot['criteria']}
    fixed = reason == 'fixed_before_related_results'
    return {'specification_status': 'pre_specified' if fixed else 'exploratory',
            'verification': ('verified' if fixed else 'unverified' if reason == 'source_history_unverified'
                             else 'not_prespecified'),
            'reason': reason, 'question_id': criteria['plan_id'], 'criteria_event_id': criteria['event_id'],
            'specification_event_id': key, 'exact_specification_sha256': sha256_canonical(exact),
            'source_upload_sha256': source, 'step_ids': [step['step_id'] for step in _steps(record)]}


def _specification_reason(changed, verified, prior):
    if changed:
        return 'question_changed'
    if not verified:
        return 'source_history_unverified'
    return 'prior_result_on_same_original_data' if prior else 'fixed_before_related_results'


def _before_results(rows, record, key):
    from .research_contracts import same_request

    criteria, changed, sources = {}, set(), set()
    frozen = None
    for entry in rows:
        plan_id = entry.get('plan_id')
        source = entry.get('source_upload_sha256')
        if entry.get('event_id') == key:
            approved = criteria.get((plan_id, entry.get('plan_version')))
            proof = entry.get('research_specification')
            if (frozen is not None or not approved or not isinstance(proof, dict)
                    or entry.get('event_type') != 'specification_status'
                    or entry.get('session_id') != record.agent_session_id
                    or entry.get('proposal_id') != record.proposal_id
                    or entry.get('proposal_fingerprint') != record.proposal_fingerprint
                    or entry.get('criteria_event_id') != approved['event_id']
                    or not same_request(entry.get('proposal_revision'), record.proposal_revision)):
                raise ValueError('Frozen research specification differs from the execution request.')
            reason = _specification_reason(plan_id in changed, source is not None and
                                            proof.get('reason') != 'source_history_unverified',
                                            entry['prior_results'] or source in sources)
            if not same_request(proof, _specification_proof(record, key, approved, source, reason)):
                raise ValueError('Reconcile the frozen research proof with the original approved criteria.')
            frozen = proof
        elif entry.get('event_type') == 'criteria_fixed' and entry.get('session_id') == record.agent_session_id:
            identity = plan_id, entry['plan_version']
            if identity in criteria or entry.get('actor') != 'user':
                raise ValueError('Reconcile the unique user approval for this research plan.')
            criteria[identity] = entry
        elif entry.get('event_type') == 'question_change':
            changed.add(plan_id)
        if source is not None and any(step.get('category') in {'model', 'inferential', 'descriptive'}
                                      for step in entry.get('steps', [])):
            sources.add(source)
    return frozen, criteria, changed, sources


def freeze_operation(root, record, plan, *, first_dispatch):
    """Called under the common domain lease, before any effect is prepared.

    The immutable operation request fixes every member of a multi-step set.
    A plan containing operation names alone is insufficient. Historical work
    is never retroactively certified. The append-only ledger survives undo.
    """
    from . import analysis_ledger
    from .canonical import sha256_canonical
    from .services.research_history import result_history

    root = Path(root)
    key = sha256_canonical(['research-specification.v1',record.record_id])
    with analysis_ledger.ledger_transaction(root, require_terminator=True) as (rows, publish):
        frozen, approvals, changed, sources = _before_results(rows, record, key)
        if frozen is not None:
            return frozen
        if not first_dispatch:
            return _exploratory(record, 'missing_pre_execution_snapshot')
        if plan is None or plan.status not in {'approved', 'completed'} or plan.approved_version is None:
            return _exploratory(record, 'criteria_not_fixed')
        criteria = approvals.get((plan.plan_id, plan.approved_version))
        if (not criteria or criteria['plan_snapshot']['question'] != plan.question
                or criteria['plan_snapshot']['criteria'] != list(plan.criteria)):
            return _exploratory(record, 'criteria_approval_unverified')
        history = result_history(root, record.target.get('run_id'))
        source = history['source_upload_sha256']
        reason = _specification_reason(plan.plan_id in changed, history['verified'],
                                       history['prior_results'] or source in sources)
        proof = _specification_proof(record, key, criteria, source, reason)
        event = {'record_type':'research_specification','event_type':'specification_status','event_id':key,
                 'session_id':record.agent_session_id,'plan_id':plan.plan_id,'plan_version':plan.approved_version,
                 'actor':'system','authorized_by':'user','source':'operation.before_effect','status':'completed',
                 'steps':[],'inferential_steps':0,'changes_data':False,
                 'run_id':record.target.get('run_id'),'source_upload_sha256':source,
                 'proposal_id':record.proposal_id,'proposal_revision':record.proposal_revision,
                 'proposal_fingerprint':record.proposal_fingerprint,'criteria_event_id':criteria['event_id'],
                 'research_specification':proof,'prior_results':history['prior_results'],
                 'at':datetime.now(UTC).isoformat(timespec='milliseconds')}
        publish(event)
        return proof
