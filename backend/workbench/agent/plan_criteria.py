"""Read-only verification of explicitly approved, typed deliverables.

Text is never interpreted here. An operation receipt supplies provenance; a
producer-specific reader, not the receipt's success flag, verifies its output.
"""
from __future__ import annotations

from dataclasses import asdict
import json
import math

from jsonschema import Draft202012Validator

from .bounds import listed
from ..canonical import sha256_canonical
from ..contracts.common import artifact_ref_schema, closed_object
from ..repository.proposals import HUMAN_REVIEWERS
from ..contracts.workflow.graph import same_step_spec, validate_declared_spec
from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS
from ..research_contracts import same_request

_TEXT = {'type': 'string', 'minLength': 1, 'maxLength': 200}
SLOT_SCHEMA = {"oneOf": [
    closed_object({"criterion_index": {"type": "integer", "minimum": 0}}),
    closed_object({"step_id": _TEXT, "output_index": {"type": "integer", "minimum": 0}}),
]}
ASKED_RESULTS = ('confidence_interval', 'robustness_check')
VERIFIED_INTERVAL = frozenset({'iv.ar_confidence', 'time_series.native_arima'})
WITHOUT_INTERVAL = frozenset({'report.compose', 'data.subset', 'model.joint_f_test', 'statistical.explore'})
REQUIREMENTS_SCHEMA = {"type": "array", "maxItems": 40, "items": {
    "type": "object", "required": ["id", "covers", "operation"], "additionalProperties": False,
    "properties": {"id": _TEXT, "covers": {"type": "array", "minItems": 1, "maxItems": 1612,
        "uniqueItems": True, "items": SLOT_SCHEMA}, "allow_not_applicable": {"type": "boolean"},
        "delivers": {"type": "array", "uniqueItems": True, "items": {"enum": list(ASKED_RESULTS)},
                     "description": "Each of these the person asked for by name; the finished result is checked for it. "
                     "robustness_check goes on a model.genesis fit whose point estimates differ from another "
                     "declared fit of the same outcome."},
        "operation": closed_object({"step_id": _TEXT, "operation_id": _TEXT, "spec": {"type": "object"}})}}}
PROOFS_SCHEMA = {"type": "array", "maxItems": 40, "items": closed_object({
    "requirement_id": _TEXT, "operation_record_id": _TEXT, "workflow_step_id": _TEXT,
    "artifacts": {"type": "array", "minItems": 1, "maxItems": 24, "uniqueItems": True, "items": artifact_ref_schema()},
})}


FROZEN_BEFORE_EXECUTION = frozenset({'time_series.native_arima'})


def slots(criteria, steps):
    return ([{'criterion_index': i} for i in range(len(criteria))]
            + [{'step_id': step.step_id, 'output_index': i}
               for step in steps for i in range(len(step.expected_outputs))])


def _coverable(criteria, steps):
    """Name what a requirement of this plan can cover, so that a refused one is corrected and not dropped."""
    outputs = [json.dumps({'step_id': step.step_id, 'output_index': i}) for step in steps
               for i in range(len(step.expected_outputs))]
    return (f"this plan has {len(criteria)} criteria (criterion_index counts from 0) and "
            f"{'these outputs: ' + listed(outputs, 12) if outputs else 'no expected_outputs'}. "
            'Keep the requirement and cover what exists, or add the criterion it needs.')


def basis(plan):
    """Scientific declarations only; progress and late result IDs are not approval."""
    return sha256_canonical({'question': plan.question, 'criteria': list(plan.criteria),
        'outputs': [{'step_id': s.step_id, 'expected_outputs': list(s.expected_outputs)}
                    for s in plan.steps if s.expected_outputs],
        'completion': plan.completion})


class RequirementSpecError(ValueError):
    def __init__(self, index, message):
        self.path = f"completion.requirements[{index}].operation.spec"
        super().__init__(message)


def valid_requirements(definitions):
    return Draft202012Validator(REQUIREMENTS_SCHEMA).is_valid(definitions)


def validate_definitions(contract, criteria, steps):
    """Validate declarations without creating proposals or executing anything."""
    definitions = (contract or {}).get('requirements', [])
    if not valid_requirements(definitions):
        raise ValueError('completion.requirements must contain bounded typed definitions, not success flags')
    legal = {sha256_canonical(slot) for slot in slots(criteria, steps)}
    ids, producers = set(), set()
    from ..contracts.workflow.validation import CLUSTER_RERUN_HINT
    from ..contracts.common.errors import OperationValidationError
    for index, item in enumerate(definitions):
        operation = item['operation']
        if item['id'] in ids or operation['step_id'] in producers:
            raise ValueError('requirement and producer step identities must be unique')
        ids.add(item['id'])
        producers.add(operation['step_id'])
        if any(sha256_canonical(slot) not in legal for slot in item['covers']):
            raise ValueError('requirement covers an absent criterion or expected output: ' + _coverable(criteria, steps))
        delivers = item.get('delivers', ())
        if 'confidence_interval' in delivers and operation['operation_id'] in WITHOUT_INTERVAL:
            raise ValueError(f"{operation['operation_id']} reports no confidence interval: list confidence_interval in "
                             'delivers of the requirement whose operation estimates the quantity')
        if 'robustness_check' in delivers and operation['operation_id'] != 'model.genesis':
            raise ValueError('list robustness_check in delivers of the model.genesis requirement that refits the model')
        try:
            validate_declared_spec(operation['step_id'], operation['operation_id'], operation['spec'])
        except OperationValidationError as exc:
            raise RequirementSpecError(index, str(exc).removesuffix(CLUSTER_RERUN_HINT)) from exc
    return definitions


def definition_addition(old, new):
    """A legacy/draft plan may gain definitions without changing its source contract."""
    if {k: v for k, v in old.items() if k != 'requirements'} != {k: v for k, v in new.items() if k != 'requirements'}:
        return False
    existing = {r['id']: r for r in old.get('requirements', [])}
    incoming = {r['id']: r for r in new.get('requirements', [])}
    return all(incoming.get(key) == value for key, value in existing.items())


