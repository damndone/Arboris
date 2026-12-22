"""What may leave this computer in a request to an LLM provider.

Every provider call is built by ``llm.client._chat_request_payload``, which
passes its messages through :func:`guard_outgoing_messages` -- the single
checkpoint. Nothing reaches a provider around it.

A message's content is classified by what produced it. Tool results are
classified by the tool (``TOOL_CONTENT_CLASSES``); a tool with no declared
class is ``unclassified`` and handled as the most restrictive class, so a new
tool leaks nothing until someone decides what it carries. The user's own words
and the server's instructions are sent as written.

The policy decides, per provider, which classes may be sent. Remote providers
by default receive dataset structure, labels, aggregates and model results --
never row-level records. Explicitly configured local inference receives everything.
Loopback addresses may proxy a cloud service and do not grant local privileges.
A project may override both, and may declare column sensitivity: values of a
``sensitive`` column are withheld from remote providers, values of a
``restricted`` column from every provider. The column's name stays visible so
the Agent can still reason about it.

Withheld content is replaced by a note telling the model the data stayed on
this computer and that it should compute locally instead of asking again.
Every send is recorded in a JSONL audit log.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import re
import threading
from functools import singledispatch, wraps
from inspect import signature
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NamedTuple, get_args
from itertools import islice
from urllib.parse import urlparse

from .canonical import sha256_canonical
from .contracts.treatment_effects import TREATMENT_EFFECTS_CONTRACT
from .formula_terms import QUOTED_COLUMN, literal_value

POLICY_VERSION = 1

ContentClass = Literal[
    "workbench_state",
    "schema",
    "metadata",
    "aggregate",
    "model_result",
    "rows",
    "skill",
    "extension",
    "unclassified",
]
CONTENT_CLASSES: tuple[ContentClass, ...] = get_args(ContentClass)

SensitivityLevel = Literal["public", "internal", "sensitive", "restricted"]
SENSITIVITY_LEVELS: tuple[SensitivityLevel, ...] = get_args(SensitivityLevel)

REMOTE_DEFAULT_ALLOW = frozenset({"workbench_state", "schema", "metadata", "aggregate", "model_result"})
LOCAL_DEFAULT_ALLOW = frozenset(CONTENT_CLASSES)

TOOL_CONTENT_CLASSES: Mapping[str, str] = {
    "calculate": "workbench_state",
    "create_project": "workbench_state",
    "inspect_request_details": "workbench_state",
    "search_project_conversations": "workbench_state",
    "read_project_conversation": "workbench_state",
    "run_operation": "workbench_state",
    "delegate_plan_step": "model_result",
    "propose_uploaded_fit": "workbench_state",
    "plan_analysis": "workbench_state",
    "revalidate_notebook_option": "workbench_state",
    "update_plan": "workbench_state",
    "inspect_builtin_skills": "workbench_state",
    "inspect_custom_skills": "skill",
    "inspect_extensions": "extension",
    "check_model_claims": "model_result",
    "show_chart": "model_result",
    "read_reports": "model_result",
    "save_report_version": "workbench_state",
    "inspect_analysis_completion": "model_result",
    "submit_analysis_loop_intent": "workbench_state",
    "inspect_completed_operations": "workbench_state",
    "inspect_operation_contract": "workbench_state",
    "inspect_repeated_measures_recipe": "workbench_state",
    "export_dataset": "metadata",
    "export_analysis_script": "workbench_state",
    "list_project_datasets": "metadata",
    "inspect_data_schema": "metadata",
    "inspect_project_dataset_schema": "metadata",
    "inspect_uploaded_draft": "metadata",
    "inspect_node_context": "metadata",
    "inspect_notebook_state": "workbench_state",
    "inspect_notebook_workflow_results": "aggregate",
    "inspect_project_notebook_workflow_results": "aggregate",
    "inspect_operation_artifact": "aggregate",
    "inspect_design_advisories": "aggregate",
    "inspect_time_series_summary": "aggregate",
    "inspect_artifact_preview": "aggregate",
    "inspect_project_numeric_summary": "aggregate",
    "inspect_analysis_loop_context": "model_result",
    "inspect_diagnostics": "model_result",
    "inspect_statistical_evidence": "model_result",
    "inspect_project_statistical_evidence": "model_result",
    "inspect_result_summary": "model_result",
    "inspect_project_model_coefficients": "model_result",
    "inspect_project_model_figure_evidence": "model_result",
    "inspect_project_linear_interaction_effects": "model_result",
    "inspect_project_coefficient_transforms": "model_result",
    "show_dataset_rows": "rows",
    "request_notebook_inspections": "aggregate",
    "submit_notebook_option_batch": "workbench_state",
    "decline_notebook_plan": "workbench_state",
}

INITIAL_PLAN_FACTS_PROTOCOL = "initial-plan-facts/v1"
INITIAL_PLAN_FACTS_SCHEMA = "workbench.initial_plan_facts.v1"
EVIDENCE_PROTOCOL_CLASSES: Mapping[str, str] = {
    INITIAL_PLAN_FACTS_PROTOCOL: "metadata",
    "fit-operation-contract/v1": "workbench_state",
    "bound-research-steps/v1": "workbench_state",
    "research-review/v1": "model_result",
    "external-tool/v1": "extension",
    "profile/v1": "aggregate",
    "quality/v1": "aggregate",
    "time-index/v1": "aggregate",
    "sample/v1": "rows",
    "figure-series-summary/v1": "aggregate",
    "figure-rows/v1": "rows",
    "inspection-error/v1": "workbench_state",
}

_PERSONAL_NAME_PATTERNS = (
    r"(full_?|first_?|last_?|given_?|sur|family_?|user_?|real_?)?name",
    r"姓名|名字",
    r"(mobile|cell|tele)?phone(_?(no|number))?|tel|mobile",
    r"手机(号|号码)?|电话(号码)?|联系方式",
    r"e?-?mail(_?address)?",
    r"邮箱|电子邮件",
    r"(home_?|street_?|postal_?)?address|addr",
    r"(家庭|通讯|居住)?地址|住址",
    r"id_?card(_?(no|number))?|ssn|social_security(_number)?|passport(_?(no|number))?|national_id",
    r"身份证(号|号码)?|护照(号|号码)?",
    r"(date_of_)?birth_?date|dob|出生日期",
)
_PERSONAL_NAME_RE = re.compile(r"^(?:" + "|".join(_PERSONAL_NAME_PATTERNS) + r")$", re.IGNORECASE)

WITHHELD = "[withheld: sensitive column]"

_COLUMN_ENTRY_SAFE_KEYS = frozenset(
    {"name", "column", "variable", "dtype", "type", "variable_label", "label", "measurement_level",
     "missing_rate", "missing_count", "unique_count", "n", "count", "role", "sensitivity"}
)
_INITIAL_PLAN_COLUMN_SAFE_KEYS = _COLUMN_ENTRY_SAFE_KEYS - {"unique_count", "missing_rate"}
_COLUMN_ENTRY_NAME_KEYS = ("name", "column", "variable")
_ATTRIBUTION_KEYS = ("variable", "column", "group_by")
_LEVEL_KEYS = frozenset({"value", "values", "level", "levels", "key", "group", "category", "empty_group_values"})


def suggested_sensitivity(column: str) -> str:
    """The heuristic default level for a column name."""

    return "sensitive" if _PERSONAL_NAME_RE.match(column.strip()) else "internal"


@dataclass(frozen=True)
class EgressPolicy:
    """A project's data-sharing policy, as stored in ``workbench/egress/policy.json``."""

    providers: Mapping[str, frozenset[str]] = field(default_factory=dict)
    columns: Mapping[str, str] = field(default_factory=dict)
    source: str = "default"

    def allowed_classes(self, *, provider_id: str, locality: str) -> frozenset[str]:
        for key in (provider_id, locality):
            if key and key in self.providers:
                return self.providers[key]
        return LOCAL_DEFAULT_ALLOW if locality == "local" else REMOTE_DEFAULT_ALLOW

    def column_level(self, column: str) -> str:
        return self.columns.get(column) or suggested_sensitivity(column)

    def protected_column(self, column: str, *, locality: str) -> bool:
        level = self.column_level(column)
        return level == "restricted" or (level == "sensitive" and locality == "remote")

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": POLICY_VERSION,
            "providers": {key: {"allow": sorted(value)} for key, value in sorted(self.providers.items())},
            "columns": dict(sorted(self.columns.items())),
        }


