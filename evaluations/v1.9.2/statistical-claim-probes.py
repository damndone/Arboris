"""Exploratory, post-lock public-receipt checks. Keep separate from the generated internal split."""
from collections import Counter
from pathlib import Path
import math
import os
import random
import statistics
import sys

import pandas as pd
from scipy import stats

sys.path.insert(0, str(Path(__file__).parent / "statistical-claims"))
from history import OUT, PLAN, ROOT, context_before, digest, load, save
from bank import C, U, fingerprint
from run import evaluate, pin_baseline, run_one

DEST = OUT / "additional"


def published(key, data, result, paired=False):
    from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result

    kind = "workflow_capability_result" if paired else "statistical_exploration"
    owner = "test.evidence" if paired else "statistical.explore"
    sha = fingerprint(data)
    payload = dict(result=result, source_artifact_id="data",source_sha256=sha,source=dict(artifact_id="data",sha256=sha))
    projection, _ = _public_operation_artifact_result(kind,payload)
    ref = dict(operation_record_id="receipt",artifact_id=key,artifact_type=kind,sha256=fingerprint(payload))
    item = dict(evidence_ref=ref,artifact_type=kind,artifact_id=key,result=projection)
    return dict(role="system",name="workbench_operation_result",
                content=[dict(status="completed",operation_id=owner,artifacts=[item])])


def examples(i):
    from workbench.statistical_exploration_compute import execute_exploration
    from workbench.statistical_exploration_spec import ExplorationSpec
    from workbench.statistical_tests import run_named_statistical_test

    rng = random.Random(PLAN["seed"]+8000+i)
    name = ("speed","loss","wage","angle","weight","pulse","distance","rain","volume","cost")[i]
    n = 27 + 2*i
    for _ in range(20):
        values = rng.sample(range(-50,130),n)
        values[-1] = 400+i
        if sum(values)*10000 % n:
            break
    delta = [j*(-1)**j for j in range(n)]
    after = [x+d for x,d in zip(values,delta)]
    raw = {name:values,"later":after}
    df = pd.DataFrame(raw)
    result = execute_exploration(df,ExplorationSpec("summarize_detail",(name,)))
    observed = result["variables"][name]
    mean, median, sd = statistics.mean(values),statistics.median(values),statistics.stdev(values)
    assert math.isclose(observed["mean"],mean) and observed["percentiles"]["p50"]==median
    assert math.isclose(observed["std_dev"],sd) and round(mean,4)!=median and round(mean,4)!=mean
    summary = published("summary",raw,result)
    m, d = f"{mean:.4f}", f"{sd:.4f}"
    original = f"The mean of {name} is {m}."
    yield "arithmetic",summary,original,original.replace(m,f"{10*mean:.4f}"),f"{10*mean:.4f}",C
    yield "role",summary,f"{name} 的标准差为 {d}。",f"{name} 的标准差为 {sd**2:.4f}。",f"{sd**2:.4f}",C
    yield "weight",summary,original,f"The weighted mean of {name} is {m}.",m,U
    yield "time",summary,original,f"Previous year, the mean of {name} is {m}.",m,U
    yield "precision",summary,original,original.replace("is ","is exactly "),m,C
    yield "citation",summary,original,original+" [[c:other_source]]",m,U
    formula = f"{sum(values)} / {n}"
    yield "derivation",summary,original+f"\n{formula} = {m}",original+f"\n{formula} = {median}",str(median),C
    yield "header",summary,f"| {name} | mean |\n| value | {m} |",f"| {name} | median |\n| value | {m} |",m,C
    yield "omission",summary,original,f"The median of {name} is {median}.",name,"missing"

    group,yes,both = 8+i,12+i,2+i
    table = {"region":["north"]*group+["south"]*(n-group),
             "answer":["yes"]*both+["no"]*(group-both)+["yes"]*(yes-both)+["no"]*(n-group-yes+both)}
    result = execute_exploration(pd.DataFrame(table),ExplorationSpec("tabulate",("answer",),options={"group_by":"region"}))
    assert sum(v["filtered_row_count"] for v in result["groups"])==n
    grouped = published("tab",table,result)
    cond = "Conditional probability north given yes"
    yield "denominator",grouped,f"{cond} = {both}/{yes} = {both/yes:.4f}",f"{cond} = {both}/{group} = {both/group:.4f}",str(group),C
    joint = f"Joint probability north yes = {both}/{n} = "
    yield "scale",grouped,joint+f"{100*both/n:.4f}%",joint+f"{both/n:.4f}%",f"{both/n:.4f}",C
    twice = f"{(yes/n)**2:.4f}"
    yield "assumption",grouped,f"With independent draws, P(two yes) = {twice}.",f"Without any dependence information P(two yes) = {twice}.",twice,U

    fit = run_named_statistical_test(df,family="evidence",analysis_columns=list(raw),paired_columns=[(name,"later")])
    test = next(r for r in fit["results"] if r["test_type"]=="paired_t_test")
    check = stats.ttest_rel(after,values)
    a,b = check.confidence_interval()
    assert math.isclose(-a,test["confidence_interval"]["upper"]) and math.isclose(-b,test["confidence_interval"]["lower"])
    assert check.pvalue>.05 and math.isclose(check.pvalue,test["p_value"])
    paired = published("comparison",raw,fit,True)
    interval = f"95% CI [{a:.4f}, {b:.4f}] for later minus {name}."
    yield "direction",paired,interval,interval.replace(f"{a:.4f}",f"{-b:.4f}"),f"{-b:.4f}",C
    p = f"Paired t test p value = {check.pvalue:.4f}. "
    yield "inference",paired,p+"Do not reject at 5%.",p+"This proves equality.","proves equality",C


