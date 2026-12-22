import { apiUrl, draftUrl, jsonInit, readResponse, type PipelineDraftResponse } from "./api";
import type { Schema } from "./apiTypes";
import type { HeadSetResponse } from "./lineage/api/graphViewTypes";
import type { ManualRerunPatch } from "./lineage/detail/sections/manualRerunPatch";
// ── v1.6.8 — graph-native genesis (uploads / genesis draft / node patch / project forest) ──

export type UploadResult = Schema<"UploadStored">;

/** Upload a dataset file standalone (POST /uploads, multipart form).
 *  Content-addressable: the server stores by sha256 so genesis draft chains
 *  fully rehydrate after reload. */
export async function uploadDataset(
  projectRoot: string,
  file: File,
): Promise<UploadResult> {
  const form = new FormData();
  form.append("project_root", projectRoot);
  form.append("file", file);
  const response = await fetch(apiUrl("/uploads"), {
    method: "POST",
    body: form,
  });
  return readResponse<UploadResult>(response);
}

export type PipelineDraftGenesisRequest = Schema<"PipelineDraftGenesisRequest">;

/** Create a parentless genesis draft chain (source → table → model). */
export async function createGenesisDraft(
  projectRoot: string,
  body: PipelineDraftGenesisRequest,
): Promise<PipelineDraftResponse> {
  const response = await fetch(draftUrl(projectRoot, "/pipeline-drafts/genesis"), jsonInit("POST", body));
  return readResponse<PipelineDraftResponse>(response);
}

export type DraftNodePatchRequest = Schema<"DraftNodePatchRequest">;

/** Configure one genesis draft node in place (PATCH .../nodes/{nodeId}).
 *  `columns` applies to table nodes only. */
export async function patchDraftNode(
  projectRoot: string,
  draftId: string,
  nodeId: string,
  body: DraftNodePatchRequest,
): Promise<PipelineDraftResponse> {
  const response = await fetch(
    draftUrl(
      projectRoot,
      `/pipeline-drafts/${encodeURIComponent(draftId)}/nodes/${encodeURIComponent(nodeId)}`,
    ),
    jsonInit("PATCH", body),
  );
  return readResponse<PipelineDraftResponse>(response);
}

/** Fetch the project-level forest (GET /graph — union of all family
 *  head-sets; empty forest for zero-run projects). Body shape is parity with
 *  the per-run headset view, so it feeds the same adaptHeadSet. */
export async function fetchProjectForest(
  projectRoot: string,
): Promise<HeadSetResponse> {
  const response = await fetch(
    apiUrl(`/graph?project_root=${encodeURIComponent(projectRoot)}`),
  );
  return readResponse<HeadSetResponse>(response);
}

// ── v1.6.1 — head-set (cross-run forest) graph + node rerun ──

/** Fetch the family head-set (union DAG across the rerun forest). */
export async function getRunGraphHeadSet(
  projectRoot: string,
  runId: string,
): Promise<HeadSetResponse> {
  const url = apiUrl(
    `/runs/${encodeURIComponent(runId)}/graph?project_root=${encodeURIComponent(
      projectRoot,
    )}&view=headset`,
  );
  const response = await fetch(url);
  return readResponse<HeadSetResponse>(response);
}

export interface NodeWriteOperationRequestV1 {
  request_id: string;
  operation: "rerun";
  context_version: "node-operation-context/v1";
  context_fingerprint: string;
  owner_run_id: string;
  op_node_id: string;
  node_hash: string;
  forest_node_key: string;
  owner_resolution: string;
  active_head_run_id: string | null;
  op_overrides: Record<string, unknown>;
  manual_patch?: ManualRerunPatch;
  rerun_reason?: string;
}

export type RerunResponseV1 = Schema<"RerunSubmitted">;

export interface LegacyRerunFromNodeArgs {
  fromNode: string;
  opOverrides: Record<string, unknown>;
  rerunReason?: string;
}