class EgressPolicyError(ValueError):
    pass


def parse_policy(document: Mapping[str, Any], *, source: str = "project") -> EgressPolicy:
    if not isinstance(document, Mapping):
        raise EgressPolicyError("policy must be a JSON object")
    version = document.get("version", POLICY_VERSION)
    if version != POLICY_VERSION:
        raise EgressPolicyError(f"unsupported policy version: {version!r}")
    providers: dict[str, frozenset[str]] = {}
    raw_providers = document.get("providers") or {}
    if not isinstance(raw_providers, Mapping):
        raise EgressPolicyError("providers must be an object")
    for key, entry in raw_providers.items():
        allow = entry.get("allow") if isinstance(entry, Mapping) else None
        if not isinstance(allow, list) or not all(isinstance(item, str) for item in allow):
            raise EgressPolicyError(f"providers.{key}.allow must be a list of content classes")
        unknown = sorted(set(allow) - set(CONTENT_CLASSES))
        if unknown:
            raise EgressPolicyError(
                f"providers.{key}.allow has unknown classes {unknown}; known: {list(CONTENT_CLASSES)}"
            )
        providers[str(key)] = frozenset(allow)
    raw_columns = document.get("columns") or {}
    if not isinstance(raw_columns, Mapping):
        raise EgressPolicyError("columns must be an object")
    columns: dict[str, str] = {}
    for column, level in raw_columns.items():
        if level not in SENSITIVITY_LEVELS:
            raise EgressPolicyError(
                f"columns.{column} must be one of {list(SENSITIVITY_LEVELS)}, got {level!r}"
            )
        columns[str(column)] = str(level)
    return EgressPolicy(providers=providers, columns=columns, source=source)


def egress_dir(project_root: Path) -> Path:
    return Path(project_root) / "workbench" / "egress"


def policy_path(project_root: Path) -> Path:
    return egress_dir(project_root) / "policy.json"


def audit_path(project_root: Path | None) -> Path:
    if project_root is not None:
        return egress_dir(project_root) / "audit.jsonl"
    override = os.environ.get("WORKBENCH_EGRESS_AUDIT_DIR")
    base = Path(override) if override else Path.home() / ".workbench"
    return base / "egress_audit.jsonl"


def load_policy(project_root: Path | None) -> EgressPolicy:
    """The project's policy, or the default when it has none.

    A policy file that exists but cannot be read is an error, never a silent
    fallback to the more permissive default.
    """

    if project_root is None:
        return EgressPolicy()
    path = policy_path(project_root)
    if not path.is_file():
        return EgressPolicy()
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EgressPolicyError(f"cannot read {path}: {exc}") from exc
    return parse_policy(document, source=str(path))


def save_policy(project_root: Path, policy: EgressPolicy) -> None:
    path = policy_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(policy.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


_PROJECT_SCOPE: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "workbench_egress_project", default=None
)


@contextlib.contextmanager
def egress_project(project_root: Path | str | None) -> Iterator[None]:
    """Attribute provider calls made inside this block to a project.

    Calls outside any project scope still pass the checkpoint under the
    default policy and are audited to the user-level log.
    """

    token = _PROJECT_SCOPE.set(Path(project_root) if project_root is not None else None)
    try:
        yield
    finally:
        _PROJECT_SCOPE.reset(token)


