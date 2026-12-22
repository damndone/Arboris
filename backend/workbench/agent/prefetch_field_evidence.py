"""Bind a stand-alone measurement-level lookup to the inspected dataset field."""
from __future__ import annotations

from datetime import datetime
import os
import io
import json
import re
import struct
from pathlib import Path

from ..egress import INITIAL_PLAN_FACTS_PROTOCOL, INITIAL_PLAN_FACTS_SCHEMA
from . import permissions, tool_receipts
from .bounds import expand_column_table
from ..services.server_run_artifacts import bounded_context_index_ready
from .initial_plan_facts import _read_metadata, matches_registered_import
from .permission_config import project_permission_rules
from .plan_preflight import registered_workflow_context
from .request_question_text import IMPORT_NAME, focused_clauses
from ..repository.session_log import session_payload_digest
from ..egress import load_policy, tool_content_class


_FIELD = r'[`"“]?(?P<field>[^\W\d]\w{0,95}?)[`"”]?'
_NOUN = r'(?:variable|column|field)'
_TARGET = rf'(?:the )?(?:{_NOUN} )?{_FIELD}(?: {_NOUN})?'
_OPTIONS = r'(?:(?:numerical|numeric|quantitative) or categorical|categorical or (?:numerical|numeric|quantitative))'
_QUERIES = [re.compile(pattern, re.I) for pattern in (
    rf'(?:is|would you classify) {_TARGET} (?:as )?{_OPTIONS}',
    rf'(?:please )?(?:classify|identify) {_TARGET} as {_OPTIONS}',
    rf'(?:what|which) type is {_TARGET},? {_OPTIONS}',
    rf'(?:请问[，,]?)?(?:字段|变量|列)?{_FIELD}(?:字段|变量|列)?\s*'
    r'是(?:数值型?(?:变量)?还是分类型?(?:变量)?|分类型?(?:变量)?还是数值型?(?:变量)?)',
)]
_BACKGROUND = re.compile(
    r'(?:(?:the |a |an |our |this |these )?[\w -]{1,90} (?:was|were) (?:collected|conducted|recorded|measured|surveyed)\b'
    r'|(?:the |our |this |these )?(?:data(?:set)?|records|observations|file) (?:is|are|come|comes|contain|contains|'
    r'record|records|describe|describes|include|includes)\b|(?:we|researchers) (?:collected|surveyed|recorded)\b)'
    r'[\w.,\s"\x27`-]*', re.I)
_ACTION = re.compile(
    r'\b(?:then|also|please|should|must|need|want|would|could|can you|and (?:to )?[a-z]+|'
    r'fit|estimate|calculate|compute|test|compare|report|plot|graph|explain|classify|summari[sz]e|predict)\b', re.I)


def _requested_field(text):
    field = None
    for clause in focused_clauses(text):
        clause = clause.strip().rstrip("?.!？。！").strip()
        match = next((m for pattern in _QUERIES if (m := pattern.fullmatch(clause))), None)
        if match and field is None:
            field = match["field"]
        elif not clause or (not _ACTION.search(clause) and _BACKGROUND.fullmatch(clause)):
            continue
        else:
            return None
    files = set(IMPORT_NAME.findall(text))
    return (field, next(iter(files), None)) if field and len(files) <= 1 else None


_LEVELS = {"nominal": "categorical", "ordinal": "categorical", "count": "numerical", "scale": "numerical"}
_BOOLEAN_PAIRS = ({"yes", "no"}, {"true", "false"}, {"是", "否"})
_ADDRESS_FIELDS = ("owner_run_id", "active_head_run_id", "op_node_id")
_REQUIRED_ADDRESS = ("owner_run_id", "op_node_id")
_METADATA_LIMIT = 256 * 1024
_MAX_FOOTER_BYTES = 256 * 1024


def is_field_question(text):
    """Recognize a standalone classification before reading request evidence."""
    return bool(text and _requested_field(text))


