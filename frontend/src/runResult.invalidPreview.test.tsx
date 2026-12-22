import { jsonResponse, runResponse } from "./apiFixtures";
import "@testing-library/jest-dom/vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { RunResultView } from "./runResult";

import { LogsPanel } from "./workbench/panels/LogsPanel";

const originalSource = globalThis.EventSource;
let source: Events;

class Events extends EventTarget {
  constructor() {
    super();
    source = this;
  }
  close = vi.fn();
  onerror?: () => void;
  send(event: string, status: string, message: string) {
    const data = JSON.stringify({ run_id: "shared", step: "cleaning", event, status, message });
    this.dispatchEvent(new MessageEvent(event, { data }));
  }
}

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>;
const originalFetch = globalThis.fetch;

beforeEach(() => {
  fetchMock = vi.fn<typeof fetch>();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  // Restore only fetch — vi.unstubAllGlobals() would also wipe the
  // ResizeObserver stub installed once in vitest.setup.ts (needed by React Flow).
  globalThis.fetch = originalFetch;
  globalThis.EventSource = originalSource;
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

const view = (projectRoot: string) => <RunResultView projectRoot={projectRoot} runId="shared" onError={vi.fn()}/>;
const detail = (status: string, y: string) => jsonResponse({
  run_id: "shared", status, y, artifact_counts: { report: 1 }, errors: { issues: [] }, lineage: [],
});
const artifacts = (url: unknown) => /\/(artifacts|figures)\?/.test(String(url));

test("switching projects isolates late terminal replies even when run ids match", async () => {
  vi.stubGlobal("EventSource", Events);
  let release!: (response: Response) => void;
  const pending = new Promise<Response>(resolve => { release = resolve; });
  let started = false;
  fetchMock.mockImplementation(async url => {
    if (artifacts(url)) return jsonResponse({ groups: [] });
    if (String(url).includes("project_root=second")) return detail("completed", "second-owner");
    if (started) return pending;
    started = true;
    return detail("running", "first-owner");
  });
  const { rerender } = render(view("first"));
  await screen.findByLabelText("run progress");
  await act(async () => source.send("workflow_completed", "completed", "done"));
  rerender(view("second"));
  await screen.findByText("second-owner");
  await act(async () => release(detail("completed", "stale-owner")));
  expect(screen.queryByText("stale-owner")).not.toBeInTheDocument();
  expect(screen.getByText("second-owner")).toBeInTheDocument();
});

test.each(["disconnect", "early terminal"])("refetches the durable state on %s", async cause => {
  vi.stubGlobal("EventSource", Events);
  const states = ["queued", "running", "PERSISTENCE_INCOMPLETE"];
  fetchMock.mockImplementation(async url => artifacts(url)
    ? jsonResponse({ groups: [] })
    : detail(states.shift() ?? "PERSISTENCE_INCOMPLETE", "awaiting"));
  render(view("one"));
  await screen.findByLabelText("run progress");
  await act(async () => source.send("step_start", "running", "load"));
  expect(screen.getByText("Cleaning").closest("li")).toHaveClass("running");
  await act(async () => {
    if (cause === "disconnect") source.onerror?.();
    else source.send("workflow_completed", "completed", "done");
  });
  await waitFor(() => expect(screen.queryByLabelText("run progress")).not.toBeInTheDocument(), { timeout: 2000 });
  expect(states).toEqual([]);
  expect(screen.getByText("Report unavailable")).toBeDisabled();
  expect(screen.queryByText("Open in new tab")).toBeNull();
  expect(fetchMock.mock.calls.filter(([url]) => artifacts(url))).toHaveLength(0);
});

test("logs cannot follow an id into another project", async () => {
  vi.stubGlobal("EventSource", Events);
  const logs = (projectRoot: string) => <LogsPanel projectRoot={projectRoot} runId="shared"/>;
  const { rerender } = render(logs("first"));
  await act(async () => source.send("workflow_completed", "completed", "first-data"));
  await screen.findByText(/first-data/);
  rerender(logs("second"));
  expect(screen.queryByText(/first-data/)).toBeNull();
  expect(screen.getByText(/Waiting for events/)).toBeInTheDocument();
});

test("renders error state when diagnostic_summary_preview is malformed", async () => {
  const malformedDetail = runResponse("run-x", {
    started_at: "2026-05-12T00:00:00+00:00",
    diagnostic_summary_preview: {
      available: true,
      preview_contract_version: "1.0",
      source_schema_version: "diagnostic_summary.v1",
      preview_status: 42,
      run_lifecycle_status: "completed",
      trust_label: "ready_to_interpret",
      primary_reasons: [],
    },
  });

  fetchMock.mockImplementation((url) => {
    const u = String(url);
    if (u.includes("/runs/run-x") && !u.includes("/artifacts")) {
      return Promise.resolve(jsonResponse(malformedDetail));
    }
    if (u.includes("/artifacts")) {
      return Promise.resolve(jsonResponse({ groups: [] }));
    }
    return Promise.resolve(jsonResponse({}));
  });

  render(
    <RunResultView
      projectRoot="/tmp/test"
      runId="run-x"
      onError={() => {}}
    />,
  );

  await waitFor(() => {
    expect(screen.getByText(/Invalid diagnostic data/i)).toBeInTheDocument();
  });

  // Legacy fallback ("Trust preview unavailable" / contract_warnings) must NOT render
  // simultaneously with the validation error — that was the V1.3.2-code-review-found bug.
  expect(screen.queryByText(/diagnostic summary could not be loaded/i)).not.toBeInTheDocument();
});