def current_project() -> Path | None:
    return _PROJECT_SCOPE.get()


RETIRED_TOOL_CONTENT_CLASSES: Mapping[str, str] = {
    "propose_operation": "workbench_state",
    "propose_analysis_loop": "workbench_state",
}


def tool_content_class(tool_id: str | None) -> str:
    return TOOL_CONTENT_CLASSES.get(tool_id or "", RETIRED_TOOL_CONTENT_CLASSES.get(tool_id or "", "unclassified"))


def _delegated_evidence_denial(tool_id, payload, policy, provider_id, locality, allowed):
    if tool_id not in {"delegate_plan_step", "inspect_operation_artifact"} or not isinstance(payload, Mapping):
        return None
    output = payload.get("output")
    if not isinstance(output, Mapping):
        return None
    if tool_id == "inspect_operation_artifact" and "results" not in output:
        return None
    if tool_id == "delegate_plan_step" and "interpretation" not in output:
        return None
    for content_class in ("workbench_state", "aggregate", "model_result"):
        if content_class not in allowed:
            return content_class
    if (output.get("sharing_provider_id") != provider_id or output.get("sharing_locality") != locality
            or output.get("sharing_policy_sha256") != sha256_canonical(policy.to_dict())):
        return "sharing_policy"
    return None


def _tool_names_by_call_id(message: Mapping[str, Any]) -> dict[str, str | None]:
    names: dict[str, str | None] = {}
    for call in message.get("tool_calls") or ():
        if not isinstance(call, Mapping):
            continue
        function = call.get("function")
        name = function.get("name") if isinstance(function, Mapping) else call.get("tool_id")
        call_id = call.get("id") or call.get("tool_call_id")
        if call_id:
            key = str(call_id)
            names[key] = str(name) if name and key not in names else None
    return names


def _withheld_note(tool_id: str, content_class: str, payload: Any, *, reason: str | None = None) -> str:
    summary = None
    if isinstance(payload, Mapping):
        output = payload.get("output") if isinstance(payload.get("output"), Mapping) else payload
        candidate = output.get("egress_summary") if isinstance(output, Mapping) else None
        summary = candidate if isinstance(candidate, str) else None
    note: dict[str, Any] = {
        "egress_withheld": True,
        "tool_id": tool_id,
        "content_class": content_class,
        "reason": reason or (
            f"The call succeeded. This project's data-sharing policy keeps {content_class} "
            "content on the user's computer, so it was not sent to the model provider."
        ),
        "guidance": (
            "Never state, guess or reconstruct the withheld values. Answer questions about them "
            "from schema, labels, aggregates or model results, or plan workflow steps that "
            "compute locally."
        ),
    }
    if summary is not None:
        note["shown_to_user"] = summary
        note["guidance"] = (
            "Tell the user what was shown (shown_to_user); they can read it in Workbench. "
            + note["guidance"]
        )
    return json.dumps(note, ensure_ascii=False, sort_keys=True)


_COLUMN_ENTRY_MARKERS = frozenset(
    {"dtype", "type", "variable_label", "measurement_level", "unique_count", "missing_rate", "value_labels", "role"}
)


def _column_entry_name(value: Mapping[str, Any]) -> str | None:
    """The column a dict describes, when it is a column description.

    ``{"name": "age", "dtype": "float64"}`` describes a column; a row record
    ``{"name": "Alice", "age": 30}`` does not -- it has no description field.
    """

    if not (_COLUMN_ENTRY_MARKERS & value.keys()):
        return None
    for key in _COLUMN_ENTRY_NAME_KEYS:
        name = value.get(key)
        if isinstance(name, str) and name:
            return name
    return None


def _grouped_summary(value):
    return (value.get("schema_version") == "statistical-exploration.v1"
            and value.get("operation") == "summarize" and "group_by" in value)


def _grouped_columns(value):
    group = value.get("group_by")
    if isinstance(group, str):
        yield group
    filters = value.get("filters")
    for item in filters if isinstance(filters, list) else ():
        if isinstance(item, dict) and isinstance(item.get("column"), str):
            yield item["column"]
    groups = value.get("groups")
    for cell in groups if isinstance(groups, list) else ():
        if isinstance(cell, dict):
            yield from (k for k in cell if k not in {"value", "filtered_row_count", "missing_policy"})


def _individual_summary(value):
    groups = value.get("groups")
    if not isinstance(groups, list):
        return True
    for cell in groups:
        if not isinstance(cell, dict):
            return True
        for key, stats in cell.items():
            if key in {"value", "filtered_row_count", "missing_policy"}:
                continue
            if not isinstance(stats, dict) or type(stats.get("obs")) is not int or stats["obs"] < 2:
                return True
    return False


def _observed_columns(value: Any, into: set[str]) -> None:
    if isinstance(value, list):
        for item in value:
            _observed_columns(item, into)
    elif isinstance(value, Mapping):
        if _grouped_summary(value):
            into.update(_grouped_columns(value))
        name = _column_entry_name(value)
        if name is not None:
            into.add(name)
        for key, item in value.items():
            if key in {"columns", "source_columns"} and isinstance(item, list):
                into.update(entry for entry in item if isinstance(entry, str))
            _observed_columns(item, into)


