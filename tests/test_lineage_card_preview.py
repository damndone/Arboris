import json

import pytest

from workbench.lineage.card_preview import build_card_previews


def _write(run_root, relative, payload):
    path = run_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _graph(model_id="iv_2sls_1"):
    key = f"model:{model_id}"
    return {
        "nodes": {
            "stage:raw": {"kind": "dataset_stage", "summary": "Raw: 64 rows × 65 cols"},
            "stage:cleaned": {"kind": "dataset_stage", "summary": "Cleaned: 64 rows"},
            key: {"kind": "model", "payload_ref": f"model_results/{model_id}.json"},
            "report:html": {"kind": "report"},
            "var:d:cleaned": {"kind": "variable"},
        },
        "edges": {
            "report": {"source_id": key, "target_id": "report:html", "op": "render_report"},
            "endog": {
                "source_id": "var:d:cleaned", "target_id": key, "op": "enters_as_focal",
                "params": {"source": "_iv_endog", "dropped": False},
            },
        },
    }


def _model(run_root, **overrides):
    _write(run_root, "model_results/iv_2sls_1.json", {
        "model_id": "iv_2sls_1", "model_type": "iv_2sls", "nobs": 64, "y_column": "y",
        "engine": "linearmodels",
        "engine_selection": {"requested": "fast", "used": "reference", "reason": "domain unavailable"},
        "coefficients": {
            "Intercept": {"estimate": 9, "p_value": 0.001},
            "w": {"estimate": 42, "p_value": 0.001},
            "d": {"estimate": 2.5, "ci_lower": -1, "ci_upper": 6, "p_value": 0.1},
        },
        **overrides,
    })


def test_raw_uses_bound_recorded_input_and_identifies_upload_staging(tmp_path):
    graph = _graph()
    inputs = {"upload": {"filename": "sample.csv"}}
    path = "/research/source/sample.csv"
    manifest = {"lineage": [
        {"source": "/unrelated/sample.csv", "artifact_id": "raw_other.csv"},
        {"source": path, "artifact_id": "raw_sample.csv"},
    ]}
    raw = build_card_previews(tmp_path, graph, manifest, inputs, ["stage:raw"])
    assert set(raw) == {"stage:raw"}
    assert raw["stage:raw"]["title"] == "sample.csv"
    assert path in raw["stage:raw"]["detail"]
    assert "/unrelated" not in raw["stage:raw"]["detail"]
    manifest["lineage"][1]["source"] = str(tmp_path / "_uploads/sample.csv")
    staged = build_card_previews(tmp_path, graph, manifest, inputs, ["stage:raw"])["stage:raw"]
    assert "staging" in staged["detail"]
    assert "Original local path not recorded" in staged["detail"]


def test_cleaning_distinguishes_real_changes_and_kept_duplicates(tmp_path):
    graph = _graph()
    def clean():
        return build_card_previews(tmp_path, graph, {}, {}, ["stage:cleaned"])["stage:cleaned"]
    _write(tmp_path, "processed/cleaning_actions.json", {"actions": [
        {"action": "normalize_column_names", "details": {"y": "y"}},
    ]})
    assert "No recorded changes" in clean()["lines"]
    _write(tmp_path, "processed/cleaning_actions.json", {"actions": [
        {"action": "normalize_column_names", "details": {"y": "y", " X ": "x"}},
        {"action": "deduplicate_column_names", "details": [{"from": " X ", "to": "x"}]},
        {"action": "coerce_to_numeric", "column": "price"},
        {"action": "parse_date_candidate", "column": "day"},
        {"action": "duplicate_rows_found", "rows": 2, "kept": True},
    ]})
    preview = clean()
    assert len(preview["lines"]) <= 3
    assert "1 renamed" in preview["detail"]
    assert "1 numeric" in preview["detail"]
    assert "1 date" in preview["detail"]
    assert "2 duplicate rows kept" in preview["detail"]
    assert all(name in preview["detail"] for name in ("→ x", "price", "day"))
    assert "No recorded changes" not in preview["lines"]


