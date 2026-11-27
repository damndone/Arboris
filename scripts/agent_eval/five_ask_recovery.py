"""Exercise the five recorded Ask positions against the recovery journal without a live route."""
from agent_eval_v192_ask_pair_plan import CAP
from agent_eval_v192_sentinel import DEV, FIXED

from .recovery import RecoveryJournal


class FiveAskMockJournal(RecoveryJournal):
    schema = "five-ask-mock-request-checkpoint/v1"
    source_kinds = {"independent_mock"}
    position_limits = {path.name: CAP for path in FIXED if path.parent == DEV}

    @classmethod
    def create(cls, root, scope, *, source_kind):
        expected = list(cls.position_limits.items())
        positions = [(p.get("name"), p.get("proposed_request_cap")) for p in scope.get("positions", [])]
        if (scope.get("schema") != "five-ask-offline-pair-plan/v1" or scope.get("status") != "proposed_only"
                or scope.get("authorized_new_requests") != 0 or scope.get("live_driver_commit") is not None
                or positions != expected or scope.get("proposed_total_request_cap") != sum(cls.position_limits.values())):
            raise ValueError("a five-position offline plan with zero authorized requests is required")
        return super().create(root, scope, source_kind=source_kind)
