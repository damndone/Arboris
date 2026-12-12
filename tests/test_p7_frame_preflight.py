"""A compiled pack request counts as data-checked only when its declared validator ran."""

import pytest

from tests.test_p7_adoption_calls import _synthetic_control_case
from workbench.agent.p7_pack_registry import p7_pack_registry
from workbench.agent.plan_preflight import check_workflow_inputs
from workbench.agent.workflow import compile_workflow


def _preflight(frame, operation_id, bindings, options):
    draft = compile_workflow(
        workflow_id="pack-preflight",
        target={"run_id": "run", "node_ref": "stage:source", "artifact_id": "source"},
        preconditions={"context_fingerprint": "sha256:pack-preflight"},
        steps=[{"step_id": "analysis", "operation_id": operation_id, "spec": {
            "input_mode": p7_pack_registry.get(operation_id).input_mode,
            "column_bindings": bindings, "options": options,
        }}],
        available_columns=list(frame) if frame is not None else None,
    )
    checks = []
    check_workflow_inputs(draft.steps, frame, checks)
    [check] = checks
    assert check["level"] == "L1" and check["workflow_step_id"] == "analysis"
    return check


@pytest.mark.parametrize(("operation_id", "options"), [
    ("missingness.profile", {}),
    ("power_analysis.solve", {"design": "independent_t", "solve_for": "power"}),
])
def test_parameter_validation_alone_defers_the_pack_data_check(operation_id, options):
    frame, _ = _synthetic_control_case()
    check = _preflight(frame, operation_id, {}, options)
    assert (check["status"], check["code"]) == ("deferred", "OWNER_CHECK_UNAVAILABLE"), (
        "Do not count a wrapped passthrough as a completed data check."
    )
    assert p7_pack_registry.get(operation_id).has_frame_preflight is False


@pytest.mark.parametrize(("rows", "status", "code"), [
    (6, "passed", "OWNER_CHECK_PASSED"),
    (5, "blocked", "OWNER_CHECK_FAILED"),
    (None, "deferred", "SOURCE_CHECK_DEFERRED"),
])
def test_typed_pack_checks_the_resolved_frame_when_available(rows, status, code):
    frame, options = _synthetic_control_case()
    operation_id = "synthetic_control.fit"
    source = frame.head(rows) if rows is not None else None
    check = _preflight(source, operation_id, {"outcomes": list(frame)}, options)
    assert (check["status"], check["code"]) == (status, code), (
        "Use the resolved source for a declared frame check even with typed inputs.", check
    )
    if status == "blocked":
        assert "SYNTHETIC_CONTROL_PERIOD_COUNT_MISMATCH" in check["message"]
        assert check["columns"] == sorted(frame)
        assert "options.periods" in check["parameter_fields"]
    assert p7_pack_registry.get(operation_id).has_frame_preflight is True
