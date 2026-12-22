"""Explicit sample counts require exact evidence, including small integers."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from workbench.agent import numeric_grounding as grounding


def _evidence(value: object) -> list[dict]:
    return [{"role": "tool", "name": "inspect_operation_artifact", "content": json.dumps(value)}]


# Scalar excerpt from the recorded dev task ts_garch.open.r1, session entry 83.
# Coverage and lower-quantile exceptions use different thresholds, not complementary events.
RECORDED_VALIDATION = {
    "coverage_count": 233, "exception_count": 19, "exception_rate": 0.076,
    "interval_coverage": 0.932, "successful_forecast_n": 250, "validation_n": 250,
}


@pytest.mark.parametrize("reply", [
    "样本量为176。", "观测数为176。", "参与者人数为176。", "样本176人。",
    "共176个观测。", "176名参与者。", "Sample size is 176.",
    "Number of observations: 176.", "176 participants.", "N = 176.",
])
def test_unsupported_explicit_small_counts_are_found(reply: str) -> None:
    assert [f.text for f in grounding.check(reply, _evidence({"validation_n": 250}))] == ["176"]


def test_recorded_validation_excerpt_does_not_support_an_invented_sample_count() -> None:
    messages = _evidence(RECORDED_VALIDATION)
    assert not grounding.evidence_from_messages(messages).supports(Decimal("2024"))
    assert [f.text for f in grounding.check("本次样本量为2024个观测。", messages)] == ["2024"]


def test_real_development_request_rejects_a_controlled_sample_count(development_usage_frames) -> None:
    messages = development_usage_frames(16)["request"]["messages"]
    assert len(messages) == 87
    assert not grounding.evidence_from_messages(messages).supports(Decimal("2024"))
    assert [f.text for f in grounding.check("本次样本量为2024个观测。", messages)] == ["2024"]


@pytest.mark.parametrize(("reply", "value"), [
    ("样本量为176。", 176), ("观测数为0。", 0), ("参与者人数为2024。", 2024),
    ("Sample size: 1,250.", 1250), ("250 observations.", 250.0),
])
def test_supported_counts_pass_exactly(reply: str, value: object) -> None:
    assert grounding.check(reply, _evidence({"n": value})) == ()


@pytest.mark.parametrize(("reply", "value", "bad"), [
    ("样本量为176。", 175.6, "176"),  # Rounding cannot supply a count.
    ("观测数为176。", 1.76, "176"),  # Nor can percentage scaling.
    ("参与者人数为1200。", 1249, "1200"),  # Trailing zeros are exact.
])
def test_counts_cannot_round_or_scale_other_numbers(reply: str, value: object, bad: str) -> None:
    assert [f.text for f in grounding.check(reply, _evidence({"value": value}))] == [bad]


@pytest.mark.parametrize("reply", [
    "GSS 2022 的数据。", "在2024年收集样本。", "编号176，3个检验。",
    "在5%水平检验，p < 0.05。", "Model 176 uses specification 3.",
])
def test_ordinary_years_identifiers_and_thresholds_keep_their_behavior(reply: str) -> None:
    assert grounding.check(reply, []) == ()


def test_an_unrelated_code_or_statistic_cannot_supply_a_sample_count() -> None:
    for key in ("unrelated_code", "estimate", "year", "request_id"):
        assert grounding.check("样本量为176。", _evidence({key: 176, "nobs": 102}))
    assert not grounding.check("样本量为102。", _evidence({"unrelated_code": 176, "nobs": 102}))


@pytest.mark.parametrize("patch", [{"status": "failed"}, {"verification": {"passed": False}},
    {"run_id": "foreign", "evidence_ref": {"run_id": "local"}}])
def test_failed_or_conflicting_owners_cannot_authorize_values(patch):
    model = {"run_id": "local", "model_id": "fit", "nobs": 151,
             "coefficients": [{"term": "score", "estimate": 1.859}]}
    step = {"status": "completed", "model_branches": [{"run_id": "local", "model_id": "fit"}],
            "model_estimates": {"models": [model]}}
    message = {"role": "system", "name": "workbench_operation_result", "content": [step]}
    reply = "151 observations. Estimate 1.859."
    assert not grounding.check(reply, [message])
    (model if "run_id" in patch else step).update(patch)
    assert {f.text for f in grounding.check(reply, [message])} == {"151", "1.859"}


def test_pending_proposals_and_tool_failures_are_not_observations():
    for value in ({"ok": False, "error": "Estimate 3.298 failed for 71 observations."},
                  {"ok": True, "output": {"executed": False, "proposal": {"nobs": 71, "estimate": 3.298}}}):
        assert len(grounding.check("71 observations. Estimate 3.298.", _evidence(value))) == 2


def test_recorded_exception_count_is_evidence_and_the_two_metrics_need_not_be_complements() -> None:
    from types import SimpleNamespace
    from workbench.engine.packs.arma_garch.forecast import calculate_forecast_metrics

    # An interval's lower boundary and the separately configured lower
    # quantile differ. Two observations can be covered AND quantile exceptions.
    values = [0.0] * 17 + [1.0] * 2 + [2.0] * 231
    rows = [SimpleNamespace(fit_status="ok", observed_value=value, conditional_mean=2.0,
                            lower_bound=0.5, upper_bound=3.0, lower_quantile=1.5,
                            interval_covered=0.5 <= value <= 3.0, quantile_exception=value < 1.5)
            for value in values]
    metrics = calculate_forecast_metrics(rows, 0.05).to_dict()
    assert metrics["coverage_count"] == RECORDED_VALIDATION["coverage_count"] == 233
    assert metrics["exception_count"] == RECORDED_VALIDATION["exception_count"] == 19
    assert metrics["interval_coverage"] == 0.932
    assert metrics["exception_rate"] == 0.076
    assert grounding.check("例外19/250。", _evidence(RECORDED_VALIDATION)) == ()


@pytest.mark.parametrize("prompt", [
    "We interviewed 317 people in a follow-up study.",
    "A sample size of eligible entries is 317.",
    "There are 317 patients in the cohort.",
])
def test_explicit_user_populations_are_counts_without_treating_codes_as_counts(prompt):
    messages = [{"role": "user", "content": prompt + " Code 561, year 2023."}]
    assert not grounding.check("n = 317.", messages)
    assert grounding.check("n = 561.", messages)
    assert grounding.check("n = 2023.", messages)
    assert grounding.check("n = 317.", [{"role": "user", "content": "Sample size of group 317 is 42."}])
