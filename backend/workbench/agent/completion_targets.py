"""Bind a causal target to producer-owned evidence, never an Agent's label."""
import math
import re

from ..contracts.causal_estimates import CAUSAL_ESTIMATES
from ..services.model_evidence import computed_result
from ..services.research_requirements import (
    TARGET_SCHEMA, TARGETS_SCHEMA, REQUESTED_TARGET, contract_targets, without_targets, target_estimands,
    requested_outcomes, requested_targets, plan_target_roles, requested_targets_unbound,
)

__all__ = [
    "TARGET_SCHEMA", "TARGETS_SCHEMA", "REQUESTED_TARGET", "contract_targets", "without_targets", "target_estimands",
    "requested_outcomes", "requested_targets", "plan_target_roles", "requested_targets_unbound",
    "computed_result", "matches_target", "bind_target_columns",
]


def _at(value, path):
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _names(value, column):
    """A role holds one column, alone or as the only entry of a list."""
    return value == column or value == [column]


def matches_target(target, artifact, source_sha256, *, request=None):
    """Whether a result is this estimand of this outcome and treatment, as its operation declares.

    ``request`` reads the recorded request of the step that produced the result. An operation that
    declares no causal estimate leaves the target missing, and so does a regression coefficient.
    """
    if artifact is None or artifact.artifact_type != 'p7_analysis' or not artifact.payload:
        return False
    source, result = artifact.payload.get('source'), artifact.payload.get('result')
    if not isinstance(result, dict) or not isinstance(source, dict) or source.get('sha256') != source_sha256:
        return False
    declared = CAUSAL_ESTIMATES.get(result.get('operation_id'))
    values = result.get('result')
    if declared is None or result.get('status') != 'completed' or not isinstance(values, dict):
        return False
    estimate = _at(values, declared.estimate)
    if ((declared.estimand or values.get('estimand')) != target['estimand']
            or type(estimate) not in (int, float) or not math.isfinite(estimate)
            or any(_at(values, path) != expected for path, expected in declared.required)):
        return False
    columns = values
    if declared.columns_in_request:
        columns = request() if request is not None else None
    return (_names(_at(columns, declared.outcome), target['outcome'])
            and _names(_at(columns, declared.treatment), target['treatment']))


def _named_column(text, columns):
    """The one dataset column a description names as a whole word; None when it names none or several.

    A name of one or two letters is too easily an ordinary word of the description to count.
    """
    if text in columns:
        return text
    named = [column for column in columns if len(column) > 2
             and re.search(rf'(?<![\w]){re.escape(column)}(?![\w])', text, re.IGNORECASE)]
    return named[0] if len(named) == 1 else None


def bind_target_columns(contract, columns):
    """The contract with each described outcome or treatment as the column it names, and what was changed."""
    targets, changed = [], {}
    for target in contract_targets(contract):
        bound = {role: _named_column(target[role], columns) or target[role] for role in ('outcome', 'treatment')}
        if bound['outcome'] == bound['treatment']:
            bound = {}
        changed.update({target[role]: column for role, column in bound.items() if target[role] != column})
        targets.append({**target, **bound})
    if not changed:
        return contract, {}
    return {**contract, **({'targets': targets} if 'targets' in contract else {'target': targets[0]})}, changed
