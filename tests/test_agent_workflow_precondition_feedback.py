"""Generic managed-head conflicts are actionable; internal faults stay opaque."""
import copy
import json
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from tests.operation_request_fixtures import call_tool, tool_definition
from workbench.agent.chains import ChainStore
from workbench.agent.context_tools_support.tool_specs import chain_tool_specs
from workbench.agent.operation_definitions import SERVER_BOUND_CONTEXT
from workbench.agent.operations import OperationRegistry
from workbench.agent.orchestration_proposals import OrchestrationProposals
from workbench.agent.orchestration_tools import OrchestrationTools
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolRegistry, ToolVisibleError


class Binding(OrchestrationTools, OrchestrationProposals):
    main_session_id = "project"


def binding(tmp_path, snapshot):
    host = Binding()
    host.repository = JsonlSessionRepository(tmp_path/'workbench')
    host.repository.create_session('conversation', chain_id='chain', role='chain')
    ChainStore(host.repository.root).create_root(chain_id='chain', run_family_id='family',
        active_head_run_id='seed-run', agent_session_id='conversation')
    host.context_provider = SimpleNamespace(inspect_node_context=snapshot)
    return host


def arguments(head='branch-run'):
    return {'operation_id':'operation.multi_step','operation_version':'v1',
        'target':{'run_id':'branch-run','node_ref':'stage:cleaned','artifact_id':'cleaned_dataset'},
        'preconditions':{'active_head_run_id':head,'context_version':'node-operation-context/v1',
            'context_fingerprint':'original','owner_resolution':'single_candidate'},
        'changes':{'steps':[{'step_id':'summary','operation_id':'statistical.explore',
            'spec':{'operation':'summarize','selected_columns':['income']}}]},
        'evidence_refs':[],'expected_effect':['Summarize selected data.'],'risks':['No causal inference.']}


def execute(host, submitted):
    registry = ToolRegistry()
    registry.register(tool_definition('run_operation', 'proposal', OperationRegistry().proposal_tool_schema(),
        lambda args,ctx:host._bind_workflow_preconditions(args,session_id=ctx.session_id)))
    return call_tool(registry, 'proposal-call', 'run_operation', submitted, session_id='conversation')


def test_a_miscopied_head_beside_a_target_on_the_head_says_to_copy_the_target(tmp_path):
    """QRData 054 and 283 (3f281a47 round) targeted the head and miscopied it into preconditions."""
    def forbidden(request):
        raise AssertionError('conflicting head must not reach source inspection')
    host = binding(tmp_path, forbidden)
    submitted = arguments(head='seed-run_seed-run')
    submitted['target']['run_id'] = 'seed-run'
    saved = copy.deepcopy(submitted)
    result = execute(host, submitted)
    assert not result.ok and result.error == 'ToolVisibleError'
    message = result.error_details[0]['message']
    assert message.startswith('ACTIVE_HEAD_MISMATCH') and 'not executed' in message
    assert 'Copy seed-run exactly into preconditions.active_head_run_id' in message
    assert submitted == saved


def test_branch_as_head_refusal_names_durable_head_and_original_source_without_rebinding(tmp_path):
    def forbidden(request):
        raise AssertionError('conflicting head must not reach source inspection')
    host = binding(tmp_path, forbidden)
    submitted = arguments()
    saved = copy.deepcopy(submitted)
    result = execute(host, submitted)
    assert not result.ok and result.error == 'ToolVisibleError'
    message = result.error_details[0]['message']
    assert 'ACTIVE_HEAD_MISMATCH' in message
    assert 'seed-run' in message and 'branch-run' in message and 'stage:cleaned' in message
    assert 'inspect_node_context' in message and 'run_id' in message
    assert 'active_head_run_id' in message and 'not executed' in message
    read_args, _ = json.JSONDecoder().raw_decode(message.split('inspect_node_context ', 1)[1])
    read_schema = chain_tool_specs(top_level_operation_ids=[])['inspect_node_context']['input_schema']
    Draft202012Validator(read_schema).validate(read_args)
    assert read_args == {'run_id':'branch-run','node_id':'stage:cleaned',
                         'active_head_run_id':'seed-run'}
    assert submitted == saved
    assert ChainStore(host.repository.root).resolve_active_head('chain') == 'seed-run'


