"""Read the verification a person sees beneath the latest reply, as the session view projects it."""

from workbench.agent.completion import claims_completion, verification_view


def latest_reply_view(repository, session_id):
    payloads = [entry.payload for entry in repository.get_branch(session_id)
                if entry.entry_type in {"message", "analysis_candidate"} and entry.payload.get("role") == "assistant"]
    payload = payloads[-1]
    return verification_view(payload.get("completion_check"), claimed=claims_completion(payload["content"]),
                              evidence_changed=bool(payload.get("evidence_changed")))


def unverified(repository, session_id):
    view = latest_reply_view(repository, session_id)
    assert view is not None and view["status"] == "unverified", view
    return " ".join(view["unverified"])