class _Redactor:
    """Withholds the values of protected columns wherever a payload carries them.

    ``protected`` is decided once per send: the policy's explicit levels plus
    the name heuristic applied to column names seen in the conversation. The
    heuristic is never applied to arbitrary JSON keys -- ``name`` is a column in
    some datasets and a structural field in every payload.
    """

    def __init__(self, protected: frozenset[str]) -> None:
        self.protected = protected
        self.redacted: set[str] = set()

    def term(self, text: str) -> str:
        if "[" not in text or not self.protected:
            return text

        def replace(match: re.Match[str]) -> str:
            literal = match.group("literal")
            if literal is not None:
                try:
                    column = literal_value(literal)
                except ValueError:
                    self.redacted.add(literal)
                    return match.group("head") + "[withheld]"
            else:
                column = match.group("bare")
            if column in self.protected:
                self.redacted.add(column)
                return match.group("head") + "[withheld]"
            return match.group(0)

        return _TERM_RE.sub(replace, text)

    def walk(self, value: Any, *, column_safe_keys: frozenset[str] = _COLUMN_ENTRY_SAFE_KEYS) -> Any:
        if isinstance(value, str):
            return self.term(value)
        if isinstance(value, list):
            return [self.walk(item, column_safe_keys=column_safe_keys) for item in value]
        if not isinstance(value, Mapping):
            return value
        if value.get("protocol_version") == INITIAL_PLAN_FACTS_PROTOCOL:
            column_safe_keys = _INITIAL_PLAN_COLUMN_SAFE_KEYS
        if _grouped_summary(value):
            private = self.protected.intersection(_grouped_columns(value))
            if private:
                self.redacted.update(private)
                return {"values_withheld": True}
        entry_name = _column_entry_name(value)
        if entry_name is not None:
            if entry_name in self.protected:
                self.redacted.add(entry_name)
                kept = {key: item for key, item in value.items() if key in column_safe_keys}
                kept["values_withheld"] = True
                return kept
            return {key: self.walk(item, column_safe_keys=column_safe_keys) for key, item in value.items()}
        attributed = self._attributed_column(value)
        if attributed is not None:
            self.redacted.add(attributed)
            value = _without_levels(value)
        result: dict[str, Any] = {}
        for key, item in value.items():
            if key in self.protected:
                self.redacted.add(key)
                result[key] = WITHHELD
            else:
                result[self.term(key) if isinstance(key, str) else key] = self.walk(
                    item, column_safe_keys=column_safe_keys)
        return result


    def _attributed_column(self, value: Mapping[str, Any]) -> str | None:
        by_group = value.get("by_group")
        named = [value.get(key) for key in _ATTRIBUTION_KEYS]
        if isinstance(by_group, Mapping):
            named.append(by_group.get("column"))
        return next((column for column in named if isinstance(column, str) and column in self.protected), None)


def _without_levels(value: Any) -> Any:
    """The structure with every level field withheld, at any depth."""

    if isinstance(value, list):
        return [_without_levels(item) for item in value]
    if isinstance(value, Mapping):
        return {key: WITHHELD if key in _LEVEL_KEYS else _without_levels(item) for key, item in value.items()}
    return value


_TERM_RE = re.compile(
    rf"(?P<head>C\({QUOTED_COLUMN}[^\[]*\)|(?P<bare>[A-Za-z_一-鿿][\w一-鿿]*))\[T\.[^\]]*\]"
)


@dataclass
class _Decision:
    index: int
    role: str
    content_class: str
    decision: str
    tool_id: str | None = None
    redacted_columns: tuple[str, ...] = ()
    withheld_protocols: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "index": self.index,
            "role": self.role,
            "content_class": self.content_class,
            "decision": self.decision,
        }
        if self.tool_id:
            entry["tool_id"] = self.tool_id
        if self.redacted_columns:
            entry["redacted_columns"] = list(self.redacted_columns)
        if self.withheld_protocols:
            entry["withheld_protocols"] = list(self.withheld_protocols)
        return entry


_AUDIT_LOCK = threading.Lock()

CONTEXT_PACKET_KEY = "context_packet"
REQUEST_RESULT_REF = "_workbench_request_result_ref"
REQUEST_TOOL_OUT_OF_SCOPE = "_workbench_tool_out_of_scope"
SUMMARY_SCOPE = "_workbench_summary_scope"
_MODEL_ESTIMATES_LINE = "\nmodel_estimates: "
RESEARCH_RESULTS_LINE = "Verified research results with run:artifact references. Use the stated limits. "
_WORKFLOW_RESULTS_LINE = ("\nResults (the same public view inspect_operation_artifact serves; answer from these, "
                          "no need to read them again)")


@singledispatch
def project_guarded_reference(reference, message, **options):
    """Only a live, server-issued reference can shorten an already filtered message."""
    raise EgressPolicyError("Invalid result reference. Reopen the original operation.")


class ResultSection(NamedTuple):
    kind: str
    prefix: str
    body: str
    suffix: str = ""

    def render(self):
        return self.prefix + self.body + self.suffix


class OutcomeText(str):
    """A wire-compatible confirmation with the exact bounded evidence supplied by its producer."""

    __slots__ = ("status", "receipt", "record_id", "section", "checks")

    @classmethod
    def publish(cls, facts, lines, *, section=None, checks=None, prefix=""):
        if section:
            index = lines.index(section)
            before = prefix + "".join(line + "\n" for line in islice(lines, index)) + section.prefix
            after = section.suffix + "".join("\n" + line for line in islice(lines, index + 1, None))
            section = ResultSection(section.kind, before, section.body, after)
        message = cls(section.render() if section else prefix + "\n".join(lines))
        message.status = facts.get("status")
        message.receipt = lines[0]
        message.record_id = facts.get("operation_record_id")
        message.section = section
        message.checks = checks
        return message


def legacy_fit_section(content):
    """Restrict legacy read-only evidence that predates structured operation publications."""

    if not isinstance(content, str):
        return None
    intro, marker, rest = content.partition("\n" + RESEARCH_RESULTS_LINE)
    if marker:
        body, newline, tail = rest.partition("\n")
        return ResultSection("research", intro + marker, body, newline + tail)
    intro, marker, rest = content.partition(_MODEL_ESTIMATES_LINE)
    if marker:
        body, newline, tail = rest.partition("\n")
        return ResultSection("model", intro + marker, body, newline + tail)
    intro, marker, rest = content.partition(_WORKFLOW_RESULTS_LINE)
    if not marker:
        intro, marker, rest = content.partition("\nResults (the same public view inspect_operation_artifact serves)")
    line, newline, tail = rest.partition("\n")
    if not marker:
        return None
    scope = ", all read_with "
    offset = 0
    if line.startswith(scope):
        try:
            _, size = json.JSONDecoder().raw_decode(line[len(scope):])
            offset = len(scope) + size
        except ValueError:
            pass
    if not line.startswith(": ", offset):
        return ResultSection("workflow", intro, "")
    offset += 2
    return ResultSection("workflow", intro + marker + line[:offset], line[offset:], newline + tail)