@pytest.mark.parametrize('phase', ['metadata', 'snapshot'])
def test_unknown_internal_valueerror_is_not_input_feedback_and_has_correlated_local_trace(tmp_path, caplog, phase):
    original = ValueError('private backend failure, not agent input')
    def fail(*args):
        raise original
    host = binding(tmp_path, fail)
    if phase == 'metadata':
        host.repository.get_metadata = fail
    result = execute(host, arguments('seed-run'))
    assert not result.ok and result.error == 'ValueError'
    assert result.error_details is None
    payload = result.to_payload()
    assert payload.get('error_id') and original.args[0] not in str(payload)
    records = [record for record in caplog.records if getattr(record,'error_id',None) == payload['error_id']]
    assert len(records) == 1 and records[0].exc_info[1] is original
    assert records[0].tool_id == 'run_operation' and records[0].tool_call_id == 'proposal-call'


def test_correct_head_still_inspects_exact_original_target(tmp_path):
    seen = []
    def snapshot(request):
        seen.append(request)
        return {'context_version':'node-operation-context/v1','context_fingerprint':'fresh',
                'owner_resolution':'single_candidate','active_head_run_id':'seed-run'}
    submitted = arguments('seed-run')
    result = execute(binding(tmp_path, snapshot), submitted)
    assert result.ok and result.output['target'] == submitted['target']
    assert seen[0].owner_run_id == 'branch-run' and seen[0].op_node_id == 'stage:cleaned'
    assert result.output['preconditions']['context_fingerprint'] == 'fresh'


def test_same_recorded_call_failure_has_identical_replayed_payload_and_local_trace(tmp_path, caplog):
    original = ValueError('private execution detail')
    def fail(request):
        raise original
    host = binding(tmp_path, fail)
    first = execute(host, arguments('seed-run')).to_payload()
    second = execute(host, arguments('seed-run')).to_payload()
    assert first == second
    assert first['error_id'] and original.args[0] not in json.dumps(first)
    matching = [record for record in caplog.records if getattr(record,'error_id',None) == first['error_id']]
    assert len(matching) == 2 and all(record.exc_info[1] is original for record in matching)


def test_error_correlation_separates_call_identity_without_hashing_input_or_private_message():
    registry = ToolRegistry()
    def fail(arguments, context):
        raise ValueError(arguments['private'])
    for tool_id in ('first_tool', 'second_tool'):
        registry.register(tool_definition(tool_id, 'proposal', {'type':'object'}, fail))
    def invoke(session='s1', call='call1', tool='first_tool', private='first private value'):
        return call_tool(registry, call, tool, {'private':private}, session_id=session).to_payload()
    original = invoke()
    assert invoke(private='different input and failure detail') == original
    identities = [invoke(session='s2')['error_id'], invoke(call='call2')['error_id'],
                  invoke(tool='second_tool')['error_id'], original['error_id']]
    assert len(set(identities)) == 4


def test_an_internal_failure_tells_the_model_what_the_id_is_for(tmp_path, caplog):
    """A bare `KeyError` and a 64-character id left the model nothing to do but resend (66 such refusals in two
    recorded rounds). The id now comes with what it means and the log line carries the site that raised it."""

    def fail(*args):
        raise KeyError('private backend detail')

    host = binding(tmp_path, fail)
    payload = execute(host, arguments('seed-run')).to_payload()

    assert payload['error'] == 'KeyError'
    assert payload['error_id'][:16] in payload['guidance']
    assert 'changed nothing' in payload['guidance'] and 'Do not resend' in payload['guidance']
    assert 'private backend detail' not in json.dumps(payload)
    [record] = [record for record in caplog.records if getattr(record, 'error_id', None) == payload['error_id']]
    assert record.error_site.split(':')[0].endswith('.py') and record.error_site.rsplit(':', 1)[1].isdigit()
    assert record.error_class == 'KeyError' and len(record.call_sha256) == 64


def _read_address(host, head):
    address = {'target': {'run_id': 'seed-run', 'node_ref': 'stage:cleaned'},
               'preconditions': {'active_head_run_id': head}}
    return host.repository.append('conversation', 'message', {'role': 'tool', 'name': 'inspect_node_context',
        'content': json.dumps({'ok': True, 'output': {'inspected_address': address}})}).created_at


