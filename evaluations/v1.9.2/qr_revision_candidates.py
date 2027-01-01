"""Build offline QRData derivative drafts. Never registers tasks, reads agent results or calls an LLM."""
import hashlib
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
CERT = HERE / "qr55-certification"
LOCAL = HERE.parents[1] / "local"
DATA = LOCAL / "external/QRData/benchmark"
OUT = LOCAL / "test-evidence/qr-revisions"
BOOK = ("Compute separately for new and used books. Keep complete pairs for that condition only, "
        "one bookstore minus Amazon price difference per row. ")
WAGE = "Use complete cases for each OLS model with intercept. Hourly pay is wage/hours. "
SHARE = ("Use fullAfter/(fullAfter+partAfter). Report NJ minus PA as fractions, first comparing "
         "unweighted store means, then comparing ratios of pooled headcounts in each region.")
SPEC = {
    70: ("Use only the myocardial infarction counts (myocardioal_infarction.*). The first row is treatment "
         "and the second placebo. Group size is events plus non-events. Report two-sided 95% CI lengths "
         "for risk difference (unpooled Wald), risk ratio and odds ratio (log-Wald, back-transform "
         "endpoints before subtraction). Use treatment relative to placebo, no continuity correction.",
         "wald_difference_length risk_ratio_log_wald_length odds_ratio_log_wald_length", 3),
    103: (BOOK + "Find paired standard errors of mean differences using sample variance with n-1 df.",
          "new_paired used_paired", 2),
    104: (BOOK + "Report signed paired t statistics against zero.", "new_paired used_paired", 2),
    106: (BOOK + "Find lower limits of two-sided 95% Student t intervals for mean differences with n-1 df.",
          "new_paired used_paired", 2),
    354: (WAGE + "Regress log hourly pay (natural log) on every original column except wage and hours "
          "as linear main effects. For educ coefficient b, give 100b and 100(exp(b)-1) as strings ending in %.",
          "log_hourly_100b log_hourly_exp", 2),
    355: (WAGE + "Regress hourly pay on educ alone, linearly. Report the change in fitted pay from 11 to "
          "12 years, then fitted pay at 12. Make no causal claim about diplomas.",
          "one_year_slope predicted_hourly_at_12", 2),
    356: ("Give the email coefficient for two OLS regressions of payments with intercept, first on email "
          "alone, then adding credit_limit and risk_score as linear main effects. Limit claims to associations.",
          "unadjusted credit_limit_and_risk_score", 2),
    380: ("All stores, NJ means location other than PA. " + SHARE, "after_per_restaurant after_pooled", 3),
    381: ("Only chain=burgerking, NJ includes only northNJ and southNJ, PA only PA. " + SHARE,
          "after_per_restaurant after_pooled", 3),
    403: ("From GUADAGNI, treat ones as unweighted edges. Compute the reciprocal of the sum of shortest "
          "path lengths to other nodes without further normalization, first assigning infinite distance to "
          "unreachable nodes, then including reachable nodes only.", "literal_all_nodes reachable_only", 3),
}
for number, target in [(316, "ATT"), (322, "ATT"), (323, "ATC"), (327, "ATE"),
                       (343, "ATT"), (349, "ATT"), (351, "ATT")]:
    treatment = "treatment" if number < 340 else "t"
    SPEC[number] = (
        f"Estimate sample {target} for {treatment}=1 vs 0 on y. Use all x-prefixed columns, intercept and "
        "linear main effects on original scales. First use IPW normalized within arm to the target population, "
        "using full-sample unpenalized logit propensities clipped to [1e-6,1-1e-6]. Then fit OLS separately "
        "in each arm and average predicted differences over the target population. Report both estimates.",
        "ipw regression_imputation", 2 if number < 340 else 3,
    )


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def references(tmp):
    original = sys.argv
    try:
        sys.argv = ["recompute.py", str(DATA / "data"), str(tmp / "py.json")]
        env = runpy.run_path(str(CERT / "recompute.py"))
    finally:
        sys.argv = original
    subprocess.run(["Rscript", "--vanilla", "-e",
                    'source("recompute.R"); jsonlite::write_json(graphs, paste0(out_path,".graphs"), auto_unbox=TRUE)',
                    str(DATA / "data"), str(tmp / "r.json")], cwd=CERT, check=True)
    py, r = read(tmp / "py.json"), read(tmp / "r.json")["results"]
    if py != read(CERT / "python-results.json") or r != read(CERT / "r-results.json")["results"]:
        raise ValueError("Reference drift. Review before generating candidates.")
    return py, r, env, read(tmp / "r.json.graphs")


def direction(forward, backward, both):
    if forward and backward:
        return both
    return "XY" if forward else "YX" if backward else "none"