def _workflow_result_class(steps, allowed):
    """Require the same sharing permissions as the readers of embedded results."""
    level = "workbench_state"
    for step in steps:
        if not isinstance(step, Mapping):
            return "unclassified"
        if step.get("model_estimates") is not None:
            level = tool_content_class("inspect_project_model_coefficients")
            if level not in allowed:
                return level
        artifacts = step.get("artifacts")
        if isinstance(artifacts, list) and any(
                isinstance(item, Mapping) and item.get("result") is not None for item in artifacts):
            reader = tool_content_class("inspect_operation_artifact")
            if reader not in allowed:
                return reader
            if level == "workbench_state":
                level = reader
    return level


def _protected_columns(policy, locality, payloads):
    observed = set(policy.columns)
    for payload in payloads:
        _observed_columns(payload, observed)
    return frozenset(column for column in observed if policy.protected_column(column, locality=locality))


def project_evidence_content(content: str, packet: Mapping[str, Any], *, policy: EgressPolicy,
                             locality: str, allowed: frozenset[str]) -> str:
    """Project a parsed evidence message for local checks using the recipient's policy."""
    protected = _protected_columns(policy, locality, (packet,))
    projected, _, _ = _filter(content, packet, protected, allowed)
    return projected


def _summary_scope(policy, base_url, provider_id, locality):
    return sha256_canonical({"policy": policy.to_dict(), "base_url": base_url,
                             "provider_id": provider_id, "locality": locality})


def project_history(messages, *, project, config):
    """Constrain summaries and correction hints to evidence available to the same recipient."""
    policy = load_policy(project)
    base_url = getattr(config, "base_url", "")
    provider_id = getattr(config, "provider_id", "")
    locality = getattr(config, "data_location", "remote")
    allowed = policy.allowed_classes(provider_id=provider_id, locality=locality)
    if config is None:
        allowed = allowed.intersection(*policy.providers.values())
        policy = EgressPolicy(providers={locality: allowed}, columns=policy.columns)
    scope = _summary_scope(policy, base_url, provider_id, locality)
    filtered, _ = _project_messages(messages, policy, base_url, provider_id, locality)
    return filtered, scope, allowed


def guard_outgoing_messages(
    messages: Sequence[Mapping[str, Any]],
    *,
    base_url: str,
    provider_id: str = "",
    model: str = "",
    data_location: Literal["local", "remote"] = "remote",
) -> list[dict[str, Any]]:
    """Return the messages as they may be sent, and audit the send."""

    project = current_project()
    policy = load_policy(project)
    guarded, decisions = _project_messages(messages, policy, base_url, provider_id, data_location)
    for message in guarded:
        if isinstance(message.get("content"), OutcomeText):
            message["content"] = str(message["content"])
    _audit(project, policy, data_location, provider_id, base_url, model, guarded, decisions)
    return guarded


