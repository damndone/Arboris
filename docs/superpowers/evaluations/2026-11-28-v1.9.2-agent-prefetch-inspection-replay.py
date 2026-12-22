"""Audit recorded plan and immediate detail calls without contacting a provider."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from workbench.egress import REQUEST_RESULT_REF, egress_project, policy_path
from workbench.llm.client import _chat_request_payload
from workbench.llm.config import LLMConfig


def tool_calls(row):
    calls = {}
    for line in row["response_raw"].splitlines():
        if not line.startswith("data: {"):
            continue
        for choice in json.loads(line[6:]).get("choices", []):
            for call in choice.get("delta", {}).get("tool_calls", []):
                name, args = calls.get(call["index"], ("", ""))
                part = call.get("function", {})
                calls[call["index"]] = name + part.get("name", ""), args + part.get("arguments", "")
    return [(name, json.loads(args)) for name, args in calls.values()]


def compare(rows, index, reference):
    original = rows[index]["request"]
    summary = next(m for m in reversed(original["messages"]) if m["role"] == "tool"
                   and json.loads(m["content"]).get("result_ref") == reference)
    call_id = summary["tool_call_id"]
    full = next(m for m in rows[index + 1]["request"]["messages"]
                if m.get("tool_call_id") == call_id)
    if "result_ref" in json.loads(full["content"]):
        raise ValueError("The selected expansion was not delivered")
    messages = [{**full, REQUEST_RESULT_REF: reference} if m is summary else m for m in original["messages"]]
    config = LLMConfig("https://integrate.api.nvidia.com/v1", "offline", original["model"],
                       provider_id="nvidia", reasoning_efforts=("high",))
    body = _chat_request_payload(messages, config, original["tools"],
                                 model_config={"reasoning_effort": original["reasoning_effort"]}, stream=True)
    projected = next(m["content"] for m in body["messages"] if m.get("tool_call_id") == call_id)
    data = json.loads(projected)
    output = data["output"]
    return {"request": index + 1, "old_summary_bytes": len(summary["content"].encode()),
            "expanded_bytes": len(full["content"].encode()), "preview_bytes": len(projected.encode()),
            "preview_sha256": sha256(projected.encode()).hexdigest(),
            "same_reference": data["result_ref"] == reference,
            "source": {k: output[k] for k in ("op_node_id", "context_version", "owner_resolution") if k in output},
            "result_checks": [c.get("check_id") for c in output.get("result_summary", {}).get("checks", [])],
            "contract": output.get("contract", {})}


def audit(path):
    rows = [json.loads(line) for line in path.open()]
    actions, comparisons = [], []
    response_digests = 0
    for index, row in enumerate(rows):
        raw = httpx.Request("POST", "https://offline.invalid", json=row["request"]).content
        if sha256(raw).hexdigest() != row["request_sha256"] or len(raw) != row["request_bytes"]:
            raise ValueError(f"request {index + 1} body identity changed")
        if row.get("response_sha256"):
            if sha256(row["response_raw"].encode()).hexdigest() != row["response_sha256"]:
                raise ValueError(f"response {index + 1} body identity changed")
            response_digests += 1
        calls = tool_calls(row)
        names = [name for name, _ in calls]
        actions.append({"request": index + 1, "response_tools": names, "status": row["status"]})
        for name, args in calls:
            if name == "inspect_request_details" and index + 1 < len(rows):
                for ref in args.get("references", []):
                    comparisons.append(compare(rows, index, ref))
    first = next((a["request"] for a in actions if "update_plan" in a["response_tools"]), None)
    return {"tape_sha256": sha256(path.read_bytes()).hexdigest(), "requests": len(rows), "response_digests_verified": response_digests,
            "before_first_plan_call": first - 1 if first else None, "timeline": actions,
            "detail_comparisons": comparisons}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--project", type=Path, help="source project whose egress policy applies")
    args = parser.parse_args()
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        if args.project and policy_path(args.project).is_file():
            policy_path(root).parent.mkdir(parents=True, exist_ok=True)
            policy_path(root).write_bytes(policy_path(args.project).read_bytes())
        with egress_project(root):
            print(json.dumps(audit(args.tape), ensure_ascii=False, indent=2))
