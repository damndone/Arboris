"""R00 component diagnosis for numerical entry points outside the default workflow.

Each case calls the shipped API on registered values in a fresh process. Imports and
CSV parsing precede the observation. Native calls retain their Python ABI owner.
"""
from __future__ import annotations

import argparse
from importlib import import_module
import json
from pathlib import Path

from perf_v192_profile import ROOT, campaign, fixed_inputs, observe, write_new

FIX = "tests/fixtures/"
FAMILY = FIX + "v186_families/families.csv"
PARQUET = FIX + "agent_completion/iv_valid.open.r1/project/runs/20261018_035405_859683_6aef4db1/processed/cleaned_dataset.parquet"
HRM = FIX + "honest_did/honest_rm.json"
CT = FIX + "honest_did/conditional_test.json"


def case(source, modules, *, auxiliary=()):
    return {"source": source, "imports": modules.split(), "auxiliary": list(auxiliary)}


CASES = {
    "formats": case(FAMILY, "tabular_io data_operation_registry user_missing merge config", auxiliary=[PARQUET]),
    "rank-packs": case(FAMILY, "engine.packs.nonparametric statistical_test_proportions"),
    "posthoc": case(FAMILY, "engine.packs.multiple_comparisons"),
    "pca-bootstrap": case(FAMILY, "engine.packs.multivariate engine.packs.resampling"),
    "optional-iv": case(FIX + "fast_engine_iv/data.csv", "estimation_engine.iv"),
    "gmm-ar": case(FIX + "admission/iv_2sls/data.csv", "engine.packs.iv_gmm checks.ar_confidence"),
    "survey-replicates": case(FIX + "survey/design.csv", "survey survey.replicates"),
    "honest-arp": case(HRM, "engine.honest_did", auxiliary=[CT]),
    "native-research": case(FAMILY, "native_ridge native_random_forest"),
    "native-time": case(FIX + "arima_whiteness_r_case.csv", "native_time_series"),
}


def formats(frame, active, modules):
    tabular, registry, missing, merge, config = modules
    sav = active / "fixture.sav"
    tabular.write_statistical(frame, {}, sav, "sav")
    restored = tabular.read_table(sav)
    if list(restored.columns) != list(frame.columns) or restored.shape != frame.shape:
        raise ValueError("SAV roundtrip schema differs")
    for name in frame:
        if not (restored[name].to_numpy() == frame[name].to_numpy()).all():
            raise ValueError(f"SAV roundtrip differs at {name}")
    parquet = tabular.read_table(ROOT / PARQUET)
    grouped = registry.get_data_operation("aggregate").run(frame, {
        "group_by": ["grp"], "aggregations": [{"column": "y", "func": "mean", "output": "mean_y"}]})
    join = merge.recommend_merge(frame[["grp", "rating"]], grouped, config.WorkbenchConfig())
    _, converted = missing.apply_user_missing(frame, missing.normalize_user_missing({"rating": ["low"]}))
    return {"sav_rows": len(restored), "sav_columns": list(restored.columns), "sav_bytes": sav.stat().st_size,
            "parquet_rows": len(parquet), "parquet_columns": list(parquet.columns),
            "group_means": grouped.set_index("grp")["mean_y"].to_dict(), "merge": join, "missing": converted}


def rank_packs(frame, active, modules):
    ranks, proportions = modules
    groups = {str(key): g.y.to_numpy() for key, g in frame.groupby("rating", sort=True)}
    first, second, *_ = groups.values()
    results = [ranks.run_mann_whitney(first, second), ranks.run_kruskal_wallis(groups),
               ranks.run_spearman(frame.x1, frame.y), ranks.run_kendall(frame.x1, frame.y)]
    summary = ranks.run_robust_summary(frame.y)["result"]["summary"]
    selected = frame[frame.grp.isin(sorted(frame.grp.unique())[:2])]
    prop = proportions.two_proportions(selected, {"outcome_column": "event", "group_column": "grp"})
    return {"tests": {p["operation_id"]: {k: p["result"][k] for k in ("statistic", "p_value")} for p in results},
            "median": summary["median"], "proportions_z": prop["statistic"], "proportions_p": prop["p_value"]}


def posthoc(frame, active, modules):
    post = modules[0]
    groups = {str(key): g.y.to_numpy() for key, g in frame.groupby("rating", sort=True)}
    results = [post.run_scheffe(groups), post.run_games_howell(groups)]
    return {p["operation_id"]: [{"statistic": row["statistic"], "p_value": row["p_value"]}
                                for row in p["result"]["comparisons"]] for p in results}


def pca_bootstrap(frame, active, modules):
    multi, resampling = modules
    pca = multi.fit_pca(frame, ["x1", "x2", "y"], matrix="correlation", component_selection="all")
    boot = resampling.run_bootstrap(frame.y.to_numpy(), statistic_id="mean", n_resamples=199, seed=17)
    if pca["status"] != "completed" or boot["status"] != "completed":
        raise ValueError("component result not completed")
    return {"pca_eigenvalues": pca["result"]["eigenvalues"], "bootstrap": boot["result"]}


def optional_iv(frame, active, modules):
    result, selection = modules[0].fast_iv_2sls(frame, y="y", exog=["w"], endog=["d1", "d2"],
                                              instruments=["z1", "z2", "z3"], covariance="robust")
    if result is None:
        raise ValueError(selection.reason)
    return {"nobs": result.nobs, "coefficients": result.params.to_dict(),
            "standard_errors": result.std_errors.to_dict(), "selection": selection.to_dict()}