def _project_messages(messages, policy, base_url, provider_id, locality):
    allowed = policy.allowed_classes(provider_id=provider_id, locality=locality)
    tool_names: dict[str, str | None] = {}
    parsed = [_expanded(message[CONTEXT_PACKET_KEY]) if message.get(CONTEXT_PACKET_KEY) is not None
              else _expanded(_parse_json(message.get("content"))) for message in messages]
    protected = _protected_columns(policy, locality, parsed)
    batch_start = len(messages)
    while batch_start and messages[batch_start - 1].get("role") == "tool":
        batch_start -= 1
    guarded: list[dict[str, Any]] = []
    decisions: list[_Decision] = []
    for index, message in enumerate(messages):
        role = str(message.get("role", ""))
        outgoing = dict(message)
        request_ref = outgoing.pop(REQUEST_RESULT_REF, None)
        outside_scope = outgoing.pop(REQUEST_TOOL_OUT_OF_SCOPE, False)
        if role == "system" and message.get("name") == "workbench_operation_result":
            outgoing = {key: outgoing[key] for key in ("role", "name", "content", SUMMARY_SCOPE) if key in outgoing}
        content = message.get("content")
        payload = parsed[index]
        tool_id: str | None = None
        if role == "assistant":
            tool_names = _tool_names_by_call_id(message)
        elif role == "user":
            tool_names.clear()
        if SUMMARY_SCOPE in outgoing:
            if outgoing.pop(SUMMARY_SCOPE) != _summary_scope(policy, base_url, provider_id, locality):
                if role != "system":
                    raise EgressPolicyError("Sharing settings changed during compaction. Prepare a new summary.")
                outgoing["content"] = _withheld_note("conversation_summary", "sharing_policy", None,
                    reason="Read original evidence again under the current sharing settings.")
                decisions.append(_Decision(index, role, "sharing_policy", "withheld"))
                guarded.append(outgoing)
                continue
        if role == "tool":
            tool_id = tool_names.pop(str(message.get("tool_call_id", "")), None)
            content_class = tool_content_class(tool_id)
            if isinstance(payload, Mapping) and payload.get("ok") is False and payload.get("output") is None:
                content_class = "workbench_state"
            denied = _delegated_evidence_denial(tool_id, payload, policy, provider_id, locality, allowed)
            if (tool_id == "inspect_operation_contract" and isinstance(payload, Mapping)
                    and isinstance(payload.get("output"), Mapping) and "data_schema" in payload["output"]
                    and tool_content_class("inspect_data_schema") not in allowed):
                denied = tool_content_class("inspect_data_schema")
            if denied or content_class not in allowed:
                scope_changed = denied == "sharing_policy"
                if denied and not scope_changed:
                    content_class = denied
                outgoing["content"] = _withheld_note(tool_id or "unknown", content_class,
                    None if denied else payload, reason=(
                        "This delegated result is bound to its original sharing policy and provider."
                        if scope_changed else None))
                decisions.append(_Decision(index, role, content_class, "withheld", tool_id))
                guarded.append(outgoing)
                continue
            if outside_scope:
                outgoing["content"] = json.dumps({"request_evidence_unavailable": True,
                    "reason": "The original tool is unavailable in the current scope."})
                decisions.append(_Decision(index, role, content_class, "withheld", tool_id))
                guarded.append(outgoing)
                continue
        else:
            content_class = "conversation" if role in {"user", "assistant"} else "workbench_state"
        fit_section = publication = None
        workflow_steps = None
        if role == "system" and message.get("name") == "workbench_operation_result":
            publication = content if isinstance(content, OutcomeText) else None
            fit_section = publication.section if publication is not None else legacy_fit_section(content)
            published = _parse_json(fit_section.body) if fit_section else None
            if "workbench_state" not in allowed:
                content_class = "workbench_state"
            elif fit_section and isinstance(published, list) and fit_section.kind == "workflow":
                content_class = _workflow_result_class(published, allowed)
            elif fit_section and fit_section.kind == "research":
                if not _research_summary(published):
                    outgoing["content"] = _withheld_note("workbench_operation_result", "unclassified", None)
                    decisions.append(_Decision(index, role, "unclassified", "withheld"))
                    guarded.append(outgoing)
                    continue
                content_class = "aggregate" if published.get("includes_model") is False else "model_result"
            elif fit_section is not None:
                content_class = "model_result"
            if content_class not in allowed:
                outgoing["content"] = _withheld_note("workbench_operation_result", content_class, None)
                decisions.append(_Decision(index, role, content_class, "withheld"))
                guarded.append(outgoing)
                continue
        packet = outgoing.pop(CONTEXT_PACKET_KEY, None)
        if packet is not None:
            prose, prose_columns, _ = _filter(content, None, protected, allowed)
            packet_text, columns, protocols = _filter(
                json.dumps(packet, ensure_ascii=False), payload, protected, allowed)
            outgoing["content"] = (prose or "") + packet_text
            columns = tuple(sorted({*prose_columns, *columns}))
        elif fit_section is not None:
            kind, intro, text, tail = fit_section
            expected = list if kind == "workflow" else dict
            estimates = _expanded(published)
            if not isinstance(estimates, expected):
                outgoing["content"] = _withheld_note("workbench_operation_result", content_class, None)
                decisions.append(_Decision(index, role, content_class, "withheld"))
                guarded.append(outgoing)
                continue
            columns_for_fit = protected | _protected_columns(policy, locality, (estimates,))
            values, fit_columns, protocols = _filter(text, estimates, columns_for_fit, allowed)
            outgoing["content"], prose_columns, _ = _filter(
                intro + values + tail, None, columns_for_fit, allowed)
            columns = tuple(sorted({*prose_columns, *fit_columns}))
            if publication is not None and not columns and not protocols:
                outgoing["content"] = publication
            if expected is list and not columns and not protocols:
                workflow_steps = published
                scope_marker = _WORKFLOW_RESULTS_LINE + ", all read_with "
                if publication is None and scope_marker in intro:
                    scope = _parse_json(intro.partition(scope_marker)[2].removesuffix(": "))
                    if isinstance(scope, dict):
                        workflow_steps = [dict(step, read_with=scope) if isinstance(step, dict)
                                          and "read_with" not in step else step for step in published]
        else:
            outgoing["content"], columns, protocols = _filter(content, payload, protected, allowed)
        reasoning = message.get("reasoning_content")
        if role == "assistant" and isinstance(reasoning, str):
            outgoing["reasoning_content"], reasoning_columns, reasoning_protocols = _filter(
                reasoning, _parse_json(reasoning), protected, allowed)
            columns = tuple(sorted({*columns, *reasoning_columns}))
            protocols = tuple(sorted({*protocols, *reasoning_protocols}))
        if request_ref and not protocols and not columns:
            outgoing = project_guarded_reference(request_ref, outgoing, tool_id=tool_id, workflow_steps=workflow_steps)
        elif tool_id == "run_operation" and not protocols and not columns:
            from .services.operation_presentation import project_verified_research
            outgoing["content"] = project_verified_research(outgoing.get("content"), payload)
        if (tool_id in {"inspect_data_schema", "inspect_operation_contract"} and index >= batch_start
                and not protocols and not columns and "aggregate" in allowed):
            from .research_actions import project_binding_facts
            outgoing["content"] = project_binding_facts(outgoing.get("content"), payload)
        if (role == "system" and message.get("name") == "workbench_source_address"
                and not columns and not protocols and "workbench_state" in allowed):
            address = _parse_json(outgoing.get("content"))
            if isinstance(address, dict) and address.get("protocol_version") == "fit-operation-contract/v1":
                if tool_content_class("show_dataset_rows") not in allowed:
                    address["row_access"] = ("show_dataset_rows displays rows only to the user. "
                                             "Bind from the visible schema or permitted summaries.")
                if (index + 1 == len(messages) and guarded and guarded[-1].get("name") == "workbench_data_prefetch"
                        and {"metadata", "schema", "aggregate"} <= allowed):
                    from .research_actions import profile_level_scope
                    if scope := profile_level_scope(guarded[-1], address):
                        address["level_scope"] = scope
                outgoing["content"] = json.dumps(address, ensure_ascii=False, separators=(",", ":"))
        decision = "withheld_in_part" if protocols else "redacted" if columns else "sent"
        decisions.append(_Decision(index, role, content_class, decision, tool_id, columns, protocols))
        guarded.append(outgoing)
    return guarded, decisions