def _prefetch(host, head):
    """The first-turn prefetch as the facts writer builds it; round 743ecd728 found the reader looking elsewhere."""
    from workbench.agent.initial_plan_facts import facts_message

    read = {'tool_id': 'inspect_result_summary',
            'arguments': {'run_id': head, 'node_id': 'model:ols_1', 'active_head_run_id': head}}
    return host.repository.append('conversation', 'custom_message', {'name': 'workbench_data_prefetch',
        'content': facts_message({'seed_summary_read': read}, 'Prefetched.')}).created_at


def _own(run, chain, at, offset):
    from datetime import datetime, timedelta
    when = (datetime.fromisoformat(at) + timedelta(seconds=offset)).isoformat()
    return SimpleNamespace(agent_session_id='conversation', status='completed', chain_id=chain, updated_at=when,
                           to_dict=lambda: {'outputs': {'target_run_id': run}})


@pytest.mark.parametrize('seen, own, live, bound', [
    ('prefetch', [], 'seed-run', 'seed-run'),
    ('read', [], 'seed-run', 'seed-run'),
    ('prefetch', [], 'other-run', None),
    ('read', [], 'other-run', None),
    (None, [], 'seed-run', 'unseen'),
    ('read', [('run-2', 'chain', 1)], 'run-2', 'run-2'),
    ('read', [('run-1', 'chain', 1), ('run-2', 'chain', 2)], 'run-1', None),
    ('read', [('run-1', 'chain', -2), ('run-2', 'chain', -1)], 'run-1', None),
    ('read', [('run-x', 'elsewhere', 1)], 'run-x', None),
    ('read', [('run-1', 'chain', -1)], 'run-1', None),
])
def test_an_omitted_head_is_the_head_the_conversation_saw_and_any_other_move_is_refused(
        tmp_path, seen, own, live, bound):
    """W1 review 2026-12-14: the bound head is the last one shown to the model or produced by its own operation
    on this chain since; a head moved by anyone else, or rolled back to an earlier run of its own, is refused."""
    host = binding(tmp_path, lambda request: None)
    at = {'read': _read_address, 'prefetch': _prefetch}[seen](host, 'seed-run') if seen else (
        host.repository.append('conversation', 'message', {'role': 'user', 'content': 'x'}).created_at)
    records = [_own(run, chain, at, offset) for run, chain, offset in own]
    host.operation_store = SimpleNamespace(list_records=lambda: records)
    ChainStore(host.repository.root).activate('chain', active_head_run_id=live)
    rerun = {'operation_id': 'model.rerun', 'target': {'run_id': live, 'node_ref': 'model:ols_1'},
             'changes': {'model_type': 'ols'}}
    if bound is None:
        with pytest.raises(ToolVisibleError, match='ACTIVE_HEAD_MISMATCH') as refused:
            host._bind_server_known_fields(rerun, session_id='conversation')
        assert 'not executed' in str(refused.value) and live in str(refused.value)
    elif bound == 'unseen':
        with pytest.raises(ToolVisibleError, match='has not seen it'):
            host._bind_server_known_fields(rerun, session_id='conversation')
    else:
        result = host._bind_server_known_fields(rerun, session_id='conversation')
        assert result['preconditions'] == {'active_head_run_id': bound}
        assert (result['evidence_refs'], result['expected_effect'], result['risks']) == ([], [], [])


@pytest.mark.parametrize('opened_child_chain, bound', [(True, 'seed-run'), (False, None)])
def test_a_refit_on_its_own_child_chain_leaves_the_conversation_head_where_it_was(tmp_path, opened_child_chain, bound):
    """Round 27b6209a9: a refit's run went to the fork it opened while the conversation's head stayed put, and the
    next proposal was refused as a stale view three times. Only a run that stays on this chain moves the view."""
    host = binding(tmp_path, lambda request: None)
    at = _read_address(host, 'seed-run')
    refit = _own('refit-run', 'chain', at, 1)
    if opened_child_chain:
        payload = {'outputs': {'target_run_id': 'refit-run'},
                   'execution': {'child_chain_id': 'chain_fork', 'bindings': {'child_chain_id': 'chain_fork'}}}
        refit.to_dict = lambda: payload
    host.operation_store = SimpleNamespace(list_records=lambda: [refit])
    ChainStore(host.repository.root).activate('chain', active_head_run_id='seed-run')
    rerun = {'operation_id': 'model.rerun', 'target': {'run_id': 'seed-run', 'node_ref': 'model:ols_1'},
             'changes': {'model_type': 'ols'}}
    if bound is None:
        with pytest.raises(ToolVisibleError, match='ACTIVE_HEAD_MISMATCH'):
            host._bind_server_known_fields(rerun, session_id='conversation')
    else:
        assert host._bind_server_known_fields(rerun, session_id='conversation')['preconditions'] == {
            'active_head_run_id': bound}


