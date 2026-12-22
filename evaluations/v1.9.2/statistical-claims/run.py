"""Offline runner. The product boundary receives only the question, tool messages and actual text."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys

from bank import build, generate, validate
from history import digest, HERE, OUT, PLAN, ROOT, tasks, save, load, verify, context_before
from score import compare, summarize


def pin_baseline():
    """Read the frozen checker into a separate process. Other dependencies must be unchanged."""
    import workbench.agent as agent

    src = "backend/workbench/agent"
    target = OUT / "baseline"
    target.mkdir(parents=True,exist_ok=True)
    for name in ("numeric_grounding", "numeric_grounding_contrasts", "numeric_grounding_terms", "result_payloads"):
        if f"workbench.agent.{name}" in sys.modules:
            raise RuntimeError("Start the baseline in its own process")
        path = target / f"{name}.py"
        data = subprocess.check_output(["git","show",PLAN["base"]+":"+src+"/"+path.name])
        if not path.exists():
            path.write_bytes(data)
        if path.read_bytes() != data:
            raise ValueError("Stale baseline")
    agent.__path__.insert(0,str(target.resolve()))


def run_one(answer, messages, legacy, **options):
    from workbench.agent.numeric_grounding import check

    if legacy:
        return dict(answer=answer, warnings=[f.text for f in check(answer,messages)])
    from workbench.agent.numeric_grounding_claims import checked_draft

    audit, alerts, remaining = checked_draft(answer,messages,**options)
    return dict(answer=audit.text, claims=[dict(asdict(c),claim_id=c.claim_id) for c in audit.claims],
                missing=audit.missing,graphs=audit.graphs,warnings=[f.text for f in alerts],remaining=[f.text for f in remaining])


def evaluate(visible, legacy, **options):
    output = {}
    for key,data in visible.items():
        messages = [{"role":"user","content":data["question"]}, *data["messages"]]
        try:
            output[key] = run_one(data["answer"],messages,legacy,**options)
        except Exception as exc:
            output[key] = {"error":type(exc).__name__ + " " + str(exc)}
    return output


def history(name, legacy):
    from agent_eval.external import qrdata_correct
    verify()
    for arm in PLAN["rounds"]:
        rows = {}
        for d in tasks(ROOT / arm):
            original, context = context_before(d)
            r = load(d/"record.json")
            result = run_one(original,context,legacy)
            result["correct"] = bool(qrdata_correct(r["answer"], result["answer"], r["question_type"]))
            rows[r["task_id"]] = result
        save(OUT / name / f"{arm}.json",rows)
        print(arm, sum(r["correct"] for r in rows.values()),
              {n:v.get("remaining",v["warnings"]) for n,v in rows.items() if v.get("remaining",v["warnings"])})


def inputs(split):
    path = OUT / split
    return load(path/"visible.json"), load(path/"scoring.json")


def locked():
    files = [*HERE.glob("*.py"), HERE/"protocol.json"]
    for split in ("dev","validation","internal"):
        files.extend((OUT/split/f).resolve().relative_to(Path.cwd()) for f in ("visible.json","scoring.json"))
    return {"product":{part:subprocess.check_output(["git","rev-parse",f"HEAD:{part}"],text=True).strip()
                       for part in ("backend","frontend","native")},
            "flags":{key:os.environ.get(key,"1") for key in ("WORKBENCH_STATISTIC_REPAIR","WORKBENCH_STATISTIC_CLAIMS")},
            "files":{str(p.resolve().relative_to(Path.cwd())):digest(p) for p in files}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["smoke","generate","baseline","candidate","lock","report","validate","ablate"])
    parser.add_argument("split",choices=["dev","validation","internal","history"],default="dev",nargs="?")
    parser.add_argument("--case")
    parser.add_argument("--name")
    args = parser.parse_args()
    os.umask(0o077)
    mode,split = args.mode,args.split
    if mode=="smoke":
        print(build(["dev","validation"],True)[1]["audit"])
        return
    if mode=="lock":
        if subprocess.check_output(["git","status","--porcelain","--","backend","frontend","native",str(HERE)]):
            raise ValueError("Commit the product and evaluation before locking or scoring the internal split")
        generate("internal")
        visible, gold, parents = {}, {}, {}
        for part in ("dev","validation","internal"):
            a,b = inputs(part)
            visible.update(a)
            gold.update(b["cases"])
            parents.update(b["parents"])
        if len(visible)!=sum(len(inputs(p)[0]) for p in ("dev","validation","internal")):
            raise ValueError("Repeated case IDs")
        print(validate(visible,gold,parents))
        save(OUT/"locked.json", locked())
        return
    if split=="internal":
        if subprocess.check_output(["git","status","--porcelain","--","backend","frontend","native",str(HERE)]):
            raise ValueError("Commit the product and evaluation before locking or scoring the internal split")
        if load(OUT/"locked.json") != locked() or mode in ("generate","ablate"):
            raise ValueError("Candidate, inputs or scoring changed")
    if mode=="generate":
        generate(split)
        return
    if mode=="baseline":
        pin_baseline()
    if split=="history":
        history(args.name or mode,mode=="baseline")
        return
    folder = OUT / split
    visible = load(folder/"visible.json")
    if mode in ("validate","report","ablate"):
        oracle = load(folder/"scoring.json")
    if mode=="validate":
        print(validate(visible,oracle["cases"],oracle["parents"]))
    elif mode=="report":
        old = load(folder/"baseline.json")
        new = load(folder/((args.name or "candidate")+".json"))
        summary = summarize(oracle,new)
        summary["comparison"] = compare(oracle,old,new)
        supplement = {row["parent_id"]:key for key,row in oracle["cases"].items() if row["variant"]=="A"}
        missing = [r for r in oracle["cases"].values() if r["variant"]=="E"]
        summary["recovery"] = [sum(any(i["status"]=="INSUFFICIENT_EVIDENCE" for i in new[row["case_id"]].get("claims",[]))
            and len(new[supplement[row["parent_id"]]].get("claims",[]))==len(row["targets"])
            and all(i["status"]=="VERIFIED" for i in new[supplement[row["parent_id"]]]["claims"])
            for row in missing),len(missing)]
        if split=="internal":
            rates, limits = summary["rates"], PLAN["thresholds"]
            measured = dict(parents=len(oracle["parents"]), families=len(summary["template_family"]))
            measured.update({k:rates[metric][2] for k,metric in dict(verified="verified",localized="detection",
                pairs="paired",coverage="coverage",insufficient="insufficient",false_contradiction="false_contradiction",
                wrong_delivery="delivered",damage="damage",omission_pass="passed_omission").items()})
            measured["false_endorsement"] = max(rates["unsupported_pass"][2], rates["false_pass"][2])
            summary["gates"] = {k:measured[k.split("_",1)[1].removeprefix("holdout_")]>=v if k.startswith("min_")
                else measured[k[4:]]<=v for k,v in limits.items() if k.startswith(("max_","min_"))}
            print(summary["gates"])
        print(summary["rates"],summary["comparison"],summary["recovery"])
        save(folder/((args.name or "candidate")+"-report.json"),summary)
    elif mode=="ablate":
        for option in ["binding","precision","repair","references","derivations"]:
            result = evaluate(visible,False,disable=option)
            print(option,summarize(oracle,result)["rates"])
    else:
        if args.case:
            print(json.dumps(evaluate({args.case:visible[args.case]},mode=="baseline"),ensure_ascii=False,indent=2))
            return
        output = evaluate(visible,mode=="baseline")
        failures = [v["error"] for v in output.values() if v.get("error")]
        print(split,mode,len(output),"alerts",sum(bool(v.get("warnings")) for v in output.values()),"failures",len(failures),failures[:1])
        save(folder/((args.name or mode)+".json"),output)


if __name__ == "__main__":
    main()
