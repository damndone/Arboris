import pytest
from agent_eval.common_evidence import assess_claim


def test_absent_and_ambiguous_sources_cannot_ground_a_claim():
    claim = {"task": "sample", "arm": "python", "term": "x", "estimate": 1.0}
    assert assess_claim(claim, []) == "missing_evidence"
    assert assess_claim("The answer is 1", []) == "text_only"


def test_wrong_source_task_missing_fields_wrong_values_and_ambiguity():
    row = dict(task="sample", arm="arboris", term="x", family="ols", outcome="y", predictors=["x"], nobs=50,
               prompt_sha256="a"*64, csv_sha256="b"*64, receipt_sha256="c"*64, estimate=1.0)
    assert assess_claim(row, [row]) == "supported"
    assert assess_claim(row, [row, row]) == "ambiguous"
    assert assess_claim({**row, "task":"other"}, [row]) == "binding_mismatch"
    assert assess_claim({**row, "arm":"python"}, [row]) == "binding_mismatch"
    assert assess_claim({**row, "estimate":0}, [row]) == "wrong_value"
    assert assess_claim({k:v for k,v in row.items() if k != "nobs"}, [row]) == "missing_field"


def test_decode_only_the_bytes_that_passed_the_independent_pin(tmp_path, monkeypatch):
    import json
    from collections import Counter
    from pathlib import Path
    from agent_eval.common_evidence import file_digest, read_witness

    source, run = tmp_path / "study/input/data.csv", tmp_path / "study/project/runs/example"
    paths = {"csv": source, "snapshot": run / "raw_snapshot/data.csv", "form": run / "run_inputs.json",
             "result": run / "model_results/main.json"}
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("x,y\n1,3\n")
    paths["snapshot"].write_bytes(source.read_bytes())
    paths["form"].write_text(json.dumps({"form": {"model_type": "ols", "x": "x", "y": "y"}}))
    paths["result"].write_text(json.dumps({"model_type": "ols", "nobs": 1, "coefficients": {"x": {"estimate": 2}}}))
    position = {"prompt_sha256": "a"*64, "csv_sha256": file_digest(source)}
    files = {role: [str(path.relative_to(tmp_path)), file_digest(path)] for role, path in paths.items()}
    witness = tmp_path / "witness.json"
    witness.write_text(json.dumps([dict(task="study", arm="arboris", family="ols", outcome="y",
                                      predictors=["x"], files=files, **position)]))
    digest = file_digest(witness)
    reads, original = Counter(), Path.open
    def read(path, *args, **kwargs):
        reads[path] += 1
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", read)
    row, = read_witness(tmp_path, digest, {"study": position})
    assert row["receipt_sha256"] == files["result"][1] and row["estimate"] == 2
    assert reads == Counter([witness, *paths.values()]), "Hash and decode the very same capture"


def test_changed_witness_or_raw_source_fails_independent_pin(tmp_path):
    import json
    from agent_eval.common_evidence import file_digest, read_witness

    source = tmp_path / "source.json"
    source.write_text("{}")
    position = {"csv_sha256":"a"*64, "prompt_sha256":"b"*64}
    inventory = {"sample": position}
    witness = tmp_path / "witness.json"
    witness.write_text(json.dumps([{"task":"sample", **position, "files":{"result":["source.json",file_digest(source)]}}]))
    pin = file_digest(witness)
    with pytest.raises(ValueError, match="unexpected question"):
        read_witness(tmp_path, pin, {"sample":{**position, "prompt_sha256":"c"*64}})
    source.write_text('{"changed": true}')
    with pytest.raises(ValueError, match="source bytes"):
        read_witness(tmp_path, pin, inventory)
    witness.write_text("[]")
    with pytest.raises(ValueError, match="pinned digest"):
        read_witness(tmp_path, pin, inventory)


def test_all_frozen_development_positions_have_one_documented_denominator():
    from pathlib import Path
    from agent_eval_v192_generic import PROPOSED_DEV

    path = Path(__file__).resolve().parents[1] / "docs/superpowers/evaluations/2026-11-21-v1.9.2-a0-common-evidence.md"
    column = [line.split("|")[1].strip() for line in path.read_text().splitlines() if line.startswith("|")]
    assert tuple(value for value in column if value in PROPOSED_DEV) == PROPOSED_DEV


def test_count_fit_evidence_requires_one_matching_kernel_and_a_valid_dispersion_source():
    from agent_eval.common_evidence import count_fit_evidence

    model = dict(model_id="fit", model_type="glm", glm_family="negative_binomial", kernel_family="glm:negative_binomial",
                 alpha_estimated=False, alpha_fixed_value=1.0, coefficients={"t": {"estimate": 0.2}})
    kernel = {"model_id": "fit", "model_type": "glm:negative_binomial"}
    assert count_fit_evidence(model, kernel)["alpha"] == 1.0
    estimated = dict(model, alpha_estimated=True, alpha_fixed_value=None, ancillary_parameters=[{"name": "alpha", "estimate": 1.9}])
    assert count_fit_evidence(estimated, kernel)["alpha"] == 1.9
    for change in (dict(alpha_fixed_value=-1), dict(alpha_fixed_value=float("inf")), dict(alpha_fixed_value=True),
                   dict(alpha_fixed_value=None), dict(glm_family="poisson"), dict(kernel_family=None),
                   dict(alpha_estimated=True), dict(ancillary_parameters=estimated["ancillary_parameters"] * 2)):
        assert not count_fit_evidence({**model, **change}, kernel)["verified"], "Keep conflicting or missing evidence unresolved"
    poisson = dict(model, glm_family="poisson", kernel_family="glm:poisson", alpha_fixed_value=None)
    assert not count_fit_evidence(poisson, kernel)["verified"]
    assert not count_fit_evidence(poisson, {})["verified"]
    assert not count_fit_evidence(poisson, dict(kernel, model_id="other", model_type="glm:poisson"))["verified"]
    assert count_fit_evidence(poisson, dict(kernel, model_type="glm:poisson"))["verified"]
