"""First-turn design evidence derived exclusively from the outbound view."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from contextvars import ContextVar

from ..canonical import sha256_canonical
from ..design_advisor import advise_design


PREFETCH_NAMES = frozenset({"workbench_initial_plan", "workbench_data_prefetch"})


PROFILE_READERS = frozenset({"inspect_data_schema", "inspect_node_context", "inspect_operation_contract"})
PROFILE_TOOLS = PROFILE_READERS | {"update_plan", "run_operation"}


def profile_signature(facts):
    """Bind a transient address to exactly the names and types visible on the first request."""
    dataset = facts.get("dataset", {})
    columns = dataset.get("columns")
    if (not isinstance(columns, list) or not columns or dataset.get("columns_omitted") != 0
            or len(columns) != dataset.get("column_count") or not dataset.get("row_count")
            or not all(isinstance(c, dict) and all(isinstance(c.get(k), str) and c[k] for k in ("name", "dtype"))
                       for c in columns) or len({c["name"] for c in columns}) != len(columns)):
        return None
    return sha256_canonical([facts["source"], dataset["row_count"], [(c["name"], c["dtype"]) for c in columns]])


def profile_level_scope(message, address):
    """Use only a complete visible profile bound to this exact source address."""
    try:
        context = json.loads(message["content"])["context"]
        facts = context["observations"]
        dataset = facts["dataset"]
        signature = address["observations"]["profile_signature"]
        if (message.get("role") != "system" or context["protocol_version"] != "initial-plan-facts/v1"
                or not signature or signature != profile_signature(facts)):
            return None
        counts = [c["unique_count"] for c in dataset["columns"] if not c.get("values_withheld")]
        if (len(counts) != dataset["column_count"] or
                not all(type(n) is int and 0 <= n <= dataset["row_count"] for n in counts)):
            return None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if max(counts) <= 2:
        return ("No profiled column has three observed levels. Skip methods requiring more variation. "
                "This does not determine causal direction or absence.")
    if 2 not in counts:
        return ("No profiled column has exactly two observed levels. Check complete cases before a two-group "
                "comparison. For an explicitly requested pair among more groups, compose a subset first.")


def correction_evidence(messages, *, project, config, can_read):
    """A repair may quote the closest number. Exclude withheld evidence from that comparison."""
    from ..egress import EgressPolicyError, SUMMARY_SCOPE, policy_path, project_history

    has_recipient = config is not None or policy_path(project).is_file()
    if not any((has_recipient and m.get("role") == "tool") or m.get("name") in PREFETCH_NAMES
               or m.get("name") == "workbench_operation_result" or SUMMARY_SCOPE in m for m in messages):
        return messages
    try:
        messages, _, allowed = project_history(messages, project=project, config=config)
    except EgressPolicyError:
        return [m for m in messages if m.get("role") == "user" and not m.get("name")]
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
            result.append(message)
    return result


def _design(facts):
    from ..checks.context import families_serving, served_outcome_types

    model = facts.get("model", {})
    panel = facts.get("panel", {})
    columns = {item["name"]: item for item in facts["dataset"]["columns"]}
    design = dict(facts.get("design", {}))
    outcome = model.get("observed_outcome", {})
    if outcome.get("detected_type") and outcome.get("name") == model.get("outcome"):
        design["outcome_column"] = outcome["name"]
        design["outcome_type"] = outcome["detected_type"]
        served = served_outcome_types(model.get("model_type", ""), model.get("model_id", ""))
        if served is not None:
            design["seed_family_serves_outcome"] = outcome["detected_type"] in served
            if not design["seed_family_serves_outcome"]:
                design["families_serving_outcome_type"] = list(families_serving(outcome["detected_type"]))
    group = model.get("cluster_col") or panel.get("entity_col")
    if group in columns:
        design["cluster_col"] = group
        design["cluster_basis"] = "registered model covariance" if model.get("cluster_col") else "panel entity candidate"
        count = columns[group].get("unique_count")
        if type(count) is int and count >= 2:
            design["cluster_count"] = count
            design["cluster_count_scope"] = "source profile"
    return design


def _visible_advice(advice):
    return {key: advice[key] for key in ("candidates", "needs_confirmation", "playbook_id") if key in advice}


def project_guarded_prefetch(message, *, offered_tools=frozenset()):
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
        if design.get("seed_family_serves_outcome") is False:
            packet["guidance"] = (packet.get("guidance", "") +
                " The seed family does not serve its recorded outcome type. For a new estimate, if the "
                "requested roles match, draft a plan using a registered family that serves the outcome. "
                "Use operation IDs for plan steps; tools for reading and arithmetic are separate. "
                "Clarify missing roles or units before interpreting the estimate.")
    read = facts.pop("seed_summary_read", None)
    from .progressive import STARTER

    read_tools = {"inspect_result_summary", "inspect_completed_operations", "inspect_operation_artifact"}
    artifact_readers = read_tools <= offered_tools
    seed_only = "inspect_result_summary" in offered_tools and offered_tools == STARTER
    if read and message["name"] == "workbench_data_prefetch" and (artifact_readers or seed_only):
        node = facts.get("model", {}).get("node_ref")
        owner = facts.get("source", {}).get("run_id")
        if (isinstance(node, str) and node.startswith("model:") and isinstance(owner, str) and owner
                and read == {"tool_id": "inspect_result_summary", "arguments": {
                    "run_id": owner, "node_id": node, "active_head_run_id": owner}}):
            facts["seed_summary_read"] = read
            packet["guidance"] = packet.get("guidance", "") + " Use seed_summary_read only if the seed summary is still needed."
            if artifact_readers:
                packet["guidance"] += (" For an operation artifact, use operation_record_id and one of its "
                                       "artifact_ids from the same inspect_completed_operations entry.")
    advice = advise_design(facts)
    facts["design_advice"] = _visible_advice(advice)
    return {**message, "content": json.dumps(packet, ensure_ascii=False, separators=(",", ":"), sort_keys=True)}


_DELIVERY = "design_advice_delivered"
_observer = ContextVar("design_delivery_observer", default=None)


@asynccontextmanager
async def observe_design_delivery(repository, session_id, request_id, *, enabled):
    """Scope the transport acknowledgement to this coroutine's chain and request."""
    token = _observer.set((repository, session_id, request_id) if enabled else None)
    try:
        yield
    finally:
        _observer.reset(token)


