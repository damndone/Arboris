"""Chain registration binds the first-turn reader to the same principal as the tools."""

from collections import Counter
import json
from pathlib import Path

import pytest

from tests.test_agent_initial_plan_facts import RUN_ID, SOURCE_REF, panel_seed
from tests.test_agent_workflow_integration import IdleAdapter
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.orchestrator import WorkbenchOrchestrator
from workbench.agent.session import JsonlSessionRepository


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_registered_chain_binds_the_first_turn_reader_and_current_adapter(mode, panel_seed, monkeypatch):
    from workbench.agent import initial_plan_facts

    provider, run = panel_seed
    repository = JsonlSessionRepository(run.parent.parent / "workbench")
    repository.create_session("main", chain_id="project", role="main")
    repository.create_session("first", chain_id="a", role="chain")
    repository.create_session("second", chain_id="b", role="chain")
    events = AgentEventStream(repository.root)
    orch = WorkbenchOrchestrator(repository, events, main_session_id="main", context_provider=provider)
    orch.execution_mode = mode
    calls = []

    def reader(owner, chain_id, session_id, question, *, config):
        calls.append((owner, chain_id, session_id, question, config))
        return question

    monkeypatch.setattr(initial_plan_facts, "prefetch_message", reader, raising=False)
    main = AgentCore(repository, events, IdleAdapter(), session_id="main")
    orch.register_main("main", main)
    assert getattr(main, "first_turn_prefetch", None) is None
    for chain_id, session_id in [("a", "first"), ("b", "second")]:
        core = AgentCore(repository, events, IdleAdapter(), session_id=session_id)
        orch.register_chain(chain_id, session_id, core)
        config = object()
        core.adapter.config = config
        question = f"Research question for {chain_id}"
        assert core.first_turn_prefetch(question) == question
        assert calls[-1] == (orch, chain_id, session_id, question, config)
        assert callable(core.initial_plan_context) is (mode == "auto")
    assert len(calls) == 2


def test_source_context_supplies_one_bound_graph_and_index_without_opening_observations(panel_seed, monkeypatch):
    from workbench.agent import plan_preflight
    from workbench.services.pinned_run_directory import PinnedRunDirectory

    provider, run = panel_seed
    target = {"run_id": RUN_ID, "node_ref": SOURCE_REF}
    original = Path.open
    pinned_file = PinnedRunDirectory._regular_file
    reads = Counter()

    def counted(path, *args, **kwargs):
        assert path.parent == run and path.name in {"graph.json", "artifacts_index.json"}, path
        reads[path.name] += 1
        return original(path, *args, **kwargs)

    def counted_descriptor(directory, parts):
        assert tuple(parts) == ("artifacts_index.json",), "Source discovery must not open an observation file"
        reads[parts[0]] += 1
        return pinned_file(directory, parts)

    with monkeypatch.context() as observed:
        observed.setattr(Path, "open", counted)
        observed.setattr(PinnedRunDirectory, "_regular_file", counted_descriptor)
        context = plan_preflight.registered_workflow_context(provider.project_root, target)
        source, node = context.source, context.graph.nodes[SOURCE_REF]
        assert context.graph.run_id == RUN_ID
        [record] = [item for item in context.records if item.get("artifact_id") == source.artifact_id]
        assert record["path"] == node.payload_ref and record["sha256"] == source.sha256
        assert reads == {"graph.json": 1, "artifacts_index.json": 1}
    assert plan_preflight.registered_workflow_source(provider.project_root, target) == source


@pytest.mark.parametrize("invalid", ["foreign_graph", "foreign_node", "ambiguous_id", "outside_source", "foreign_root"])
def test_source_context_and_original_resolver_require_the_registered_owner(panel_seed, invalid, tmp_path):
    from workbench.agent import plan_preflight

    provider, run = panel_seed
    root = provider.project_root
    target = {"run_id": RUN_ID, "node_ref": SOURCE_REF}
    if invalid == "foreign_graph":
        graph = run / "graph.json"
        graph.write_text(json.dumps({**json.loads(graph.read_text()), "run_id": "another-run"}))
    elif invalid == "foreign_node":
        graph = run / "graph.json"
        content = json.loads(graph.read_text())
        content["nodes"][SOURCE_REF]["id"] = "stage:other"
        graph.write_text(json.dumps(content))
    elif invalid == "ambiguous_id":
        path = run / "artifacts_index.json"
        index = json.loads(path.read_text())
        index["artifacts"].append({**index["artifacts"][0], "path": "other.parquet"})
        path.write_text(json.dumps(index))
    elif invalid == "outside_source":
        source = run / "processed" / "cleaned_dataset.parquet"
        outside = tmp_path / "outside.parquet"
        source.rename(outside)
        source.symlink_to(outside)
    else:
        target["run_id"] = "../" + RUN_ID
    for resolve in (plan_preflight.registered_workflow_context, plan_preflight.registered_workflow_source):
        with pytest.raises(plan_preflight.PlanBindingError):
            resolve(root, target)


def test_caller_supplied_rows_cannot_replace_the_registered_index(panel_seed):
    from workbench.agent import plan_preflight

    provider, run = panel_seed
    target = {"run_id": RUN_ID, "node_ref": SOURCE_REF}
    context = plan_preflight.registered_workflow_context(provider.project_root, target)
    (run / "artifacts_index.json").write_text('{"artifacts": []}')
    for resolve in (plan_preflight.registered_workflow_context, plan_preflight.registered_workflow_source):
        with pytest.raises(plan_preflight.PlanBindingError):
            resolve(provider.project_root, {**target, "records": context.records, "graph": context.graph})
        with pytest.raises(TypeError):
            resolve(provider.project_root, target, records=context.records, graph=context.graph)


@pytest.mark.parametrize("role", ["empty", "focused", "chain"])
def test_registers_only_requested_readers_once(panel_seed, monkeypatch, role):
    from tests.test_v192_main_session_active_chain import _node
    from workbench.http.agent_session_routes import _refresh_focus
    from workbench.agent.context_tools_support import registration, tool_specs

    provider, run = panel_seed
    repo = JsonlSessionRepository(run.parent.parent / "workbench")
    repo.create_session("main", chain_id="project", role="main")
    events = AgentEventStream(repo.root)
    orch = WorkbenchOrchestrator(repo, events, main_session_id="main", context_provider=provider)
    calls = Counter()

    def observe(factory, key):
        def record(*args, **kwargs):
            calls[key(*args, **kwargs)] += 1
            return factory(*args, **kwargs)
        return record

    monkeypatch.setattr(tool_specs, "_reader", observe(tool_specs._reader, lambda name, *_a, **_kw: name))
    monkeypatch.setattr(registration, "skill_tool_definitions",
                        observe(registration.skill_tool_definitions, lambda *_a, **_kw: "inspect_builtin_skills"))
    if role == "chain":
        repo.create_session("child", chain_id="a", role="chain")
        orch.register_chain("a", "child", AgentCore(repo, events, IdleAdapter(), session_id="child"))
        registry = orch.tool_registry("a")
    else:
        if role == "focused":
            _refresh_focus(repo, "main", _node(run.name))
        orch.register_main("main", AgentCore(repo, events, IdleAdapter(), session_id="main"))
        registry = orch.tool_registry("project")
    offered = {item["tool_id"] for item in registry.descriptors()}
    assert ("inspect_diagnostics" in offered) == (role != "empty")
    assert "inspect_data_schema" in offered and "inspect_builtin_skills" in offered
    assert not calls.keys() - offered, "select source-only readers before constructing inactive node schemas"
    assert calls and max(calls.values()) == 1, "build shared project and chain tools once per registry"
