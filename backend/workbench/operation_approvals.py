"""Project rules, operation permissions and durable approval receipts.

A deny rule takes precedence over the safety floor, explicit review, grants
and mode defaults. Composed operations retain their individual restrictions.
Capability receipts and risk tokens cannot replace the operation approval.
"""
from __future__ import annotations

from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from enum import Enum
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
from stat import S_ISREG
from threading import RLock
from typing import Any, Iterator

from .analysis_ledger import SELECTION_REFUSAL, step_category
from .api_errors import WorkbenchAPIError
from .jsonl_store import append_jsonl_atomic, read_jsonl, replace_document
from .native_research_declarations import NATIVE_RESEARCH_OPERATIONS


class Mode(str, Enum):
    ASK = "ask"
    AUTO = "auto"


class PermissionClass(str, Enum):
    READ = "read"
    ANALYZE = "analyze"
    DERIVE = "derive"
    MODIFY = "modify"
    EXTERNAL = "external"
    HIGH = "high"


class Outcome(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


_CATEGORY_CLASS = {
    "descriptive": PermissionClass.ANALYZE,
    "inferential": PermissionClass.ANALYZE,
    "model": PermissionClass.DERIVE,
    "data_change": PermissionClass.DERIVE,
    "report": PermissionClass.DERIVE,
    "metadata_change": PermissionClass.MODIFY,
    "export": PermissionClass.EXTERNAL,
    "deletion": PermissionClass.HIGH,
}
_OVERRIDES = {
    "code.execute": PermissionClass.EXTERNAL,
    "graph.fork": PermissionClass.DERIVE,
    **dict.fromkeys(NATIVE_RESEARCH_OPERATIONS, PermissionClass.DERIVE),
}
GRANTABLE = frozenset({PermissionClass.ANALYZE, PermissionClass.DERIVE, PermissionClass.MODIFY})


def permission_class(operation_id: str, *, risk_level: str | None = None) -> PermissionClass:
    """The permission class of a workflow step or registered operation.

    Unknown operations fail closed to ``modify`` (asks in every mode) rather
    than to an allowing class.
    """
    if risk_level == "high":
        return PermissionClass.HIGH
    if operation_id in _OVERRIDES:
        return _OVERRIDES[operation_id]
    return _CATEGORY_CLASS.get(step_category(operation_id), PermissionClass.MODIFY)


def request_for_operation(operation_id, changes, *, contracts=None, risk_level=None, within_budget=True, scope=None):
    """Classify the declaration once for every execution entry point."""
    components = ()
    if operation_id == "operation.multi_step":
        if contracts is None:
            raise ValueError("Supply current workflow declarations to classify a composed request.")
        steps = changes.get("steps") or ()
        components = tuple(request_for_operation(step["operation_id"], step.get("spec", {}),
            contracts=contracts, risk_level=contracts[step["operation_id"]].risk_level,
            within_budget=within_budget, scope=scope) for step in steps)
        cls = strictest(part.permission_class for part in components) if steps else PermissionClass.MODIFY
    else:
        cls = permission_class(operation_id, risk_level=risk_level)
    scope = scope or {}
    return Request(operation_id=operation_id, permission_class=cls, components=components,
        touches_source=operation_id in {"metadata.edit", "data.column.cast", "data.columns.cast"},
        in_plan=bool(scope.get("in_plan")), class_allowed_by_plan=cls.value in set(scope.get("allowed_classes") or ()),
        named_in_plan=bool(scope.get("named")), within_budget=within_budget and scope.get("within_budget") is not False)


def strictest(classes: Iterable[PermissionClass]) -> PermissionClass:
    """The class of a multi-step request: its most restrictive step."""
    order = list(PermissionClass)
    values = list(classes)
    return max(values, key=order.index) if values else PermissionClass.READ


@dataclass(frozen=True)
class Rule:
    """One project rule: a class, optionally narrowed to one operation id."""

    permission_class: PermissionClass
    operation_id: str | None = None

    def matches(self, request: "Request") -> bool:
        return self.permission_class == request.permission_class and (
            self.operation_id is None or self.operation_id == request.operation_id
        )


@dataclass(frozen=True)
class Rules:
    allow: tuple[Rule, ...] = ()
    ask: tuple[Rule, ...] = ()
    deny: tuple[Rule, ...] = ()


def with_execution_policy(rules: Rules, policy: str) -> Rules:
    if policy == "auto_read_only":
        return rules
    return replace(rules, ask=(*rules.ask, Rule(PermissionClass.ANALYZE)))


@dataclass(frozen=True)
class Request:
    operation_id: str
    permission_class: PermissionClass
    touches_source: bool = False
    in_plan: bool = False
    class_allowed_by_plan: bool = False
    named_in_plan: bool = False
    within_budget: bool = True
    target_decision_required: bool = False
    components: tuple["Request", ...] = ()
    selection_conflict: dict | None = None


@dataclass(frozen=True)
class Grants:
    """Per-conversation "don't ask again" answers."""

    entries: frozenset[Rule] = field(default_factory=frozenset)

    def covers(self, request: Request) -> bool:
        return request.permission_class in GRANTABLE and not request.touches_source and not request.target_decision_required and any(
            rule.matches(request) for rule in self.entries
        )


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    reason: str
    floor: bool = False
    authority: str = "default"

    @property
    def requires_explicit_review(self):
        return self.outcome == Outcome.ASK and (self.floor or self.authority == "project_rule")


def on_floor(request: Request) -> bool:
    return (request.permission_class in {PermissionClass.EXTERNAL, PermissionClass.HIGH}
            or request.touches_source or request.target_decision_required
            or any(on_floor(part) for part in request.components))


def decide(mode: Mode, request: Request, rules: Rules = Rules(), grants: Grants = Grants()) -> Decision:
    members = (request, *request.components)
    if any(member.selection_conflict for member in members):
        return Decision(Outcome.DENY, SELECTION_REFUSAL, floor=True)
    if any(rule.matches(member) for rule in rules.deny for member in members):
        return Decision(Outcome.DENY, "a project rule denies this operation")
    if on_floor(request):
        what = ("changes an unresolved analysis target" if request.target_decision_required
                else "changes source data" if request.touches_source
                else "leaves the Workbench" if request.permission_class == PermissionClass.EXTERNAL
                else "is registered as high risk")
        return Decision(Outcome.ASK, f"this operation {what}, which always needs your approval", floor=True)
    if any(rule.matches(member) for rule in rules.ask for member in members):
        return Decision(Outcome.ASK, "a project rule asks before this operation", authority="project_rule")
    if any(rule.matches(request) for rule in rules.allow):
        return Decision(Outcome.ALLOW, "a project rule allows this operation", authority="project_rule")
    if grants.covers(request):
        return Decision(Outcome.ALLOW, "you allowed this kind of operation for this conversation",
                        authority="session_grant")
    if request.components:
        decisions = [decide(mode, replace(part, within_budget=part.within_budget and request.within_budget),
                            rules, grants) for part in request.components]
        for outcome in (Outcome.DENY, Outcome.ASK):
            restricted = next((decision for decision in decisions if decision.outcome == outcome), None)
            if restricted is not None:
                return restricted
        authority = next((decision.authority for decision in decisions if decision.authority != "default"), "default")
        return Decision(Outcome.ALLOW, "every constituent operation is allowed", authority=authority)
    return _default(mode, request)


def _default(mode: Mode, request: Request) -> Decision:
    cls = request.permission_class
    if cls == PermissionClass.READ:
        return Decision(Outcome.ALLOW, "reading results changes nothing")
    if mode == Mode.ASK:
        if cls == PermissionClass.ANALYZE:
            if request.within_budget:
                return Decision(Outcome.ALLOW, "read-only analysis changes no data or model")
            return Decision(Outcome.ASK, "this conversation's budget of inferential steps is spent")
        return Decision(Outcome.ASK, "every step that changes something is confirmed in Ask every step")
    if not request.in_plan:
        return Decision(Outcome.ASK, "this step is not in the approved plan")
    if not request.within_budget:
        return Decision(Outcome.ASK, "the approved plan's budget is spent")
    if cls in {PermissionClass.ANALYZE, PermissionClass.DERIVE}:
        if request.class_allowed_by_plan:
            return Decision(Outcome.ALLOW, "the approved plan covers this step", authority="approved_plan")
        return Decision(Outcome.ASK, "the approved plan does not allow this kind of step")
    if cls == PermissionClass.MODIFY and request.named_in_plan and request.class_allowed_by_plan:
        return Decision(Outcome.ALLOW, "the approved plan names this change", authority="approved_plan")
    return Decision(Outcome.ASK, "changes to existing objects are confirmed unless the plan names them")


def rules_from_payload(payload: object) -> Rules:
    """Project rules from ``<project>/workbench/agent-permissions.json``.

    Shape: ``{"allow": [{"class": "derive", "operation_id": "model.genesis"}], "ask": [...], "deny": [...]}``.
    An omitted ``operation_id`` means the whole class. A supplied qualifier
    must be a non-empty string; it is never coerced or removed. Malformed
    documents raise ``ValueError`` as a whole, so invalid deny entries cannot
    silently disappear while other entries grant authority.
    """
    if type(payload) is not dict:
        raise ValueError("permission rules must be an object")
    if payload.keys() - {"allow", "ask", "deny"}:
        raise ValueError("permission rules contain unknown fields")

    def entries(name: str) -> tuple[Rule, ...]:
        items = payload.get(name, [])
        if type(items) is not list:
            raise ValueError(f"permission rules {name} must be a list")
        out = []
        for index, item in enumerate(items):
            location = f"permission rules {name}[{index}]"
            if type(item) is not dict:
                raise ValueError(f"{location} must be an object")
            if item.keys() - {"class", "operation_id"}:
                raise ValueError(f"{location} contains unknown fields")
            if type(item.get("class")) is not str:
                raise ValueError(f"{location}.class must be a known permission class string")
            try:
                cls = PermissionClass(item["class"])
            except ValueError as exc:
                raise ValueError(f"{location}.class must be a known permission class string") from exc
            operation_id = item.get("operation_id")
            if "operation_id" in item and (type(operation_id) is not str or not operation_id):
                raise ValueError(f"{location}.operation_id must be a non-empty string when supplied")
            out.append(Rule(cls, operation_id))
        return tuple(out)

    return Rules(allow=entries("allow"), ask=entries("ask"), deny=entries("deny"))


_RULES_FILENAME = "agent-permissions.json"
MISSING_PERMISSIONS_REVISION = "missing"


def _parse_rules(document: str) -> Rules:
    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate permission key")
            result[key] = value
        return result

    try:
        return rules_from_payload(json.loads(document, object_pairs_hook=unique_keys))
    except ValueError as exc:
        raise WorkbenchAPIError(
            status_code=503, code="AGENT_PERMISSION_RULES_INVALID",
            message="The project permission rules are invalid; repair the permission file before continuing.",
        ) from exc


def _unreadable_rules() -> WorkbenchAPIError:
    return WorkbenchAPIError(
        status_code=503, code="AGENT_PERMISSION_RULES_INVALID",
        message="The project permission rules cannot be read; repair the permission file before continuing.",
    )


def project_permission_rules(root: Path) -> Rules:
    """Read complete project rules; an invalid store must not discard denies."""

    return read_project_permission_settings(root)[0]


def permission_rules_document(rules: Rules) -> dict[str, list[dict[str, str]]]:
    return {
        outcome: [
            {"class": rule.permission_class.value, **(
                {"operation_id": rule.operation_id} if rule.operation_id is not None else {}
            )}
            for rule in entries
        ]
        for outcome, entries in (("allow", rules.allow), ("ask", rules.ask), ("deny", rules.deny))
    }


@contextmanager
def _permission_directory(root: Path, *, create: bool = False) -> Iterator[int | None]:
    directory = root / "workbench"
    try:
        if create:
            directory.mkdir(exist_ok=True)
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError as exc:
        if create:
            raise _unreadable_rules() from exc
        yield None
        return
    except OSError as exc:
        raise _unreadable_rules() from exc
    try:
        yield directory_fd
    finally:
        os.close(directory_fd)


def _permission_snapshot(directory_fd: int) -> tuple[Rules, str]:
    try:
        file_fd = os.open(_RULES_FILENAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    except FileNotFoundError:
        return Rules(), MISSING_PERMISSIONS_REVISION
    except OSError as exc:
        raise _unreadable_rules() from exc
    try:
        with os.fdopen(file_fd, "rb") as handle:
            if not S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise _unreadable_rules()
            raw = handle.read()
        return _parse_rules(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()
    except (OSError, UnicodeError) as exc:
        raise _unreadable_rules() from exc


def read_project_permission_settings(root: Path) -> tuple[Rules, str]:
    """Read the settings and a revision bound to the complete file bytes."""

    with _permission_directory(root) as directory_fd:
        if directory_fd is None:
            return Rules(), MISSING_PERMISSIONS_REVISION
        return _permission_snapshot(directory_fd)


def allowed_read_names(root: Path, turn_rules: Rules | None, names) -> set[str]:
    """Restrict reads to the intersection of the original turn and current project permissions."""
    return permitted_reads(read_policies(root, turn_rules), names)


def read_policies(root: Path, turn_rules: Rules | None) -> tuple[Rules, ...]:
    """Use one current project snapshot for the read and its optional follow-ups."""
    current, _ = read_project_permission_settings(root)
    return (current,) if turn_rules is None or turn_rules == current else (current, turn_rules)


def permitted_reads(policies, names):
    return {name for name in names if all(
        decide(Mode.ASK, Request(name, PermissionClass.READ), rules).outcome == Outcome.ALLOW
        for rules in policies)}


def save_project_permission_settings(
    root: Path, *, expected_revision: str, payload: object
) -> tuple[Rules, str]:
    """Validate and replace a project policy only if the user's revision is current."""

    rules = rules_from_payload(payload)
    raw = (json.dumps(permission_rules_document(rules), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        with _permission_directory(root, create=True) as directory_fd:
            assert directory_fd is not None
            fcntl.flock(directory_fd, fcntl.LOCK_EX)
            _, current_revision = _permission_snapshot(directory_fd)
            if current_revision != expected_revision:
                raise WorkbenchAPIError(
                    status_code=409, code="AGENT_PERMISSION_RULES_CONFLICT",
                    message="The project rules changed. Reload rules before saving.",
                )
            replace_document(directory_fd, _RULES_FILENAME, raw)
    except OSError as exc:
        raise WorkbenchAPIError(
            status_code=500, code="AGENT_PERMISSION_RULES_UNWRITABLE",
            message="The project permission rules could not be saved.",
        ) from exc
    return rules, hashlib.sha256(raw).hexdigest()



class OperationApprovalError(ValueError):
    """An operation has no usable approval for the requested execution."""


class OperationApprovalExpired(OperationApprovalError):
    """The approval ran out before any execution claimed it, so nothing ran."""


class OperationApprovalStore:
    def __init__(self, root, *, clock=None):
        self.root = Path(root)
        self.directory = self.root / "operation-approvals"
        self.clock = clock or (lambda:datetime.now(timezone.utc))
        self._lock = RLock()

    def _path(self, approval_id):
        if not approval_id or Path(approval_id).name != approval_id:
            raise ValueError("approval_id must be path-safe")
        return self.directory / f"{approval_id}.jsonl"

    @contextmanager
    def _locked(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with self._lock, (self.directory / ".control.lock").open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def read(self, approval_id):
        rows = read_jsonl(self._path(approval_id))
        if not rows:
            raise OperationApprovalError("operation approval is missing")
        return rows[-1]

    @staticmethod
    def _identity(confirmation):
        payload = confirmation.to_dict()
        binding = {key:payload[key] for key in (
            "proposal_id", "revision", "fingerprint", "operation_id", "operation_version", "session_id", "chain_id")}
        approval_id = "approval_" + hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
        return binding, approval_id

    def existing(self, confirmation):
        """Read an already durable grant for this exact confirmed revision."""
        binding, approval_id = self._identity(confirmation)
        if not self._path(approval_id).exists():
            return None
        from .research_contracts import same_request

        row = self.read(approval_id)
        if (row.get("approval_id") != approval_id or row.get("actor_type") != confirmation.actor_type
                or not same_request({key: row.get(key) for key in binding}, binding)):
            raise OperationApprovalError("operation approval does not match its confirmation")
        return row

    def issue(self, confirmation, *, ttl_seconds=300):
        """Called after the common policy and confirmation gate, never by a model."""
        binding, approval_id = self._identity(confirmation)
        with self._locked():
            if self._path(approval_id).exists():
                return self.existing(confirmation)
            issued = datetime.fromisoformat(confirmation.confirmed_at)
            row = {**binding, "approval_id":approval_id, "actor_type":confirmation.actor_type,
                "status":"approved", "issued_at":issued.isoformat(),
                "expires_at":(issued + timedelta(seconds=ttl_seconds)).isoformat(),
                "execution_key":None}
            append_jsonl_atomic(self._path(approval_id), row)
            return row

    def require_live(self, current, *, execution_key):
        if current["status"] == "revoked":
            raise OperationApprovalError("operation approval was revoked")
        if current["execution_key"] is not None:
            if current["status"] != "claimed" or current["execution_key"] != execution_key:
                raise OperationApprovalError("operation approval belongs to another execution")
        elif current["status"] != "approved" or self.clock() >= datetime.fromisoformat(current["expires_at"]):
            raise OperationApprovalExpired("operation approval expired before execution")

    @contextmanager
    def preparation_permit(self, confirmation, approval_id):
        """Order the first local write against revocation without consuming the dispatch grant."""
        with self._locked():
            issued = self.existing(confirmation)
            if issued is None or issued["approval_id"] != approval_id:
                raise OperationApprovalError("operation approval binding changed")
            self.require_live(issued, execution_key=None)
            yield

    def claim(self, approval_id, *, execution_key, credential_digest=None):
        with self._locked():
            current = self.read(approval_id)
            self.require_live(current, execution_key=execution_key)
            if current["execution_key"] is not None:
                if credential_digest is None or current.get("credential_digest") == credential_digest:
                    return current
                if current.get("credential_digest") is not None:
                    raise OperationApprovalError("operation approval is bound to another execution credential")
            row = {**current, "status":"claimed", "execution_key":execution_key,
                   "claimed_at":current.get("claimed_at") or self.clock().isoformat(),
                   "credential_digest":credential_digest}
            append_jsonl_atomic(self._path(approval_id), row)
            return row

    def revoke(self, approval_id, *, actor_type):
        with self._locked():
            current = self.read(approval_id)
            if current["status"] == "revoked":
                return current
            row = {**current, "status":"revoked", "revoked_by":actor_type,
                   "revoked_at":self.clock().isoformat()}
            append_jsonl_atomic(self._path(approval_id), row)
            return row

    def start(self, approval_id, *, execution_key):
        with self._locked():
            current = self.read(approval_id)
            if current["status"] == "revoked":
                raise OperationApprovalError("operation approval was revoked")
            if current["execution_key"] != execution_key:
                raise OperationApprovalError("operation approval execution changed")
            if current.get("started_at") is not None:
                return current
            row = {**current, "started_at":self.clock().isoformat()}
            append_jsonl_atomic(self._path(approval_id), row)
            return row

    @contextmanager
    def dispatch_permit(self, approval_id, *, execution_key, credential_digest):
        """Serialize the last dispatch boundary with revocation of this approval."""
        with self._locked():
            current = self.read(approval_id)
            if current["status"] == "revoked":
                raise OperationApprovalError("operation approval was revoked")
            if current["status"] != "claimed" or current["execution_key"] != execution_key:
                raise OperationApprovalError("operation approval execution is not claimed")
            if current.get("credential_digest") != credential_digest:
                raise OperationApprovalError("operation approval execution credential changed")
            yield current

    def require_binding(self, approval_id, *, proposal_id, fingerprint, execution_key, credential_digest=None, reconcile=False):
        """Bind a derived execution credential to its original approved proposal."""
        if not approval_id:
            raise OperationApprovalError("operation approval is missing")
        with self._locked():
            current = self.read(approval_id)
            if current["proposal_id"] != proposal_id or current["fingerprint"] != fingerprint:
                raise OperationApprovalError("operation approval proposal binding changed")
            if reconcile and current.get("started_at") is not None and current["execution_key"] == execution_key:
                return current
        return self.claim(approval_id, execution_key=execution_key, credential_digest=credential_digest)


def is_uploaded_fit(proposal):
    return proposal.operation_id == "model.genesis" and isinstance(proposal.preconditions.get("genesis_draft"), dict)
