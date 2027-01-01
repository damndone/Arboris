import { describe, expect, it, vi } from "vitest";
import { generateReport, ReportGenerationError, saveAiReport } from "./reportClient";

describe("generateReport project scope", () => {
  it("names the project whose data-sharing policy governs the send", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ text: "ok" }) });
    vi.stubGlobal("fetch", fetchMock);
    const input = { facts: [], scope: { run_id: "run-1", node_count: 1, node_keys: [] }, fingerprints: [] };
    await generateReport({ ...input, projectRoot: "/proj" });
    await generateReport(input);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).project_root).toBe("/proj");
    expect("project_root" in JSON.parse(fetchMock.mock.calls[1][1].body)).toBe(false);
    vi.unstubAllGlobals();
  });
});

describe("generateReport error boundary", () => {
  it("aborts a network request that outlives the server Report deadline", async () => {
    const fetchMock = vi.fn((_url: unknown, init?: RequestInit) => new Promise<Response>((_resolve, reject) => {
      const fallback = globalThis.setTimeout(() => reject(new Error("fetch was never aborted")), 50);
      init?.signal?.addEventListener("abort", () => {
        globalThis.clearTimeout(fallback);
        reject(new DOMException("aborted", "AbortError"));
      }, { once: true });
    }));
    vi.stubGlobal("fetch", fetchMock);

    const rejection = generateReport({
      facts: [],
      scope: { run_id: "run-1", node_count: 1, node_keys: [] },
      fingerprints: [],
      figures: [],
      instruction: "Write a report",
      clientTimeoutMs: 5,
    } as Parameters<typeof generateReport>[0] & { clientTimeoutMs: number });

    await expect(rejection).rejects.toMatchObject({
      name: "ReportGenerationError",
      code: "LLM_REPORT_CLIENT_TIMEOUT",
    } satisfies Partial<ReportGenerationError>);
    expect(fetchMock.mock.calls[0]?.[1]?.signal).toBeInstanceOf(AbortSignal);
    vi.unstubAllGlobals();
  });

  it("lets the user stop waiting for a draft", async () => {
    vi.stubGlobal("fetch", vi.fn((_url: string, init: RequestInit) => new Promise((_resolve, reject) => {
      init.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
    })));
    const request = new AbortController();
    const rejection = generateReport({
      facts: [],
      scope: { run_id: "run-1", node_count: 1, node_keys: [] },
      fingerprints: [],
      signal: request.signal,
    });
    request.abort();
    await expect(rejection).rejects.toMatchObject({ code: "LLM_REPORT_STOPPED" });
    vi.unstubAllGlobals();
  });

  it("preserves structured contract violations in the user-visible error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false,
      status: 502,
      json: async () => ({
        error: {
          code: "LLM_RESPONSE_CONTRACT_INVALID",
          message: "The report did not satisfy the evidence contract.",
          details: {
            retry_attempted: true,
            retry_count: 1,
            violations: [
              {
                code: "missing_figure",
                message: "missing figure marker coef_plot",
                subject: "coef_plot",
              },
            ],
            report_quality: {
              status: "needs_revision",
              missing_sections: ["Diagnostics and robustness"],
            },
          },
        },
      }),
    }));

    const rejection = generateReport({
      facts: [],
      scope: { run_id: "run-1", node_count: 1, node_keys: [] },
      fingerprints: [],
      figures: [],
      instruction: "Write a report",
    });

    await expect(rejection).rejects.toMatchObject({
      name: "ReportGenerationError",
      code: "LLM_RESPONSE_CONTRACT_INVALID",
      details: {
        retry_attempted: true,
        violations: [expect.objectContaining({ code: "missing_figure" })],
      },
    } satisfies Partial<ReportGenerationError>);

    await expect(rejection).rejects.toThrow(/missing figure marker coef_plot/);
    vi.unstubAllGlobals();
  });

  it("shows string violations returned by the API instead of hiding the cause", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false,
      status: 502,
      json: async () => ({
        error: {
          code: "LLM_RESPONSE_CONTRACT_INVALID",
          message: "The report did not satisfy the evidence contract.",
          details: {
            retry_attempted: true,
            violations: ["missing section: Diagnostics and robustness"],
          },
        },
      }),
    }));

    await expect(generateReport({
      facts: [],
      scope: { run_id: "run-1", node_count: 1, node_keys: [] },
      fingerprints: [],
      figures: [],
      instruction: "Write a report",
    })).rejects.toThrow(/missing section: Diagnostics and robustness/);

    vi.unstubAllGlobals();
  });

  it("returns server-derived report metadata after a successful save", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        schema_version: "workbench-ai-report/v1",
        record: {
          fact_snapshot_hash: "hash-from-server",
          artifact_ids: ["ai_report_rpt_abc"],
          validation_status: "exportable",
        },
      }),
    }));

    await expect(saveAiReport({
      projectRoot: "/tmp/project",
      runId: "run-1",
      record: { id: "rpt_abc", text: "# Report" },
    })).resolves.toEqual({
      fact_snapshot_hash: "hash-from-server",
      artifact_ids: ["ai_report_rpt_abc"],
      validation_status: "exportable",
    });

    vi.unstubAllGlobals();
  });
});