function isNodeWriteOperationRequestV1(
  args: LegacyRerunFromNodeArgs | NodeWriteOperationRequestV1,
): args is NodeWriteOperationRequestV1 {
  return (
    "operation" in args &&
    args.operation === "rerun" &&
    "context_version" in args &&
    args.context_version === "node-operation-context/v1"
  );
}

/** Create a child run by editing one node's operation (POST /runs/{id}/rerun).
 *  Legacy callers may still pass `fromNode`; context-driven callers submit the
 *  validated NodeOperationContext write target. */
export async function rerunFromNode(
  projectRoot: string,
  runId: string,
  args: LegacyRerunFromNodeArgs | NodeWriteOperationRequestV1,
): Promise<RerunResponseV1> {
  const url = apiUrl(
    `/runs/${encodeURIComponent(runId)}/rerun?project_root=${encodeURIComponent(projectRoot)}`,
  );
  const body = isNodeWriteOperationRequestV1(args)
    ? {
        ...args,
        from_node: args.op_node_id,
        rerun_reason: args.rerun_reason ?? "manual_override",
      }
    : {
        from_node: args.fromNode,
        op_overrides: args.opOverrides,
        rerun_reason: args.rerunReason ?? "manual_override",
      };
  const response = await fetch(url, jsonInit("POST", body));
  return readResponse<RerunResponseV1>(response);
}

const terminalStatuses = [
  "completed", "blocked", "failed", "interrupted", "partial", "cancelled", "PERSISTENCE_INCOMPLETE",
] as const;

export function isRunTerminal(status: unknown): boolean {
  return terminalStatuses.some(value => value === status);
}

export function isRunPublished(status: unknown): boolean {
  return isRunTerminal(status) && status !== "PERSISTENCE_INCOMPLETE";
}

export type RunProgressEvent = {
  event: "step_start" | "step_complete" | "step_blocked" | `workflow_${typeof terminalStatuses[number]}`;
  run_id: string;
  sequence: number;
  timestamp: string;
  step: string | null;
  message: string;
  status: string | null;
};

export type RunProgressCallbacks = {
  onProgress?: (event: RunProgressEvent) => void;
  onStepStart?: (step: string, msg: string) => void;
  onStepComplete?: (step: string, msg: string) => void;
  onStepBlocked?: (step: string, msg: string) => void;
  onTerminal?: (status: string, msg: string) => void;
  onError?: (err: Error) => void;
};

export function connectRunEvents(
  projectRoot: string,
  runId: string,
  callbacks: RunProgressCallbacks,
): () => void {
  const url = apiUrl(
    `/runs/${encodeURIComponent(runId)}/events?project_root=${encodeURIComponent(projectRoot)}`,
  );
  const source = new EventSource(url);

  let closed = false;
  let sequence = -1;
  const close = () => {
    if (!closed) {
      closed = true;
      source.close();
    }
  };
  const listen = (name: RunProgressEvent["event"], receive: (data: RunProgressEvent) => void) => {
    source.addEventListener(name, (e: MessageEvent) => {
      if (closed) return;
      let data: RunProgressEvent;
      try {
        data = JSON.parse(e.data);
        if (data.event !== name || (data.run_id != null && data.run_id !== runId)
          || (name.startsWith("workflow_") && name !== "workflow_" + data.status)) {
          throw new Error("Workflow event identity mismatch");
        }
      } catch {
        close();
        callbacks.onError?.(new Error("Invalid workflow event"));
        return;
      }
      if (Number.isInteger(data.sequence)) {
        if (data.sequence <= sequence) return;
        sequence = data.sequence;
      }
      callbacks.onProgress?.(data);
      receive(data);
    });
  };
  listen("step_start", data => callbacks.onStepStart?.(data.step ?? "", data.message));
  listen("step_complete", data => callbacks.onStepComplete?.(data.step ?? "", data.message));
  listen("step_blocked", data => callbacks.onStepBlocked?.(data.step ?? "", data.message));
  for (const status of terminalStatuses) {
    listen(`workflow_${status}`, data => {
      close();
      callbacks.onTerminal?.(status, data.message);
    });
  }
  source.onerror = () => {
    if (!closed) callbacks.onError?.(new Error("SSE connection error"));
  };
  return close;
}
