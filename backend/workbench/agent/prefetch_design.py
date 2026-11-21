"""First-turn design evidence derived exclusively from the outbound view."""
from __future__ import annotations

import json


PREFETCH_NAMES = frozenset({"workbench_initial_plan", "workbench_data_prefetch"})


def correction_evidence(messages, *, project, config, can_read):
    """A repair may quote the closest number. Keep private profile values out of that comparison."""
    from ..egress import EgressPolicyError, _filter, _observed_columns, load_policy

    if not any(m.get("name") in PREFETCH_NAMES for m in messages):
        return messages
    locality = getattr(config, "data_location", "remote")
    try:
        policy = load_policy(project)
        allowed = policy.allowed_classes(provider_id=getattr(config, "provider_id", ""), locality=locality)
        if config is None:
            allowed = allowed.intersection(*policy.providers.values())
    except EgressPolicyError:
        can_read = False
    result = []
    for message in messages:
        if message.get("role") != "system" or message.get("name") not in PREFETCH_NAMES:
            result.append(message)
        elif can_read and "metadata" in allowed:
            try:
                packet = json.loads(message["content"])
                if packet["context"]["protocol_version"] != "initial-plan-facts/v1":
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            names = set(policy.columns)
            _observed_columns(packet, names)
            protected = frozenset(c for c in names if policy.protected_column(c, locality=locality))
            content, _, _ = _filter(message["content"], packet, protected, allowed)
            result.append({**message, "content": content})
    return result


def _design(facts):
    model = facts.get("model", {})
    panel = facts.get("panel", {})
    columns = {item["name"]: item for item in facts["dataset"]["columns"]}
    design = dict(facts.get("design", {}))
    outcome = model.get("observed_outcome", {})
    if outcome.get("detected_type") and outcome.get("name") == model.get("outcome"):
        design["outcome_column"] = outcome["name"]
        design["outcome_type"] = outcome["detected_type"]
    group = model.get("cluster_col") or panel.get("entity_col")
    if group in columns:
        design["cluster_col"] = group
        design["cluster_basis"] = "registered model covariance" if model.get("cluster_col") else "panel entity candidate"
        count = columns[group].get("unique_count")
        if type(count) is int and count >= 2:
            design["cluster_count"] = count
            design["cluster_count_scope"] = "source profile"
    return design


def project_guarded_prefetch(message):
    """The raw packet stays in the branch; current egress governs every send."""
    if message.get("role") != "system" or message.get("name") not in PREFETCH_NAMES:
        return message
    try:
        packet = json.loads(message["content"])
        context = packet["context"]
        facts = context["observations"]
        if (context["protocol_version"] != "initial-plan-facts/v1"
                or facts.get("schema") != "workbench.initial_plan_facts.v1"
                or not isinstance(facts.get("dataset", {}).get("columns"), list)):
            return message
        design = _design(facts)
    except (KeyError, TypeError, ValueError, AttributeError):
        return message
    if design:
        facts["design"] = design
    # The design advisor consumes only this filtered, in-memory evidence. Older
    # installations using this prefetch can still deliver the registered profile.
    try:
        from ..design_advisor import advise_design
    except ModuleNotFoundError as exc:
        if exc.name != "workbench.design_advisor":
            raise
    else:
        advice = advise_design(facts)
        facts["design_advice"] = {key: advice[key] for key in ("candidates", "needs_confirmation") if key in advice}
    return {**message, "content": json.dumps(packet, ensure_ascii=False, separators=(",", ":"), sort_keys=True)}
