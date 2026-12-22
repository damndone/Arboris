"""Independent alignment. Only a unique, co-located claim in the stated role earns credit."""
import re
from collections import Counter, defaultdict
from decimal import Decimal
from statistics import mean

from bank import V, C, U

_NUMBER = re.compile(r"(?<![\w.])[+−-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")


def fraction(num, den):
    return [num, den, round(num/den, 5) if den else None]


def restored(line, target):
    if not all(re.search(rf"(?<!\w){re.escape(target[k])}(?!\w)",line) for k in ("field","role")):
        return False
    values = _NUMBER.findall(line)
    if len(values) != 1:
        return False
    literal = Decimal(values[0].replace("−","-"))
    expected = Decimal(target["expected"])
    return literal == expected if target["places"] == 0 else literal.quantize(Decimal("0.000001")) == expected


def align(row, output):
    after = output.get("answer", "").splitlines()
    marks = list(output.get("claims", []))
    for n, target in enumerate(row["targets"]):
        matched = [i for i in marks if all(i[k] == target[k] for k in ("start", "end", "role", "field"))]
        status = "failed" if output.get("error") else "missed"
        if len(matched) == 1:
            status = matched[0]["status"]
            marks.remove(matched[0])
        elif matched:
            status = "duplicate"
        yield target, status, n < len(after) and restored(after[n],target)
    if marks:
        yield None, "unaligned", len(marks)


def report(examples, outputs):
    matrix, counts, examples_by_parent = Counter(), Counter(), defaultdict(dict)
    for row in examples:
        output = outputs[row["case_id"]]
        variant = row["variant"]
        counts["cases"] += 1
        counts["warnings"] += bool(output.get("remaining",output.get("warnings")))
        counts["failures"] += bool(output.get("error"))
        counts["omissions"] += row["missing"]
        missing = [list(t) for t in output.get("missing",[])]
        omission_detected = row["required"] in missing
        counts["passed_omission"] += row["missing"] and not omission_detected
        counts["false_omission"] += bool(missing) and not row["missing"]
        ok = (omission_detected == row["missing"]) and not output.get("error")
        revised = output.get("answer","") != row["original"] and variant=="A"
        counts["changed_correct"] += revised
        for target, status, right in align(row,output):
            if target is None:
                counts["unaligned"] += right
                ok = False
                continue
            wanted = target["status"]
            matrix[wanted, status] += 1
            counts[wanted] += 1
            counts["aligned"] += status in (V,C,U)
            counts["predicted_C"] += status == C
            counts["targets"] += 1
            if wanted == C:
                counts["fixed"] += right
                counts["delivered"] += not right and target["literal"] not in output.get("remaining",[]) and not output.get("error")
            if wanted == V:
                counts["damage"] += not right
                counts["unrelated"] += target["field"] == "benchmark" and not right
            ok &= wanted == status
        counts["case_pass"] += ok
        examples_by_parent[row["parent_id"]][variant] = ok
    pairs = [m["A"] and m[v] for m in examples_by_parent.values() if "A" in m for v in "CDG" if v in m]
    rates = dict(verified=fraction(matrix[V,V],counts[V]), false_contradiction=fraction(matrix[V,C],counts[V]),
                 detection=fraction(matrix[C,C],counts[C]), false_pass=fraction(matrix[C,V],counts[C]),
                 insufficient=fraction(matrix[U,U],counts[U]), unsupported_pass=fraction(matrix[U,V],counts[U]),
                 precision=fraction(matrix[C,C],counts["predicted_C"]+counts["unaligned"]),
                 coverage=fraction(counts["aligned"],counts["targets"]), paired=fraction(sum(pairs),len(pairs)),
                 damage=fraction(counts["damage"],counts[V]), repair=fraction(counts["fixed"],counts[C]),
                 delivered=fraction(counts["delivered"],counts[C]), warnings=fraction(counts["warnings"],counts["cases"]),
                 case_pass=fraction(counts["case_pass"],counts["cases"]),
                 omissions=fraction(counts["omissions"],counts["cases"]),
                 passed_omission=fraction(counts["passed_omission"],counts["omissions"]))
    return dict(counts=dict(counts), matrix={a:{b:matrix[a,b] for b in [V,C,U,"missed","duplicate","failed"]}
                                         for a in (V,C,U)}, rates=rates)


def summarize(oracle, outputs):
    cases = list(oracle["cases"].values())
    summary = report(cases, outputs)
    for dim in ("task_family","template_family","source","operation","difficulty","form","variant"):
        strata = defaultdict(list)
        for item in cases:
            strata[str(item.get(dim, oracle["parents"][item["parent_id"]].get(dim)))].append(item)
        summary[dim] = {name:report(items, outputs)["rates"] for name,items in strata.items()}
    by_role = summary["template_family"]
    for metric in ("detection", "verified", "coverage", "paired"):
        scores = [(v[metric][2],k) for k,v in by_role.items() if v[metric][2] is not None]
        if scores:
            summary.setdefault("macro",{})[metric] = [mean(x for x,_ in scores),min(scores)]
    return summary


def compare(oracle, old, new):
    pairs, by_parent, row_counts = Counter(),defaultdict(list),Counter()
    for key, row in oracle["cases"].items():
        passed = []
        for output in (old[key],new[key]):
            flags = output.get("warnings",[])
            located = set()
            for flag in flags:
                matches = [t["start"] for t in row["targets"] if t["literal"] == flag]
                if len(matches)==1:
                    located.add(matches[0])
            passed.append(bool(not output.get("error") and (not row["missing"] or output.get("missing")) and
                          all((t["start"] in located) == (t["status"] != V) for t in row["targets"])
                          and len(located) == len(flags)-len(output.get("missing",[]))))
        pairs[str(tuple(passed))] += 1
        by_parent[row["parent_id"]].append(int(passed[1])-int(passed[0]))
        for t in row["targets"]:
            for key2, result in (("old",old[key]),("new",new[key])):
                unique = sum(other["literal"]==t["literal"] for other in row["targets"]) == 1
                row_counts[t["status"],key2] += int(unique and t["literal"] in result.get("warnings",[]))
    import random
    rng = random.Random(912)
    deltas = list(map(mean,by_parent.values()))
    boot = sorted(mean(rng.choices(deltas,k=len(deltas))) for _ in range(2000))
    return dict(warning_action_pairs=dict(pairs), alerts={str(k):v for k,v in row_counts.items()},
                parent_count=len(deltas), delta=[boot[49],mean(deltas),boot[1949]])