def test_model_uses_actual_family_and_engine_with_fallback(tmp_path):
    _model(tmp_path)
    _write(tmp_path, "model_results/inference_kernels/iv_2sls_1.json", {
        "model_id": "iv_2sls_1", "covariance_estimator": "unadjusted",
    })
    key = "model:iv_2sls_1"
    preview = build_card_previews(
        tmp_path, _graph(), {"requested_model_type": "ols"},
        {"form": {"covariance": "robust", "y": "wrong"}}, [key, "var:d:cleaned"],
    )
    assert set(preview) == {key}
    card = preview[key]
    assert card["title"] == "IV (2SLS)"
    assert len(card["lines"]) == 3
    assert "n=64" in card["lines"][0] and "y" in card["lines"][0]
    assert "unadjusted" in card["lines"][1]
    assert "linearmodels" in card["lines"][2] and "fallback" in card["lines"][2]
    assert "domain unavailable" in card["detail"]


def test_report_uses_first_bound_iv_endogenous_term_even_if_not_significant(tmp_path):
    _model(tmp_path)
    card = build_card_previews(tmp_path, _graph(), {}, {}, ["report:html"])["report:html"]
    assert card["title"] == "IV (2SLS) results"
    assert len(card["lines"]) <= 3
    assert card["lines"][0].startswith("d ")
    assert "2.5" in card["lines"][0] and "Not significant" in card["lines"][0]
    assert card["lines"][1] == "95% CI [-1, 6]"
    assert "endogenous" in card["detail"] and "does not establish" in card["detail"]
    assert "42" not in str(card)
    assert "5%" in card["detail"] and "this coefficient only" in card["detail"]


def test_outcome_fallback_requires_matching_effective_model_id(tmp_path):
    _model(tmp_path, y_column=None)
    key = "model:iv_2sls_1"
    routing = {"effective_model_id": "iv_2sls_1", "current_y": "income"}
    matching = build_card_previews(tmp_path, _graph(), {"model_routing": routing}, {}, [key])[key]
    assert matching["lines"][0] == "n=64 · y=income"
    routing["effective_model_id"] = "iv_2sls_2"
    different = build_card_previews(tmp_path, _graph(), {"model_routing": routing}, {}, [key])[key]
    assert different["lines"][0] == "n=64 · outcome unavailable"


@pytest.mark.parametrize("binding", ["absent", "multiple", "outside", "wrong-model", "oversize"])
def test_report_requires_unique_local_bounded_model_evidence(tmp_path, binding):
    root = tmp_path / "owner"
    graph = _graph()
    _model(root)
    if binding == "absent":
        graph["edges"].pop("report")
    elif binding == "multiple":
        graph["edges"]["extra"] = dict(graph["edges"]["report"])
    elif binding == "outside":
        _model(tmp_path / "other")
        path = root / "model_results/iv_2sls_1.json"
        path.unlink()
        path.symlink_to(tmp_path / "other/model_results/iv_2sls_1.json")
    elif binding == "wrong-model":
        _model(root, model_id="other_1")
    else:
        with (root / "model_results/iv_2sls_1.json").open("ab") as handle:
            handle.truncate(32 * 1024 * 1024)
    card = build_card_previews(root, graph, {}, {}, ["report:html"])["report:html"]
    assert card["lines"] == ["Effect evidence unavailable"]
    assert "2.5" not in card["detail"]


def test_report_marks_rounded_boundary_and_rejects_nonfinite_ci(tmp_path):
    _model(tmp_path, coefficients={"d": {
        "estimate": 2.5, "ci_lower": float("nan"), "ci_upper": 6, "p_value": 0.05,
    }})
    card = build_card_previews(tmp_path, _graph(), {}, {}, ["report:html"])["report:html"]
    assert "p≈.05" in card["lines"][0]
    assert card["lines"][1] == "CI unavailable"
