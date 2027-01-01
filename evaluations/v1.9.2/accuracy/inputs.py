"""Run with PYTHONPATH=backend:tests:. and a new local/ directory for the reference inputs."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from test_v192_dynamic_support import panel


def selection(folder):
    rows = [(i + 20*j, code, i - 9.5, (i - 9.5)*effect + (i - 9.5)**2/90)
            for j, (code, effect) in enumerate([("007", -6), ("7", 6), ("A", 0)]) for i in range(20)]
    pd.DataFrame(rows, columns=["idx", "code", "x", "y"]).to_csv(folder / "categories.csv", index=False)
    idx = np.arange(60)
    x = idx % 30 - 14.5
    frame = pd.DataFrame(dict(idx=idx, parcel=2**53 + idx//30, x=x, y=2 + x*np.where(idx < 30, -3, 3) + .01*x**2))
    frame.to_csv(folder / "identifiers.csv", index=False)


def support(folder):
    cases = ("ordinary late partial missing future controls reversal singleton biennial half irregular gap wave "
             "individual_control one_control both_small pair_cluster few_clusters mixed_cluster single_missing "
             "few_before no_y_later ever_down")
    for case in cases.split():
        df = panel(case)
        if case in ("biennial", "half"):
            df.year = 2000 + (df.year - 2000) * (2 if case == "biennial" else .5)
        if case == "irregular":
            df.year = df.year.astype(float).replace(2003, 2003.5)
        if case == "gap":
            df.loc[df.year >= 2005, "year"] += 1
        if case == "wave":
            df.year = df.year.rank(method="dense")
        if case == "one_control":
            df = df[df.id <= 20]
        if case == "both_small":
            df = df[df.id.isin([1, 20])]
        if case == "pair_cluster":
            df["cl"] = df.id // 2
            df.y += df.id % 7 * df.year
        if case == "few_clusters":
            df["cl"] = df.id // 10
        if case == "mixed_cluster":
            df["cl"] = df.id % 6
        miss = {"individual_control": (22, 2005), "single_missing": (22, 2003),
                "few_before": (22, 2001), "no_y_later": (21, 2006)}
        if case in miss:
            unit, year = miss[case]
            df.loc[(df.id == unit) & (df.year == year), "y"] = np.nan
        if case == "ever_down":
            df.loc[(df.id == 21) & (df.year == 2004), "d"] = 1
        df.to_csv(folder / (case + ".csv"), index=False)


def contrast(folder):
    from test_v192_contrast_precision import crossing, sample, staggered

    for k, origin in enumerate([0, 10**8, 10**10, 10**12, 10**14, 10**15, 2**55, -2**55, 2**63 + 64]):
        for name in ("x", "y"):
            data = sample(**{name + "0": origin})
            data.assign(x0=origin if name == "x" else 0, y0=origin if name == "y" else 0).to_csv(
                folder / f"linear{name}{k}.csv", index=False)
        staggered(origin).assign(y0=origin).to_csv(folder / f"event{k}.csv", index=False)
    crossing().to_csv(folder / "crossing.csv", index=False)


def series(folder):
    from test_v192_series_validity import levels

    for name, cell in (("sample", None), ("blank", ""), ("declared", "unavailable"),
                       ("literal", "invalid"), ("nonfinite", "Inf"), ("underflow", "1e-600")):
        df = levels()
        if cell is not None:
            df.loc[250, "level"] = cell
        df.to_csv(folder / (name + ".csv"), index=False)


def decomposition(folder):
    from test_v192_decomposition import staggered

    times = staggered()
    times["typed"] = times.cohort.astype(str).mask(times.id == 1, "2O03")
    times.year += 2**55
    times.loc[times.cohort > 0, "cohort"] += 2**55
    times.to_csv(folder / "timing.dat", index=False)
    for case in ("full", "empty", "absent", "raw", "adjusted", "control_gap", "mixed", "staggered", "single"):
        frame = staggered(case)
        timing = {"mixed": [2001, 2003, 0], "staggered": [2003, 2005, 2007], "single": [2005, 2005, 0]}
        if case in timing:
            frame["cohort"] = np.repeat(timing[case], np.array([4, 11, 15])*9)
            frame["d"] = ((frame.cohort > 0) & (frame.year >= frame.cohort)).astype(int)
        frame.to_csv(folder / f"{case}.csv", index=False)


def claims(folder):
    from test_v192_statistical_claims import boundary_data

    for j,p in enumerate((.0499998,.0500002,.0009998,.0010002,.0000003)):
        boundary_data(p).to_csv(folder / f"boundary{j}.csv",index=False)
    i = np.arange(96)
    u,v,noise = [2*(i//k%2)-1 for k in (1,2,4)]
    pd.DataFrame(dict(low=u,high=v,y=1+u/16+v/2+noise)).to_csv(folder/"effects.csv",index=False)


def dates(folder):
    from test_v192_date_reproduction import clock_frame, visits

    for zone in ("Asia/Shanghai", "America/New_York"):
        clock_frame(zone).to_csv(folder / f"{zone.split('/')[1]}.csv", index=False)
    data = visits()
    data.to_stata(folder / "visits.dta", write_index=False, convert_dates={"at": "tc"}, version=118)


def event(folder):
    from test_v192_event_inference import panel as sample

    for name in ("exact", "mixed", "ragged", "tiny", "large", "ordinary", "near", "zero"):
        data = sample({"tiny": 1., "ordinary": 1., "near": 1e-9, "large": 1e-5}.get(name, 0))
        if name in ("mixed", "ragged"):
            data["y"] += (data.cohort == 2003) * data.d
        if name == "zero":
            data["y"] -= 2 * data.d
        if name == "ragged":
            data = data.drop([9, 42, 193])
        data["y"] *= {"tiny": 1e-12, "large": 1e6}.get(name, 1)
        data.to_csv(folder / f"{name}.csv", index=False)


def tails(folder):
    for name,file in (("iv_2sls","iv"),("panel_ols","fe")):
        pd.read_csv(f"tests/fixtures/admission/{name}/data.csv").to_csv(folder/f"{file}.csv",index=False)


def extremes(folder):
    pd.read_csv("tests/fixtures/panel_cluster/staggered.csv").to_csv(folder/"initial.csv",index=False)
    for i,x in enumerate(([2**53+j for j in range(4)], [0,2**60,2**60+1,2**60+2])):
        pd.DataFrame(dict(x=x,y=[1,3,2,4])).to_csv(folder/f"rank{i}.csv",index=False)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    if Path("local").resolve() not in root.parents:
        raise ValueError("Choose an unused directory inside local/.")
    for builder in (selection, support, contrast, series, decomposition, event, dates, claims, extremes, tails):
        target = root / builder.__name__
        target.mkdir(parents=True)
        builder(target)