def test_an_omitted_head_reaches_the_workflow_binding_with_the_fresh_node_context(tmp_path):
    def snapshot(request):
        return {'context_version': 'node-operation-context/v1', 'context_fingerprint': 'fresh',
                'owner_resolution': 'single_candidate', 'active_head_run_id': request.active_head_run_id}
    host = binding(tmp_path, snapshot)
    host.operation_store = SimpleNamespace(list_records=lambda: [])
    _prefetch(host, 'seed-run')
    submitted = {key: value for key, value in arguments().items()
                 if key not in {'preconditions', 'evidence_refs', 'expected_effect', 'risks'}}
    submitted['target'] = {'run_id': 'seed-run', 'node_ref': 'stage:cleaned'}
    registry = ToolRegistry()
    registry.register(tool_definition('run_operation', 'proposal', OperationRegistry().proposal_tool_schema(),
        lambda args, ctx: host._bind_workflow_preconditions(host._bind_server_known_fields(
            args, session_id=ctx.session_id), session_id=ctx.session_id)))
    result = call_tool(registry, 'proposal-call', 'run_operation', submitted, session_id='conversation')
    assert result.ok, result.error_details
    assert result.output['preconditions']['active_head_run_id'] == 'seed-run'
    assert result.output['preconditions']['context_fingerprint'] == 'fresh'


@pytest.mark.parametrize('head, live, refused', [
    ('seed-run', 'seed-run', None),
    ('seed-run', 'other-run', 'ACTIVE_HEAD_MISMATCH'),
    (None, 'seed-run', 'has none'),
])
def test_a_cast_runs_only_on_the_head_its_proposal_saw(tmp_path, head, live, refused):
    """W1 review 2026-12-14: the cast canonicalizer rewrites the head to its target run, so the chain is checked first."""
    host = binding(tmp_path, lambda request: None)
    ChainStore(host.repository.root).activate('chain', active_head_run_id=live)
    cast = {'operation_id': 'data.columns.cast', 'target': {'run_id': 'seed-run', 'node_ref': 'stage:cleaned',
            'casts': [{'column': 'income', 'target_dtype': 'float64'}]},
            'preconditions': {'active_head_run_id': head} if head else {}, 'changes': {}}
    if refused:
        with pytest.raises(ToolVisibleError, match=refused):
            host._canonicalize_proposal_arguments('data.columns.cast', cast, session_id='conversation')
    else:
        assert host._canonicalize_proposal_arguments('data.columns.cast', cast, session_id='conversation') == cast


def test_the_agent_copies_no_field_the_backend_binds():
    """W1: node context and review notes are the server's; a workflow target defaults to the plan source."""
    schema = OperationRegistry().proposal_tool_schema()
    forms = {form['properties']['operation_id']['const']: form for form in schema['oneOf']
             if 'const' in form.get('properties', {}).get('operation_id', {})}
    assert SERVER_BOUND_CONTEXT <= forms.keys()
    assert set(schema['required']) <= {'operation_id', 'changes'}
    for operation_id, form in forms.items():
        assert not {'evidence_refs', 'expected_effect', 'risks'} & set(form['required']), operation_id
        if operation_id in SERVER_BOUND_CONTEXT:
            assert 'preconditions' not in form['required'], operation_id
            assert form['properties']['preconditions'].get('required', []) == [], operation_id
    assert 'target' not in forms['operation.multi_step']['required']


@pytest.mark.parametrize('completion', [{'source': {'run_id': 'seed-run', 'node_ref': 'stage:cleaned',
                                                    'artifact_id': 'cleaned_dataset'}}, None])
