"""A confirmed refit's result message carries its estimates, as a workflow's does.

2026-11-08 NVIDIA positions (binary_logit, Ask): after every confirmed model.rerun the outcome
message told the Agent to read the new results with inspect_project_model_coefficients, and it
did: one model request per refit for numbers the Workbench already had.
"""
from __future__ import annotations

from types import SimpleNamespace

from tests.operation_request_fixtures import write_project_run as _write_project_run
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent import operation_outcome
from workbench.agent.context_tools_support.requests import InspectProjectModelCoefficientsRequest

RECORD = {"record_id": "oprec_1", "operation_id": "model.rerun", "proposal_id": "proposal_1",
          "status": "completed", "outputs": {"status": "completed", "target_run_id": "run-a"},
          "execution": {"bindings": {"child_run_id": "run-a"}}}


def _record():
    return SimpleNamespace(status="completed", operation_id="model.rerun", changes={"model_type": "logit"},
                           to_dict=lambda: dict(RECORD))


def test_the_refit_message_carries_the_coefficients_the_inspect_tool_returns(tmp_path):
    root = tmp_path / "project"
    _write_project_run(root)
    extras = operation_outcome.outcome_extras(root, "s", _record())
    terms = tuple(row["term"] for row in extras["model_estimates"]["models"][0]["coefficients"])
    expected = NodeOperationContextProvider(root).inspect_project_model_coefficients(
        InspectProjectModelCoefficientsRequest(run_ids=("run-a",), terms=terms))
    assert extras["model_estimates"]["models"] == expected["models"]
    text = operation_outcome.outcome_text({**operation_outcome.outcome(root, RECORD), **extras})
    assert "model_estimates: " in text and "Read the new results with" not in text
    assert "only to compare with another run" in text


def test_read_each_fitted_source_once_and_reject_aliases_before_reading(tmp_path, monkeypatch):
    from workbench.agent.context_tools_support import model_tools

    root = tmp_path / "project"
    _write_project_run(root)
    provider = NodeOperationContextProvider(root)
    calls = []
    for name in ("read_model_results", "project_published_coefficients"):
        def observe(path, *args, reader=getattr(model_tools, name), source=name):
            calls.append((source, path))
            return reader(path, *args)
        monkeypatch.setattr(model_tools, name, observe)
    run_root = root / "runs" / "run-a"
    requested = {"run_id": "run-a", "model_id": "ols_1"}
    mixed = provider._branch_estimates([requested, requested, dict(requested, model_id="absent")])
    assert [m["model_id"] for m in mixed["models"]] == ["ols_1"], "Read each selected fit once per run"
    assert mixed["runs_not_shown"] == ["run-a"], "Do not hide an unresolved model in a partially read run"
    monkeypatch.setattr(type(provider), "_project_run_root", lambda self, run_id: run_root)
    refused = provider._branch_estimates([{"run_id": "alias"}])
    assert refused["runs_not_shown"] == ["alias"] and refused["models"] == []
    assert calls == [("read_model_results", run_root), ("project_published_coefficients", run_root)]


def test_named_fit_never_borrows_the_other_model_in_its_run(tmp_path):
    _write_project_run(tmp_path)
    provider = NodeOperationContextProvider(tmp_path)
    for name in ("absent", None, ""):
        view = provider._branch_estimates([{"run_id": "run-a", "model_id": name}])
        assert not view["models"] and view["runs_not_shown"] == ["run-a"], "Match both run_id and model_id"
    assert provider._branch_estimates([{"run_id": "run-a"}])["models"]
    branches = [{"run_id": "run-a", "model_id": "ols_1"}] * 4
    others = [{"run_id": "run-a", "model_id": str(i)} for i in range(4)]
    view = provider._branch_estimates(branches + others)
    assert view["branches_omitted"] == 1 and view["runs_not_shown"] == ["run-a"], "Count distinct fitted branches"


def test_fit_receipt_names_terms_beyond_the_limit_in_persisted_order(tmp_path, monkeypatch):
    from workbench.agent.context_tools_support import model_tools, workflow_results

    root = tmp_path / "project"
    _write_project_run(root)
    model, = model_tools.read_model_results(root / "runs" / "run-a")
    model["coefficients"].update({"x3": {"estimate": 3.}, "x2": {"estimate": 2.}})
    monkeypatch.setattr(model_tools, "read_model_results", lambda path: [model])
    monkeypatch.setattr(workflow_results, "ESTIMATED_TERMS", 1)
    receipt = NodeOperationContextProvider(root)._branch_estimates([{"run_id": "run-a"}])
    shown, = receipt["models"]
    assert [row["term"] for row in shown["coefficients"]] == ["x1"]
    assert shown["terms_not_shown"] == ["x3", "x2"]
    assert "inspect_project_model_coefficients" in receipt["read_more_with"]


def test_estimates_too_large_for_the_message_are_left_to_the_tool(tmp_path, monkeypatch):
    root = tmp_path / "project"
    _write_project_run(root)
    monkeypatch.setattr(operation_outcome, "ESTIMATES_CHARS", 10)
    extras = operation_outcome.outcome_extras(root, "s", _record())
    text = operation_outcome.outcome_text({**operation_outcome.outcome(root, RECORD), **extras})
    assert "model_estimates: " not in text
    assert "inspect_project_model_coefficients using run_ids [run-a]" in text


def test_a_run_without_a_model_gets_no_estimates(tmp_path):
    root = tmp_path / "project"
    (root / "runs" / "run-a").mkdir(parents=True)
    assert "model_estimates" not in operation_outcome.outcome_extras(root, "s", _record())


def test_the_refit_message_names_the_head_and_the_fields_that_use_the_new_model(tmp_path):
    from workbench.agent.chains import ChainStore

    root = tmp_path / "project"
    _write_project_run(root)
    ChainStore(root / "workbench").create_root(chain_id="chain-a", run_family_id="family",
                                               active_head_run_id="run-head", agent_session_id="s")
    record = _record()
    record.chain_id = "chain-a"
    text = operation_outcome.outcome_text({**operation_outcome.outcome(root, RECORD),
                                           **operation_outcome.outcome_extras(root, "s", record)})
    assert "The conversation's head stays run run-head" in text
    assert 'model_ref to the model node ("model:ols_1", a string) and model_run_id to "run-a"' in text


def test_without_a_known_head_nothing_is_guessed(tmp_path):
    root = tmp_path / "project"
    _write_project_run(root)
    text = operation_outcome.outcome_text({**operation_outcome.outcome(root, RECORD),
                                           **operation_outcome.outcome_extras(root, "s", _record())})
    assert "head stays" not in text
