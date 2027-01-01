import { jsonResponse, runResponse } from "./apiFixtures";
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    if (url.includes("/artifacts")) {
      return Promise.resolve(jsonResponse({ groups: [] }));
    }
    return Promise.resolve(jsonResponse(runResponse("run-direct", { model_results: [] })));
  }));
  localStorage.clear();
    // This suite retains the classic-shell compatibility contract.
    localStorage.setItem("workbench:workspace", "classic");
  document.body.innerHTML = '<div id="root"></div>';
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.body.innerHTML = "";
  window.history.pushState(null, "", "/");
});

test("browser entrypoint honors direct /runs/:runId URLs", async () => {
  window.history.pushState(
    null,
    "",
    "/runs/run-direct?project_root=/tmp/demo",
  );

  await act(async () => {
    await import("./main");
  });

  // v1.6.8 route inversion: /runs/:id (without tab=overview) redirects into
  // the project graph home; the Workbench tab reflects the active route.
  await waitFor(() => {
    expect(screen.getByTestId("project-graph-route")).toBeInTheDocument();
  });
  expect(document.querySelector(".workbench-shell--workspace")).not.toBeNull();
});


test("a standalone server opens project creation and settings without sending Agent requests", async () => {
  const calls: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    calls.push(url);
    return new Response("{}", { headers: { "X-Workbench-Agent": "disabled" } });
  }));
  await act(async () => { await import("./main"); });
  expect(await screen.findByRole("button", { name: "New project" })).toBeEnabled();
  expect(screen.queryByLabelText("Message the Agent")).toBeNull();
  await act(async () => { screen.getByRole("button", { name: "Settings" }).click(); });
  expect(await screen.findByRole("button", { name: /^Appearance/ })).toBeEnabled();
  expect(screen.queryByRole("button", { name: /^LLM providers/ })).toBeNull();
  expect(calls).toContain("/api/health");
  expect(calls.filter(url => /\/(agent|llm)\//.test(url))).toEqual([]);
});