def test_an_omitted_workflow_target_is_the_plans_analysis_source(tmp_path, completion):
    host = binding(tmp_path, lambda request: None)
    host.operation_store = SimpleNamespace(list_records=lambda: [])
    host._current_plan = lambda session_id: SimpleNamespace(completion=completion)
    _prefetch(host, 'seed-run')
    submitted = {'operation_id': 'operation.multi_step', 'changes': arguments()['changes']}
    if completion is None:
        with pytest.raises(ToolVisibleError, match='no plan names an analysis source'):
            host._bind_server_known_fields(submitted, session_id='conversation')
        return
    bound = host._bind_server_known_fields(submitted, session_id='conversation')
    assert bound['target'] == {'run_id': 'seed-run', 'node_ref': 'stage:cleaned'}
    assert bound['preconditions'] == {'active_head_run_id': 'seed-run'}


@pytest.mark.parametrize('case', ['fitted_dataset', 'two_datasets', 'nothing_read'])
def test_without_a_plan_source_a_workflow_reads_the_dataset_the_head_fitted_on(tmp_path, monkeypatch, case):
    """User decision 2026-12-16 ("按推荐改"): a target with one possible dataset is filled; otherwise the datasets
    are offered as choices, or the read that lists them."""
    from tests.test_agent_completion_sensitivity import _fit, _leverage_frame
    from workbench.graph_model import Edge
    from workbench.agent.orchestration_tools import OrchestrationTools
    from workbench.graph_model import NodeKind
    from workbench.graph_store import GraphStore
    from workbench.refusals import refusal_fix

    project, run_id, _ = _fit(tmp_path, _leverage_frame())
    graph = GraphStore(project / 'runs').read(run_id)
    datasets = sorted(key for key, node in graph.nodes.items() if node.kind == NodeKind.DATASET_STAGE)
    fitted = {edge.source_id for edge in graph.edges.values()
              if graph.nodes[edge.target_id].kind == NodeKind.MODEL and edge.source_id in datasets}
    host = SimpleNamespace(data_operation_project_root=project,
                           _head_seen=lambda session_id: None if case == 'nothing_read' else run_id)
    if case == 'fitted_dataset':
        assert len(fitted) == 1
        target = OrchestrationTools._head_dataset_target(host, 'conversation')
        assert target == {'run_id': run_id, 'node_ref': next(iter(fitted))}
        return
    if case == 'two_datasets':
        model = next(key for key, node in graph.nodes.items() if node.kind == NodeKind.MODEL)
        extra = next(node for node in datasets if node not in fitted)
        graph.edges["second"] = Edge("second", extra, model, "fit")
        GraphStore(project / "runs").write(graph)
    with pytest.raises(ToolVisibleError, match='no plan names an analysis source') as refused:
        OrchestrationTools._head_dataset_target(host, 'conversation')
    fix = refusal_fix(refused.value)
    if case == 'nothing_read':
        assert fix == {'next_call': {'tool_id': 'list_project_datasets', 'arguments': {}}}
    else:
        assert len(datasets) > 1
        assert fix == {'field': 'target', 'choices': [{'run_id': run_id, 'node_ref': node} for node in datasets]}


def test_default_target_and_precondition_share_one_seen_version_and_graph(tmp_path, monkeypatch):
    from workbench.graph_model import Edge, NodeKind
    from workbench.graph_store import GraphStore

    host = Binding()
    host.context_provider = SimpleNamespace(project_root=tmp_path)
    host._current_plan = lambda key: None
    heads, graphs = [], []
    host._head_seen = lambda key: heads.append(key) or ("seen" if len(heads) == 1 else "changed")
    models = [f"m{i}" for i in range(12)]
    nodes = {key: SimpleNamespace(kind=NodeKind.MODEL) for key in models}
    nodes.update({key: SimpleNamespace(kind=NodeKind.DATASET_STAGE) for key in ("source", "other")})
    edges = {key: Edge(key, "source", key, "fit") for key in models}
    graph = SimpleNamespace(nodes=nodes, edges=edges)
    monkeypatch.setattr(GraphStore, "read", lambda self, run_id: graphs.append(run_id) or graph)
    bound = host._bind_server_known_fields({"operation_id": "operation.multi_step"}, session_id="session")
    assert (len(heads), len(graphs)) == (1, 1)
    assert (heads, graphs) == (["session"], ["seen"])
    assert bound["target"] == {"run_id": "seen", "node_ref": "source"}
    assert bound["preconditions"] == {"active_head_run_id": "seen"}