def _receipts(entries, field, *, allow_joint):
    intents = {}
    for entry in entries:
        payload = entry.payload
        if entry.entry_type == "tool_intent":
            intents[payload.get("invocation_id")] = entry
            continue
        joint = allow_joint and payload.get("tool_id") == "inspect_operation_contract"
        if entry.entry_type != "tool_receipt" or not (joint or payload.get("tool_id") == "inspect_data_schema"):
            continue
        intent_entry = intents.get(payload.get("invocation_id"))
        if not intent_entry:
            continue
        intent = intent_entry.payload
        try:
            identity = tool_receipts._identity(**{key: intent[key] for key in (
                "session_id", "command_id", "provider_step", "tool_call_id", "invocation_id", "tool_call")})
            result = payload["tool_result"]
            if (entry.session_id != identity["session_id"] or any(payload.get(k) != v for k, v in identity.items())
                    or entry.idempotency != {"key": identity["invocation_id"], "stage": tool_receipts.RECEIPT_STAGE,
                                             "payload_sha256": session_payload_digest("tool_receipt", payload)}
                    or result["ok"] is not True or result["error"] is not None):
                continue
            output = result["output"]
            args = _named_coordinates(intent["tool_call"]["arguments"])
            if joint and (args.get("include_data_schema") is not True
                          or output["operation"]["operation_id"] != args["operation_id"]):
                continue
            if any(not isinstance(output.get(k), str) or args.get(k, output[k]) != output[k]
                   for k in _ADDRESS_FIELDS) or any(k not in args for k in _REQUIRED_ADDRESS):
                continue
            schema = expand_column_table(output["data_schema"])
            columns = [c for c in schema["columns"] if c["name"] == field]
            if schema.get("available") is not True or len(columns) != 1:
                continue
            node = output["op_node_id"]
            if schema.get("dataset_node_id", node) != node:
                continue
            levels = schema.get("declared_metadata", {}).get("measurement_level", {})
            yield (output["owner_run_id"], node, output["node_hash"], None, columns[0].get("dtype"),
                   levels.get(field), entry.entry_id, intent_entry.created_at)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue


def _named_coordinates(arguments):
    """The call's coordinates under the names the schema tool's output uses, whichever published name it sent."""
    from .tools import COORDINATE_SYNONYMS

    named = dict(arguments)
    for names in COORDINATE_SYNONYMS:
        internal = next((name for name in names if name in _ADDRESS_FIELDS), None)
        values = {repr(arguments[name]) for name in names if name in arguments}
        if internal is None or not values:
            continue
        named[internal] = (next(arguments[name] for name in names if name in arguments)
                           if len(values) == 1 else None)
    return named


def _prefetch(entries, field):
    for entry in entries:
        p = entry.payload
        if (entry.entry_type != "custom_message" or p.get("message_type") != "agent_data_prefetch"
                or p.get("name") != "workbench_data_prefetch" or p.get("audience") != "model"
                or (entry.idempotency or {}).get("stage") != "first_turn_prefetch"
                or (entry.idempotency or {}).get("payload_sha256") != session_payload_digest("custom_message", p)):
            continue
        try:
            packet = json.loads(p["content"])["context"]
            facts = packet["observations"]
            source = facts["source"]
            columns = [c for c in facts["dataset"]["columns"] if c["name"] == field]
            if (packet["protocol_version"] != INITIAL_PLAN_FACTS_PROTOCOL
                    or facts["schema"] != INITIAL_PLAN_FACTS_SCHEMA
                    or p["metadata"]["source_run_id"] != source["run_id"] or len(columns) != 1):
                continue
            yield source["run_id"], source["node_ref"], None, source, columns[0].get("dtype"), None, entry.entry_id, None
        except (AttributeError, KeyError, TypeError, ValueError):
            continue


_NUMERIC_STORAGE = re.compile(r"u?int\d*|float\d*|Int\d+|UInt\d+|Float\d+", re.I)
CODE_VALUES_LIMIT = 10


def _profiled_distinct(source, field, dtype, profile):
    """Distinct values of a numeric field from the registered profile of this very source, else None.

    User decision 2026-12-11: a numeric field with more than CODE_VALUES_LIMIT distinct values is numerical;
    fewer may be category codes and still need the dictionary or the person.
    """
    if profile is None or profile.artifact_type != "profile" or profile.inputs != (source.artifact_id,):
        return None
    column = (profile.payload or {}).get("columns", {}).get(field, {})
    distinct = column.get("unique_count")
    if column.get("dtype") != dtype or not isinstance(distinct, int) or isinstance(distinct, bool):
        return None
    return distinct


def _boolean_domain(source, field, profile, run, inspected_at):
    """Attest the two textual levels using only a registered profile and Parquet footer."""
    if (profile is None or profile.artifact_type != "profile" or profile.inputs != (source.artifact_id,)
            or source.path.suffix != ".parquet" or not inspected_at):
        return False
    column = (profile.payload or {}).get("columns", {}).get(field, {})
    if column.get("unique_count") != 2 or column.get("dtype") not in {"str", "object", "string"}:
        return False
    import pyarrow.parquet as pq

    cutoff = datetime.fromisoformat(inspected_at).timestamp()
    if not bounded_context_index_ready(run, max_bytes=_METADATA_LIMIT, unchanged_before=cutoff):
        return False
    with source.path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if before.st_size < 12 or before.st_ctime >= cutoff:
            return False
        stream.seek(-8, os.SEEK_END)
        trailer = stream.read(8)
        size = struct.unpack_from("<I", trailer)[0]
        if trailer[4:] != b"PAR1" or not 0 < size <= min(before.st_size - 12, _MAX_FOOTER_BYTES):
            return False
        stream.seek(-8 - size, os.SEEK_END)
        metadata = pq.read_metadata(io.BytesIO(b"PAR1" + stream.read(size) + trailer))
        after = source.path.stat()
        if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
            return False
    names = metadata.schema.names
    if names.count(field) != 1 or metadata.num_rows != profile.payload.get("row_count"):
        return False
    pos = names.index(field)
    labels = set()
    for i in range(metadata.num_row_groups):
        chunk = metadata.row_group(i).column(pos)
        stats = chunk.statistics
        if chunk.file_path or chunk.path_in_schema != field or stats is None:
            return False
        if stats.num_values == 0:
            continue
        if not stats.has_min_max or not all(isinstance(value, str) for value in (stats.min, stats.max)):
            return False
        labels.update((stats.min.casefold(), stats.max.casefold()))
    return labels in _BOOLEAN_PAIRS


