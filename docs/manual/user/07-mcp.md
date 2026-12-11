# Preview research from a local MCP host

Arboris offers research design previews over [MCP stdio](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports). Each connection is scoped to one local project and dataset at startup. Use a trusted local host. The host sees the tool schemas, your input, the generated request ID, operation names, step IDs and review status. A connected host may have its own data sharing policy.

## Connect

From the checkout, choose an existing run and its registered dataset. Use the exact IDs from the selected run. For a cleaned dataset the node is typically `stage:cleaned` and the artifact is `cleaned_dataset`.

```sh
export PYTHONPATH="$PWD/backend"
scope=(--project-root "$PROJECT_ROOT" --run-id "$RUN_ID" --node-id stage:cleaned --artifact-id cleaned_dataset)
.venv/bin/python -P -m workbench.mcp_client "${scope[@]}" list
```

Set `PROJECT_ROOT` to an absolute project path and `RUN_ID` to the run ID before running the commands. For a separate MCP host, use the checkout's absolute `.venv/bin/python` as the executable and the absolute `backend` directory as its `PYTHONPATH`. Pass `-P`, `-m`, `workbench.mcp_server` and the same four scope flags and values as separate arguments. The [initialization handshake](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) advertises tools. No HTTP listener or API key is needed.

## Review

1. Find the design in [tools/list](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) and supply its declared fields. For the local command, save just the tool arguments in `intent.json`.
2. Run `.venv/bin/python -P -m workbench.mcp_client "${scope[@]}" preview < intent.json`. This registers a pending proposal in the project. It does not run the analysis.
3. In the selected dataset's **Analyze → Research** view, enter the returned request ID. Review the data, assumptions, operations and risks before deciding whether to confirm.
4. A host keeping the same connection open can call `arboris_status` with that request ID. A fresh connection cannot inspect another connection's IDs. The one-shot command closes its connection on exit.

The server does not expose an approval or execution tool. Read results inside Workbench. The MCP response omits dataset contents, numerical results, paths and confirmation credentials.

## Python client

```python
import json
import os
from pathlib import Path
from workbench.mcp_client import connect

intent = json.loads(Path("intent.json").read_text())
with connect(os.environ["PROJECT_ROOT"], os.environ["RUN_ID"], "stage:cleaned", "cleaned_dataset") as client:
    result = client.call_tool("arboris_preview_" + intent["design"], intent)
    if result["isError"]:
        raise ValueError(result["content"][0]["text"])
    request_id = result["structuredContent"]["request_id"]
    print(request_id)
    input("Review in Workbench, then press Enter.")
    print(client.call_tool("arboris_status", {"request_id": request_id}))
```

This client launches the bundled Arboris server. For a local integration that already owns connected binary streams, `MCPClient(reader, writer)` supports synchronous tool discovery and calls. It does not run arbitrary server commands.
