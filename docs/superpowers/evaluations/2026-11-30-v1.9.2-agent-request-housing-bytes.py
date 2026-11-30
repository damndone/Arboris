"""Account for the recorded housing HTTP bodies and SSE usage, without emitting message text."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

import httpx


TAPE = "4692266febdb7c552080904311844aacc3839ced3a69a5a432c87dc2e5ee6abf"


def wire(value):
    return httpx.Request("POST", "https://offline.invalid", json=value).content


def ledger(path):
    tape_digest = sha256()
    previous, initial, tools = [], [], None
    totals = Counter()
    rows = []
    with path.open("rb") as stream:
        for ordinal, line in enumerate(stream, 1):
            tape_digest.update(line)
            record = json.loads(line)
            body, raw = record["request"], record["response_raw"]
            encoded = wire(body)
            assert record["status"] == 200 and len(encoded) == record["request_bytes"]
            assert sha256(encoded).hexdigest() == record["request_sha256"]
            assert sha256(raw.encode()).hexdigest() == record["response_sha256"]
            usage, = [event["usage"] for line in raw.splitlines()
                      if line.startswith("data: {") and (event := json.loads(line[6:])).get("usage")]
            assert usage == record["usage"]
            messages = body["messages"]
            if ordinal == 1:
                initial, tools = messages, body["tools"]
            assert messages[:len(initial)] == initial and body["tools"] == tools

            parts = Counter(tools=len(wire(tools)))
            for i, message in enumerate(messages):
                size = len(wire(message))
                if i < len(initial):
                    category = message.get("name", "original_question")
                elif message["role"] == "tool":
                    payload = json.loads(message["content"])
                    if payload.get("result_ref"):
                        category = "referenced_receipts"
                    elif payload.get("ok") is False:
                        category = "tool_refusals"
                    else:
                        category = "other_tool_receipts"
                elif message["role"] == "assistant":
                    category = "assistant_history"
                    if "reasoning_content" in message:
                        public = {k: v for k, v in message.items() if k != "reasoning_content"}
                        reasoning_size = size - len(wire(public))
                        parts["assistant_reasoning_field"] += reasoning_size
                        size -= reasoning_size
                else:
                    category = "later_system_and_continuation"
                parts[category] += size
            parts["wire_envelope_and_delimiters"] = len(encoded) - sum(parts.values())
            prefix = 0
            for left, right in zip(previous, messages):
                if left != right:
                    break
                prefix += 1
            rows.append(dict(request=ordinal, bytes=len(encoded), previous_messages=len(previous),
                             common_messages=prefix, prompt=usage["prompt_tokens"],
                             cached=usage["prompt_tokens_details"]["cached_tokens"],
                             generated=usage["completion_tokens"],
                             reasoning_output=usage["completion_tokens_details"]["reasoning_tokens"],
                             parts=dict(parts)))
            totals.update(parts)
            previous = messages
    assert tape_digest.hexdigest() == TAPE
    assert len(rows) == 16 and sum(totals.values()) == sum(row["bytes"] for row in rows)
    return {"tape_sha256": TAPE, "rows": rows, "total_bytes_by_part": dict(totals)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    print(json.dumps(ledger(parser.parse_args().tape), indent=2))
