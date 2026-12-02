"""A planning hint must ask about the same workflow steps as the real proposal."""
from workbench.agent.operations import OperationRegistry
from workbench.agent.orchestration_permissions import OrchestrationPermissions
from workbench.agent.permissions import rules_from_payload


def test_fit_hint_and_proposal_agree_on_composed_genesis_permission():
    policy = OrchestrationPermissions()
    policy.operation_registry = OperationRegistry()
    policy.execution_mode = "ask"
    request = {"operation_id": "operation.multi_step", "changes": {"steps": [{"operation_id": "model.genesis"}]}}
    for rules, expected in (({}, False), ({"deny": [{"class": "external"}, {"class": "high"}]}, True)):
        policy.permission_rules = rules_from_payload(rules)
        hint = policy.operation_denied(request["operation_id"], changes=request["changes"])
        denial = policy._operation_policy_denial(request, allowed_operations=())
        assert hint is expected
        assert bool(denial) is expected
