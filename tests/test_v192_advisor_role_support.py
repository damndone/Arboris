"""First-turn design advice respects the encodings accepted by the registered fits."""
import json
from pathlib import Path

import pandas as pd
import pytest

from tests.test_v192_advisor_design import facts, families
from workbench.agent.prefetch_design import project_guarded_prefetch
from workbench.econometrics.panel_iv import run_iv_2sls
from workbench.artifacts import initialize_artifact_index
from workbench.engine.context import DataHandle, ModelingContext, RunEnv
from workbench.engine.packs.v186_model_families.runtime import model_handlers
from workbench.profiling import profile_frame


def first_advice(frame, roles, *, omit_dtype=None):
    data = facts(**roles)
    data["schema"] = "workbench.initial_plan_facts.v1"
    profile = profile_frame(frame)
    columns = [{"name": name, **{k: col[k] for k in ("dtype", "unique_count", "missing_rate")}}
               for name, col in profile["columns"].items()]
    for col in columns:
        if col["name"] == omit_dtype:
            col.pop("dtype")
    data["dataset"] = {"row_count": len(frame), "columns": columns}
    packet = {"context": {"protocol_version": "initial-plan-facts/v1", "observations": data}}
    message = {"role": "system", "name": "workbench_initial_plan", "content": json.dumps(packet)}
    result = project_guarded_prefetch(message)
    return json.loads(result["content"])["context"]["observations"]["design_advice"]


@pytest.mark.parametrize("encoding", ["labels", "numeric_text", "numeric", "boolean", "unknown"])
def test_iv_instrument_conversion_before_fit(encoding):
    frame = pd.read_csv(Path(__file__).parent / "fixtures/admission/iv_2sls/data.csv")
    frame = frame.rename(columns={"y": "target", "xe": "exposure", "z": "assignment"})
    flag = frame.assignment > 0
    if encoding == "labels":
        frame["assignment"] = flag.map({True: "east", False: "west"})
    if encoding == "numeric_text":
        frame["assignment"] = frame.assignment.astype(str)
    if encoding == "boolean":
        frame["assignment"] = flag
    roles = {"iv_endog": ["exposure"], "iv_instruments": ["assignment"]}
    args = (frame, "target", ["x1"], roles["iv_endog"], roles["iv_instruments"], "iv")
    if encoding == "labels":
        with pytest.raises(ValueError, match="full column rank"):
            run_iv_2sls(*args)
    else:
        primary, _ = run_iv_2sls(*args)
        assert primary["nobs"] == len(frame)
    advice = first_advice(frame, roles, omit_dtype="assignment" if encoding == "unknown" else None)
    assert families(advice) == ["iv_2sls"]
    checks = " ".join(advice["needs_confirmation"])
    assert ("assignment" in checks and "numeric" in checks) == (encoding in {"labels", "numeric_text", "unknown"})


@pytest.mark.parametrize(("levels", "completed", "check_coding"), [
    ((0, 1), True, True), ((1, 2), False, True), (("censored", "event"), False, True),
    (("0", "1"), True, True), ((False, True), True, False), ((1, 1), True, True),
    ((0, 0), False, True),
])
def test_cox_checks_actual_event_codes_and_preserves_all_event_designs(tmp_path, levels, completed, check_coding):
    frame = pd.DataFrame({"target": list(range(1, 9)) * 8, "exposure": [float(i % 5) for i in range(64)],
                          "status": [levels[i] for i in (1, 1, 0, 1, 0, 1, 0, 1)] * 8})
    initialize_artifact_index(tmp_path)
    ctx = ModelingContext(data=DataHandle.of(frame, artifact_id="cleaned_dataset", provenance=()),
                          y_col="target", x_cols=["exposure"], artifacts={"_normalized_y": "target",
                          "_normalized_x": ["exposure"], "_model_options": {"event_column": "status"}})
    fit = model_handlers()["survival_cox"].fit
    env = RunEnv(tmp_path, "study", None)
    if completed:
        _, primary, _ = fit(ctx, env)
        assert primary["nobs"] == len(frame)
    else:
        cause = "Unable to parse string" if isinstance(levels[0], str) else "MUST_BE_BINARY_WITH_AN_EVENT"
        with pytest.raises(ValueError, match=cause):
            fit(ctx, env)
    advice = first_advice(frame, {"event_col": "status", "duration_col": "target"})
    assert families(advice) == ["survival_cox"]
    checks = " ".join(advice["needs_confirmation"])
    assert ("status" in checks and "0/1" in checks) == check_coding
