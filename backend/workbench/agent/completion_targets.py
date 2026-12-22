"""Bind a causal target to producer-owned evidence, never an Agent's label."""
import math

from ..services.model_evidence import computed_result
from ..services.research_requirements import (
    TARGET_SCHEMA, TARGETS_SCHEMA, REQUESTED_TARGET, contract_targets, without_targets, target_estimands,
    requested_outcomes, requested_targets, plan_target_roles, requested_targets_unbound,
)

__all__ = [
    "TARGET_SCHEMA", "TARGETS_SCHEMA", "REQUESTED_TARGET", "contract_targets", "without_targets", "target_estimands",
    "requested_outcomes", "requested_targets", "plan_target_roles", "requested_targets_unbound",
    "computed_result", "matches_target",
]


def matches_target(target, artifact, source_sha256):
    # Matching and the treatment-effects family certify an estimand and its
    # variable bindings. No OLS coefficient proves ATT/ATC/ATE.
    # Unsupported targets remain missing; do not relabel an approximation.
    if artifact is None or artifact.artifact_type != 'p7_analysis' or not artifact.payload:
        return False
    payload = artifact.payload
    result = payload.get('result', {})
    if not isinstance(result, dict) or not isinstance(payload.get('source'), dict):
        return False
    estimate = result.get('result', {})
    if result.get('operation_id') == 'treatment_effects.estimate':
        return (result.get('status') == 'completed' and isinstance(estimate, dict)
                and estimate.get('estimand') == target['estimand']
                and type(estimate.get('estimate')) is float and math.isfinite(estimate['estimate'])
                and payload['source'].get('sha256') == source_sha256
                and estimate.get('outcome_column') == target['outcome']
                and estimate.get('treatment_column') == target['treatment'])
    if not isinstance(estimate, dict) or not isinstance(estimate.get('matching_policy'), dict):
        return False
    bindings = estimate['matching_policy']
    return (target['estimand'] == 'ATT' and result.get('operation_id') == 'matching.att'
            and result.get('status') == 'completed' and estimate.get('estimand') == 'ATT'
            and estimate.get('causal_claim_eligible') is True
            and type(estimate.get('att')) in (int, float) and math.isfinite(estimate['att'])
            and payload['source'].get('sha256') == source_sha256
            and bindings.get('outcome_column') == target['outcome']
            and bindings.get('treatment_column') == target['treatment'])