def _wire_advice(messages):
    for message in reversed(messages):
        if message.get("role") != "system" or message.get("name") not in PREFETCH_NAMES:
            continue
        try:
            context = json.loads(message["content"])["context"]
            facts = context["observations"]
            advice = advise_design(facts)
            if (context["protocol_version"] == "initial-plan-facts/v1"
                    and facts["schema"] == "workbench.initial_plan_facts.v1"
                    and advice["source"] and facts["design_advice"] == _visible_advice(advice)):
                return advice
        except (KeyError, TypeError, ValueError):
            pass
        break
    return None


def _requested_roles(question):
    from .completion_targets import plan_target_roles, requested_outcomes, requested_targets

    targets = requested_targets(question) if isinstance(question, str) else set()
    return plan_target_roles(targets, requested_outcomes(question)) if targets else None


def _plan_source(address, profile):
    """Refer to the visible artifact when possible. Saving always resolves the source in the registry."""
    target = address.get("target") if isinstance(address, dict) else None
    if not isinstance(target, dict):
        return {}
    run, node = target.get("run_id"), target.get("node_ref")
    if not (isinstance(run, str) and 0 < len(run) <= 200 and isinstance(node, str)
            and node.startswith("stage:") and 6 < len(node) <= 200):
        return {}
    if profile.get("role") == "system" and profile.get("name") == "workbench_data_prefetch":
        try:
            context = json.loads(profile["content"])["context"]
            source = context["observations"]["source"]
            if (context["protocol_version"] == "initial-plan-facts/v1" and source["run_id"] == run
                    and source["node_ref"] == node and source["artifact_id"]):
                return {"copy_source_from": "observations.source (run_id, artifact_id)"}
        except (ValueError, TypeError, KeyError):
            return {}
    alias = {"run_id": run, "artifact_id": node}
    return {"completion.source": alias} if len(json.dumps(alias)) <= 192 else {}


