"""Chain registration binds the first-turn reader to the same principal as the tools."""

from collections import Counter
import json
from pathlib import Path

import pytest

from tests.test_agent_initial_plan_facts import RUN_ID, SOURCE_REF, panel_seed
from tests.test_agent_workflow_integration import IdleAdapter


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_registered_chain_binds_the_first_turn_reader_and_current_adapter(mode, panel_seed, monkeypatch):
    from workbench.agent import initial_plan_facts
    from workbench.agent.core import AgentCore
    from workbench.agent.events import AgentEventStream
    from workbench.agent.orchestrator import WorkbenchOrchestrator
    from workbench.agent.session import JsonlSessionRepository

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

    # This boundary test exercises registration itself; the wire-level Ask and
    # Auto tests exercise the real reader and provider request in the companion lane.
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

    provider, run = panel_seed
    target = {"run_id": RUN_ID, "node_ref": SOURCE_REF}
    original = Path.open
    reads = Counter()

    def counted(path, *args, **kwargs):
        assert path.parent == run and path.name in {"graph.json", "artifacts_index.json"}, path
        reads[path.name] += 1
        return original(path, *args, **kwargs)

    with monkeypatch.context() as observed:
        observed.setattr(Path, "open", counted)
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
