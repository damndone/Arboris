import json

import pytest

from perf_v192_cross_ols import compare, identity, read_r, registration


def test_alignment_requires_terms_and_effective_sample():
    result = read_r("12\t11\t9\t0.02\t0.01\tR\nIntercept\t1.4\nx\t0.9\n")
    pair = {"arboris": dict(result), "r": result}
    assert compare(pair, 12, ["x"]) == {"Intercept": 0, "x": 0}
    pair["arboris"].update(nobs=10, df=8)
    with pytest.raises(ValueError, match="effective sample"):
        compare(pair, 12, ["x"])
    with pytest.raises(ValueError, match="coefficient terms"):
        compare(pair, 12, ["different"])


def test_registration_requires_unchanged_unweighted_source(tmp_path):
    source = tmp_path / "a.csv"
    source.write_text("y,x\n1,2\n")
    manifest = tmp_path / "source.json"
    item = dict(case="ols", kwargs=dict(model_type="ols", y="y", x=["x"]),
                source=str(source), source_stat=identity(source), sha256="a" * 64)
    manifest.write_text(json.dumps(item))
    assert registration(manifest) == item
    item["kwargs"]["analysis_weight"] = "w"
    manifest.write_text(json.dumps(item))
    with pytest.raises(ValueError, match="unweighted"):
        registration(manifest)
    source.write_text("y,x\n1,2\n3,4\n")
    with pytest.raises(ValueError, match="source changed"):
        registration(manifest)
