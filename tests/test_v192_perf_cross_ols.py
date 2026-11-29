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


def test_hc3_reference_requires_all_standard_errors():
    from perf_v192_cross_ols import read_reference

    with pytest.raises(ValueError, match="external result fields"):
        read_reference("12\t11\t9\t0\t0\tStata MP 18\nIntercept\t1\n", "hc3")
    parsed = read_reference("12\t11\t9\t0\t0\tStata MP 18\nIntercept\t1\t.1\nx\t2\t.2\n", "hc3")
    candidate = {**parsed, "standard_errors": {"Intercept": .1, "x": .3}}
    errors = compare({"arboris": candidate, "stata": parsed}, 12, ["x"], "stata", "standard_errors")
    assert errors["x"] == pytest.approx(.1)


def test_pin_only_device_change_checks_digest_and_preserves_source(tmp_path):
    import hashlib

    from perf_v192_cross_ols import pin_registration

    data = tmp_path / "ols.csv"
    data.write_bytes(b"y,x\n1,2\n")
    before = identity(data)
    old = {**before, "device": 0}
    item = dict(case="ols", kwargs={"model_type": "ols", "y": "y", "x": ["x"]},
                source=str(data), source_stat=old, sha256=hashlib.sha256(data.read_bytes()).hexdigest())
    manifest = tmp_path / "original.json"
    manifest.write_text(json.dumps(item))
    pin_registration(manifest, tmp_path / "new")
    pinned = registration(tmp_path / "new/source.json")
    assert pinned["source_stat"] == before
    assert pinned["original_source_stat"] == old
    assert json.loads(manifest.read_text()) == item
    item["sha256"] = "b" * 64
    manifest.write_text(json.dumps(item))
    with pytest.raises(ValueError, match="digest"):
        pin_registration(manifest, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()
