"""v1.6.8 Task 6 (spec F1): GET /graph?project_root= — project-level forest.

Shape parity with the per-run headset body (build_headset) is the hard
requirement: `nodes` is a DICT keyed by the dedup key, `edges` a list of
{source, target, op, params}, `heads` a list — the frontend feeds both bodies
through the same adapter (adaptHeadSet).
"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from workbench.api import app
from workbench.artifacts import register_artifact
from workbench.lineage.project_forest import build_project_forest

# Shared genesis-run helpers (upload / draft / configure / validate / wait).
from test_pipeline_drafts_genesis import (
    _configure_chain,
    _genesis_rich,
    _validate,
    _wait_terminal,
)

client = TestClient(app)


def _mkproject(tmp_path, name="p1"):
    return client.post(
        "/projects", json={"parent": str(tmp_path), "name": name}
    ).json()["project_root"]


def _execute_genesis_run(root):
    """Create + configure + validate + execute a genesis draft; return run_id."""
    d = _genesis_rich(root)
    did = d["draft"]["draft_id"]
    _configure_chain(root, did)
    v = _validate(root, did).json()
    r = client.post(
        f"/pipeline-drafts/{did}/execute?project_root={root}",
        json={
            "execution_mode": "genesis",
            "validated_draft_hash": v["validated_draft_hash"],
        },
    )
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    status = _wait_terminal(root, run_id)
    assert status == "completed", f"genesis run ended {status!r}"
    return run_id


def test_zero_run_project_returns_empty_forest(tmp_path):
    root = _mkproject(tmp_path)
    r = client.get(f"/graph?project_root={root}")
    assert r.status_code == 200
    body = r.json()
    # Shape parity with build_headset: nodes is a DICT keyed by dedup key.
    assert body["nodes"] == {}
    assert body["edges"] == []
    assert body["heads"] == []
    assert body["families"] == []
    assert body["legacy"] is False
    assert isinstance(body["schema_version"], int)


def test_project_forest_unions_families(tmp_path):
    root = _mkproject(tmp_path)
    run_id = _execute_genesis_run(root)

    body = client.get(f"/graph?project_root={root}").json()
    assert body["nodes"], "run nodes must appear in project forest"

    per_run = client.get(
        f"/runs/{run_id}/graph?project_root={root}&view=headset"
    ).json()
    assert per_run.get("legacy") is False, "genesis run must not be legacy"
    # Per-run headset nodes are a subset of the project forest (dict keys ARE
    # the dedup keys) and shape-identical per node key.
    assert set(per_run["nodes"]).issubset(set(body["nodes"]))
    # Edge + head parity for a single-family project.
    per_run_edges = {
        (e["source"], e["target"], e.get("op")) for e in per_run["edges"]
    }
    forest_edges = {(e["source"], e["target"], e.get("op")) for e in body["edges"]}
    assert per_run_edges.issubset(forest_edges)
    assert [h["run_id"] for h in body["heads"]] == [run_id]
    assert body["families"] == [{"family_root": run_id, "members": [run_id]}]
    # Annotation parity: the model node stays editable in the project view.
    assert any(n.get("editable") for n in body["nodes"].values())


def test_project_forest_two_roots_no_cross_family_edges(tmp_path):
    """Two independent genesis runs = two families, one head each, disjoint union."""
    root = _mkproject(tmp_path)
    run_a = _execute_genesis_run(root)
    run_b = _execute_genesis_run(root)

    body = client.get(f"/graph?project_root={root}").json()
    assert sorted(h["run_id"] for h in body["heads"]) == sorted([run_a, run_b])
    # Heads are unique per run even across overlapping family scans.
    assert len(body["heads"]) == len({h["run_id"] for h in body["heads"]})
    roots = sorted(f["family_root"] for f in body["families"])
    assert roots == sorted([run_a, run_b])


def _write_role_graph(runs_dir, run_id, *, data_hash, index_variable=False, rerun_of=None):
    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True)
    cleaned, variable, model = "stage:cleaned", "var:z:cleaned", "model:iv_1"
    graph = {
        "schema_version": 3,
        "run_id": run_id,
        "nodes": {
            node_id: {
                "id": node_id,
                "kind": kind,
                "display_label": node_id,
                "created_at": "2026-01-01T00:00:00+00:00",
                "parent_stage_id": cleaned if node_id == variable else None,
            }
            for node_id, kind in ((cleaned, "dataset_stage"), (variable, "variable"), (model, "model"))
        },
        "edges": {
            "role:z": {
                "id": "role:z", "source_id": variable, "target_id": model,
                "op": "role:instrument", "params": {"role": "instrument"},
            }
        },
    }
    index = {model: {"node_hash": f"model-{run_id}"}}
    if data_hash:
        index[cleaned] = {"node_hash": data_hash}
    if index_variable:
        index[variable] = {"node_hash": data_hash}
    for filename, content in (
        ("graph.json", graph), ("node_index.json", index),
        ("run_manifest.json", {"status": "completed"}), ("run_inputs.json", {"rerun_of": rerun_of}),
    ):
        (run_dir / filename).write_text(json.dumps(content), encoding="utf-8")


@pytest.mark.parametrize("data_hashes", [("clean-a", "clean-b"), (None, None)])
@pytest.mark.parametrize("rerun", [False, True])
def test_unindexed_role_variables_follow_their_own_dataset(tmp_path, data_hashes, rerun):
    _write_role_graph(tmp_path, "first", data_hash=data_hashes[0])
    _write_role_graph(
        tmp_path, "second", data_hash=data_hashes[1], rerun_of="first" if rerun else None,
    )
    forest = build_project_forest(tmp_path)
    nodes = forest["nodes"]

    for edge in forest["edges"]:
        model = nodes[edge["target"]]
        variable = nodes[edge["source"]]
        dataset = nodes[variable["parent_stage_id"]]
        assert variable["runs"] == dataset["runs"] == model["runs"]
        assert variable["id"] == "var:z:cleaned"
        assert edge["params"] == {"role": "instrument"}
    assert len(forest["edges"]) == 2


def test_role_variable_dedups_with_indexed_variable_on_same_dataset(tmp_path):
    _write_role_graph(tmp_path, "first", data_hash="shared-clean")
    _write_role_graph(tmp_path, "second", data_hash="shared-clean", index_variable=True)
    forest = build_project_forest(tmp_path)
    sources = {edge["source"] for edge in forest["edges"]}

    assert len(forest["edges"]) == 2
    assert len(sources) == 1
    variable = forest["nodes"][sources.pop()]
    assert variable["runs"] == ["first", "second"]
    assert forest["nodes"][variable["parent_stage_id"]]["runs"] == variable["runs"]


def test_project_forest_uses_newest_presentation_for_shared_result_node(tmp_path):
    """A corrected result label wins when identical nodes span two families."""

    root = _mkproject(tmp_path)
    older_run = _execute_genesis_run(root)
    middle_run = _execute_genesis_run(root)
    newer_run = _execute_genesis_run(root)
    newer_inputs_path = Path(root) / "runs" / newer_run / "run_inputs.json"
    newer_inputs = json.loads(newer_inputs_path.read_text())
    newer_inputs["rerun_of"] = older_run
    newer_inputs_path.write_text(json.dumps(newer_inputs))

    graph_paths = {
        run_id: Path(root) / "runs" / run_id / "graph.json"
        for run_id in (older_run, middle_run, newer_run)
    }
    graphs = {
        run_id: json.loads(path.read_text(encoding="utf-8"))
        for run_id, path in graph_paths.items()
    }
    model_id = next(
        node_id
        for node_id, node in graphs[older_run]["nodes"].items()
        if node_id.startswith("model:")
    )
    assert model_id in graphs[newer_run]["nodes"]
    for run_id, label, summary, created_at in (
        (older_run, "legacy presentation", "legacy summary", "2026-01-01T00:00:00+00:00"),
        (middle_run, "middle presentation", "middle summary", "2026-01-02T00:00:00+00:00"),
        (newer_run, "canonical presentation", "canonical summary", "2026-01-03T00:00:00+00:00"),
    ):
        graphs[run_id]["nodes"][model_id].update(
            {
                "display_label": label,
                "summary": summary,
                "created_at": created_at,
                "decision_points": [{"decision_id": "variance", "selected": summary}],
            }
        )
        graph_paths[run_id].write_text(json.dumps(graphs[run_id]), encoding="utf-8")

    older_index_path = Path(root) / "runs" / older_run / "node_index.json"
    newer_index_path = Path(root) / "runs" / newer_run / "node_index.json"
    older_index = json.loads(older_index_path.read_text(encoding="utf-8"))
    newer_index = json.loads(newer_index_path.read_text(encoding="utf-8"))
    newer_index[model_id]["node_hash"] = older_index[model_id]["node_hash"]
    newer_index_path.write_text(json.dumps(newer_index), encoding="utf-8")
    middle_index_path = Path(root) / "runs" / middle_run / "node_index.json"
    middle_index = json.loads(middle_index_path.read_text())
    middle_index[model_id]["node_hash"] = older_index[model_id]["node_hash"]
    middle_index_path.write_text(json.dumps(middle_index))

    body = client.get("/graph", params={"project_root": root}).json()
    shared_model = next(
        node
        for node in body["nodes"].values()
        if node.get("id") == model_id
        and set(node.get("runs", [])) == {older_run, middle_run, newer_run}
    )
    assert shared_model["display_label"] == "canonical presentation"
    assert shared_model["summary"] == "canonical summary"
    assert shared_model["decision_points"][0]["selected"] == "canonical summary"


def test_project_forest_unicode_root(tmp_path):
    root = _mkproject(tmp_path, name="中文项目")
    r = client.get(f"/graph?project_root={root}")
    assert r.status_code == 200
    assert r.json()["nodes"] == {}


def test_project_forest_unknown_root_404(tmp_path):
    r = client.get(f"/graph?project_root={tmp_path}/nope")
    assert r.status_code == 404


def test_project_forest_skips_non_run_clutter(tmp_path):
    """Stray files / manifest-less dirs in runs/ are ignored, not crashed on."""
    root = _mkproject(tmp_path)
    runs_dir = Path(root) / "runs"
    (runs_dir / "not_a_run").mkdir()
    (runs_dir / "stray.txt").write_text("x", encoding="utf-8")
    r = client.get(f"/graph?project_root={root}")
    assert r.status_code == 200
    assert r.json()["nodes"] == {} and r.json()["heads"] == []


def test_forest_dataset_nodes_carry_profile_artifacts(tmp_path):
    # v1.6.11 A2 — serve-time dataset decoration: the raw node exposes a compact
    # data_profile preview (rows/cols/dtypes/missingness) and the cleaned node its
    # cleaning actions, so Ask AI can describe the dataset instead of disclosing
    # an empty packet. graph.json on disk stays undecorated.
    root = _mkproject(tmp_path)
    run_id = _execute_genesis_run(root)
    body = client.get("/graph", params={"project_root": root}).json()

    raw_nodes = [n for k, n in body["nodes"].items() if k.endswith("::stage:raw") or k == "stage:raw"]
    assert raw_nodes, f"no raw node in forest keys: {list(body['nodes'])[:8]}"
    run_root = Path(root) / "runs" / run_id
    inputs = json.loads((run_root / "run_inputs.json").read_text())
    assert raw_nodes[0]["card_preview"]["title"] == inputs["upload"]["filename"]
    artifacts = raw_nodes[0].get("artifacts")
    assert artifacts and artifacts[0]["name"] == "data_profile.json"
    preview = artifacts[0]["preview"]
    assert preview["row_count"] > 0
    assert preview["column_count"] > 0
    assert isinstance(preview["columns"], dict)
    first_col = next(iter(preview["columns"].values()))
    assert "missing_rate" in first_col and "dtype" in first_col

    cleaned = [n for k, n in body["nodes"].items() if k.endswith("::stage:cleaned")]
    assert cleaned and cleaned[0].get("artifacts"), "cleaned node missing artifacts"
    assert cleaned[0]["artifacts"][0]["name"] == "cleaning_actions.json"
    assert cleaned[0]["card_preview"]["lines"]
    report = next(n for n in body["nodes"].values() if n["id"] == "report:html")
    # The fixture is an exact fit: the stored slope is defined, but inference is withheld.
    assert any("x 2" in line and "p unavailable" in line for line in report["card_preview"]["lines"])
    assert "CI unavailable" in report["card_preview"]["lines"]

    # decorate-only: on-disk graph.json has no artifacts field
    graph = json.loads(
        (Path(root) / "runs" / run_id / "graph.json").read_text()
    )
    assert all("card_preview" not in n for n in graph["nodes"].values())
    assert all("artifacts" not in n or n["artifacts"] is None
               for n in graph["nodes"].values())


def test_forest_model_node_carries_stats(tmp_path):
    # v1.6.11 C-2 — serve-time model decoration: the model node exposes fit
    # metrics + n_observations + compact coefficient rows read from
    # diagnostic_summary.json, so the report fact table can cite R²/coefficients.
    # graph.json on disk stays undecorated.
    root = _mkproject(tmp_path)
    run_id = _execute_genesis_run(root)
    figure_path = Path(root) / "runs" / run_id / "figures" / "residuals_vs_pfl.png"
    figure_path.parent.mkdir(parents=True, exist_ok=True)
    figure_path.write_bytes(b"png-placeholder")
    register_artifact(
        Path(root) / "runs" / run_id,
        "residuals_vs_pfl",
        figure_path,
        "figure",
        "visualization",
        [],
    )
    body = client.get("/graph", params={"project_root": root}).json()

    model_nodes = [
        n for n in body["nodes"].values() if n["id"].startswith("model:")
    ]
    assert model_nodes, f"no model node in forest: {list(body['nodes'])[:8]}"
    stats = model_nodes[0].get("stats")
    assert stats, "model node missing stats decoration"
    assert stats["n_observations"] > 0
    coefficients = stats.get("coefficients")
    assert coefficients, "model stats missing coefficient rows"
    first = coefficients[0]
    assert first["variable"] and isinstance(first["estimate"], (int, float))
    assert "p_value" in first and "significance_label" in first
    diagnostic_artifacts = stats.get("diagnostic_artifacts")
    assert diagnostic_artifacts
    assert {
        "artifact_id": "residuals_vs_pfl",
        "mime": "image/png",
        "sha256": next(item["sha256"] for item in diagnostic_artifacts if item["artifact_id"] == "residuals_vs_pfl"),
    } in diagnostic_artifacts
    # Fit metrics from model_quality flow through as scalars.
    summary = json.loads(
        (Path(root) / "runs" / run_id / "diagnostic_summary.json").read_text()
    )
    for key, val in summary["model_quality"]["metrics"].items():
        if isinstance(val, (int, float)):
            assert stats[key] == val

    # Non-model nodes stay undecorated; on-disk graph.json has no stats field.
    assert all(
        "stats" not in n
        for n in body["nodes"].values()
        if not n["id"].startswith("model:")
    )
    graph = json.loads(
        (Path(root) / "runs" / run_id / "graph.json").read_text()
    )
    assert all("stats" not in n or n["stats"] is None
               for n in graph["nodes"].values())


@pytest.mark.parametrize(
    ("parent", "name", "message"),
    [
        ("", "p", "Project parent path is required."),
        ("{tmp}", " ", "Project name is required."),
        ("{tmp}", "a/b", "Project name must not contain path separators."),
        ("{tmp}", "..", "Project name must be a real directory name."),
        ("relative/dir", "p", "Project parent path must be absolute."),
    ],
)
def test_project_create_refuses_the_same_way_for_the_dialog_and_the_agent(tmp_path, parent, name, message):
    from workbench.agent.launcher import proposal_from_arguments
    from workbench.project_creation import ProjectRequestError

    parent = parent.replace("{tmp}", str(tmp_path))
    response = client.post("/projects", json={"parent": parent, "name": name})
    assert response.status_code == 422
    assert response.json()["error"]["message"] == message
    if parent:
        with pytest.raises(ProjectRequestError, match=message.replace(".", r"\.")):
            proposal_from_arguments({"parent": parent, "name": name})


def test_an_agent_proposal_creates_through_the_dialogs_route(tmp_path):
    from workbench.agent.launcher import proposal_from_arguments

    proposal = proposal_from_arguments({"parent": str(tmp_path), "name": "工资分析"})
    created = client.post("/projects", json={"parent": proposal.parent, "name": proposal.name})
    assert created.status_code == 200, created.text
    assert created.json()["project_root"] == proposal.project_root
    assert json.loads(Path(proposal.project_root, "project.yaml").read_text())["name"] == "工资分析"


def _write_table_run(runs_dir, run_id, *, table, source=None, step=None):
    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True)
    nodes = {"stage:raw": "Raw input data", **({step: "Dedupe data"} if step else {})}
    files = {
        "graph.json": {
            "schema_version": 3, "run_id": run_id, "edges": {},
            "nodes": {node_id: {"id": node_id, "kind": "dataset_stage", "display_label": label,
                                "created_at": "2026-01-01T00:00:00+00:00"} for node_id, label in nodes.items()},
        },
        "node_index.json": {"stage:raw": {"node_hash": table}, **({step: {"node_hash": f"{table}-clean"}} if step else {})},
        "run_manifest.json": {"status": "completed"},
        "run_inputs.json": {"dataset_source": dict(zip(
            ("source_run_id", "op_node_id", "source_artifact_id"), (*source, "a"), strict=True))} if source else {},
    }
    for name, content in files.items():
        (run_dir / name).write_text(json.dumps(content), encoding="utf-8")


CLEAN = "upload-clean::data-dedupe:1"


@pytest.mark.parametrize(("runs", "edges", "names"), [
    ([("b", "t", ("a", "data-dedupe:1"))], {(CLEAN, "t::stage:raw")}, {"t": "Dedupe data"}),
    ([("b", "t", ("a", "data-dedupe:1")), ("c", "t", ("b", "stage:raw"))],
     {(CLEAN, "t::stage:raw")}, {"t": "Dedupe data"}),
    ([("b", "t", ("a", "data-dedupe:1")), ("c", "u", ("b", "stage:raw"))],
     {(CLEAN, "t::stage:raw"), ("t::stage:raw", "u::stage:raw")}, {"t": "Dedupe data", "u": "Dedupe data"}),
    ([("b", "t", ("c", "stage:raw")), ("c", "u", ("b", "stage:raw"))],
     {("u::stage:raw", "t::stage:raw"), ("t::stage:raw", "u::stage:raw")}, {"t": "Raw input data"}),
    ([("b", "t", ("a", "data-dedupe:1")), ("c", "t", None)], {(CLEAN, "t::stage:raw")}, {"t": "Raw input data"}),
    ([("b", "t", ("gone", "data-dedupe:1"))], set(), {"t": "Raw input data"}),
    ([("b", "t", None)], set(), {"t": "Raw input data"}),
], ids=["cleaned", "shared-table", "chain", "cycle", "also-uploaded", "source-deleted", "uploaded"])
def test_a_run_is_joined_to_the_step_that_made_its_table(tmp_path, runs, edges, names):
    runs_dir = tmp_path / "runs"
    _write_table_run(runs_dir, "a", table="upload", step="data-dedupe:1")
    for run_id, table, source in runs:
        _write_table_run(runs_dir, run_id, table=table, source=source)
    before = {path: path.read_bytes() for path in runs_dir.rglob("*.json")}

    forest = build_project_forest(runs_dir)

    assert {(edge["source"], edge["target"]) for edge in forest["edges"]} == edges
    assert {edge["op"] for edge in forest["edges"]} <= {"dataset_source"}
    assert {table: forest["nodes"][f"{table}::stage:raw"]["display_label"] for table in names} == names
    assert forest["nodes"]["upload::stage:raw"]["display_label"] == "Raw input data"
    assert {path: path.read_bytes() for path in runs_dir.rglob("*.json")} == before