def gmm_ar(frame, active, modules):
    import numpy as np
    iv, ar = modules
    y, x = frame.y.to_numpy(), frame[["xe"]].to_numpy()
    z = frame[["z"]].to_numpy()
    ex = np.column_stack((np.ones(len(frame)), frame.x1))
    gmm = iv.fit_gmm(y, ex, x, z, estimator="two_step")["result"]
    # AR adds the intercept internally; explicit-matrix GMM uses the supplied one.
    confidence = ar.robust_set(y, x, z, frame[["x1"]].to_numpy())
    if confidence["kind"] == "unavailable":
        raise ValueError(confidence)
    return {"coefficients": gmm["coefficients"], "ar": confidence}


def survey_replicates(frame, active, modules):
    survey, rep = modules
    design = survey.SurveyDesign(frame, weight="weight", strata="stratum", psu="psu")
    weights, scales = rep.build_replicates(design, "jackknife")
    return {"rows": weights.shape[0], "replicates": weights.shape[1], "scales": scales,
            "first_weight_sum": float(weights[:, 0].sum())}


def honest_arp(source, active, modules):
    import numpy as np
    ref = json.loads((ROOT / CT).read_text())
    out = modules[0].arp_conditional_test(betahat=np.array(source["betahat"]), sigma=np.array(source["sigma"]),
                                         num_pre=ref["numPre"], num_post=ref["numPost"],
                                         l_vec=np.array(ref["l_vec"]), mbar=ref["Mbar"], s=ref["s"],
                                         max_positive=ref["max_positive"], theta=ref["theta"], alpha=ref["alpha"])
    if int(out["reject"]) != int(ref["reject"]) or abs(out["eta"]-ref["eta"]) >= 1e-6:
        raise ValueError("conditional-test result differs from the original R oracle")
    return {"reject": int(out["reject"]), "eta": float(out["eta"])}


def native_research(frame, active, modules):
    ridge, forest = modules
    opts = {"outcome": "y", "predictors": ["x1", "x2"], "holdout_fraction": .2}
    models = [ridge.run_ridge(frame, alpha=1., **opts),
              forest.run_random_forest_regression(frame, seed=17, n_trees=16, max_depth=4, **opts)]
    return {model["engine"]: {"metrics": model["metrics"], "native_build": model["native_build"]} for model in models}


def native_time(frame, active, modules):
    ts = modules[0]
    opts = {"outcome": "y", "time_col": "time"}
    local = ts.run_local_level(frame, process_variance=1., observation_variance=1.,
                              initial_mean=0., initial_variance=1., **opts)
    arima = ts.run_arima_with_whiteness(frame, ar_order=1, ma_order=1, whiteness_lag=8, **opts)
    return {"local_level_loglik": local["fit"]["log_likelihood"], "local_level_build": local["engine"],
            "arima_forecast_mean": arima["forecast"]["mean"], "arima_build": arima["engine"]}


OPERATIONS = {"formats": formats, "rank-packs": rank_packs, "posthoc": posthoc, "pca-bootstrap": pca_bootstrap,
              "optional-iv": optional_iv, "gmm-ar": gmm_ar, "survey-replicates": survey_replicates,
              "honest-arp": honest_arp, "native-research": native_research, "native-time": native_time}


def worker(name, out):
    import pandas as pd
    manifest = json.loads((out / "registration.json").read_text())
    spec = manifest["cases"][name]
    source = ROOT / spec["source"]
    for relative in [spec["source"], *spec["auxiliary"]]:
        info = manifest["inputs"][relative]
        stat = (ROOT / relative).stat()
        if (stat.st_ino, stat.st_mtime_ns, stat.st_size) != (info["inode"], info["mtime_ns"], info["bytes"]):
            raise ValueError("input changed after registration")
    data = json.loads(source.read_text()) if source.suffix == ".json" else pd.read_csv(source, float_precision="round_trip")
    modules = [import_module("workbench." + name) for name in spec["imports"]]
    active = out / "active"
    active.mkdir(exist_ok=False)
    measured = observe(lambda: OPERATIONS[name](data, active, modules))
    principal = measured["result"]
    write_new(active / "principal.json", principal)
    measured.update(case=name, principal=principal, run_root=str(active),
                    run_bytes=sum(p.stat().st_size for p in active.iterdir() if p.is_file()),
                    commit=manifest["commit"], input_source=str(source), input_sha256=manifest["inputs"][spec["source"]]["sha256"])
    write_new(out / f"{name}.json", measured)
    return int(measured["status"] != "completed")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("inputs", "run", "worker"))
    cli.add_argument("--out", type=Path)
    cli.add_argument("--case", dest="cases", nargs="+", choices=CASES)
    args = cli.parse_args()
    if args.action == "inputs":
        print(json.dumps(fixed_inputs(CASES), indent=2))
    elif args.out is None:
        cli.error("run and worker require --out")
    elif args.action == "worker":
        if not args.cases or len(args.cases) != 1:
            cli.error("worker requires one case")
        raise SystemExit(worker(args.cases[0], args.out))
    else:
        raise SystemExit(campaign(args.out, args.cases or list(CASES), definitions=CASES, worker_script=__file__))
