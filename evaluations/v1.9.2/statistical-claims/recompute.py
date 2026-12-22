"""Regression only. Refit from pinned CSVs and validate the archived, unselected answers separately."""
from fractions import Fraction
import math

import pandas as pd
from scipy import stats

from workbench.statistical_exploration_compute import execute_exploration
from workbench.statistical_exploration_spec import ExplorationSpec, FilterSpec
from workbench.statistical_test_kernels import paired_t_test
from history import load, OUT, ROOT, PLAN, save, tasks, verify


def recompute():
    verify()
    snapshots = {}
    answers = []
    for d in tasks(ROOT/PLAN["rounds"][1]):
        path, = d.glob("*.csv")
        if path.name not in snapshots:
            snapshots[path.name] = pd.read_csv(path)
        answers.append(load(d/"record.json")["conversation"]["turns"][-1]["reply"].partition("⚠")[0])
    people = snapshots["smoking.csv"]
    assert len(people)==1691 and all(people[c].dtype.kind in "OUS" for c in ("smoke","highest_qualification"))
    assert people.amt_weekends.dtype.kind in "if"
    air = execute_exploration(snapshots["pm25_2011_durham.csv"], ExplorationSpec(
        "summarize_detail",("daily_aqi_value",)))["variables"]["daily_aqi_value"]
    assert round(air["mean"],2)==31.67 and round(air["skewness"],3)==.544
    assert [air["percentiles"]["p"+q] for q in ("10","50","90")]==[16,30,54]
    heart = snapshots["heart_transplant.csv"]
    cells = pd.crosstab(heart.transplant, heart.survived)
    chi, p, df, _ = stats.chi2_contingency(cells,correction=True)
    assert round(chi,3)==4.989 and round(p,4)==.0255 and df==1
    assert cells.dead.tolist()==[30,45] and cells.alive.tolist()==[4,24]
    rates = [Fraction(row.dead,row.sum()) for _,row in cells.iterrows()]
    assert rates[0]-rates[1]==Fraction(90,391)
    loans = snapshots["loans_full_schema.csv"]
    table = execute_exploration(loans, ExplorationSpec("tabulate",("application_type",),options={"group_by":"homeownership"}))
    counts = {g["value"]:g["filtered_row_count"] for g in table["groups"]}
    assert counts=={"MORTGAGE":4789,"OWN":1353,"RENT":3858} and len(loans)==10000
    n, = [r["count"] for g in table["groups"] if g["value"]=="MORTGAGE" for r in g["rows"] if r["value"]=="joint"]
    assert n==((loans.homeownership=="MORTGAGE") & (loans.application_type=="joint")).sum()==950
    heights = snapshots["fcid.csv"]
    total, band = [execute_exploration(heights,ExplorationSpec("summarize_detail",("num_of_adults",),filters=fs))
                   ["variables"]["num_of_adults"]["sum"] for fs in ((),(FilterSpec("height","gte",180),
                                                                         FilterSpec("height","lte",185)))]
    assert (total,band)==(3000000,351546)
    q = 1-Fraction(int(band),int(total))
    assert q**3==Fraction("0.688039764545447432")
    hours = snapshots["gss2010.csv"].hrsrelax
    assert len(hours)==2044 and hours.count()==1154 and hours.isna().sum()==890
    climate = snapshots["climate70.csv"]
    x,y = climate.dx90_1948,climate.dx90_2018
    result = paired_t_test(x,y)
    ci = result["confidence_interval"]
    other = stats.ttest_rel(x,y).confidence_interval()
    assert len(x)==197 and round(result["p_value"],6)==.018747 and round(stats.wilcoxon(x,y).pvalue,3)==.011
    assert all(math.isclose(ci[key],value,rel_tol=1e-14) for key,value in zip(("lower","upper"),other))
    assert [round(-ci[key],2) for key in ("upper","lower")]==[.49,5.31]
    checks = ("1,691","categorical","categorical","numerical","0.544","0.0255","0.2302","4,789","0.6142",
              "9.5%","0.8828","1,154","4 survived","0.018747","0.011","+5.31")
    assert all(needle in text for text,needle in zip(answers,checks,strict=True))
    return dict(sources=sorted(snapshots),anchors=len(answers),risk_difference=str(rates[0]-rates[1]),
                counts=counts,joint=n/len(loans),complement=str(q),power=str(q**3),missing=890,valid=1154,
                paired=ci,chi_square_yates=chi,aqi=air["skewness"])


if __name__=="__main__":
    report = recompute()
    print(report)
    save(OUT/"recomputed.json",report)
