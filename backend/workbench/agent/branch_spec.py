"""One canonical form of a model branch's scientific specification, for freezing and for verifying.

The runtime records this form on every fitted branch, and plan verification rebuilds it from the approved
declaration with the same function, so two spellings of one fit (an empty option mapping or an omitted one,
a default covariance named or left out) can never verify differently from what was fitted.
"""

from __future__ import annotations

from typing import Any, Mapping

FROZEN_STEP_FIELDS = frozenset({"model_family", "covariance", "by_group", "model_options"})
FROZEN_BRANCH_FIELDS = frozenset({"outcome", "predictors", "categorical", "polynomials", "covariance"})


def branch_covariance(step_spec: Mapping[str, Any], branch: Mapping[str, Any], family_contract) -> str:
    return branch.get("covariance") or step_spec.get("covariance") or family_contract.default_covariance


def frozen_branch_spec(step_spec: Mapping[str, Any], branch: Mapping[str, Any], family_contract) -> dict[str, Any]:
    """What a fitted branch records of its specification: everything that changes the fit, nothing else."""

    by_group = step_spec.get("by_group")
    return {
        "model_family": str(step_spec["model_family"]),
        "covariance": branch_covariance(step_spec, branch, family_contract),
        **({"by_group": str(by_group)} if by_group else {}),
        **{field_name: step_spec.get(field_name) for field_name in family_contract.context_spec_fields},
        "outcome": str(branch["outcome"]),
        "predictors": [str(item) for item in branch["predictors"]],
        "categorical": [str(item) for item in branch.get("categorical", []) or []],
        "polynomials": [dict(item) for item in branch.get("polynomials", []) or []],
        **({"model_options": dict(step_spec["model_options"])} if step_spec.get("model_options") else {}),
    }


def recorded_fields(family_contract) -> tuple[frozenset[str], frozenset[str]]:
    """The step and branch fields the frozen form reads; a declared field outside them is not recorded."""

    return FROZEN_STEP_FIELDS | frozenset(family_contract.context_spec_fields), FROZEN_BRANCH_FIELDS
