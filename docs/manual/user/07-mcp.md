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
3. In the selected dataset's **Add step → Research** view, enter the returned request ID. Review the data, assumptions, operations and risks before deciding whether to confirm.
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

## Research designs

Choose **Add step → Research** on a dataset to work without a model. An external agent uses the same design and field names. For example, on a repeated cross-section with two cities and two periods, use the following input with `arboris_preview_difference_in_differences`.

```json
{
  "design": "difference_in_differences",
  "outcome": "deposits",
  "group": "city",
  "time": "period",
  "treated_group": "A",
  "post_period": "after"
}
```

Choose the treatment and timing yourself. Use numbers for numerical levels. Omit `control_group` and `pre_period` only when each has a unique alternative on the common complete sample. Review both bindings and excluded rows before confirmation. The result shows the four cell means, treated and control changes, their difference and evidence references. Below the modeling minimum it remains descriptive. Otherwise the interaction coefficient must agree with the contrast on the same observations. The displayed OLS standard error uses the unadjusted covariance. Two periods cannot test parallel trends. Repeated measurements or group-level shocks require further inference choices.

For independent groups, `compare_means` binds `outcome` and `group`. For an existing IV fit, `iv_first_stage` binds a `model_ref` in this run. For a 0/1 outcome, `compare_binary_specs` takes `outcome` and an array of `predictors`. Review the saved step outputs for these designs. The built-in Agent can submit the same object as `intent` alongside `source` with the inspected `run_id` and `node_ref` in a single `run_operation` call. The usual permissions, plan checks and confirmations still apply.

### Estimate a treatment effect

Select **Estimate a treatment effect** in the research form or call `arboris_preview_treatment_effect`. Replace these column names with the ones you verified in the selected dataset.

```json
{"design":"treatment_effect","treatment":"arm","outcome":"score","covariates":["age"],"estimand":"ATT","method":"aipw"}
```

Choose the target population explicitly (`ATE` for everyone, `ATT` for treated units, `ATC` for controls). Choose the adjustment variables and estimator before submitting. Complete observations must include both 0 and 1 in the treatment column. Review the sample exclusions, overlap and identification assumptions before interpreting the estimate. The data alone cannot establish that all confounders were measured.

The `ipw` and `aipw` methods use influence-function standard errors. The `ra` method requests 500 bootstrap draws. Use the full operation for custom settings. Confirm in Workbench to see the estimate, inference method and evidence references. The connected host receives the review status only.
