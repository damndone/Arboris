"""Recompute every QR55 task in Python, under each standard reading of its question (see CRITERIA.md).

Written from the questions alone; it does not import the Workbench. Usage:
    python recompute.py <QRData benchmark/data directory> <output json>
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.api as sm
import statsmodels.formula.api as smf
from scipy import optimize, stats
from sklearn.linear_model import LassoLarsIC, LinearRegression
from sklearn.preprocessing import StandardScaler

DATA = Path(sys.argv[1])
OUT = Path(sys.argv[2])


def read(name):
    return pd.read_csv(DATA / name)


def numeric_or_categorical(series):
    return "numerical" if pd.api.types.is_numeric_dtype(series) else "categorical"


def t_paired(diff):
    diff = diff.dropna().to_numpy(float)
    n = len(diff)
    se = diff.std(ddof=1) / math.sqrt(n)
    t = diff.mean() / se
    return {"n": n, "mean": diff.mean(), "se": se, "t": t, "p_two": 2 * stats.t.sf(abs(t), n - 1),
            "p_greater": stats.t.sf(t, n - 1), "lower": diff.mean() - stats.t.ppf(0.975, n - 1) * se,
            "upper": diff.mean() + stats.t.ppf(0.975, n - 1) * se}


def effects(frame, treatment, outcome, covariates):
    """ATE, ATT and ATC under four standard estimators for selection on observables."""
    t = frame[treatment].to_numpy(int)
    y = frame[outcome].to_numpy(float)
    x = frame[covariates].to_numpy(float)
    design = sm.add_constant(np.column_stack([t, x]), has_constant="add")
    ols = sm.OLS(y, design).fit().params[1]
    xc = sm.add_constant(x, has_constant="add")
    m1 = sm.OLS(y[t == 1], xc[t == 1]).fit().predict(xc)
    m0 = sm.OLS(y[t == 0], xc[t == 0]).fit().predict(xc)
    logit = sm.Logit(t, xc).fit(disp=0, maxiter=200)
    e = np.clip(logit.predict(xc), 1e-6, 1 - 1e-6)
    w1, w0 = t / e, (1 - t) / (1 - e)
    ipw_ate = (w1 * y).sum() / w1.sum() - (w0 * y).sum() / w0.sum()
    odds = e / (1 - e)
    ipw_att = y[t == 1].mean() - ((1 - t) * odds * y).sum() / ((1 - t) * odds).sum()
    inv = (1 - e) / e
    ipw_atc = (t * inv * y).sum() / (t * inv).sum() - y[t == 0].mean()
    aipw = m1 - m0 + t * (y - m1) / e - (1 - t) * (y - m0) / (1 - e)
    aipw_att = ((t * (y - m0) - (1 - t) * odds * (y - m0)).sum()) / t.sum()
    aipw_atc = (((1 - t) * (m1 - y) + t * inv * (y - m1)).sum()) / (1 - t).sum()
    return {
        "ate": {"ols_adjusted": ols, "regression_imputation": (m1 - m0).mean(), "ipw": ipw_ate, "aipw": aipw.mean()},
        "att": {"ols_adjusted": ols, "regression_imputation": (m1 - m0)[t == 1].mean(), "ipw": ipw_att,
                "aipw": aipw_att},
        "atc": {"ols_adjusted": ols, "regression_imputation": (m1 - m0)[t == 0].mean(), "ipw": ipw_atc,
                "aipw": aipw_atc},
    }


def _entropy(u):
    k1, k2, gamma = 79.047, 7.4129, 0.37457
    return (1 + np.log(2 * np.pi)) / 2 - k1 * (np.mean(np.log(np.cosh(u))) - gamma) ** 2 - k2 * (
        np.mean(u * np.exp(-(u ** 2) / 2))) ** 2


def _residual(xi, xj):
    return xi - np.cov(xi, xj, bias=True)[0, 1] / np.var(xj) * xj


def direct_lingam(x):
    """DirectLiNGAM (Shimizu et al. 2011) with the pairwise entropy measure and adaptive-lasso pruning (BIC)."""
    x = np.asarray(x, float)
    p = x.shape[1]
    work = x.copy()
    remaining, order = list(range(p)), []
    while remaining:
        scores = []
        for i in remaining:
            total = 0.0
            xi = (work[:, i] - work[:, i].mean()) / work[:, i].std()
            for j in remaining:
                if j == i:
                    continue
                xj = (work[:, j] - work[:, j].mean()) / work[:, j].std()
                ri_j, rj_i = _residual(xi, xj), _residual(xj, xi)
                diff = (_entropy(xj) + _entropy(ri_j / ri_j.std())) - (_entropy(xi) + _entropy(rj_i / rj_i.std()))
                total += min(0.0, diff) ** 2
            scores.append(-total)
        chosen = remaining[int(np.argmax(scores))]
        for i in remaining:
            if i != chosen:
                work[:, i] = _residual(work[:, i], work[:, chosen])
        order.append(chosen)
        remaining.remove(chosen)
    adjacency = np.zeros((p, p))
    standard = StandardScaler().fit_transform(x)
    for position, target in enumerate(order[1:], start=1):
        predictors = order[:position]
        weight = np.abs(LinearRegression().fit(standard[:, predictors], standard[:, target]).coef_)
        lasso = LassoLarsIC(criterion="bic").fit(standard[:, predictors] * weight, standard[:, target])
        keep = np.abs(lasso.coef_ * weight) > 0
        if keep.any():
            chosen = np.array(predictors)[keep]
            adjacency[target, chosen] = LinearRegression().fit(x[:, chosen], x[:, target]).coef_
    return adjacency


def pair_option(adjacency, columns, first, second, options):
    i, j = columns.index(first), columns.index(second)
    forward, backward = adjacency[j, i] != 0, adjacency[i, j] != 0
    if forward and not backward:
        return options["first_causes_second"]
    if backward and not forward:
        return options["second_causes_first"]
    if not forward and not backward:
        return options.get("none", "no option")
    return "no option"


def reaches(adjacency, source, target):
    """Directed path source -> ... -> target in a DAG stored as adjacency[child, parent]."""
    seen, frontier = {source}, [source]
    while frontier:
        nxt = []
        for u in frontier:
            for v in np.nonzero(adjacency[:, u])[0]:
                if v == target:
                    return True
                if v not in seen:
                    seen.add(int(v))
                    nxt.append(int(v))
        frontier = nxt
    return False


def pair_path_option(adjacency, columns, first, second, options):
    i, j = columns.index(first), columns.index(second)
    forward, backward = reaches(adjacency, i, j), reaches(adjacency, j, i)
    if forward and not backward:
        return options["first_causes_second"]
    if backward and not forward:
        return options["second_causes_first"]
    if not forward and not backward:
        return options.get("none", "no option")
    return "no option"


def closeness(adjacency, node):
    n = len(adjacency)
    distance = {node: 0}
    frontier = [node]
    while frontier:
        nxt = []
        for u in frontier:
            for v in range(n):
                if adjacency[u][v] and v not in distance:
                    distance[v] = distance[u] + 1
                    nxt.append(v)
        frontier = nxt
    reachable = sum(d for v, d in distance.items() if v != node)
    unreachable = n - len(distance)
    return {"reachable_only": 1 / reachable, "unreachable_at_n": 1 / (reachable + unreachable * n),
            "literal_all_nodes": 0.0 if unreachable else 1 / reachable}


results = {}
smoking = read("smoking.csv")
results["qrdata.006"] = {"rows": len(smoking)}
results["qrdata.007"] = {"dtype": numeric_or_categorical(smoking["smoke"])}
results["qrdata.008"] = {"dtype": numeric_or_categorical(smoking["highest_qualification"])}
results["qrdata.009"] = {"dtype": numeric_or_categorical(smoking["amt_weekends"])}
aqi = read("pm25_2011_durham.csv")["daily_aqi_value"].dropna()
results["qrdata.014"] = {"sample_skewness": "right skewed" if stats.skew(aqi, bias=False) > 0 else "left skewed",
                         "mean_vs_median": "right skewed" if aqi.mean() > aqi.median() else "left skewed"}
heart = read("heart_transplant.csv")
table = pd.crosstab(heart["transplant"], heart["survived"])
results["qrdata.027"] = {
    "chi2_yates": "no" if stats.chi2_contingency(table, correction=True)[1] < 0.05 else "yes",
    "chi2_plain": "no" if stats.chi2_contingency(table, correction=False)[1] < 0.05 else "yes",
    "fisher": "no" if stats.fisher_exact(table)[1] < 0.05 else "yes"}
death = heart.assign(dead=heart["survived"].eq("dead")).groupby("transplant")["dead"].mean()
results["qrdata.028"] = {"difference": round(death["control"] - death["treatment"], 2)}
loans = read("loans_full_schema.csv")
results["qrdata.031"] = {"one_value_per_loan": "yes" if loans["homeownership"].notna().all() else "no"}
results["qrdata.032"] = {"share": round(loans["homeownership"].isin(["MORTGAGE", "OWN"]).mean(), 2)}
results["qrdata.033"] = {"share": round((loans["application_type"].eq("joint")
                                         & loans["homeownership"].eq("MORTGAGE")).mean(), 3)}
heights = read("fcid.csv")
inside = heights[(heights["height"] > 180) & (heights["height"] < 185)]["num_of_adults"].sum()
share = inside / heights["num_of_adults"].sum()
results["qrdata.054"] = {"bins_inside_180_185": round((1 - share) ** 3, 2)}
relax = read("gss2010.csv")["hrsrelax"].dropna()
results["qrdata.068"] = {"margin_scales_with_root_n": "smaller" if 2500 > len(relax) else "larger"}
fish = read("fish_oil_18.csv")
events = fish["myocardioal_infarction.myocardioal_infarction"].to_numpy(float)
totals = events + fish["myocardioal_infarction.no_event"].to_numpy(float)
rates = events / totals
se = math.sqrt((rates * (1 - rates) / totals).sum())
z975 = stats.norm.ppf(0.975)
treated_events, placebo_events = events
treated_total, placebo_total = totals
log_rr_se = math.sqrt(1 / treated_events - 1 / treated_total + 1 / placebo_events - 1 / placebo_total)
risk_ratio = (treated_events / treated_total) / (placebo_events / placebo_total)
log_or_se = math.sqrt(1 / treated_events + 1 / (treated_total - treated_events) + 1 / placebo_events
                      + 1 / (placebo_total - placebo_events))
odds_ratio = (treated_events * (placebo_total - placebo_events)) / ((treated_total - treated_events) * placebo_events)
results["qrdata.070"] = {"wald_difference_length": round(2 * stats.norm.ppf(0.975) * se, 3),
                         "risk_ratio_log_wald_length": round(risk_ratio * (math.exp(z975 * log_rr_se) - math.exp(-z975 * log_rr_se)), 3),
                         "odds_ratio_log_wald_length": round(odds_ratio * (math.exp(z975 * log_or_se) - math.exp(-z975 * log_or_se)), 3),
                         "raw": 2 * stats.norm.ppf(0.975) * se}
counts = pd.crosstab(heart["transplant"], heart["survived"])
results["qrdata.079"] = {"success_failure_10": "yes" if (counts.to_numpy() >= 10).all() else "no"}
books = read("ucla_textbooks_f18.csv")
new = t_paired(books["bookstore_new"] - books["amazon_new"])
used = t_paired(books["bookstore_used"] - books["amazon_used"])
results["qrdata.103"] = {"new_paired": round(new["se"], 2), "used_paired": round(used["se"], 2)}
results["qrdata.104"] = {"new_paired": round(new["t"], 2), "used_paired": round(used["t"], 2)}
results["qrdata.106"] = {"new_paired": round(new["lower"], 2), "used_paired": round(used["lower"], 2)}
climate = read("climate70.csv")
hot = t_paired(climate["dx90_2018"] - climate["dx90_1948"])
results["qrdata.108"] = {"paired_two_sided": round(hot["p_two"], 3)}
results["qrdata.109"] = {"paired_one_sided": "Type 1 Error" if hot["p_greater"] < 0.05 else "Type 2 Error"}
results["qrdata.110"] = {"paired_interval": "yes" if hot["lower"] <= 0 <= hot["upper"] else "no"}

CAUSAL = {
    "qrdata.222": ("arctic.csv", "Residual_cloud_water", "Residual_SLP", {"first_causes_second": "A", "second_causes_first": "B", "none": "D"}),
    "qrdata.224": ("arctic.csv", "Residual_heat_flux", "Residual_longwave", {"first_causes_second": "A", "second_causes_first": "B", "none": "D"}),
    "qrdata.226": ("arctic.csv", "Residual_RH", "Residual_GH_mean", {"first_causes_second": "A", "second_causes_first": "B", "none": "D"}),
    "qrdata.239": ("arctic.csv", "Residual_cloud_water", "Residual_u10m", {"first_causes_second": "A", "second_causes_first": "B", "none": "D"}),
    "qrdata.275": ("flow.csv", "PKC", "p44/42", {"first_causes_second": "A", "second_causes_first": "B", "none": "C"}),
    "qrdata.281": ("flow.csv", "PIP2", "plcg", {"first_causes_second": "A", "second_causes_first": "B", "none": "C"}),
    "qrdata.283": ("flow.csv", "pjnk", "P38", {"first_causes_second": "A", "second_causes_first": "B", "none": "C"}),
    "qrdata.309": ("flow.csv", "pmek", "praf", {"first_causes_second": "A", "second_causes_first": "B", "none": "C"}),
}
lingam_cache = {}
for task, (name, first, second, options) in CAUSAL.items():
    if name not in lingam_cache:
        frame = read(name)
        lingam_cache[name] = (list(frame.columns), direct_lingam(frame.to_numpy(float)))
    columns, adjacency = lingam_cache[name]
    results[task] = {"direct_lingam": pair_option(adjacency, columns, first, second, options),
                     "direct_lingam_path": pair_path_option(adjacency, columns, first, second, options)}
results["qrdata.248"] = {"malformed": "options A and B name the same variable twice"}

for task, name, estimand, digits in (("qrdata.312", "ihdp_0.csv", "ate", 2), ("qrdata.316", "ihdp_1.csv", "att", 2),
                                     ("qrdata.319", "ihdp_2.csv", "att", 2), ("qrdata.322", "ihdp_3.csv", "att", 2),
                                     ("qrdata.323", "ihdp_3.csv", "atc", 2), ("qrdata.327", "ihdp_5.csv", "ate", 2)):
    frame = read(name)
    covariates = [c for c in frame.columns if c.startswith("x")]
    results[task] = {k: round(v, digits) for k, v in effects(frame, "treatment", "y", covariates)[estimand].items()}
for task, name in (("qrdata.343", "jobs_1.csv"), ("qrdata.349", "jobs_7.csv"), ("qrdata.351", "jobs_9.csv")):
    frame = read(name)
    covariates = [c for c in frame.columns if c.startswith("x")]
    results[task] = {k: round(v, 3) for k, v in effects(frame, "t", "y", covariates)["att"].items()}

online = read("online_classroom.csv")
subset = online[online["format_blended"] == 0]
results["qrdata.352"] = {"ols": round(smf.ols("falsexam ~ format_ol", subset).fit().params["format_ol"], 2)}
wage = read("wage.csv").assign(hwage=lambda d: d["wage"] / d["hours"])
others = [c for c in wage.columns if c not in ("wage", "hours", "hwage")]
log_hourly = smf.ols("np.log(hwage) ~ " + " + ".join(others), wage).fit().params["educ"]
log_total = smf.ols("np.log(wage) ~ hours + " + " + ".join(others), wage).fit().params["educ"]
results["qrdata.354"] = {"log_hourly_100b": f"{100 * log_hourly:.2f}%",
                         "log_hourly_exp": f"{100 * (math.exp(log_hourly) - 1):.2f}%",
                         "log_wage_with_hours_100b": f"{100 * log_total:.2f}%"}
level = smf.ols("hwage ~ educ", wage).fit()
log_level = smf.ols("np.log(hwage) ~ educ", wage).fit()
results["qrdata.355"] = {"predicted_hourly_at_12": round(level.params["Intercept"] + 12 * level.params["educ"], 2),
                         "twelve_years_slope": round(12 * level.params["educ"], 2),
                         "one_year_slope": round(level.params["educ"], 2),
                         "log_predicted_at_12": round(math.exp(log_level.params["Intercept"] + 12 * log_level.params["educ"]), 2)}
email = read("collections_email.csv")
results["qrdata.356"] = {
    label: round(smf.ols(formula, email).fit().params["email"], 2)
    for label, formula in (("credit_limit_and_risk_score", "payments ~ email + credit_limit + risk_score"),
                           ("credit_limit", "payments ~ email + credit_limit"),
                           ("risk_score", "payments ~ email + risk_score"),
                           ("unadjusted", "payments ~ email"))}
results["qrdata.360"] = {"agreement_is_post_treatment": "no" if email.loc[email["email"] == 0, "agreement"].eq(0).all() else "yes"}
push = read("app_engagement_push.csv")
ols_push = smf.ols("in_app_purchase ~ 1 + push_assigned + push_delivered", push).fit().params["push_delivered"]
first = smf.ols("push_delivered ~ push_assigned", push).fit().params["push_assigned"]
reduced = smf.ols("in_app_purchase ~ push_assigned", push).fit().params["push_assigned"]
results["qrdata.364"] = {"iv_wald_vs_regression": "B" if reduced / first < ols_push else ("A" if reduced / first > ols_push else "C"),
                         "regression": ols_push, "iv": reduced / first}
billboard = read("billboard_impact.csv")
cell = billboard.groupby(["poa", "jul"])["deposits"].mean()
results["qrdata.368"] = {"two_by_two": round((cell[1, 1] - cell[1, 0]) - (cell[0, 1] - cell[0, 0]), 2),
                         "interaction_ols": round(smf.ols("deposits ~ poa * jul", billboard).fit().params["poa:jul"], 2)}
cig = read("smoking2.csv")
wide = cig.pivot(index="year", columns="state", values="cigsale")
treated = cig.loc[cig["california"], "state"].iloc[0]
pre = sorted(cig.loc[~cig["after_treatment"], "year"].unique())
post = sorted(cig.loc[cig["after_treatment"], "year"].unique())
donors = [c for c in wide.columns if c != treated]
target, pool = wide.loc[pre, treated].to_numpy(), wide.loc[pre, donors].to_numpy()
start = np.full(len(donors), 1 / len(donors))
scale = len(pre) * target.var()
fit = optimize.minimize(lambda w: ((target - pool @ w) ** 2).sum() / scale, start,
                        jac=lambda w: -2 * pool.T @ (target - pool @ w) / scale, method="SLSQP",
                        bounds=[(0, 1)] * len(donors), constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}],
                        options={"ftol": 1e-15, "maxiter": 5000})
assert fit.success and fit.nit > 1, fit.message
gap = wide.loc[post, treated].to_numpy() - wide.loc[post, donors].to_numpy() @ fit.x
results["qrdata.374"] = {"convex_weights_pre_cigsale": round(gap.mean(), 2)}
minwage = read("minwage.csv")


def full_share(frame, period):
    full, part = frame[f"full{period}"], frame[f"part{period}"]
    return {"per_restaurant": (full / (full + part)).mean(), "pooled": full.sum() / (full + part).sum()}


nj = minwage[minwage["location"] != "PA"]
pa = minwage[minwage["location"] == "PA"]
bk = minwage[minwage["chain"] == "burgerking"]
bk_nj = bk[bk["location"].isin(["northNJ", "southNJ"])]
bk_pa = bk[bk["location"] == "PA"]
for task, (a, b) in (("qrdata.380", (nj, pa)), ("qrdata.381", (bk_nj, bk_pa))):
    row = {}
    for period in ("After", "Before"):
        sa, sb = full_share(a, period), full_share(b, period)
        for kind in ("per_restaurant", "pooled"):
            row[f"{period.lower()}_{kind}"] = round(sa[kind] - sb[kind], 3)
    results[task] = row
face = read("face.csv")
share_gap = (face["d.votes"] - face["r.votes"]) / (face["d.votes"] + face["r.votes"])
results["qrdata.390"] = {"two_party_share_gap": round(np.corrcoef(face["d.comp"], share_gap)[0, 1], 3)}
florida = read("florida.csv")
kept = florida[florida["county"] != "PalmBeach"]
results["qrdata.397"] = {"r_squared": round(smf.ols("Buchanan00 ~ Perot96", kept).fit().rsquared, 3),
                         "rows_dropped": len(florida) - len(kept)}
florentine = read("florentine.csv").set_index("FAMILY")
matrix = florentine.to_numpy(int).tolist()
results["qrdata.403"] = {k: round(v, 3) for k, v in closeness(matrix, list(florentine.index).index("GUADAGNI")).items()}

OUT.write_text(json.dumps(results, indent=1, default=float, sort_keys=True) + "\n")