def _parse_json(content: Any) -> Any:
    if not isinstance(content, str):
        return None
    stripped = content.lstrip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return None


_INVALID_COLUMN_TABLE = {"available": False, "egress_withheld": True}


def _expanded(value: Any) -> Any:
    """The payload with JSON text inside it decoded, so a value cannot hide in a string.

    A chart's numeric source travels as ``preview_json``, a JSON document inside
    the JSON packet; the redactor must see the columns in it.
    """

    if isinstance(value, list):
        return [_expanded(item) for item in value]
    if isinstance(value, Mapping):
        expanded = {key: _expanded(item) for key, item in value.items()}
        schema = expanded.get("data_schema")
        if isinstance(schema, dict) and "column_fields" in schema:
            from .services.family_evidence import expand_column_table

            restored = expand_column_table(schema)
            expanded["data_schema"] = restored if restored.get("available") is True else _INVALID_COLUMN_TABLE
        return expanded
    if isinstance(value, str):
        inner = _parse_json(value)
        if isinstance(inner, (Mapping, list)):
            return _expanded(inner)
    return value


def _research_summary(value):
    return isinstance(value, Mapping) and {"intent", "assumptions", "results"} <= value.keys()


def _statistical_attachment(value):
    operation = value.get("operation_id")
    return "results" in value and isinstance(operation, str) and operation.startswith("test.")


def _incomplete_field(value, field):
    return any(isinstance(value.get(key), (list, Mapping)) and field in value[key]
               for key in ("_truncated_keys", "_omitted_keys"))


def _withhold_evidence(value: Any, allowed: frozenset[str], withheld: set[str], redactor: _Redactor,
                       *, model_branches=None) -> Any:
    if isinstance(value, list):
        return [_withhold_evidence(item, allowed, withheld, redactor) for item in value]
    if not isinstance(value, Mapping):
        return value
    if value is _INVALID_COLUMN_TABLE:
        withheld.add("invalid_column_table")
        return value
    if value.get("role") == "summary" and "entry_id" in value and ("snippet" in value or "content" in value):
        withheld.add("unbound_summary")
        return {"entry_id": value["entry_id"], "role": "summary", "egress_withheld": True}
    if "aggregate" not in allowed and "distinct_non_null" in value and _column_entry_name(value):
        withheld.add("aggregate")
        value = {k: v for k, v in value.items() if k != "distinct_non_null"}
    if "models" in value:
        from .services.model_evidence import conflicting_model_sources

        if conflicting_model_sources(value, model_branches):
            withheld.add("unverified_model_source")
            return {"status": "unverified", "reason": "Model source references disagree. Read the named models again."}
    if isinstance(value.get("results"), list) and ("executed" in value or "operation_id" in value and "status" in value):
        from .services.operation_presentation import checked_workflow_step, workflow_receipt_owner

        steps = value["results"]
        owner = workflow_receipt_owner(value)
        checked = [checked_workflow_step(step, owner) for step in steps]
        if any(a is not b for a, b in zip(checked, steps)):
            withheld.add("unverified_workflow_step")
            value = {**value, "results": checked}
    if "model_estimates" in value or "artifacts" in value:
        level = _workflow_result_class((value,), allowed)
        if level != "workbench_state" and level not in allowed:
            withheld.add(level)
            return {"egress_withheld": True, "content_class": level}
    research = _research_summary(value)
    treatment = value.get("contract") == TREATMENT_EFFECTS_CONTRACT
    if research or treatment or _statistical_attachment(value):
        required = {"aggregate", "schema", "metadata"}
        if research:
            if value.get("includes_model") is not False:
                required.add("model_result")
            minimum = value.get("minimum_cell_size")
            if type(minimum) is not int or minimum < 2:
                required.add("rows")
            columns = value.get("columns")
        elif treatment:
            required.add("model_result")
            columns = value.get("source_columns")
            details = value.get("result")
            if not isinstance(details, Mapping) or any(
                    type(details.get(key)) is not int or details[key] < 2 for key in ("treated_rows", "control_rows")):
                required.add("rows")
        else:
            columns = value.get("source_columns")
            rows = value.get("results")
            for row in rows if isinstance(rows, list) else ():
                if not isinstance(row, Mapping):
                    continue
                if row.get("group_sizes_incomplete") or _incomplete_field(row, "group_sizes"):
                    required.add("rows")
                elif "group_sizes" in row:
                    sizes = row["group_sizes"]
                    if not isinstance(sizes, list) or not sizes or any(type(n) is not int or n < 2 for n in sizes):
                        required.add("rows")
        if treatment:
            incomplete = (not isinstance(columns, list) or len(columns) != value.get("source_column_count")
                          or len(columns) < 2)
        else:
            incomplete = value.get("source_columns_incomplete", not research and value.get("_omitted_item_count"))
        bound = (isinstance(columns, list) and columns and not incomplete
                 and not _incomplete_field(value, "columns" if research else "source_columns")
                 and all(isinstance(col, str) and col and not col.startswith("[omitted:") for col in columns))
        private = redactor.protected.intersection(columns) if bound else set()
        if not bound or private or not required.issubset(allowed):
            redactor.redacted.update(private)
            withheld.add("research_summary" if research else "statistical_attachment")
            return {"egress_withheld": True}
    if _grouped_summary(value):
        required = {"aggregate", "schema", "metadata"}
        if _individual_summary(value):
            required.add("rows")
        if not required.issubset(allowed):
            redactor.redacted.update(redactor.protected.intersection(_grouped_columns(value)))
            withheld.add("statistical-exploration.v1")
            return {"egress_withheld": True}
    protocol = value.get("protocol_version")
    if isinstance(protocol, str) and "observations" in value:
        content_class = EVIDENCE_PROTOCOL_CLASSES.get(protocol, "unclassified")
        observations = value["observations"]
        if (protocol == INITIAL_PLAN_FACTS_PROTOCOL and isinstance(observations, Mapping)
                and "refit_read_scope" in observations and "workbench_state" not in allowed):
            content_class = "workbench_state"
        if content_class not in allowed:
            withheld.add(protocol)
            kept = {key: item for key, item in value.items() if key not in {"observations", "metrics"}}
            kept["observations"] = {
                "egress_withheld": True,
                "content_class": content_class,
                "reason": (
                    f"{content_class} evidence stays on the user's computer under this "
                    "project's data-sharing policy; plan from the other evidence records."
                ),
            }
            kept["metrics"] = {}
            return kept
        return value
    return {key: _withhold_evidence(item, allowed, withheld, redactor,
                                    model_branches=value.get("model_branches") if key == "model_estimates" else None)
            for key, item in value.items()}