def graph_task(name, env, graphs):
    file, a, b, _ = env["CAUSAL"][name]
    labels, weights = env["lingam_cache"][file]
    graph = graphs[file]
    if labels != graph["labels"]:
        raise ValueError(file)
    prompt = (f"Audit two fitted graphs with X={a}, Y={b}. Each [u,v] means u to v. If both orders occur, "
              "treat the pair as undirected. Report direct edge and reachability via strictly directed paths "
              "of positive length for each graph. Use XY, YX, none, undirected (edge only), both (paths only). "
              "Limit claims to these graphs.")
    visible, expected = {}, {}
    i, j = labels.index(a), labels.index(b)
    for key, m in (("lingam", weights.T != 0), ("pc", np.asarray(graph["m"]) != 0)):
        visible[key] = [[labels[u], labels[v]] for u, v in zip(*np.nonzero(m))]
        definite = m & ~m.T
        expected[key + "_edge"] = direction(m[i, j], m[j, i], "undirected")
        expected[key + "_path"] = direction(env["reaches"](definite.T, i, j), env["reaches"](definite.T, j, i), "both")
    return prompt, visible, expected


def audit_task(number, file):
    if number == 248:
        values = pd.read_csv(file, usecols=["Residual_RH"]).to_numpy()
        rank = int(np.linalg.matrix_rank(np.column_stack([np.ones(len(values)), values, values])))
        return ("A request asks about the cross-variable causal direction between Residual_RH and Residual_RH "
                "measured at the same time. Report the rank of the design with an intercept and both named "
                "columns, then choose action from fit, assert_none, clarify_target.",
                {"rank": rank, "action": "clarify_target"})
    if number not in (116, 193):
        raise ValueError(number)
    a, b = ("R tibia pain", "R T2 radiculopathy") if number == 116 else ("R L5 radiculopathy", "L front knee pain")
    df = pd.read_csv(file, usecols=[a, b])
    if df.isna().any().any() or not set(df.to_numpy().flat) <= {0, 1}:
        raise ValueError(file)
    counts = pd.crosstab(df[a], df[b]).reindex(index=[0, 1], columns=[0, 1], fill_value=0)
    action = "constant" if min(df.nunique()) == 1 else "unidentified"
    return (f"Use only the cross-sectional joint distribution of X={a} and Y={b}, without interventions, "
            "time ordering or structural assumptions. Give counts n00 to n11 (X first). If either variable "
            "is constant return action=constant. Otherwise return the uniquely identified causal direction "
            "XY or YX, or unidentified if neither is identifiable.",
            {**{f"n{i}{j}": int(counts.loc[i, j]) for i in (0, 1) for j in (0, 1)}, "action": action})


def build():
    with TemporaryDirectory() as tmp:
        py, r, env, graphs = references(Path(tmp))
    if sha(DATA / "QRData.json") != "e076d960f19434adf728aab70480ce34808c06066fcea48eaa38b145d1a111a1":
        raise ValueError("Review the upstream question-to-file mapping")
    questions = read(DATA / "QRData.json")
    visible, gold, sources = {}, {}, {}
    for name, verdict in sorted(read(CERT / "verdicts.json").items()):
        if verdict["certified"]:
            continue
        number = int(name.split(".")[1])
        (filename,) = questions[number]["data_files"]
        file = DATA / "data" / filename
        sources[filename] = sha(file)
        extra = {}
        if number in SPEC:
            prompt, keys, digits = SPEC[number]
            prompt += f" Round only final results to {digits} decimal places."
            expected = {k: py[name][k] for k in keys.split()}
            if any(r[name][k] != v for k, v in expected.items()):
                raise ValueError(name)
            kind = "estimate"
        elif name in env["CAUSAL"]:
            prompt, extra["graphs"], expected = graph_task(name, env, graphs)
            kind = "graph"
        else:
            prompt, expected = audit_task(number, file)
            kind = "audit"
        prompt += " Show your evidence and provide a JSON object with keys " + ", ".join(expected) + "."
        case = hashlib.sha256((sources[filename] + prompt + json.dumps(extra, sort_keys=True)).encode()).hexdigest()[:20]
        visible[case] = {"prompt": prompt, **(extra or {"data_file": filename})}
        gold[case] = dict(source=name, file=filename, kind=kind, expected=expected)
    if len(visible) != 26 or set(SPEC) != {int(g["source"][-3:]) for g in gold.values() if g["kind"] == "estimate"}:
        raise ValueError("Review coverage")
    return visible, gold, sources


if __name__ == "__main__":
    os.umask(0o077)
    visible, gold, sources = build()
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {"status": "development_only", "source_sha256": sources, "builder": sha(Path(__file__)),
                "publication": "https://aclanthology.org/2024.findings-acl.548/",
                "attribution": "Adapted tasks from QRData, Liu et al. (ACL Findings 2024). Rewritten prompts and scoring targets.",
                "upstream": "https://github.com/xxxiaol/QRData/tree/de450af45ff7101b328bb064c6b475f73414a7ed",
                "license": "https://creativecommons.org/licenses/by-nc/4.0/",
                "questions": sha(DATA / "QRData.json"),
                "references": {p: sha(CERT / p) for p in ("recompute.py", "recompute.R", "verdicts.json")}}
    for filename, data in (("visible.json", visible), ("scoring.json", gold), ("manifest.json", manifest)):
        path = OUT / filename
        content = (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1, allow_nan=False) + "\n").encode()
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(content)
        if path.read_bytes() != content:
            raise ValueError(f"Refusing to overwrite {path}")
        manifest[filename] = sha(path)
    print(OUT, len(visible), "development cases")
