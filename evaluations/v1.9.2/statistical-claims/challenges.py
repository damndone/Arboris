"""Handwritten red-team contrasts. Outside the generated score. Source facts are fixed by arithmetic."""
from history import OUT, save
from bank import fingerprint
from run import evaluate, pin_baseline

FACTS = dict(mean=6, median=4, valid=3, missing=1, observations=4, weighted_mean=7.5,
             variance=28, standard_deviation=28**.5, standard_error=(28/3)**.5,
             proportion=1/3, mean_difference=-2, correlation=.8, p_value=.08,
             estimate=12, adjusted_p_value=.16, intercept=2, slope=.8)
ITEMS = [
    ("arithmetic","Mean of dose is 6.","Mean of dose is 60.","60","C"),
    ("role","Median of dose is 4.","Median of dose is 6.","6","C"),
    ("denominator","Valid of dose is 3.","Valid of dose is 4.","4","C"),
    ("weight","Weighted mean of dose is 7.5.","Weighted mean of dose is 6.","6","C"),
    ("scale","Proportion of dose is 33.33%.","Proportion of dose is 0.3333%.","0.3333","C"),
    ("direction","Mean difference of dose is −2.","Mean difference of dose is +2.","+2","C"),
    ("independence","P(two) needs independence.","P(two) is 0.1111 without any dependence information.","0.1111","U"),
    ("inference","p value of dose is 0.08. Inconclusive.","p value of dose is 0.08. This proves equality.","proves equality","C"),
    ("model","Slope of dose is 0.8.","Slope of dose is 2.","2","C"),
    ("precision","Standard deviation of dose is 5.29.","Standard deviation of dose is exactly 5.29.","5.29","C"),
    ("source","Mean of dose is 6.","Mean of dose is 6 [[c:unknown_table]].","6","U"),
    ("steps","Mean of dose is 6.\n18/3 = 6","Mean of dose is 6.\n18/4 = 6","6","C"),
    ("header","| dose | mean | 6 |","| dose | median | 6 |","6","C"),
    ("missing","Median of dose is 4.","Mean of dose is 6.","","missing"),
]


def run(legacy):
    if legacy:
        pin_baseline()
    result = {"results":[{"outcome":"dose",**FACTS}]}
    ref = {"artifact_id":"statistics","operation_record_id":"r","sha256":fingerprint(result)}
    artifact = {"artifact_id":"statistics","artifact_type":"workflow_capability_result","result":result,"evidence_ref":ref}
    message = {"role":"system","name":"workbench_operation_result","content":[
        {"operation_id":"test.evidence","status":"completed","artifacts":[artifact]}]}
    rows = {}
    for name,good,bad,anchor,status in ITEMS:
        question = "Give median for dose." if status=="missing" else "Interpret the reported results for dose."
        pair = evaluate({k:dict(question=question,answer=text,messages=[message])
                         for k,text in (("positive",good),("negative",bad))},legacy)
        wrong = pair["negative"]
        hits = [c for c in wrong.get("claims",[]) if c["start"]==bad.rfind(anchor)
                and c["observed"]==anchor and c["status"]=={"C":"CONTRADICTED","U":"INSUFFICIENT_EVIDENCE"}.get(status)]
        matched = bool(wrong.get("missing")) if status=="missing" else len(hits)==1
        rows[name] = dict(pair=pair,anchor=anchor,expected=status,located=matched)
        print(name, "positive warnings",pair["positive"].get("warnings"),"negative warnings",
              wrong.get("warnings"),"located",matched if not legacy else "NA")
    save(OUT/("challenges-old.json" if legacy else "challenges-new.json"),rows)


if __name__=="__main__":
    import sys
    run(sys.argv[1:]==["baseline"])
