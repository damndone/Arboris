"""Generate public reports and separately keyed oracle rows. No product imports."""
import ast
import hashlib
import inspect
import json
import random
import re
from collections import Counter
from decimal import Decimal

from history import OUT, PLAN, save
from reference import COUNTS, VERSION, crosscheck, display, results, structures

V, C, U = PLAN["status"]
VALIDATION = {"variance", "standard deviation", "standard error", "paired standard error", "mean difference",
              "interquartile range", "degrees of freedom", "margin of error"}
RESERVED = {"linear", "time", "scale"}
FIELDS = ["yield", "cost", "delay", "output", "flow", "price", "depth", "income", "traffic", "sales"]
RULES = {
    "counts": "Use nonmissing X, distinct nonmissing X and missing rows separately.",
    "description": "Summarize X excluding nulls.",
    "dispersion": "Use sample moments and Stata detail quantiles of nonmissing X.",
    "weight": "Use frequency weights W for weighted statistics and G=1 for group means. Event X>10.",
    "probability": "Event X>10 among nonmissing rows. Group G=1 for joint and conditional probabilities.",
    "sampling": "Use complete X and its one-sample standard error and residual degrees of freedom.",
    "interval": "Two-sided 95% Student interval for the mean of complete X.",
    "hypothesis": "Two-sided one-sample Student test of mean X=10, Bonferroni family size two.",
    "linear": "Complete pairs, Pearson correlation and least squares of Y on X with intercept.",
    "comparison": "Paired X minus Y, complete pairs.",
    "time": "First to last complete X for growth and log change. Relative change uses event rates Y>10 to X>10.",
    "scale": "Compare shares above 10 from Y to X on complete pairs.",
    "multistep": "Complete pairs X over Y. Sample CV uses the standard deviation of X divided by its mean.",
}
OPERATORS = {
    "digit": ("scalar", "shift decimal", "zero or rounding tie"),
    "offset": ("scalar", "add one reporting unit", "coarse display"),
    "negate": ("signed", "reverse sign", "zero"),
    "reciprocal": ("nonzero", "invert ratio", "unit magnitude"),
    "substitute": ("distinct role", "reuse another true statistic", "equal at shown precision"),
    "relabel": ("distinct role", "change only metric label", "equal at shown precision"),
    "withhold": ("isolated table", "withhold target row", "determined by remaining cells"),
    "replace": ("two possible populations", "change data only", "same displayed result"),
    "compound": ("two claims", "substitute and corrupt control", "equal at shown precision"),
    "omit": ("required target", "remove first claim", "optional target"),
    "original": ("complete", "no change", "identity"),
    "paraphrase": ("complete", "reverse order and change notation", "identity"),
}


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def group(family, role):
    if family in RESERVED or role == "coefficient of variation":
        return "internal"
    return "validation" if role in VALIDATION else "dev"