def _filter(
    content: Any, payload: Any, protected: frozenset[str], allowed: frozenset[str]
) -> tuple[Any, tuple[str, ...], tuple[str, ...]]:
    """Withhold disallowed evidence and protected column values from one message."""

    if payload is None:
        if isinstance(content, str) and protected:
            redactor = _Redactor(protected)
            return redactor.term(content), tuple(sorted(redactor.redacted)), ()
        return content, (), ()
    withheld: set[str] = set()
    redactor = _Redactor(protected)
    filtered = _withhold_evidence(payload, allowed, withheld, redactor)
    if protected:
        filtered = redactor.walk(filtered)
    redacted = redactor.redacted
    if not withheld and not redacted:
        return content, (), ()
    output = filtered.get("output") if isinstance(filtered, Mapping) else None
    if isinstance(output, Mapping) and "artifact_evidence" in output and "selection" in output:
        filtered = {**filtered, "output": {k: v for k, v in output.items() if k != "selection"}}
    return (
        json.dumps(filtered, ensure_ascii=False, sort_keys=True),
        tuple(sorted(redacted)),
        tuple(sorted(withheld)),
    )


def _audit(
    project: Path | None,
    policy: EgressPolicy,
    locality: str,
    provider_id: str,
    base_url: str,
    model: str,
    guarded: Sequence[Mapping[str, Any]],
    decisions: Sequence[_Decision],
) -> None:
    serialized = json.dumps(guarded, ensure_ascii=False, sort_keys=True).encode("utf-8")
    record = {
        "at": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "project_root": str(project) if project is not None else None,
        "provider_id": provider_id,
        "provider_host": urlparse(base_url).hostname or "",
        "provider_locality": locality,
        "model": model,
        "policy_source": policy.source,
        "message_count": len(guarded),
        "withheld_count": sum(1 for item in decisions if item.decision.startswith("withheld")),
        "redacted_columns": sorted({column for item in decisions for column in item.redacted_columns}),
        "payload_bytes": len(serialized),
        "payload_sha256": hashlib.sha256(serialized).hexdigest(),
        "decisions": [item.to_dict() for item in decisions if item.role == "tool" or item.decision != "sent"],
    }
    _append_audit_line(audit_path(project), record)


def append_user_audit_record(record: Mapping[str, Any]) -> None:
    """Append a non-provider record (e.g. a refused local request) to the user-level log."""
    _append_audit_line(audit_path(None), record)


def _append_audit_line(path: Path, record: Mapping[str, Any]) -> None:
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    with _AUDIT_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)


_EXPORT_ACTIVE = contextvars.ContextVar("workbench_export_active", default=False)


def authorize_export(project_root: Path | str, operation_id: str) -> None:
    """The actor-independent hook decision for export creation and delivery."""
    from uuid import uuid4
    from .services.extension_runtime import dispatch_hooks
    from .services.extensions import ExtensionError
    if _EXPORT_ACTIVE.get():
        return
    try:
        dispatch_hooks(Path(project_root), "before_operation", {"operation_ids": ["export", operation_id]},
                       key="export:" + uuid4().hex)
    except ExtensionError as exc:
        raise EgressPolicyError(str(exc)) from exc


def export_boundary(operation_id: str, *, run_root: bool = False):
    """Guard shared service effects once, including nested/pinned renderers."""
    def decorate(function):
        first = next(iter(signature(function).parameters))
        @wraps(function)
        def guarded(*args, **kwargs):
            root = Path(args[0] if args else kwargs[first])
            project = root.parent.parent if run_root else root
            authorize_export(project, operation_id)
            token = _EXPORT_ACTIVE.set(True)
            try:
                return function(*args, **kwargs)
            finally:
                _EXPORT_ACTIVE.reset(token)
        return guarded
    return decorate


def authorize_local_artifact_export(project_root: Path, *, columns: Sequence[str], content_classes: Sequence[str]) -> None:
    """Audit and enforce local export policy before a bundle is persisted."""
    authorize_export(project_root, "script.export")
    policy = load_policy(project_root)
    allowed = policy.allowed_classes(provider_id="script-export", locality="local")
    blocked = sorted(set(content_classes) - set(allowed))
    protected = sorted({name for name in columns if policy.protected_column(name, locality="local")})
    denied = bool(blocked or protected)
    decisions = [_Decision(0, "tool", "rows", "withheld-export" if denied else "sent",
        tool_id="export_analysis_script", redacted_columns=tuple(protected))]
    _audit(project_root, policy, "local", "script-export", "http://localhost", "",
        [{"role": "tool", "content": {"operation": "export_analysis_script", "classes": list(content_classes), "denied": denied}}], decisions)
    if denied:
        raise EgressPolicyError("Local script export is denied by the project sharing policy")


def read_audit(project_root: Path | None, *, limit: int = 50) -> list[dict[str, Any]]:
    path = audit_path(project_root)
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    records = []
    for line in lines[-limit:]:
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(records))
