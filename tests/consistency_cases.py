"""Small complete workflows for checking saved estimates against independent references."""
import json

import numpy as np
import pandas as pd

from workbench.orchestrator import run_workflow
from workbench.projects import create_project


def analysis(tmp_path, data, model="ols", *, y="y", x=("x",), mode="explicit", **kwargs):
    src = tmp_path / "data.csv"
    if isinstance(data, str):
        src.write_text(data)
    else:
        data.to_csv(src, index=False)
    root = create_project(tmp_path, "Synthetic").root
    response = run_workflow(root, [src], mode=mode, model_type=model, y=y, x=list(x), **kwargs)
    run = root / "runs" / response["run_id"]
    assert response["status"] == "completed", (run / "errors.json").read_text()[:500]
    return run, json.loads((run / "model_results" / f"{model}_1.json").read_bytes())


def survey_data(slope=.6):
    i = np.arange(160)
    g = i // 20
    x = i % 20 - 9
    deviations = np.array([-.7, .8, .45, -.55, -.2, .1, -.45, .45])[g]
    return pd.DataFrame(dict(x=x, y=1 + slope * x + deviations * x + (i % 3 - 1),
                             wt=1, stratum=np.where(g < 4, "East", "West"), psu=g % 4))


def design_fit(tmp_path, data):
    return analysis(tmp_path, data, mode="auto", sampling_weight="wt",
                    survey_strata_col="stratum", survey_psu_col="psu")


def wide_data(origin=2**53):
    i = np.arange(90)
    return pd.DataFrame(dict(idx=i, x=origin + i % 3, y=np.array([0, 10, 3])[i % 3] + i // 3 % 3 - 1))
