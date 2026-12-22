"""Independently check the registered dose contrast against R. Does not assign a chat score."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()
def read(path):
    return json.loads(path.read_bytes())

def checked_record(directory, records, record):
    if record not in records:
        raise ValueError("no registered record")
    path = (directory/record["path"]).resolve(strict=True)
    if not path.is_relative_to(directory) or digest(path) != record["sha256"]:
        raise ValueError("registered bytes differ")
    return path

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path)
    parser.add_argument("owner_run")
    parser.add_argument("artifact_id")
    parser.add_argument("output",type=Path)
    a = parser.parse_args()
    root = a.project.resolve(strict=True)
    run = (root/"runs"/a.owner_run).resolve(strict=True)
    assert run.parent == root/"runs"
    records = read(run/"artifacts_index.json")["artifacts"]
    record, = [r for r in records if r["artifact_id"] == a.artifact_id and r["artifact_type"]=="post_estimation"]
    envelope = read(checked_record(run,records,record))
    result = envelope["result"]
    origin = envelope["source"]
    model_run = (root/"runs"/result["model_run_id"]).resolve(strict=True)
    assert model_run.parent == root/"runs" and origin["model_run_id"] == model_run.name
    model_records = read(model_run/"artifacts_index.json")["artifacts"]
    model_rec, = [r for r in model_records if r["artifact_id"] == origin["model_artifact_id"]]
    model = read(checked_record(model_run,model_records,model_rec))
    raw, = [r for r in model_records if r["artifact_type"] == "raw_data"]
    fixture = Path(__file__).resolve().parent
    expected = next(csv.DictReader((fixture/"reference.tsv").read_text().splitlines(),delimiter="\t"))
    diag_rec, = [r for r in model_records if r["path"] == "diagnostic_summary.json"]
    labels = read(checked_record(model_run,model_records,diag_rec))["labels"]
    source, = [r for r in records if r["artifact_id"]==origin["artifact_id"]]
    assert source["sha256"]==origin["sha256"]
    checked_record(run,records,source)
    source_sha = digest(checked_record(model_run,model_records,raw))
    coefficient_names = set(model["coefficients"])
    evidence = dict(study="synthetic contract renewal", outcome="renew_flag",run=model_run.name,
        product_artifact_sha256=record["sha256"], raw_sha256=source_sha, model_sha256=model_rec["sha256"],
        reference_sha256=digest(fixture/"reference.tsv"), reference_engine="R glm binomial()",
        input_matches=source_sha==digest(fixture/"renewal.dta"), column_labels=labels,
        adjusted_model=coefficient_names=={"Intercept","spend_k","tenure_years"},
        contrast=(result.get("model_type")=="logit" and result.get("operation")=="discrete_change"
                  and result.get("outcome")=="renew_flag" and result.get("variable")=="spend_k"
                  and result.get("at")=="observed_average" and result.get("scale")=="response_probability"
                  and result.get("delta")==float(expected["delta_in_column_units"])
                  and result.get("covariance_estimator")=="nonrobust"),
        n=int(result["nobs"]), recorded_sample_verified=result["nobs"]==int(expected["n"]),
        estimate_pp=100*result["estimate"], se_pp=100*result["std_error"],
        given_positive_label=result.get("outcome_event_label"))
    evidence["registered_semantics"] = (labels["variable_labels"].get("spend_k") == "年度服务投入（千元人民币）"
        and labels["value_labels"].get("renew_flag") == {"0":"未续约","1":"续约"})
    for measure in ("estimate_pp","se_pp"):
        evidence[measure+"_abs_error"]=abs(evidence[measure]-float(expected[measure]))
    evidence["numerics_pass"] = all(math.isfinite(evidence[m]) and evidence[m] <= 1e-6
                                    for m in ("estimate_pp_abs_error","se_pp_abs_error"))
    evidence["registered_result_pass"] = all(evidence[k] for k in
        ("input_matches","adjusted_model","contrast","registered_semantics","recorded_sample_verified","numerics_pass"))
    evidence["delivery"] = "not evaluated here; requires the exact final user-visible reply and its saved report"
    a.output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2)+"\n")
    print(json.dumps({k:evidence[k] for k in ("registered_result_pass","n","estimate_pp","se_pp","estimate_pp_abs_error","se_pp_abs_error")}))
    if not evidence["registered_result_pass"]:
        raise SystemExit(1)

if __name__=="__main__":
    main()