def field_delivery(project_root, question_text, entries, products):
    """Return field-level evidence, or None when other analytical work could be required."""
    requested = _requested_field(question_text)
    if not requested:
        return None
    field, filename = requested
    missing = {"missing": ["field_measurement_level:" + field], "evidence": {},
               "next_step": (f"Inspect the requested dataset with inspect_data_schema and verify the measurement "
                             f"level for {field}. If its storage type is ambiguous, use its declared dictionary or "
                             "a permitted field-specific tabulation. Preserve the existing permissions.")}
    root = Path(project_root).resolve()
    try:
        policy = load_policy(root)
        allowed = policy.allowed_classes(provider_id="", locality="remote").intersection(*policy.providers.values())
        rules = project_permission_rules(root)

        def can_read(tool):
            request = permissions.Request(tool, permissions.PermissionClass.READ)
            return (tool_content_class(tool) in allowed
                    and permissions.decide(permissions.Mode.ASK, request, rules).outcome == permissions.Outcome.ALLOW)

        if ("schema" not in allowed or not can_read("inspect_data_schema")
                or policy.protected_column(field, locality="remote")):
            return missing
        matches = [*_receipts(entries, field, allow_joint=can_read("inspect_operation_contract")),
                   *_prefetch(entries, field)]
        if len({(row[0], row[1]) for row in matches}) != 1:
            return missing
        for run_id, node, node_hash, pin, dtype, level, entry_id, inspected_at in reversed(matches):
            run = root / "runs" / run_id
            if (Path(run_id).name != run_id or run_id.startswith(".") or run.resolve() != run
                    or not bounded_context_index_ready(run, max_bytes=_METADATA_LIMIT)):
                continue
            if pin is None and (not isinstance(node_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", node_hash)
                    or _read_metadata(run, "node_index.json").get(node, {}).get("node_hash") != node_hash):
                continue
            context = registered_workflow_context(root, {"run_id": run_id, "node_ref": node})
            source = context.source
            if (pin is not None and pin != source.view()) or (filename and not matches_registered_import(context, filename)):
                continue
            missing["next_step"] = (
                f"The inspected storage type does not establish the measurement level of {field}. "
                "Check the field's data dictionary or use a permitted field-specific tabulation. "
                "If its coding remains ambiguous, ask for the measurement level.")
            classification, basis = _LEVELS.get(level), "declared_measurement_level"
            if classification is None and dtype in {"bool", "boolean", "category", "categorical"}:
                classification, basis = "categorical", "categorical_storage"
            if classification is None and level in (None, "unspecified") and dtype in {"str", "object", "string"}:
                classification, basis = "categorical", "text_storage"
                if inspected_at and "aggregate" in allowed:
                    profile = products.load({"run_id": run_id, "artifact_id": "data_profile"})
                    if _boolean_domain(source, field, profile, run, inspected_at):
                        basis = "registered_boolean_domain"
            if (classification is None and level in (None, "unspecified") and _NUMERIC_STORAGE.fullmatch(str(dtype))
                    and "aggregate" in allowed):
                profile = products.load({"run_id": run_id, "artifact_id": "data_profile"})
                distinct = _profiled_distinct(source, field, dtype, profile)
                if distinct is not None and distinct > CODE_VALUES_LIMIT:
                    classification, basis = "numerical", "registered_profile_values"
                elif distinct is not None:
                    missing["next_step"] = (
                        f"{field} is stored as numbers with only {distinct} distinct values, which may be codes for "
                        "categories. Check the field's data dictionary; if its coding remains ambiguous, ask for "
                        "the measurement level.")
            if classification:
                return {"missing": [], "evidence": {"source": source.view(), "field": field,
                        "classification": classification, "basis": basis, "entry_id": entry_id}, "next_step": ""}
    except (KeyError, OSError, TypeError, ValueError, RuntimeError, AttributeError):
        return missing
    return missing