def population(rng, design, reserve):
    n = rng.randrange(15, 54) + 8*design
    if reserve:
        x = [rng.choice([1, 7, 8, 9, 11, 12, 19, 23]) + int(i % 7 == 0)*design for i in range(n)]
    else:
        x = [rng.randrange(1, 22) for _ in range(n)]
    if design == 1:
        x[1::4] = [0]*len(x[1::4])
    if design == 2:
        x[2::3] = [11]*len(x[2::3])
    if design == 3:
        x[n//2] = 170
    data = [[v, rng.randrange(1, 18)+v//4, rng.randint(1, 6), int(i % (9 if design == 4 else 2) == 0)]
            for i, v in enumerate(x)]
    for i in rng.sample(range(1, n-1), rng.randrange(1, n//4)):
        data[i][0] = None
    return data


def select(rng, design, split, roles, rejected, previous=None):
    for _ in range(100):
        data = population(rng, rng.randrange(5) if previous is not None else design, split == "internal")
        if not data[-1][0]:
            rejected["undefined log endpoint"] += 1
            continue
        try:
            ref = results(data)
            a, b = (display(k, ref[k]) for k in roles)
            if Decimal(a) == Decimal(b) or previous == a:
                rejected["indistinguishable at precision"] += 1
                continue
            crosscheck(data, ref)
            return data, ref
        except ZeroDivisionError:
            rejected["undefined denominator"] += 1
    raise RuntimeError(roles)


def evidence(data, name, roles, control, hidden=False):
    def number(v):
        return int(v) if int(v) == v else float(v)
    ref = results(data)
    rows = [{"outcome": "benchmark", "mean": control}]
    if not hidden:
        rows += [{"outcome": name, **{k.replace(" ", "_"): number(ref[k]) for k in sorted(roles)}}]
    result = {"results": rows, "dataset_source": {"sha256": fingerprint(data), "artifact_id": "sample"}}
    if hidden:
        result.pop("dataset_source")
    ref = {"artifact_id": "table", "operation_record_id": "observation", "sha256": fingerprint(result)}
    step = {"status": "completed", "operation_id": "test.evidence", "artifacts": [{
        "artifact_id": "table", "artifact_type": "workflow_capability_result", "evidence_ref": ref, "result": result}]}
    return [{"role": "system", "name": "workbench_operation_result", "content": [step]}]


def render(field, role, literal, form):
    return [f"The {role} of {field} is {literal}.", f"{field} 的 {role} 为 {literal}。",
            f"| {field} | {role} | {literal} |", f"{role}({field}) = {literal}",
            f"For {field}, the {role} equals {literal}.", f"Metric for {field}. Its {role} is {literal}."][form]


def adjudicate(data, field, role, text, control, hidden):
    value = results(data)[role] if field != "benchmark" else control
    wanted = display(role, value)
    truth = V if Decimal(text) == Decimal(wanted) else C
    return dict(field=field, role=role, literal=text, expected=wanted, truth=truth,
                status=U if hidden and field != "benchmark" else truth, restored=truth,
                places=0 if role in COUNTS else 6, repair="value only" if truth == C else "preserve")


def variants(family, main, other, split, design, seed, rejected):
    rng = random.Random(seed)
    roles = main, other
    field = rng.choice(FIELDS) if split != "internal" else rng.choice(["rainfall", "salinity", "harvest", "humidity"])
    data, ref = select(rng, design, split, roles, rejected)
    a, b = [display(k, ref[k]) for k in roles]
    alt, _ = select(rng, design, split, roles, rejected, a)
    control = rng.randint(23, 41)
    styles = 6 if split == "internal" else 5
    form = (design + seed//100) % styles
    op = "offset" if main in COUNTS or not Decimal(a) else rng.choice(["digit", "offset", "negate", "reciprocal"])
    number = Decimal(a)
    changed = display(main, {"digit": number*10, "offset": number+1, "negate": -number,
                             "reciprocal": 1/(number or 1)}[op])
    if Decimal(changed) == number:
        rejected["equivalent proposed mutation"] += 1
        op, changed = "offset", display(main, number+1)
    prompt = f"{RULES[family]} Report {main} for {field} and the benchmark mean. Use six decimals except for counts."
    parent = fingerprint([prompt, data])[:20]
    public, gold = {}, {}
    for mode, transform in zip("ABCDEFG", ("original", "paraphrase", op, "relabel" if design%2 else "substitute",
                                           "withhold", "compound" if design != 4 else "omit", "replace")):
        case = fingerprint([parent, mode])[:24]
        raw = alt if mode == "G" else data
        style = ((form+1)%styles) if mode == "B" else form
        role = other if transform == "relabel" else main
        literal = b if transform in ("substitute", "compound") else changed if mode == "C" else a
        claims = [(field, role, literal), ("benchmark", "mean", str(control + int(transform == "compound")))]
        if transform == "omit":
            claims.pop(0)
        if mode == "B":
            claims.reverse()
        lines, targets = [], []
        for subject, metric, value in claims:
            line = render(subject, metric, value, style)
            start = sum(len(v)+1 for v in lines) + line.rindex(value)
            targets.append(dict(start=start, end=start+len(value), **adjudicate(
                raw, subject, metric, value, control, mode == "E")))
            lines.append(line)
        if mode in ("C", "D", "G") and sum(t["truth"] == C for t in targets) != 1:
            raise ValueError("Non-isolated counterexample")
        answer = "\n".join(lines)
        if mode == "A":
            original, original_claims = answer, claims
        if mode in "CD" and sum(v!=w for q,r in zip(claims,original_claims) for v,w in zip(q,r)) != 1:
            raise ValueError("Mutation changed multiple fields")
        packet = dict(question=prompt, messages=evidence(raw, field, roles, control, mode == "E"), answer=answer)
        public[case] = packet
        gold[case] = dict(case_id=case, parent_id=parent, variant=mode, targets=targets, operation=transform,
                          missing=not any(q[:2] == (field, main) for q in claims), required=[field, main],
                          mechanism=OPERATORS[transform][1], snapshot=fingerprint(raw), form=style,
                          original=original, difficulty="hard" if mode in "DFG" else "basic")
    return public, gold, dict(parent_id=parent, origin_id=parent, dataset_family=fingerprint(data),
        template_family=main, generator_family=family+"."+main, task_family=family, split=split, seed=seed,
        source="synthetic", snapshot=data, alternative=alt, oracle=VERSION)


def build(splits, smoke=False):
    inputs, gold, parents, rejected = {}, {}, {}, Counter()
    for index, (family, main, other) in enumerate(structures()):
        split = group(family, main)
        if split not in splits:
            continue
        for design in range(1 if smoke else 5):
            public, hidden, info = variants(family, main, other, split, design, PLAN["seed"]+index*100+design, rejected)
            inputs.update(public)
            gold.update(hidden)
            parents[info["parent_id"]] = info
    audit = validate(inputs, gold, parents)
    return inputs, dict(cases=gold, parents=parents, rejected=dict(rejected), audit=audit, operators=OPERATORS)


def validate(inputs, gold, parents):
    seen, roles = {}, {}
    expr = next(node for node in ast.walk(ast.parse(inspect.getsource(results))) if isinstance(node, ast.Dict))
    formulas = {k.value:ast.dump(v) for k,v in zip(expr.keys,expr.values)}
    for key, item in gold.items():
        meta = parents[item["parent_id"]]
        data = inputs[key]
        if set(data) != {"question", "messages", "answer"}:
            raise ValueError("Scorer labels in input")
        for t in item["targets"]:
            if data["answer"][t["start"]:t["end"]] != t["literal"]:
                raise ValueError("Broken anchor")
        role = meta["template_family"]
        skeleton = re.sub(r"\d+","N",data["question"])
        layout = tuple(sorted(next((x[1:] for x in structures() if x[1] == role))))
        for name, value in dict(origin=meta["origin_id"], source=meta["dataset_family"], prompt=skeleton,
                                template=role, generator=meta["generator_family"], formula=formulas[role],
                                table=layout, data=item["snapshot"]).items():
            if seen.setdefault((name, value), meta["split"]) != meta["split"]:
                raise ValueError(f"Cross-split leak: {name}")
        roles.setdefault(meta["split"], set()).add(role)
    return {"parents":len(parents), "variants":len(inputs), "structures":{k:len(v) for k,v in roles.items()},
            "comparisons":len(seen)}


def generate(split):
    inputs, hidden = build([split])
    target = OUT / split
    save(target/"visible.json", inputs)
    save(target/"scoring.json", hidden)
    print(hidden["audit"], hidden["rejected"])