def approved_plan_review(project_root, plan):
    """Use one human approval and one ledger generation for requirements and promised work."""
    from ..analysis_ledger import read
    from .plans import Plan

    if plan.status not in {'approved', 'completed'} or plan.approved_version is None:
        return None, None, ()
    ledger = read(project_root)
    fixed = [row for row in ledger if isinstance(row, dict) and row.get('event_type') == 'criteria_fixed'
             and row.get('plan_id') == plan.plan_id and row.get('plan_version') == plan.approved_version]
    if len(fixed) != 1:
        return None, None, ledger
    row = fixed[0]
    if (row.get('authorized_by') != 'user' or row.get('actor') != 'user'
            or not row.get('session_id') or not row.get('event_id')):
        return None, None, ledger
    try:
        snapshot = Plan.from_dict(row['plan_snapshot'])
    except (KeyError, ValueError, AttributeError, TypeError, OverflowError):
        return None, None, ledger
    if snapshot.plan_id != plan.plan_id or snapshot.version != plan.approved_version:
        return None, None, ledger
    return row, snapshot, ledger


def _require_native_forecast_preapproval(record, approval, ledger):
    if (approval is None or approval.get('session_id') != record.agent_session_id
            or approval.get('actor') != 'user' or approval.get('authorized_by') != 'user'):
        raise ValueError('approved_requirement_basis_unverified')
    frozen = record.execution.get('research_specification')
    if not isinstance(frozen, dict):
        raise ValueError('native_forecast_preapproval_unverified')
    event_id = frozen.get('specification_event_id')
    matches = [(index, row) for index, row in enumerate(ledger) if row.get('event_id') == event_id] if event_id else []
    expected = {'event_type': 'specification_status', 'source': 'operation.before_effect', 'actor': 'system',
                'status': 'completed', 'authorized_by': 'user',
                'session_id': record.agent_session_id, 'plan_id': approval['plan_id'],
                'plan_version': approval['plan_version'], 'criteria_event_id': approval['event_id'],
                'proposal_id': record.proposal_id, 'proposal_fingerprint': record.proposal_fingerprint,
                'proposal_revision': record.proposal_revision, 'research_specification': frozen}
    if (frozen.get('criteria_event_id') != approval['event_id'] or len(matches) != 1
            or matches[0][0] <= ledger.index(approval)
            or any(matches[0][1].get(key) != value for key, value in expected.items())):
        raise ValueError('native_forecast_preapproval_unverified')


def _validated_record(project_root, record_id):
    from .operation_records import OperationRecordStore
    from .proposals import ProposalStore
    from .operation_requests import OperationRequest
    root = project_root / 'workbench'
    record = OperationRecordStore(root, create=False).get(record_id)
    proposals = [p for p in ProposalStore(root, create=False).revisions(record.proposal_id)
                 if p.revision == record.proposal_revision and p.fingerprint == record.proposal_fingerprint]
    if len(proposals) != 1:
        raise ValueError('original_proposal_unverified')
    proposal = proposals[0]
    record.require_verified_result(proposal)
    if record.operation_id != 'operation.multi_step':
        raise ValueError('producer_record_kind_not_supported')
    request = OperationRequest.from_arguments(proposal.to_dict())
    workflow = record.outputs.get('workflow_state') or {}
    if workflow.get('status') != 'completed':
        raise ValueError('workflow_not_completed')
    return record, workflow, sha256_canonical(asdict(request))


def _record(project_root, proof, cache):
    record_id = proof['operation_record_id']
    if record_id not in cache:
        try:
            cache[record_id] = _validated_record(project_root, record_id)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            cache[record_id] = exc
    cached = cache[record_id]
    if isinstance(cached, Exception):
        raise cached
    record, workflow, request_sha = cached
    matches = [s for s in record.changes.get('steps', []) if s.get('step_id') == proof['workflow_step_id']]
    state = (workflow.get('steps') or {}).get(proof['workflow_step_id'])
    if len(matches) != 1 or not state or state.get('status') != 'completed' or state.get('error'):
        raise ValueError('producer_step_not_completed')
    return record, matches[0], state, request_sha


def _own_record_id(project_root, step):
    from .operation_records import OperationRecordStore
    from .proposals import ProposalStore

    reviewed = step.proposal_ref
    proposal, = [row for row in ProposalStore(project_root / 'workbench', create=False).revisions(reviewed.proposal_id)
                 if (row.revision, row.fingerprint) == (reviewed.revision, reviewed.fingerprint)]
    return OperationRecordStore.record_id_for(proposal)


def _fitted(state):
    return [{'run_id': branch['run_id'], 'artifact_id': branch['model_id']} for branch in state.get('model_branches') or ()]


def recorded_proofs(project_root, plan, products, records):
    """What each finished plan step itself recorded, by requirement: its reviewed proposal names the one record.

    The products still go through ``verify``; a record that is absent or ran another specification gives no proof.
    """
    from .question_plan_obligations import registered_results

    completion = (plan.completion or {}) if plan else {}
    steps = {step.step_id: step for step in plan.steps if step.proposal_ref and step.status == 'done'} if plan else {}
    found = {}
    for item in completion.get('requirements') or ():
        operation = item['operation']
        step = steps.get(operation['step_id'])
        if step is None:
            continue
        try:
            proof = {'requirement_id': item['id'], 'workflow_step_id': operation['step_id'],
                     'operation_record_id': _own_record_id(project_root, step)}
            record, executed, state, _ = _record(project_root, proof, records)
            if not same_step_spec(operation, executed):
                continue
            artifacts = _fitted(state) or list(registered_results(record, state, products, completion['source']))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if artifacts:
            found[item['id']] = {**proof, 'artifacts': artifacts}
    return found


