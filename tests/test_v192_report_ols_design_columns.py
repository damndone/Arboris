from workbench.artifact_index import artifact_index_transaction
from workbench.artifacts import register_artifact, write_json
from workbench.graph_store import GraphStore
from workbench.services.manual_report_text import render_values

from test_manual_reports import draft, report_case


def test_three_fitted_columns_are_reported_without_independent_change_claims(report_case):
    _, _, run, model = report_case
    terms = ["poa", "jul", "feature"]
    store = GraphStore(run.root.parent)
    graph = store.read(run.run_id)
    graph.edges["fit"].params["x"] = terms
    store.write(graph)
    model.update(formula="outcome ~ poa + jul + feature", coefficients={
        term: {"estimate": estimate, "ci_lower": estimate - 11, "ci_upper": estimate + 11}
        for term, estimate in zip(terms, [-125.6, 34.52, 6.525])
    })
    path = run.root / "model_results/ols_1.json"
    with artifact_index_transaction(run.root) as index:
        index["artifacts"] = [r for r in index["artifacts"] if r["artifact_id"] != "ols_1"]
    write_json(path, model)
    register_artifact(run.root, "ols_1", path, "model_result", "econometrics", [])
    snapshot = draft(report_case)
    text = render_values(snapshot["text"], {fact["id"]: fact for fact in snapshot["facts"]})
    abstract = text.split("## Research question")[0]
    assert all(term in abstract for term in ["**poa**", "**jul**", "**feature**", "6.525", "-4.475", "17.52"])
    assert "held fixed" not in abstract and "one-unit increase" not in abstract
    assert "interaction" not in abstract and "difference-in-differences" not in abstract