def project_inspected_plan(messages, offered):
    """Show requested roles once on the latest visible read, never on stored evidence."""
    readers = offered & {"inspect_data_schema", "inspect_operation_contract"}
    if not readers or "update_plan" not in offered:
        return messages
    start = len(messages)
    while start and messages[start - 1].get("role") == "tool":
        start -= 1
    if not start or start == len(messages) or messages[start - 1].get("role") != "assistant":
        return messages
    inspections = set()
    allowed_reads = PROFILE_READERS | {"show_dataset_rows", "inspect_request_details"}
    for i in range(start - 1, -1, -1):
        item = messages[i]
        if item.get("role") == "user":
            if item.get("name") or not (roles := _requested_roles(item.get("content"))):
                return messages
            after_question = messages[i + 1]
            break
        if item.get("role") == "assistant":
            batch = item.get("tool_calls")
            if not batch:
                return messages
            for call in batch:
                function = call.get("function") if isinstance(call, dict) else None
                if not isinstance(function, dict) or function.get("name") not in allowed_reads:
                    return messages
                if i == start - 1 and function["name"] in readers and call.get("id"):
                    inspections.add(call["id"])
            if not inspections:
                return messages
    else:
        return messages
    for index in range(len(messages) - 1, start - 1, -1):
        reply = messages[index]
        if reply.get("tool_call_id") not in inspections:
            continue
        try:
            payload = json.loads(reply["content"])
            output = payload["output"]
            if (payload["ok"] is not True or "update_plan" in output or "update_plan" not in output.get("next_actions", ())
                    or not output.get("inspected_address") or output.get("truncated_sections")
                    or output["data_schema"].get("available") is not True):
                continue
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        source = _plan_source(output["inspected_address"], after_question) if len(inspections) == 1 else {}
        output["update_plan"] = {**roles, **source, "guidance": "If planning on this source, bind distinct outcome and "
                                                              "treatment columns per target. Clarify uncertainty. Check saved."}
        revised = {**reply, "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}
        return [*messages[:index], revised, *messages[index + 1:]]
    return messages


def bind_visible_contract(messages, offered):
    """Send addresses only beside their eligible, currently visible evidence."""
    last = messages[-1]
    try:
        packet = json.loads(last["content"])
        view = packet["observations"]
    except (ValueError, TypeError, KeyError):
        return messages[:-1]
    if not isinstance(view, dict):
        return messages[:-1]
    if last["name"] == "workbench_source_address":
        if (not PROFILE_TOOLS <= offered or len(messages) < 2 or messages[-2].get("role") != "system"
                or messages[-2].get("name") != "workbench_data_prefetch"):
            return messages[:-1]
        try:
            facts = json.loads(messages[-2]["content"])["context"]["observations"]
            signature = profile_signature(facts)
            source = facts["source"]
            inspected = view.get("inspected_address", {})
            if (signature and signature == view.pop("profile_signature", None)
                    and inspected.get("target") == {"run_id": source["run_id"], "node_ref": source["node_ref"]}
                    and inspected.get("preconditions", {}).get("active_head_run_id") == source["run_id"]
                    and not any(c.get("values_withheld") for c in facts["dataset"]["columns"])):
                if (len(messages) >= 3 and messages[-3].get("role") == "user"
                        and (roles := _requested_roles(messages[-3].get("content")))):
                    packet["update_plan"] = {
                        **roles,
                        "guidance": "Use source.run_id and artifact_id. Bind all outcomes before estimation. "
                                    "Clarify ambiguity. Check saved. The estimand does not select the estimator. "
                                    "Keep method and sample. For unadjusted regression compose model.<family> "
                                    "with outcome, predictors=[treatment] and from for prior sample goals. "
                                    "Assess identification separately.",
                    }
                return [*messages[:-1], {**last, "content": json.dumps(packet, separators=(",", ":"), sort_keys=True)}]
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
        return messages[:-1]
    if view.get("playbook_id") != "two_group_two_period":
        return messages
    advice = _wire_advice(messages[:-1]) or {}
    source = advice.get("source", {})
    if (PROFILE_TOOLS <= offered
            and advice.get("playbook_id") == view["playbook_id"] and source
            and view.get("inspected_address", {}).get("target") ==
                {"run_id": source.get("run_id"), "node_ref": source.get("node_ref")}):
        return messages
    return messages[:-1]


def _last_receipt(repository, session_id):
    from .session import EntryRef

    branch = repository.get_branch(session_id, payload_entry_types=frozenset())
    for entry in reversed(branch):
        if entry.session_id == session_id and entry.entry_type == _DELIVERY:
            return repository.get_entry(EntryRef(session_id, entry.entry_id)).payload
    return {}


def acknowledge_design_delivery(messages):
    """Called only after HTTP 2xx with the final outbound message list."""
    observer = _observer.get()
    if observer is None:
        return
    repository, session_id, request_id = observer
    advice = _wire_advice(messages)
    fit_ref = None
    if advice and advice.get("playbook_id") == "two_group_two_period":
        for message in reversed(messages):
            if message.get("role") == "system" and message.get("name") == "workbench_fit_contract":
                view = json.loads(message["content"])["observations"]
                if advice["playbook_id"] == view.get("playbook_id"):
                    fit_ref = view.get("fit_ref")
                break
    try:
        if advice is None and not _last_receipt(repository, session_id).get("advice"):
            return
        repository.append(session_id, _DELIVERY, {
            "request_id": request_id, "advice": advice,
            "advice_sha256": sha256_canonical(advice) if advice is not None else None,
            **({"fit_ref": fit_ref} if fit_ref else {}),
        })
    except Exception as exc:
        raise RuntimeError("Cannot record the accepted request's design advice") from exc


def delivered_design_advice(repository, session_id, *, source):
    """Resolve only the latest acknowledged request on this branch for this source."""
    if not isinstance(source, dict):
        return None
    receipt = _last_receipt(repository, session_id)
    advice = receipt.get("advice")
    if not isinstance(advice, dict) or receipt.get("advice_sha256") != sha256_canonical(advice):
        return None
    bound = advice.get("source", {})
    keys = ("run_id", "artifact_id", "sha256", "node_ref") if "node_ref" in source else ("run_id", "artifact_id", "sha256")
    if not all(source.get(key) and source[key] == bound.get(key) for key in keys):
        return None
    return receipt


def focused_fit_recovery(repository, session_id, command_id, question):
    """Bridge a transport-acknowledged fit and the gate's immediate repair of a text-only answer."""
    from itertools import islice
    from .session import EntryRef

    if not question or not command_id:
        return False
    branch = repository.get_branch(session_id, payload_entry_types=frozenset())
    recent = list(islice((entry for entry in reversed(branch) if entry.entry_type != "turn_state"), 3))
    if (len(recent) != 3 or any(entry.session_id != session_id for entry in recent)
            or [entry.entry_type for entry in recent] != ["custom_message", "message", _DELIVERY]):
        return False
    correction, candidate, _ = recent
    identity = correction.idempotency or {}
    if (identity.get("key") != command_id
            or identity.get("stage") != "completion_recovery:" + candidate.entry_id):
        return False
    repair = repository.get_entry(EntryRef(session_id, correction.entry_id)).payload
    answer = repository.get_entry(EntryRef(session_id, candidate.entry_id)).payload
    check = answer.get("completion_check") or {}
    return (repair.get("message_type") == "completion_recovery" and repair.get("model_role") == "user"
            and repair.get("name") == "workbench_completion_recovery"
            and repair.get("candidate_entry_id") == candidate.entry_id
            and repair.get("command_id") == command_id == answer.get("command_id")
            and answer.get("role") == "assistant" and answer.get("stop_reason") == "stop"
            and not answer.get("tool_calls") and not answer.get("error")
            and check.get("status") == "partial" and check.get("scope") == "question"
            and check.get("recovery_scope") == "focused_evidence"
            and check.get("recovery_action") == "inspect_and_repair"
            and check.get("recovery_question_sha256") == sha256_canonical(question)
            and check.get("missing") == ["question:fit_source_and_design"])