def planned_fits(project_root, plan, proofs, records):
    """The fits the plan defined before any result was seen, leaving out those it defined as comparisons.

    A step whose outputs no requirement defines counts by what its own reviewed proposal fitted.
    """
    if plan is None:
        return []
    late = {step.step_id for step in plan.steps if step.added_after_results}
    requirements = (plan.completion or {}).get('requirements') or ()
    fits = [ref for item in requirements
            if item['id'] in proofs and item['operation']['step_id'] not in late
            and 'robustness_check' not in (item.get('delivers') or ())
            for ref in proofs[item['id']]['artifacts']]
    defined = {item['operation']['step_id'] for item in requirements} | {
        cover.get('step_id') for item in requirements for cover in item.get('covers') or ()}
    for step in plan.steps:
        if step.step_id in defined | late or step.status != 'done' or not step.proposal_ref:
            continue
        try:
            proof = {'operation_record_id': _own_record_id(project_root, step), 'workflow_step_id': step.step_id}
            fits.extend(_fitted(_record(project_root, proof, records)[2]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return fits


def _source(products, source, ref):
    registered = products.load(source)
    return (registered is not None and registered.sha256 == source['sha256']
            and any(item is registered for item in products.ancestors(ref)))


def _human_confirmation(record):
    confirmation = record.confirmation
    return (record.actor_type in HUMAN_REVIEWERS
            and confirmation.get('actor_type') == record.actor_type
            and confirmation.get('proposal_id') == record.proposal_id
            and confirmation.get('revision') == record.proposal_revision
            and confirmation.get('fingerprint') == record.proposal_fingerprint)


def _published(record, state, ref):
    return (f"{ref['run_id']}:{ref['artifact_id']}" in state.get('artifact_ids', [])
        or ref['run_id'] == record.target['run_id'] and ref['artifact_id'] in state.get('artifact_ids', []))


def _upstream(record, step_id, definitions, *, scientific=True):
    """Project an original completed producer, never resolve a live workflow."""
    workflow = record.outputs['workflow_state']
    if (workflow['workflow_id'] != record.execution.get('workflow_id')
            or not workflow.get('plan_fingerprint')
            or workflow['plan_fingerprint'] != record.execution.get('workflow_plan_fingerprint')):
        raise ValueError('workflow_binding_unverified')
    matches = [s for s in record.changes['steps'] if s['step_id'] == step_id]
    state = workflow['steps'].get(step_id)
    if len(matches) != 1 or not state or state['status'] != 'completed' or state.get('error'):
        raise ValueError('producer_step_not_completed')
    step = matches[0]
    if scientific:
        fixed = definitions.get(step_id)
        if fixed is not None:
            if not same_step_spec(fixed, step):
                raise ValueError('upstream_scientific_spec_changed')
        elif not _human_confirmation(record):
            # An Auto execution receipt is not human approval of an unspecified
            # scientific input. Ask may reuse the exact whole request confirmation.
            raise ValueError('upstream_scientific_definition_unverified')
    return step, state


def _dataset_binding(products, record, step, state, source, definitions, seen):
    from .workflow_runtime_parts.constants import _PRODUCED_DATASET_SCHEMA
    if step['operation_id'] != 'data.subset':
        raise ValueError('typed_dataset_verifier_not_available: ' + step['operation_id'])
    produced = state.get('produced_dataset') or {}
    if not isinstance(produced, dict):
        raise ValueError('produced_dataset_unverified')
    ref = {key: produced.get(key) for key in ('run_id', 'artifact_id')}
    artifact = products.load(ref)
    if (produced.get('schema_version') != _PRODUCED_DATASET_SCHEMA
            or produced.get('run_id') != record.target['run_id'] or not produced.get('node_ref')
            or produced.get('dataset_kind') != 'derived_data'
            or artifact is None or artifact.artifact_type != 'derived_data'
            or artifact.sha256 != produced.get('content_sha256') or not _published(record, state, ref)
            or not state.get('result_fingerprint')
            or produced.get('result_fingerprint') != state['result_fingerprint']):
        raise ValueError('produced_dataset_unverified')
    parent = _step_source(products, record, step, source, definitions, seen)
    if not _source(products, parent, ref):
        raise ValueError('produced_dataset_source_unverified')
    return {**ref, 'sha256': artifact.sha256, 'node_ref': produced['node_ref']}


def _step_source(products, record, step, source, definitions, seen=()):
    if step['step_id'] in seen:
        raise ValueError('cyclic_source_binding')
    commitment = step['spec'].get('source')
    if commitment is None:
        pending, visited = list(step.get('depends_on', [])), set()
        while pending:
            dependency = pending.pop()
            if dependency in visited:
                continue
            visited.add(dependency)
            ancestor, _ = _upstream(record, dependency, definitions, scientific=False)
            contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(ancestor['operation_id'])
            if contract is None or contract.produces_dataset:
                raise ValueError('implicit_dataset_source_unverified; declare a supported persisted source')
            pending.extend(ancestor.get('depends_on', []))
            if ancestor['spec'].get('source'):
                pending.append(ancestor['spec']['source']['from_step'])
        ref = {key: record.target[key] for key in ('run_id', 'artifact_id')}
        artifact = products.load(ref)
        if artifact is None or not _source(products, source, ref):
            raise ValueError('workflow_target_source_unverified')
        return {**ref, 'sha256': artifact.sha256, 'node_ref': record.target['node_ref']}
    # source.from_step itself declares the edge; the compiler inserts it into
    # depends_on while the immutable original proposal may omit that list.
    if commitment['output'] != 'produced_dataset':
        raise ValueError('source_dependency_unverified')
    producer, state = _upstream(record, commitment['from_step'], definitions)
    return _dataset_binding(products, record, producer, state, source, definitions, (*seen, step['step_id']))


def _model_kernel(products, record, state, branch, source):
    from ..artifacts import read_json
    from ..services.server_run_artifacts import read_completion_dataset_source
    from ..contracts.model.inference_kernel import validate_inference_kernel
    model_id = branch.get('model_id')
    frozen = branch.get('branch_spec')
    if not isinstance(model_id, str) or not model_id or not isinstance(frozen, dict) or frozen.get('by_group'):
        raise ValueError('single_model_binding_unverified')
    ref = {'run_id': branch['run_id'], 'artifact_id': model_id}
    kernel_ref = {**ref, 'artifact_id': 'inference_kernel_' + model_id}
    kernel = products.load(kernel_ref)
    if (model_id not in branch.get('artifact_ids', []) or not _published(record, state, ref)
            or kernel is None or kernel.artifact_type != 'inference_kernel'
            or kernel.sha256 != branch.get('inference_kernel_sha256')
            or (kernel.payload or {}).get('model_id') != model_id):
        raise ValueError('inference_kernel_unverified')
    validate_inference_kernel(kernel.payload)
    run = products.runs / ref['run_id']
    manifest = read_json(run / 'run_manifest.json')
    if not isinstance(manifest, dict):
        raise ValueError('model_run_manifest_unverified')
    origin = manifest.get('dataset_source') or {}
    lineage = read_completion_dataset_source(run)
    if (manifest.get('status') != 'completed' or lineage is None
            or lineage['source'] != {k: source[k] for k in ('run_id', 'artifact_id', 'sha256')}
            or origin.get('source_run_id') != source['run_id']
            or origin.get('source_artifact_id') != source['artifact_id']
            or origin.get('source_sha256') != source['sha256'] or origin.get('op_node_id') != source['node_ref']
            or not _source(products, source, ref)):
        raise ValueError('model_input_source_unverified')
    return ref


def _run_outcome(products, ref):
    """The outcome a family without y_column in its result was fitted on, from the run manifest _model_kernel verified."""
    from ..artifacts import read_json
    manifest = read_json(products.runs / ref['run_id'] / 'run_manifest.json')
    return manifest.get('y') if isinstance(manifest, dict) else None


def _declares_nothing(value):
    """An empty mapping or list sets nothing, so a field the fit does not record may carry one."""
    return isinstance(value, (dict, list)) and not value


def _recorded(spec):
    from ..contracts.model.family import model_family_contract
    from ..research_specifications import recorded_fields

    from ..contracts.common.errors import OperationValidationError

    try:
        return recorded_fields(model_family_contract(spec.get('model_family', 'ols')))
    except (KeyError, ValueError, OperationValidationError):
        raise ValueError('model_scientific_spec_changed') from None


def _declared_freeze(spec, branch):
    """The approved declaration in the form the fit records, by the function the runtime freezes with."""
    from ..contracts.model.family import model_family_contract
    from ..research_specifications import frozen_branch_spec

    from ..contracts.common.errors import OperationValidationError

    family = spec.get('model_family', 'ols')
    try:
        return frozen_branch_spec({**spec, 'model_family': family}, branch, model_family_contract(family))
    except (KeyError, TypeError, ValueError, OperationValidationError):
        raise ValueError('model_scientific_spec_changed') from None


def _model_output(products, definition, record, state, refs, source, definitions):
    spec = definition['operation']['spec']
    step, _ = _upstream(record, definition['operation']['step_id'], definitions)
    input_source = _step_source(products, record, step, source, definitions)
    branches = state.get('model_branches') or []
    expected = spec.get('branches') or []
    if not expected or len(branches) != len(expected):
        raise ValueError('model_branches_unverified')
    verified = []
    for requested in expected:
        candidates = [b for b in branches if b.get('branch_id') == requested['branch_id']]
        if len(candidates) != 1:
            raise ValueError('model_branch_ambiguous')
        branch = candidates[0]
        executed_branch = next((b for b in step['spec'].get('branches') or []
                                if isinstance(b, dict) and b.get('branch_id') == requested['branch_id']), {})
        ref = _model_kernel(products, record, state, branch, input_source)
        if ref not in refs or f"{ref['run_id']}:{ref['artifact_id']}" not in state.get('artifact_ids', []):
            raise ValueError('model_not_published_by_this_step')
        artifact = products.load(ref)
        model = products.model(ref, artifact)
        if model is None or model.get('model_id') != ref['artifact_id'] or not _source(products, source, ref):
            raise ValueError('model_or_source_unverified')
        frozen = branch.get('branch_spec') or {}
        outcome = model['y_column'] if 'y_column' in model else _run_outcome(products, ref)
        if model.get('model_type') == 'iv_2sls':
            actual = model.get('point_definition')
            kernel = products.load({**ref, 'artifact_id': 'inference_kernel_' + ref['artifact_id']}).payload
            if (not isinstance(actual, dict)
                    or sha256_canonical(actual) != model.get('point_estimation_fingerprint')
                    or actual.get('family') != 'iv_2sls' or actual.get('intercept') is not True
                    or actual.get('outcome') != [requested['outcome']]
                    or actual.get('exogenous') != ['Intercept', *requested['predictors']]
                    or actual.get('endogenous') != spec.get('iv_endog')
                    or actual.get('instruments') != spec.get('iv_instruments')
                    or len(str(actual.get('actual_design_sha256', ''))) != 64
                    or requested.get('categorical') or requested.get('polynomials')
                    or kernel.get('param_names') != actual['exogenous'] + actual['endogenous']
                    or kernel.get('nobs') != model['nobs']
                    or kernel.get('covariance_estimator') != frozen.get('covariance')):
                raise ValueError('iv_runtime_definition_unverified')
            outcome = actual['outcome'][0]
        step_fields, branch_fields = _recorded(spec)
        for key, value in spec.items():
            if key in {'branches', 'source'}:
                continue
            if (key not in step_fields and not _declares_nothing(value) or key not in step['spec']
                    or key == 'model_options' and not isinstance(value, dict)):
                raise ValueError('model_scientific_fields_unverified: ' + key)
        for key, value in requested.items():
            if key == 'branch_id':
                continue
            if key not in branch_fields and not _declares_nothing(value) or key not in executed_branch:
                raise ValueError('model_scientific_fields_unverified: branches.' + key)
        if frozen != _declared_freeze(spec, requested) or outcome != requested['outcome']:
            raise ValueError('model_scientific_spec_changed')
        if model.get('model_type') in {'panel_ols', 'iv_2sls', 'survival_cox', 'did'}:
            companion = products.load({**ref, 'artifact_id': branch['model_id'] + '.completion'})
            if companion is None:
                raise ValueError('native_model_completion_unverified')
            verified.append({**ref, 'artifact_id': branch['model_id'] + '.completion', 'sha256': companion.sha256})
        verified.append({**ref, 'sha256': artifact.sha256})
    if any(ref not in [{'run_id': b['run_id'], 'artifact_id': b['model_id']} for b in branches] for ref in refs):
        raise ValueError('unrelated_artifact_reference')
    return verified


def _iv_ar_output(products, definition, record, state, refs, source, definitions,
                  proofs, read_record, approved):
    from .completion_profiles import iv_ar_wrapper, verified_iv_ar
    from .postestimation_steps import model_step_reference
    step, _ = _upstream(record, definition['operation']['step_id'], definitions)
    input_source = _step_source(products, record, step, source, definitions)
    spec = step['spec']
    symbolic = model_step_reference(spec['model_ref'])
    candidates = []
    if symbolic is not None:
        producer, produced = _upstream(record, symbolic[0], definitions)
        candidates = [(record, producer, produced, branch) for branch in produced.get('model_branches', [])
                      if branch.get('branch_id') == symbolic[1]]
    else:
        target = {'run_id': spec.get('model_run_id', record.target['run_id']), 'artifact_id': spec['model_ref']}
        for producer in definitions.values():
            if producer['operation_id'] != 'model.genesis':
                continue
            matches = [p for p in proofs if p['workflow_step_id'] == producer['step_id']]
            if len(matches) != 1:
                continue
            owner, executed, produced, _ = read_record(matches[0])
            if not same_step_spec(producer, executed):
                raise ValueError('upstream_scientific_spec_changed')
            if not approved and not _human_confirmation(owner):
                raise ValueError('human_request_confirmation_or_approved_basis_required')
            candidates.extend((owner, executed, produced, b) for b in produced.get('model_branches', [])
                if {'run_id': b.get('run_id'), 'artifact_id': b.get('model_id')} == target)
    if len(candidates) != 1:
        raise ValueError('iv_ar_model_producer_unverified')
    owner, producer, produced, branch = candidates[0]
    if producer['operation_id'] != 'model.genesis':
        raise ValueError('typed_model_producer_not_available')
    model_source = _step_source(products, owner, producer, source, definitions)
    if input_source != model_source:
        raise ValueError('iv_ar_model_source_unverified')
    model_refs = [{'run_id': b['run_id'], 'artifact_id': b['model_id']} for b in produced['model_branches']]
    _model_output(products, {'operation': producer}, owner, produced, model_refs, source, definitions)
    main_ref = {'run_id': branch['run_id'], 'artifact_id': branch['model_id']}
    main = products.model(main_ref, products.load(main_ref))
    verified = []
    for ref in refs:
        artifact = products.load(ref)
        wrapper = iv_ar_wrapper(artifact)
        origin = (wrapper or {}).get('source') or {}
        execution = (wrapper or {}).get('execution') or {}
        if (not _published(record, state, ref) or wrapper is None
                or origin.get('workflow_id') != record.outputs.get('workflow_id')
                or origin.get('workflow_step_id') != state['step_id']
                or origin.get('workflow_step_fingerprint') != state['fingerprint']
                or origin.get('run_id') != record.target['run_id']
                or execution.get('workflow_id') != record.outputs.get('workflow_id')
                or execution.get('plan_fingerprint') != record.execution.get('workflow_plan_fingerprint')
                or any(origin.get(k) != input_source[k] for k in ('artifact_id', 'sha256', 'node_ref'))
                or not _source(products, source, ref)):
            raise ValueError('iv_ar_published_source_unverified')
        region = verified_iv_ar(products, main_ref, main, ref, artifact)
        if not isinstance(region, dict):
            raise ValueError('iv_ar_model_binding_unverified')
        certificate = region.get('global_certification') or {}
        computation = region.get('computation') or {}
        common = {'coefficient_order', 'cauchy_bound', 'distinct_real_roots', 'root_brackets',
                  'cell_accepted', 'boundary_tolerance'}
        if (certificate.get('status') != 'certified'
                or certificate.get('arithmetic') != 'exact_binary64_input_rationals'
                or not common <= certificate.keys()
                or region.get('kind') not in {'interval', 'singleton', 'whole_line', 'ray_below',
                    'ray_above', 'union_of_rays', 'disjoint', 'empty'}
                or not isinstance(region.get('components'), list)
                or not region.get('critical_binary64_ratio') or region.get('coverage_certified') is not False):
            raise ValueError('iv_ar_global_certificate_unverified')
        if region.get('method') == 'robust_hc0':
            if computation.get('certification_target') != 'original_binary64_observations':
                raise ValueError('iv_ar_original_input_unverified')
            if computation.get('path') == 'verified_numpy':
                reduction = certificate.get('reduction') or {}
                if (certificate.get('algorithm') != 'gamma_moments_rational_intervals_sturm_bernstein_v1'
                        or certificate.get('input_topology_certified') is not True
                        or not all(certificate.get(k) for k in ('numerator_coefficient_bounds',
                            'denominator_coefficient_bounds', 'denominator_proof'))
                        or not {'root_proofs', 'complement_proof'} <= certificate.keys()
                        or reduction.get('rows') != main['nobs']
                        or len(str(reduction.get('input_sha256', ''))) != 64
                        or not all(reduction.get(k) for k in ('gamma_steps', 'gamma', 'underflow_allowance', 'moment_bounds'))):
                    raise ValueError('iv_ar_original_input_unverified')
            elif computation.get('path') != 'exact_fallback':
                raise ValueError('iv_ar_original_input_unverified')
        elif region.get('method') != 'homoskedastic':
            raise ValueError('iv_ar_method_unverified')
        if (region.get('method') == 'homoskedastic' or computation.get('path') == 'exact_fallback') and (
                certificate.get('algorithm') != 'sturm_sign_decomposition_v1'
                or not certificate.get('numerator') or not certificate.get('denominator')):
            raise ValueError('iv_ar_global_certificate_unverified')
        verified.append({**ref, 'sha256': artifact.sha256})
    return verified


def _joint_f_output(products, definition, record, state, refs, source, definitions):
    step, _ = _upstream(record, definition['operation']['step_id'], definitions)
    candidates = []
    for dependency in step.get('depends_on', []):
        producer, produced_state = _upstream(record, dependency, definitions, scientific=False)
        for branch in produced_state.get('model_branches') or []:
            if branch.get('branch_id') == step['spec']['branch_id']:
                candidates.append((producer, produced_state, branch))
    if len(candidates) != 1:
        raise ValueError('model_branch_ambiguous')
    producer, produced_state, branch = candidates[0]
    _upstream(record, producer['step_id'], definitions)
    if producer['operation_id'] != 'model.genesis':
        raise ValueError('typed_model_producer_not_available')
    input_source = _step_source(products, record, producer, source, definitions)
    model_ref = _model_kernel(products, record, produced_state, branch, input_source)
    producer_refs = [{'run_id': b['run_id'], 'artifact_id': b['model_id']}
                     for b in produced_state['model_branches']]
    _model_output(products, {'operation': producer}, record, produced_state, producer_refs, source, definitions)
    if _step_source(products, record, step, source, definitions) != input_source:
        raise ValueError('joint_f_model_source_unverified')
    verified = []
    for ref in refs:
        qualified = f"{ref['run_id']}:{ref['artifact_id']}"
        if qualified not in state.get('artifact_ids', []) and ref['artifact_id'] not in state.get('artifact_ids', []):
            raise ValueError('test_not_published_by_this_step')
        artifact = products.load(ref)
        payload = artifact.payload if artifact else None
        result = (payload or {}).get('result') or {}
        origin = (payload or {}).get('source') or {}
        if (origin.get('model_run_id') != model_ref['run_id'] or origin.get('model_artifact_id') != model_ref['artifact_id']
                or result.get('branch_id') != branch['branch_id']
                or result.get('covariance') != branch['branch_spec'].get('covariance')):
            raise ValueError('joint_f_model_binding_unverified')
        if (artifact is None or artifact.artifact_type != 'statistical_test'
                or payload.get('schema_version') != 'workbench.workflow.post-estimation/v1'
                or origin.get('workflow_step_id') != state['step_id']
                or origin.get('workflow_id') != record.outputs.get('workflow_id')
                or origin.get('workflow_step_fingerprint') != state['fingerprint']
                or any(origin.get(k) != input_source[k] for k in ('artifact_id', 'sha256', 'node_ref'))
                or result.get('schema_version') != 'workbench.model.joint-f-test/v1'
                or result.get('test') != 'joint_f_test' or result.get('distribution') != 'F'
                or result.get('term_selectors') != definition['operation']['spec'].get('term_selectors')
                or not _source(products, source, ref)):
            raise ValueError('typed_joint_f_result_unverified')
        if not all(type(result.get(k)) in (int, float) and math.isfinite(result[k])
                   for k in ('f_statistic', 'p_value', 'numerator_df', 'denominator_df')):
            raise ValueError('joint_f_result_not_computed')
        if not 0 <= result['p_value'] <= 1 or result['f_statistic'] < 0 or min(result['numerator_df'], result['denominator_df']) <= 0:
            raise ValueError('joint_f_result_not_computed')
        verified.append({**ref, 'sha256': artifact.sha256})
    return verified


def _report_output(products, record, state, refs, source, selected_evidence):
    from .completion import report_missing_sources
    selected = [ref for key in ('models', 'diagnostics', 'sensitivity', 'results')
                for ref in (selected_evidence or {}).get(key, [])]
    verified = []
    for ref in refs:
        artifact = products.load(ref)
        published = (f"{ref['run_id']}:{ref['artifact_id']}" in state.get('artifact_ids', [])
            or ref['run_id'] == record.target.get('run_id') and ref['artifact_id'] in state.get('artifact_ids', []))
        if (not published or artifact is None or artifact.artifact_type != 'report'
                or not ((artifact.payload or {}).get('sections') or
                        artifact.suffix in {'.html', '.pdf', '.md'} and artifact.size_bytes > 0)
                or not _source(products, source, ref)
                or report_missing_sources(products, ref, selected)):
            raise ValueError('registered_report_or_result_sources_unverified')
        verified.append({**ref, 'sha256': artifact.sha256})
    return verified


def _arima_intervals(path, periods, critical):
    import numpy as np
    from ..native_time_series import _interval_forecast

    fields = ('time', 'mean', 'observation_variance', 'lower', 'upper')
    if (not isinstance(path, dict) or path.get('steps') != list(range(1, periods + 1))
            or any(not isinstance(path.get(key), list) or len(path[key]) != periods for key in fields)
            or any(type(value) not in (int, float) for key in fields[1:] for value in path[key])):
        return False
    try:
        values = np.column_stack((path['mean'], path['observation_variance'])).astype(np.float64)
        return path == _interval_forecast(values, path['time'], critical, 'ARIMA')
    except (OverflowError, ValueError, TypeError):
        return False


def _statistical_capability(operation_id):
    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation_id)
    if contract and contract.capability_kind == 'statistical_test' and contract.semantic_validator_key == 'workflow_capability':
        return contract
    return None


def _statistical_output(products, step, record, state, refs, source, definitions):
    from ..services.server_run_artifacts import matches_step_receipt

    operation = step['operation_id']
    contract = _statistical_capability(operation)
    _upstream(record, step['step_id'], definitions)
    parent = _step_source(products, record, step, source, definitions)
    expected_source = {**parent, 'operation_id': operation, 'workflow_id': record.execution['workflow_id'],
                       'workflow_step_id': step['step_id'], 'workflow_step_fingerprint': state['fingerprint']}
    if len(refs) != 1 or not _published(record, state, refs[0]) or state.get('result_fingerprint') != state['fingerprint']:
        raise ValueError('statistical_test_producer_unverified')
    ref = refs[0]
    artifact = products.load(ref)
    if not matches_step_receipt(state, artifact) or artifact.artifact_type != 'workflow_capability_result' or not _source(products, source, ref):
        raise ValueError('statistical_test_source_unverified')
    envelope = artifact.payload or {}
    capability = WORKFLOW_STEP_SPEC_CONTRACTS.resolve(operation)
    request = capability.request(step['spec'])
    if (envelope.get('schema_version') != 'workbench.workflow.capability/v1' or envelope.get('source') != expected_source
            or not same_request(envelope.get('request'), request)
            or envelope.get('result_schema') != contract.output_schema_ref):
        raise ValueError('statistical_test_approved_request_unverified')
    result = envelope.get('result')
    capability.adapter.validate_result(operation, result)
    computed = result.get('result')
    if (not isinstance(computed, dict) or computed.get('error') or computed.get('status') not in (None, 'completed')
            or not isinstance(computed.get('results'), list) or not computed['results']
            or result.get('source_columns') != request['column_bindings']['columns']):
        raise ValueError('statistical_test_result_unverified')
    return [{**ref, 'sha256': artifact.sha256}]


def _exploration_output(products, definition, record, state, refs, source, definitions):
    from ..contracts.workflow.validation import workflow_explorations
    from ..services.model_evidence import registered_result
    from ..services.workflow_runtime_parts.projection import exploration_digest
    from ..statistical_exploration_spec import exploration_fingerprint

    step, _ = _upstream(record, definition['operation']['step_id'], definitions)
    parent = _step_source(products, record, step, source, definitions)
    requested = {exploration_fingerprint(parent['sha256'], spec): spec.to_dict()
                 for spec in workflow_explorations(step['spec'])}
    digests = {}
    for ref in refs:
        artifact = products.load(ref)
        if (artifact is None or artifact.artifact_type != 'statistical_exploration' or not _published(record, state, ref)
                or not registered_result(products, ref, artifact) or not _source(products, parent, ref)):
            raise ValueError('exploration_result_unverified')
        payload = artifact.payload
        stored = {**(payload.get('spec') or {}), 'derived_definitions': []}
        if payload.get('fingerprint') not in requested and stored != payload.get('spec') and any(
                stored == {**spec, 'derived_definitions': []} for spec in requested.values()):
            raise ValueError('typed_artifact_verifier_not_available: statistical.explore on replayed columns')
        if (payload.get('source_artifact_id') != parent['artifact_id'] or payload.get('source_sha256') != parent['sha256']
                or payload.get('spec') != requested.pop(payload.get('fingerprint'), None)):
            raise ValueError('exploration_request_unverified')
        digests[ref['artifact_id']] = artifact.sha256
    if requested:
        raise ValueError('exploration_result_missing')
    if state.get('product_sha256') is not None and exploration_digest(digests) != state['product_sha256']:
        raise ValueError('exploration_result_changed')
    return [{**ref, 'sha256': digests[ref['artifact_id']]} for ref in refs]


def _asked_results(products, definitions, rows):
    """Check every named result the person asked for against the verified products of its requirement."""
    from ..services.model_evidence import has_coefficient_interval, reports_interval

    if not any(definition.get('delivers') for definition in definitions):
        return
    fits = {}
    for definition, row in zip(definitions, rows, strict=True):
        if row['status'] == 'verified' and definition['operation']['operation_id'] == 'model.genesis':
            models = [products.model(ref, products.load(ref)) for ref in row['verified_artifacts']
                      if not ref['artifact_id'].endswith('.completion')]
            fits[row['id']] = list(zip([branch['outcome'] for branch in definition['operation']['spec']['branches']],
                                       models, strict=True))

    def states_interval(definition, row):
        if row['id'] in fits:
            return all(reports_interval(model['coefficients'] if has_coefficient_interval(model) else model)
                       for _, model in fits[row['id']])
        return definition['operation']['operation_id'] in VERIFIED_INTERVAL or any(
            reports_interval(products.load(ref).payload) for ref in row['verified_artifacts'])

    for definition, row in zip(definitions, rows, strict=True):
        delivers = definition.get('delivers')
        if not delivers or row['status'] != 'verified':
            continue
        found = {}
        if 'confidence_interval' in delivers:
            found['confidence_interval'] = states_interval(definition, row)
        if 'robustness_check' in delivers:
            found['robustness_check'] = any(
                outcome == other_outcome
                and model['point_estimation_fingerprint'] != other['point_estimation_fingerprint']
                for outcome, model in fits[row['id']] for listed in fits.values() for other_outcome, other in listed)
        row['delivers'] = [{'result': name, 'status': 'delivered' if found[name] else 'missing'} for name in delivers]
        if missing := [name for name in delivers if not found[name]]:
            row.update(status='unverified', reason=ASKED_RESULT_MISSING + ', '.join(missing))


ASKED_RESULT_MISSING = 'asked_result_missing: '


def _native_arima_output(products, definition, record, state, refs, source, definitions):
    from ..native_research import native_result_operation
    from ..native_time_series import _prediction_level

    step_id = definition['operation']['step_id']
    step, _ = _upstream(record, step_id, definitions)
    operation = step['operation_id']
    if len(refs) != 1 or not _published(record, state, refs[0]):
        raise ValueError('native_forecast_producer_unverified')
    ref = refs[0]
    artifact = products.load(ref)
    if (artifact is None or artifact.artifact_type != 'workflow_capability_result'
            or native_result_operation(ref['artifact_id']) != operation or not _source(products, source, ref)):
        raise ValueError('native_forecast_source_unverified')
    input_source = _step_source(products, record, step, source, definitions)
    expected_source = {**input_source, 'workflow_id': record.execution['workflow_id'], 'workflow_step_id': step_id,
                       'workflow_step_fingerprint': state['fingerprint'], 'operation_id': operation}
    envelope = artifact.payload or {}
    if (envelope.get('schema_version') != 'workbench.workflow.capability/v1' or envelope.get('source') != expected_source
            or state.get('result_fingerprint') != state['fingerprint']):
        raise ValueError('native_forecast_source_unverified')

    spec = step['spec']
    if not {'forecast_periods', 'holdout_periods', 'confidence_level'} <= spec['options'].keys():
        raise ValueError('native_forecast_options_must_be_explicit')
    request = WORKFLOW_STEP_SPEC_CONTRACTS.resolve(operation).request(spec)
    if not same_request(envelope.get('request'), request):
        raise ValueError('native_forecast_request_unverified')

    options = request['options']
    periods, holdout_periods = options['forecast_periods'], options['holdout_periods']
    level, critical = _prediction_level(options['confidence_level'])
    result, local = envelope.get('result'), envelope.get('local_detail')
    if not isinstance(result, dict) or not isinstance(local, dict):
        raise ValueError('native_forecast_output_unverified')
    policy, forecast = result.get('policy'), result.get('forecast')
    rows = result.get('n_rows')
    expected_policy = {**request['column_bindings'], 'deterministic': options['deterministic'],
                       'order': [options[key] for key in ('ar_order', 'differences', 'ma_order')]}
    if (result.get('operation_id') != operation or result.get('model') != 'arima' or type(rows) is not int
            or rows != state['row_counts'].get('n_rows') or not isinstance(policy, dict)
            or any(policy.get(key) != value for key, value in expected_policy.items())):
        raise ValueError('native_forecast_output_unverified')
    if not isinstance(forecast, dict) or type(forecast.get('steps')) is not int or forecast['steps'] != periods:
        raise ValueError('native_forecast_horizon_unverified')
    if (policy.get('confidence_level') != level or policy.get('forecast_interval') != 'gaussian_plugin'
            or not _arima_intervals(local.get('forecast'), periods, critical)):
        raise ValueError('native_forecast_interval_unverified')
    for name, index in (('first', 0), ('last', -1)):
        if forecast.get(name) != {key: local['forecast'][key][index] for key in ('mean', 'lower', 'upper')}:
            raise ValueError('native_forecast_interval_unverified')

    holdout = result.get('holdout')
    if holdout_periods:
        if (not isinstance(holdout, dict) or holdout.get('status') != 'completed'
                or policy.get('holdout_method') != 'training_prefix_fit_fixed_origin'):
            raise ValueError('native_forecast_holdout_unverified')
        observed, missing = holdout.get('n_observed'), holdout.get('n_missing')
        metrics = holdout.get('metrics')
        if (type(observed) is not int or observed <= 0 or type(missing) is not int or missing < 0
                or observed + missing != holdout_periods or holdout.get('training_steps') != rows - holdout_periods
                or not isinstance(metrics, dict)
                or any(type(metrics.get(key)) not in (int, float) or not 0 <= metrics[key] < math.inf
                       for key in ('mae', 'rmse', 'interval_coverage'))
                or metrics['interval_coverage'] > 1
                or not _arima_intervals(local.get('holdout_forecast'), holdout_periods, critical)):
            raise ValueError('native_forecast_holdout_unverified')
    elif holdout is not None or 'holdout_forecast' in local:
        raise ValueError('native_forecast_holdout_unverified')
    return [{**ref, 'sha256': artifact.sha256}]


def verify(project_root, plan, products, selected_evidence=None, *, answer_steps=None, recorded=None):
    """Return small verification metadata; never write records or replay an effect."""
    from pathlib import Path
    project_root = Path(project_root)
    required = slots(plan.criteria, plan.steps) if plan else []
    result = {'plan_id': plan.plan_id if plan else '', 'plan_version': plan.version if plan else 0,
        'basis_sha256': basis(plan) if plan else '', 'status': 'requirements_met',
        'requirements': [], 'unbound_slots': []}
    focused = plan and plan.completion and plan.completion.get('scope') == 'question'
    records = {}
    inferred_proofs = []
    review = None
    if focused and plan.approved_version is not None:
        from .question_plan_obligations import verify_steps
        review = approved_plan_review(project_root, plan)
        missing, inferred_proofs, verified_outputs = verify_steps(project_root, plan, products, records,
                                                                  answer_steps=answer_steps, review=review)
        if verified_outputs:
            result['verified_proposal_outputs'] = verified_outputs
        if missing:
            result.update(status='partial', missing_plan_steps=missing)
        if not plan.completion.get('requirements'):
            if not missing:
                result['status'] = 'not_machine_checked' if required else 'not_required'
                result['unbound_slots'] = required
            return result
    elif not plan or not plan.completion or focused:
        result['status'] = 'not_required'
        return result
    try:
        definitions = validate_definitions(plan.completion, plan.criteria, plan.steps)
    except (ValueError, TypeError, KeyError) as exc:
        result['status'] = 'partial'
        result['unbound_slots'] = required
        result['requirements'] = [{'id': '', 'status': 'unverified', 'reason': str(exc), 'verified_artifacts': []}]
        return result
    proofs = (plan.completion_evidence or {}).get('requirements', [])
    proof_valid = Draft202012Validator(PROOFS_SCHEMA).is_valid(proofs)
    approval, snapshot, ledger = review or approved_plan_review(project_root, plan)
    if snapshot is None or basis(snapshot) != result['basis_sha256']:
        approval = None
    approved = approval is not None
    source = plan.completion['source']
    covered = {sha256_canonical(slot) for item in definitions for slot in item['covers']}
    result['unbound_slots'] = [slot for slot in required if sha256_canonical(slot) not in covered]
    definitions_by_step = {d['operation']['step_id']: d['operation'] for d in definitions}
    for definition in definitions:
        row = {'id': definition['id'], 'status': 'unverified', 'reason': '', 'verified_artifacts': []}
        result['requirements'].append(row)
        own = None
        try:
            if plan.status == 'needs_approval':
                raise ValueError('approved_requirement_basis_unverified')
            operation_id = definition['operation']['operation_id']
            if not _statistical_capability(operation_id) and operation_id not in {'model.genesis', 'model.joint_f_test', 'report.compose', 'data.subset', 'iv.ar_confidence',
                                    'time_series.native_arima', 'statistical.explore'}:
                raise ValueError('typed_artifact_verifier_not_available: ' + operation_id)
            matches = [p for p in proofs if p['requirement_id'] == definition['id']] if proof_valid else []
            if not matches and proof_valid:
                matches = [p for p in inferred_proofs if p['requirement_id'] == definition['id']]
            own = not matches and proof_valid and (recorded or {}).get(definition['id'])
            if own:
                matches = [own]
            if len(matches) != 1:
                raise ValueError('unique_execution_evidence_required')
            proof = matches[0]
            record, step, state, request_sha = _record(project_root, proof, records)
            if not same_step_spec(definition['operation'], step):
                raise ValueError('executed_scientific_spec_changed')
            if operation_id in FROZEN_BEFORE_EXECUTION:
                _require_native_forecast_preapproval(record, approval, ledger)
            if not approved and not _human_confirmation(record):
                raise ValueError('human_request_confirmation_or_approved_basis_required')
            if _statistical_capability(operation_id):
                row['verified_artifacts'] = _statistical_output(products, step, record, state, proof['artifacts'],
                    source, definitions_by_step)
            elif operation_id == 'report.compose':
                row['verified_artifacts'] = _report_output(products, record, state, proof['artifacts'], source, selected_evidence)
            elif operation_id == 'iv.ar_confidence':
                row['verified_artifacts'] = _iv_ar_output(products, definition, record, state, proof['artifacts'], source,
                    definitions_by_step, proofs, lambda p: _record(project_root, p, records), approved)
            elif operation_id == 'data.subset':
                _upstream(record, step['step_id'], definitions_by_step)
                binding = _dataset_binding(products, record, step, state, source, definitions_by_step, ())
                if proof['artifacts'] != [{k: binding[k] for k in ('run_id', 'artifact_id')}]:
                    raise ValueError('produced_dataset_proof_unverified')
                row['verified_artifacts'] = [{k: binding[k] for k in ('run_id', 'artifact_id', 'sha256')}]
            elif operation_id == 'statistical.explore':
                row['verified_artifacts'] = _exploration_output(products, definition, record, state, proof['artifacts'],
                    source, definitions_by_step)
            elif operation_id == 'time_series.native_arima':
                row['verified_artifacts'] = _native_arima_output(products, definition, record, state, proof['artifacts'],
                    source, definitions_by_step)
            else:
                reader = _model_output if operation_id == 'model.genesis' else _joint_f_output
                row['verified_artifacts'] = reader(products, definition, record, state, proof['artifacts'], source, definitions_by_step)
            row['status'] = 'verified'
            # A digest is recorded by the verifier, not accepted from the caller.
            row['reason'] = 'verified_registered_producer; request_sha256=' + request_sha
        except (OSError, ValueError, KeyError, TypeError) as exc:
            row['reason'] = 'unique_execution_evidence_required' if own else str(exc)
    _asked_results(products, definitions, result['requirements'])
    if not definitions:
        result['requirements'].append({'id': '', 'status': 'unverified',
            'reason': 'No machine-checkable approved deliverable definitions were saved; retain partial completion for human takeover.',
            'verified_artifacts': []})
    # Only evidence that contradicts an approved definition blocks delivery. A criterion in free
    # text, an operation with no typed verifier, or a proof the Agent did not hand-copy cannot be
    # satisfied by any further analysis: 8 nudges each on panel and survival Auto (2026-10-31),
    # with the playbook's fit, diagnostics, sensitivity and report all checked separately.
    unchecked = [r for r in result['requirements'] if r['status'] != 'verified' and _not_checkable(r['reason'])]
    result['unchecked_requirements'] = [r['id'] for r in unchecked if r['id']]
    if any(r['status'] != 'verified' and not _not_checkable(r['reason']) for r in result['requirements']):
        result['status'] = 'partial'
    elif plan.status == 'needs_approval':
        result['status'] = 'partial'  # a plan waiting for the person is never delivered
    elif unchecked or result['unbound_slots']:
        result['status'] = 'not_machine_checked'
    if focused and (result.get('missing_plan_steps') or unchecked or result['unbound_slots']):
        result['status'] = 'partial'
    return result


def _not_checkable(reason):
    return (reason.startswith('typed_artifact_verifier_not_available') or reason == 'unique_execution_evidence_required'
            or reason.startswith('No machine-checkable'))