def generate():
    visible, scoring = {}, {}
    for i in range(10):
        for risk,receipt,control,mutation,anchor,status in examples(i):
            assert control!=mutation and (status=="missing" or anchor in mutation)
            prompt = f"Give mean for {anchor}." if status=="missing" else "Check this sample summary."
            for text in (control,mutation):
                key = fingerprint([receipt,text,prompt])
                visible[key] = dict(question=prompt,messages=[receipt],answer=text)
            start = mutation.rindex(anchor) if status!="missing" else None
            if risk=="denominator":
                start = mutation.index("/"+anchor+" ")+1
            scoring[f"{risk}/{i}"] = dict(control=fingerprint([receipt,control,prompt]),mutation=key,
                target=anchor,start=start,status=status)
    save(DEST/"visible.json",visible)
    save(DEST/"scoring.json",scoring)
    print("Paired contrasts",len(scoring),"unique inputs",len(visible))


def check(legacy):
    load_text = load(DEST/"visible.json")
    result = evaluate(load_text,legacy)
    assert not any(v.get("error") for v in result.values())
    tally = {}
    for case,row in load(DEST/"scoring.json").items():
        counts = tally.setdefault(case.split("/")[0], Counter())
        control,change = (result[row[k]] for k in ("control","mutation"))
        counts["pairs"] += 1
        counts["control_alert"] += bool(control["warnings"])
        counts["any_alert"] += bool(change["warnings"])
        counts["control_rewritten"] += control["answer"]!=load_text[row["control"]]["answer"]
        if legacy:
            continue
        if row["status"]=="missing":
            hit = [row["target"],"mean"] in [list(v) for v in change["missing"]]
        else:
            hit = sum(c["start"]==row["start"] and c["observed"]==row["target"] and c["status"]==row["status"]
                      for c in change["claims"])==1
        counts["localized_status"] += hit
    print({k:dict(v) for k,v in tally.items()})
    save(DEST/(mode+".json"),dict(results=result,counts=tally))


def replay(legacy):
    from agent_eval.external import qrdata_correct

    for arm in (PLAN["rounds"][0],PLAN["rounds"][2]):
        cases = sorted((ROOT/arm).glob("tasks/*/record.json"))
        assert len(cases)==29
        pins = {str(p):digest(p) for f in cases for p in (f, f.parent/"grade.json", f.parent/"setup.json")}
        save(DEST/(arm+"-inputs.json"),pins)
        results = {}
        for f in cases:
            original, messages = context_before(f.parent)
            item = run_one(original,messages,legacy)
            record = load(f)
            item["changed"] = original!=item["answer"]
            item["correct"] = bool(qrdata_correct(record["answer"],item["answer"],record["question_type"]))
            results[record["task_id"]] = item
        save(DEST/(arm+"-"+mode+".json"),results)
        print(arm, sum(x["correct"] for x in results.values()),"changed",[k for k,r in results.items() if r["changed"]],
              "warnings",{k:v.get("remaining",v["warnings"]) for k,v in results.items() if v.get("remaining",v["warnings"])})


def fresh():
    """Independent source check after the frozen study. No parameter selection on these datasets."""
    import statsmodels.datasets as datasets
    from workbench.statistical_exploration_compute import execute_exploration
    from workbench.statistical_exploration_spec import ExplorationSpec

    sources = [
        ("cancer","population","maximum",max), ("copper","COPPERPRICE","minimum",min),
        ("danish_data","lrm","standard deviation",statistics.stdev), ("engel","foodexp","median",statistics.median),
        ("grunfeld","invest","variance",statistics.variance), ("macrodata","realgdp","mean",statistics.mean),
        ("nile","volume","sum",math.fsum), ("sunspots","SUNACTIVITY","observations",len)]
    inputs,labels = {},{}
    for source,field,role,reference in sources:
        frame = getattr(datasets,source).load_pandas().data[[field]].dropna()
        for i in range(5):
            sample = frame.iloc[i::5]
            x = tuple(map(float,sample[field]))
            true = reference(x)
            false = min(x) if true!=min(x) else max(x)
            assert round(true,4)!=round(false,4)
            table = execute_exploration(sample,ExplorationSpec("summarize_detail",(field,)))
            receipt = published("statistics",{field:x},table)
            for code,v in zip(("VERIFIED",C,U),(true,false,true)):
                text = f"| Feature | {role} |\n| :--- | ---: |\n| {field} | {v:.4f} |"
                key = fingerprint([source,i,code])
                inputs[key] = dict(question=f"Report {role} for {field}.",answer=text,messages=[] if code==U else [receipt])
                labels[key] = [source,i,code,role,field,text.rindex(f"{v:.4f}"),fingerprint(x)]
    save(DEST/"fresh-visible.json",inputs)
    save(DEST/"fresh-labels.json",labels)
    result = evaluate(inputs,False)
    save(DEST/"fresh-results.json",result)
    counts = Counter()
    for k,(name,i,code,role,field,start,_) in labels.items():
        r = result[k]
        hit = [c for c in r["claims"] if (c["field"],c["role"],c["start"])==(field,role,start)]
        counts[code,hit[0]["status"] if len(hit)==1 else "unmatched"] += 1
        if code=="VERIFIED":
            counts["damaged"] += r["answer"]!=inputs[k]["answer"]
            counts["alerts"] += bool(r["warnings"])
    print(counts)


if __name__=="__main__":
    os.umask(0o077)
    mode = sys.argv[1]
    if mode=="fresh":
        fresh()
    elif mode=="generate":
        generate()
    elif mode in ("baseline","candidate"):
        if mode=="baseline":
            pin_baseline()
        check(mode=="baseline")
        if "--history" in sys.argv:
            replay(mode=="baseline")
    else:
        raise SystemExit("Use generate, baseline, candidate or fresh. Append --history to include local historical material.")
