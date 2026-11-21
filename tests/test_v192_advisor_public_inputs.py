"""Use the existing public model-admission inputs as sources; class labels are never features."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pandas as pd
import pytest

from workbench.profiling import profile_frame
from workbench.router import classify_dataset, detect_y_kind


@pytest.mark.parametrize(("fixture", "units", "times", "roles", "supported"), [
    ("glm_binomial", [], [], {}, "logit"),
    ("glm_poisson", [], [], {}, "poisson"),
    ("glm_negative_binomial", [], [], {}, "negative_binomial"),
    ("panel_ols", ["g"], ["time"], {}, "panel_ols"),
    ("did", ["g"], ["time"], {"did_treat_col": "treat", "did_post_col": "post", "treatment_timing": "common"}, "did"),
    ("iv_2sls", [], [], {"iv_endog": ["xe"], "iv_instruments": ["z"]}, "iv_2sls"),
    ("linear_mixed_effects", ["g"], ["time"], {"subject_id": "g", "time_col": "time", "group": "arm"},
     "linear_mixed_effects"),
])
def test_registered_data_structure_and_declared_roles_support_design(fixture, units, times, roles, supported):
    from workbench.design_advisor import advise_design

    path = Path(__file__).parent / "fixtures" / "admission" / fixture / "data.csv"
    raw = path.read_bytes()
    frame = pd.read_csv(BytesIO(raw))
    profile = profile_frame(frame)
    router = classify_dataset(frame, units, times)
    packet = {
        "source": {"run_id": "seed", "artifact_id": "source", "node_ref": "stage:cleaned",
                   "sha256": sha256(raw).hexdigest()},
        "dataset": {"row_count": profile["row_count"], "columns": [
            {"name": name, "dtype": col["dtype"], "unique_count": col["unique_count"], "missing_rate": col["missing_rate"]}
            for name, col in profile["columns"].items()]},
        "model": {"outcome": "y", "model_type": "ols"},
        "design": {"outcome_type": detect_y_kind(frame, "y").value, "kind": router["kind"], **roles},
    }
    if router["kind"] == "panel":
        packet["panel"] = {"entity_col": units[0], "time_col": times[0]}
    advice = advise_design(packet)
    assert supported in {candidate["family"] for candidate in advice["candidates"]}
