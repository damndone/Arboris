import {
  clickButton, clickByTestId, expectButton, expectContent, expectDisabledButton, expectNoTestId, expectNoText,
  expectTestId, expectText, findButton, findByTestId, getButton, getByTestId, queryByTestId,
} from "../fixtures/testControls";
import { AgentAvailability } from "../workbench/featureFlags";
import { ReportReviewPanel } from "./ReportReviewPanel";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { makeOwnerResolutionSeedFixture } from "../lineage/api/nodeOperationContext";
import { loadAiActivity } from "../aiActivity/aiActivityLog";
import { AgentSurfaceContext, type AgentSurfaceContextValue } from "../workbench/agent/AgentSurfaceContext";
import { ReportGenerationError } from "./reportClient";
import { ReportView as ProductionReportView, ReportViewContent } from "./ReportView";
import { ReportWorkspaceProvider } from "./ReportWorkspaceContext";

const mockForest = vi.hoisted(() => ({ current: null as unknown }));
const mockWb = vi.hoisted(() => ({ current: null as unknown }));
const mockGenerate = vi.hoisted(() => ({
  current: vi.fn() as ReturnType<typeof vi.fn>,
}));
const mockExportResultTable = vi.hoisted(() => ({
  current: vi.fn() as ReturnType<typeof vi.fn>,
}));
const mockExportReport = vi.hoisted(() => ({
  current: vi.fn() as ReturnType<typeof vi.fn>,
}));
const mockSaveAiReport = vi.hoisted(() => vi.fn());
const mockFetchAiReports = vi.hoisted(() => vi.fn());
const mockRunDetail = vi.hoisted(() => ({ current: vi.fn() }));
const mockFigureArtifacts = vi.hoisted(() => ({ groups: [] as unknown[] }));
const mockFigureContext = vi.hoisted(() => vi.fn());
const mockArtifactJson = vi.hoisted(() => vi.fn());
const mockFigureArtifactsError = vi.hoisted(() => ({ current: null as Error | null }));

vi.mock("../workbench/ForestContext", () => ({
  useForest: () => mockForest.current,
}));
vi.mock("../workbench/WorkbenchStateProvider", () => ({
  useWorkbenchOptional: () => mockWb.current,
}));
vi.mock("./reportClient", async (importOriginal) => {
  const original = await importOriginal<typeof import("./reportClient")>();
  return {
    ...original,
    generateReport: (...args: unknown[]) => mockGenerate.current(...args),
    exportReport: (...args: unknown[]) => mockExportReport.current(...args),
    exportResultTable: (...args: unknown[]) => mockExportResultTable.current(...args),
    saveAiReport: (...args: unknown[]) => mockSaveAiReport(...args),
    fetchAiReports: (...args: unknown[]) => mockFetchAiReports(...args),
  };
});
vi.mock("../api", async (importOriginal) => {
  const original = await importOriginal<typeof import("../api")>();
  return {
    ...original,
    fetchRunDetail: (...args: unknown[]) => mockRunDetail.current(...args),
    fetchRunArtifacts: () => mockFigureArtifactsError.current
      ? Promise.reject(mockFigureArtifactsError.current)
      : Promise.resolve(mockFigureArtifacts),
    fetchArtifactJson: (...args: unknown[]) => mockArtifactJson(...args),
  };
});
vi.mock("../workbench/views/figureAi", async (importOriginal) => {
  const original = await importOriginal<typeof import("../workbench/views/figureAi")>();
  return { ...original, fetchFigureAiContext: (...args: unknown[]) => mockFigureContext(...args) };
});

function ReportView({ projectRoot }: { projectRoot?: string }) {
  return (
    <ReportWorkspaceProvider projectRoot={projectRoot}>
      <ReportViewContent />
      <ReportReviewPanel />
    </ReportWorkspaceProvider>
  );
}

function seedForest() {
  const seed = makeOwnerResolutionSeedFixture();
  const model = seed.forest.nodes.find((n) => n.nodeKey === seed.sharedNodeKey)!;
  model.editableSchema = [
    { key: "covariance", kind: "select", label: "Covariance", value: "HC1" },
  ] as never;
  model.stats = { r_squared: 0.86 } as never;
  return seed;
}

function resetReportProject() {
  window.localStorage.clear();
  localStorage.setItem("workbench:workspace", "classic");
  const seed = seedForest();
  mockForest.current = { forest: seed.forest, activeRunId: "run_c", setActiveRunId: vi.fn() };
  mockWb.current = {
    state: {},
    dispatch: { setView: vi.fn(), selectByCanvasClick: vi.fn() },
  };
}

function mockCoefficientFigure() {
  mockFigureArtifacts.groups = [
    {
      artifact_type: "figure",
      items: [{ artifact_id: "coef_plot", path: "figures/coef_plot.png", artifact_type: "figure" }],
    },
  ];
  mockFigureContext.mockResolvedValue({
    figure: { artifact_id: "coef_plot", path: "figures/coef_plot.png", chart_type: "coefficient plot", sha256: null },
    source: { artifact_id: "ols_1", kind: "model", preview_json: '{"estimate":2.0}', sha256: null, path: "model_results/ols_1.json", preview_truncated: false },
  });
}

async function showProjectEvidence() {
  render(<ReportView projectRoot="/tmp/projA" />);
  fireEvent.click(await findButton("Evidence"));
}

async function generateAndWaitForReport() {
  fireEvent.click(await findButton(/generate report/i));
  await waitFor(() => expectTestId("report-body"));
}

async function waitForGeneration() {
  await waitFor(() => expect(getButton(/generate report/i)).toBeEnabled());
}

function requestGeneration() {
  clickButton(/generate report/i);
}

async function showEvidence() {
  fireEvent.click(await findButton("Evidence"));
}

async function waitForReport() {
  await waitFor(() => expectTestId("report-body"));
}

function showProject() {
  render(<ReportView projectRoot="/tmp/projA" />);
}

describe("ReportView", () => {
  beforeEach(() => {
    resetReportProject();
    mockGenerate.current = vi.fn();
    mockExportResultTable.current.mockReset();
    mockExportResultTable.current.mockResolvedValue(new Blob(["xlsx"]));
    mockExportReport.current.mockReset();
    mockExportReport.current.mockResolvedValue(new Blob(["report"]));
    mockSaveAiReport.mockReset();
    mockFetchAiReports.mockReset();
    mockFetchAiReports.mockResolvedValue([]);
    mockRunDetail.current = vi.fn().mockResolvedValue({
      model_results: [],
      post_estimation_results: [],
      prediction_evidence: null,
    });
    mockFigureArtifacts.groups = [];
    mockFigureArtifactsError.current = null;
    mockFigureContext.mockReset();
    mockArtifactJson.mockReset();
  });

  it("standalone report links keep the manual writer open even on a restored AI focus", async () => {
    mockFigureArtifacts.groups = [{ items: [{ artifact_type: "figure", artifact_id: "plot" }] }];
    render(<AgentAvailability.Provider value={false}>
      <ReportWorkspaceProvider projectRoot="/tmp/projA">
        <ProductionReportView projectRoot="/tmp/projA" focusRequest={2} />
      </ReportWorkspaceProvider>
    </AgentAvailability.Provider>);
    expect(await findButton("Write by hand")).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: "With AI" })).toBeNull();
    expect(mockGenerate.current).not.toHaveBeenCalled();
    expect(mockFetchAiReports).toHaveBeenCalled();
    expect(mockFigureContext).not.toHaveBeenCalled();
    expect(mockRunDetail.current).not.toHaveBeenCalled();
  });

  it("keeps saved model reports readable and checks their evidence offline", async () => {
    mockFetchAiReports.mockResolvedValue([{
      id: "existing", generatedAt: "2026-11-02", scope: { run_id: "run_c", node_keys: [] },
      text: "Saved results", facts: [], excluded_fact_ids: [],
    }]);
    render(<AgentAvailability.Provider value={false}>
      <ReportWorkspaceProvider projectRoot="/tmp/projA"><ReportReviewPanel /></ReportWorkspaceProvider>
    </AgentAvailability.Provider>);
    expect(await findByTestId("report-body")).toHaveTextContent("Saved results");
    await waitFor(() => expect(mockRunDetail.current).toHaveBeenCalled());
    expect(screen.queryByText(/Agent may revise/)).toBeNull();
  });

  it("routes With AI generation and revision to the journal writer with the Agent mounted", async () => {
    const sendPrompt = vi.fn();
    const agent = { sendPrompt, sessionStatus: "idle", model: "model", modelOptions: [] } as unknown as AgentSurfaceContextValue;
    mockGenerate.current
      .mockResolvedValueOnce({ text: "# Original", model: "model" })
      .mockRejectedValueOnce(new ReportGenerationError("LLM_RESPONSE_CONTRACT_INVALID", "Revision needs evidence", {
        report_quality: { status: "needs_revision", missing_sections: ["Discussion"] },
      }));
    render(<AgentSurfaceContext.Provider value={agent}>
      <ReportWorkspaceProvider projectRoot="/tmp/projA">
        <ProductionReportView projectRoot="/tmp/projA" />
        <ReportReviewPanel />
      </ReportWorkspaceProvider>
    </AgentSurfaceContext.Provider>);
    clickButton("With AI");
    await showEvidence();
    fireEvent.click(screen.getByRole("checkbox", { name: "Include fact c1" }));
    const generate = getButton("Generate report");
    await waitFor(() => expect(generate).toBeEnabled());
    expect(mockGenerate.current).not.toHaveBeenCalled();
    fireEvent.click(generate);
    await waitFor(() => expect(mockGenerate.current).toHaveBeenCalledTimes(1));
    const packet = mockGenerate.current.mock.calls[0][0];
    expect(packet).toMatchObject({
      reportStandard: "journal_full_v1", projectRoot: "/tmp/projA", scope: { run_id: "run_c" }, excludedFactIds: ["c1"],
    });
    expect(packet.facts.map((fact: { id: string }) => fact.id)).toEqual(["c2"]);
    const revision = await screen.findByRole("textbox", { name: "Report revision instruction" });
    fireEvent.change(revision, { target: { value: "Clarify the design limits" } });
    clickButton("Revise draft");
    expect(await screen.findByRole("alert")).toHaveTextContent("Missing sections: Discussion");
    expect(mockGenerate.current.mock.calls[1][0]).toMatchObject({
      reportStandard: "journal_full_v1", facts: packet.facts, figures: packet.figures,
      instruction: expect.stringContaining("# Original"),
    });
    expect(revision).toHaveValue("Clarify the design limits");
    const version = screen.getByRole("combobox", { name: "Report version" }) as HTMLSelectElement;
    const previous = version.value;
    fireEvent.change(version, { target: { value: previous } });
    mockGenerate.current.mockResolvedValueOnce({ text: "# Revised", model: "model" });
    clickButton("Revise draft");
    await waitFor(() => expectContent("report-body", "Revised"));
    expect(version.options[version.selectedIndex].textContent).toMatch(/^Version 2/);
    expect(sendPrompt).not.toHaveBeenCalled();
  });

  it("shows the deterministic fact table before any AI call", () => {
    render(<ReportView />);
    expectTestId("report-fact-preview");
    expectText("Covariance");
    expectNoText("param:covariance");
    expect(mockGenerate.current).not.toHaveBeenCalled();
  });

  it("blocks report generation when server-owned result evidence cannot load", async () => {
    mockRunDetail.current = vi.fn().mockRejectedValue(new Error("server evidence unavailable"));

    render(<ReportView projectRoot="/tmp/project" />);

    await waitFor(() => expectContent("report-post-estimation-load-error", "server evidence unavailable"));
    expectDisabledButton(/generate report/i);
    expect(screen.getByRole("textbox", { name: "Report instruction" })).not.toBeDisabled();
  });

  it("loads bounded time-series artifacts into the citable fact table", async () => {
    mockFigureArtifacts.groups = [{
      artifact_type: "time_series_json",
      items: [
        { artifact_id: "ts.arma_selection", path: "artifacts/time_series/ts.arma_selection.json", artifact_type: "time_series_json" },
        { artifact_id: "ts.forecast_metrics", path: "artifacts/time_series/ts.forecast_metrics.json", artifact_type: "time_series_json" },
        { artifact_id: "ts.analysis_contract", path: "artifacts/time_series/ts.analysis_contract.json", artifact_type: "time_series_json" },
        { artifact_id: "ts.data_audit", path: "artifacts/time_series/ts.data_audit.json", artifact_type: "time_series_json" },
      ],
    }];
    mockArtifactJson.mockImplementation((_root, _run, artifactId) => {
      if (artifactId === "ts.arma_selection") {
        return Promise.resolve({ payload: { final_selected_candidate_id: "arma-p1-q1-n" } });
      }
      if (artifactId === "ts.analysis_contract") {
        return Promise.resolve({ payload: { transform: "log_return_pct" } });
      }
      if (artifactId === "ts.data_audit") {
        return Promise.resolve({ payload: { data_quality: { finite_value_count: 2542 } } });
      }
      return Promise.resolve({ payload: { rmse: 7.4, interval_coverage: 1 } });
    });

    showProject();

    expect(await screen.findByText("Selected ARMA specification")).toBeInTheDocument();
    expectText("Validation RMSE");
    expectText("Analysis transform");
    expectText("Analysis-view observations");
    expectNoText("ts:arma:selected_candidate");
    expectText("arma-p1-q1-n");
  });

  it("projects persisted model results into deterministic regression evidence", async () => {
    mockRunDetail.current = vi.fn().mockResolvedValue({
      model_results: [
        {
          model_id: "ols_1",
          model_type: "Baseline",
          nobs: 100,
          method_version: 2,
          method_notice: "Controls not used by this estimator: z",
          coefficients: {
            x: {
              estimate: 1.25,
              std_error: 0.2,
              p_value: 0.04,
              ci_lower: 0.8,
              ci_upper: 1.7,
              source_id: "model_results.ols_1.coefficients.x",
            },
          },
        },
      ],
      post_estimation_results: [],
      prediction_evidence: null,
    });

    showProject();

    expect(await findByTestId("regression-evidence")).toBeInTheDocument();
    expectText("Baseline (ols_1)");
    expect(screen.getByLabelText("Method for ols_1"))
      .toHaveTextContent("Method version 2Controls not used by this estimator: z");
    expectText("1.25 **");
    expectText("source: model_results.ols_1.coefficients.x");
    expect(queryByTestId("model-family-evidence")).not.toBeInTheDocument();
  });

  it("shows typed family evidence from the serialized RunDetail and artifact packets", async () => {
    mockRunDetail.current = vi.fn().mockResolvedValue({
      model_results: [{
        contract: "workbench.ordinal_logit.result.v1",
        schema_version: 1,
        model_id: "ordinal_logit_1",
        model_type: "ordinal_logit",
        outcome_levels: ["low", "middle", "high"],
        coefficients: {
          education: {
            estimate: 0.76,
            std_error: 0.2,
            p_value: 0.02,
            ci_lower: 0.37,
            ci_upper: 1.15,
          },
        },
        odds_ratios: {
          education: { odds_ratio: 2.15, ci_lower: 1.4, ci_upper: 3.3 },
        },
        marginal_effects: [{
          variable: "education",
          average_effect_by_category: { low: -0.12, middle: 0.03, high: 0.09 },
        }],
        predicted_probabilities: [{
          row: 0,
          probabilities: { low: 0.2, middle: 0.5, high: 0.3 },
        }],
        diagnostic_artifacts: ["diagnostics_ordinal_logit_1"],
      }],
      post_estimation_results: [],
      prediction_evidence: null,
    });
    mockFigureArtifacts.groups = [{
      artifact_type: "model_diagnostic",
      items: [{
        artifact_id: "diagnostics_ordinal_logit_1",
        path: "model_results/diagnostics_ordinal_logit_1.json",
        artifact_type: "model_diagnostic",
      }],
    }];
    mockArtifactJson.mockImplementation((_root, _run, artifactId) => {
      if (artifactId === "diagnostics_ordinal_logit_1") {
        return Promise.resolve({
          contract: "workbench.ordinal_logit.diagnostics.v1",
          parallel_lines: {
            status: "computed",
            method: "cumulative_logit_slope_range",
            slope_ranges: { education: 0.31 },
            comparisons: [{ threshold: 1, coefficients: { education: 0.9 } }],
          },
        });
      }
      return Promise.resolve(undefined);
    });

    showProject();

    const familyEvidence = await findByTestId("family-evidence-ordinal_logit_1");
    expect(familyEvidence).toHaveTextContent("2.15");
    expect(familyEvidence).toHaveTextContent(/parallel-lines/i);
    expectContent("regression-evidence", "0.76");
  });

  it("the default workspace owns exactly one report document and collapsed sources", async () => {
    localStorage.removeItem("workbench:workspace");
    mockGenerate.current = vi.fn().mockResolvedValue({text: "Result [[c:c1]]", model: "test-model"});
    render(<ReportView />);
    fireEvent.click(await screen.findByRole("button", {name: /generate report/i}));
    expect(await findByTestId("report-body")).toHaveTextContent("Result");
    expect(screen.getAllByTestId("report-body")).toHaveLength(1);
    expect(screen.getByRole("button", {name: "Evidence"})).toHaveAttribute("aria-expanded", "false");
  });

  it("generate renders prose with verified chips and flags unknown ids", async () => {
    mockGenerate.current = vi.fn().mockResolvedValue({
      text: "R² 良好 [[c:c2]],而这个引用不存在 [[c:c99]]。",
      model: "deepseek-v4-flash",
    });
    render(<ReportView />);
    fireEvent.click(await findButton(/generate report/i));

    await waitForReport();
    expectTestId("cite-chip");
    expectTestId("cite-chip-unverified");
    expect(getByTestId("report-provenance").textContent).toContain(
      "deepseek-v4-flash",
    );
  });

  it("durably stores an AI report with its full fact snapshot when a project is open", async () => {
    mockGenerate.current = vi.fn().mockResolvedValue({ text: "Result [[c:c1]]", model: "deepseek-v4-pro" });
    showProject();
    fireEvent.click(await findButton(/generate report/i));
    await waitFor(() => expect(mockSaveAiReport).toHaveBeenCalledTimes(1));
    expect(mockSaveAiReport.mock.calls[0][0]).toMatchObject({ projectRoot: "/tmp/projA", runId: "run_c" });
    expect(mockSaveAiReport.mock.calls[0][0].record.facts.length).toBeGreaterThan(0);
    expect(mockSaveAiReport.mock.calls[0][0].record.context_fingerprints)
      .toEqual(expect.arrayContaining([expect.stringMatching(/^report-evidence-v1:/)]));
  });

  it("keeps a generated draft in the original project when run ids match", async () => {
    let complete!: (value: unknown) => void;
    mockGenerate.current.mockReturnValue(new Promise((done) => { complete = done; }));
    const original = render(<ReportView projectRoot="/tmp/projA" />);
    fireEvent.click(await findButton(/generate report/i));
    await waitFor(() => expect(mockGenerate.current).toHaveBeenCalled());
    original.rerender(<ReportView projectRoot="/tmp/projB" />);
    await act(async () => complete({ text: "Draft A", model: "m" }));
    expect(mockSaveAiReport).toHaveBeenCalledWith(expect.objectContaining({ projectRoot: "/tmp/projA" }));
    expectNoTestId("report-body");
  });

  it("does not let late durable history replace a newly generated draft", async () => {
    let resolveHistory: ((records: unknown[]) => void) | undefined;
    mockFetchAiReports.mockReturnValue(new Promise((resolve) => {
      resolveHistory = resolve;
    }));
    mockGenerate.current = vi.fn().mockResolvedValue({ text: "New draft [[c:c1]]", model: "m" });
    showProject();

    await waitFor(() => expect(mockFetchAiReports).toHaveBeenCalledTimes(1));
    await generateAndWaitForReport();
    const revisionInput = screen.getByRole("textbox", { name: "Report revision instruction" });
    fireEvent.change(revisionInput, { target: { value: "Keep this draft visible" } });

    resolveHistory?.([{
      id: "old-durable",
      generatedAt: "2026-07-30T10:00:00Z",
      instruction: "old",
      text: "Old durable report",
      scope: { run_id: "run_c", node_count: 1, node_keys: [] },
      facts: [],
      excluded_fact_ids: [],
    }]);
    await waitFor(() => expectContent("report-body", "New draft"));
    expect(getByTestId("report-body")).not.toHaveTextContent("Old durable report");
    expect(revisionInput).toHaveValue("Keep this draft visible");
  });

  it("keeps report export actions visible and reserves More formats for document formats", async () => {
    mockGenerate.current = vi.fn().mockResolvedValue({ text: "Result [[c:c1]]", model: "m" });
    showProject();

    expectDisabledButton("Export report");
    expectDisabledButton("Export result table");

    await generateAndWaitForReport();
    expectButton("Export report");
    expectButton("Export result table");

    clickButton("More formats");
    expect(screen.queryByRole("menuitem", { name: "Export result table" })).not.toBeInTheDocument();
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole("menu", { name: "More report formats" })).not.toBeInTheDocument();

    clickButton("Export result table");
    await waitFor(() => expect(mockExportResultTable.current).toHaveBeenCalledWith({
      projectRoot: "/tmp/projA",
      runId: "run_c",
      sections: [],
    }));
  });

  it("sends report export through the download client instead of a silent print call", async () => {
    mockGenerate.current = vi.fn().mockResolvedValue({ text: "Result [[c:c1]]", model: "m" });
    const printSpy = vi.spyOn(window, "print").mockImplementation(() => undefined);
    showProject();

    await generateAndWaitForReport();
    clickButton("Export report");

    await waitFor(() => expect(mockExportReport.current).toHaveBeenCalledWith(expect.objectContaining({
      projectRoot: "/tmp/projA",
      runId: "run_c",
      format: "pdf-print",
    })));
    expect(printSpy).not.toHaveBeenCalled();
    printSpy.mockRestore();
  });

  it("explains scope separately from source regression evidence", () => {
    render(<ReportView />);

    expectContent("report-scope-summary", "Scope");
    expect(screen.getByRole("button", { name: "Source results" })).toHaveAttribute("aria-expanded", "false");
    expect(getByTestId("report-evidence-divider").compareDocumentPosition(getByTestId("report-scope-divider")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("allows prose-only report revisions while preserving the source evidence snapshot", async () => {
    mockGenerate.current = vi.fn().mockResolvedValue({ text: "Generated [[c:c1]]", model: "m" });
    showProject();
    await generateAndWaitForReport();
    const originalRecord = mockSaveAiReport.mock.calls[0][0].record as { id: string };

    clickButton("Edit report");
    const editor = screen.getByRole("textbox", { name: "Report editor" });
    fireEvent.change(editor, { target: { value: "# Edited prose\nNo result values changed." } });
    expectButton("Save revision");
    expectButton("Reset to generated draft");
    clickButton("Save revision");

    await waitFor(() => expect(mockSaveAiReport).toHaveBeenCalledTimes(2));
    const savedRevision = mockSaveAiReport.mock.calls[1][0].record as {
      text: string;
      scope: { run_id: string };
      facts: Array<{ id: string; value: unknown }>;
      revision?: { source: { source_record_id: string; source_run_id: string; facts: Array<{ id: string; value: unknown }> } };
    };
    expect(savedRevision.text).toBe("# Edited prose\nNo result values changed.");
    expect(savedRevision.scope.run_id).toBe("run_c");
    expect(savedRevision.facts).toEqual(expect.arrayContaining([
      expect.objectContaining({ id: "c1", value: "HC1" }),
    ]));
    expect(savedRevision.revision?.source.source_record_id).toBe(originalRecord.id);
    expect(savedRevision.revision?.source.source_run_id).toBe("run_c");
    expect(savedRevision.revision?.source.facts).toEqual(savedRevision.facts);
    expectContent("report-body", "Edited prose");

    clickButton("Edit report");
    expectTestId("report-readonly-evidence");
    expect(getByTestId("report-readonly-evidence").querySelectorAll("input, textarea")).toHaveLength(0);
  });

  it("chip click jumps back to the graph and selects the node", async () => {
    mockGenerate.current = vi.fn().mockResolvedValue({ text: "见 [[c:c1]]", model: "m" });
    render(<ReportView />);
    requestGeneration();
    await waitForReport();

    clickByTestId("cite-chip");
    const wb = mockWb.current as { dispatch: { setView: ReturnType<typeof vi.fn>; selectByCanvasClick: ReturnType<typeof vi.fn> } };
    expect(wb.dispatch.setView).toHaveBeenCalledWith("graph");
    expect(wb.dispatch.selectByCanvasClick).toHaveBeenCalled();
  });

  it("surfaces backend errors honestly", async () => {
    mockGenerate.current = vi.fn().mockRejectedValue(new Error("LLM is not configured"));
    showProject();
    fireEvent.click(await findButton(/generate report/i));
    await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
    expect(screen.getByRole("alert").textContent).toContain("LLM is not configured");
    expect(loadAiActivity("/tmp/projA")).toEqual([
      expect.objectContaining({
        kind: "report_generate",
        status: "error",
        error: "LLM is not configured",
      }),
    ]);
  });

  it("sends figure source packets and expands [[fig:...]] in the generated report", async () => {
    mockCoefficientFigure();
    mockGenerate.current = vi.fn().mockResolvedValue({
      text: "# Results\n\n[[fig:coef_plot]]",
      model: "m",
    });
    showProject();

    await waitFor(() => expect(mockFigureContext).toHaveBeenCalledWith("/tmp/projA", "run_c", "coef_plot"));
    requestGeneration();
    await waitFor(() => expectTestId("report-figure-coef_plot"));

    const sent = mockGenerate.current.mock.calls[0][0] as {
      facts: Array<{ field: string; value: unknown }>;
      figures: Array<{ artifact_id: string; source: unknown }>;
    };
    expect(sent.figures).toHaveLength(1);
    expect(sent.figures[0].artifact_id).toBe("coef_plot");
    expect(sent.figures[0].source).toEqual({
      artifact_id: "ols_1",
      kind: "model",
      preview_json: '{"estimate":2.0}',
      sha256: null,
      path: "model_results/ols_1.json",
      preview_truncated: false,
    });
    expect(sent.facts.some((fact: { field: string; value: unknown }) =>
      fact.field === "figure:coef_plot:source.estimate" && fact.value === 2,
    )).toBe(true);
    expect(getByTestId("report-figure-coef_plot").getAttribute("src")).toContain("coef_plot");
  });

  it("sends only selected figures while saving the complete figure provenance", async () => {
    mockCoefficientFigure();
    mockGenerate.current = vi.fn().mockResolvedValue({
      text: "# Results\n\nNo figure selected.",
      model: "m",
    });
    await showProjectEvidence();

    await waitFor(() => expect(mockFigureContext).toHaveBeenCalledWith("/tmp/projA", "run_c", "coef_plot"));
    clickButton("Choose figures");
    fireEvent.click(screen.getByRole("checkbox", { name: "Include figure coef_plot" }));
    expectContent("report-figure-selection", "0 of 1 selected");

    requestGeneration();
    await waitForReport();

    const sent = mockGenerate.current.mock.calls[0][0] as {
      facts: Array<{ node_key: string }>;
      figures: Array<{ artifact_id: string }>;
    };
    expect(sent.figures).toEqual([]);
    expect(sent.facts.some((fact) => fact.node_key === "figure:coef_plot")).toBe(false);
    const saved = mockSaveAiReport.mock.calls[0][0].record as {
      figures: Array<{ artifact_id: string }>;
      excluded_figure_ids: string[];
    };
    expect(saved.figures.map((figure) => figure.artifact_id)).toEqual(["coef_plot"]);
    expect(saved.excluded_figure_ids).toEqual(["coef_plot"]);
  });

  it("surfaces a backend contract error when the model omits a marker", async () => {
    mockFigureArtifacts.groups = [
      {
        artifact_type: "figure",
        items: [{ artifact_id: "coef_plot", path: "figures/coef_plot.png", artifact_type: "figure" }],
      },
    ];
    mockFigureContext.mockResolvedValue({
      figure: { artifact_id: "coef_plot", path: "figures/coef_plot.png", chart_type: "coefficient plot", sha256: null },
      source: null,
    });
    mockGenerate.current = vi.fn().mockRejectedValue(
      new Error("LLM_RESPONSE_CONTRACT_INVALID"),
    );
    await showProjectEvidence();

    await waitFor(() =>
      expect(getButton(/generate report/i)).toBeEnabled(),
    );
    requestGeneration();
    await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
    expect(screen.getByRole("alert").textContent).toContain("LLM_RESPONSE_CONTRACT_INVALID");
    expect(queryByTestId("report-body")).not.toBeInTheDocument();
  });

  it("without an active run, asks the user to pick one", () => {
    mockForest.current = null;
    render(<ReportView />);
    expectText(/select a completed run/i);
  });

  it("lets the user choose which run's report facts are in view", () => {
    render(<ProductionReportView />);

    expect(getByTestId("report-view-run-picker")).toHaveClass(
      "wb-run-version-picker",
    );
    clickButton(/^Choose a version/);
    expect(getButton(/^Show report for run run_a/)).toHaveClass(
      "wb-run-version-picker__button",
    );
    clickButton(/^Show report for run run_a/);

    const forest = mockForest.current as { setActiveRunId: ReturnType<typeof vi.fn> };
    expect(forest.setActiveRunId).toHaveBeenCalledWith("run_a");
  });

  it("numbers versions as the graph and tables do, oldest first, whatever order the heads arrive in", () => {
    const seed = seedForest();
    const heads = [["oldest", "2026-07-28"], ["middle", "2026-07-29"], ["newest", "2026-07-30"]]
      .map(([runId, day]) => ({ runId, createdAt: `${day}T00:00:00Z` }));
    for (const order of [heads, [...heads].reverse()]) {
      mockForest.current = { forest: { ...seed.forest, heads: order }, activeRunId: "oldest", setActiveRunId: vi.fn() };
      const view = render(<ProductionReportView />);
      expect(getByTestId("report-view-run-picker")).toHaveTextContent("1/3");
      expect(getButton("Older version")).toBeDisabled();
      clickButton("Newer version");
      expect((mockForest.current as { setActiveRunId: unknown }).setActiveRunId).toHaveBeenCalledWith("middle");
      view.unmount();
    }
  });

  it("keeps the compact Run identifier visible for a single-run report", () => {
    const seed = seedForest();
    mockForest.current = {
      forest: { ...seed.forest, heads: [{ runId: "only-run", createdAt: "2026-07-30T00:00:00Z" }] },
      activeRunId: "only-run",
      setActiveRunId: vi.fn(),
    };

    render(<ProductionReportView />);

    expectTestId("report-view-run-picker");
    clickButton(/^Choose a version/);
    expect(getButton(/^Show report for run only-run/)).toHaveClass(
      "wb-run-version-picker__button",
    );
  });

  it("keeps persisted report history scoped to the selected run", async () => {
    mockFetchAiReports.mockResolvedValue([
      {
        id: "report-run-a",
        generatedAt: "2026-07-30T10:00:00Z",
        model: "model-a",
        instruction: "Run A only",
        text: "Run A report",
        scope: { run_id: "run_a", node_count: 1 },
        facts: [],
        excluded_fact_ids: [],
        figures: [],
      },
      {
        id: "report-run-c",
        generatedAt: "2026-07-30T11:00:00Z",
        model: "model-c",
        instruction: "Run C only",
        text: "Run C report",
        scope: { run_id: "run_c", node_count: 1 },
        facts: [],
        excluded_fact_ids: [],
        figures: [],
      },
    ]);

    render(<ReportView projectRoot="/tmp/run-scoped-report-history" />);

    expect(await screen.findByText("Run C report")).toBeInTheDocument();
    expectText("Run C only");
    expectNoText("Run A report");
    expectNoText("Run A only");
  });

  it("does not show a completed report from a run that is no longer active", async () => {
    let resolveGenerate: ((value: { text: string; model: string }) => void) | undefined;
    mockGenerate.current = vi.fn().mockReturnValue(new Promise((resolve) => {
      resolveGenerate = resolve;
    }));
    const setActiveRunId = vi.fn();
    mockForest.current = {
      ...(mockForest.current as object),
      activeRunId: "run_c",
      setActiveRunId,
    };

    const view = render(<ReportView projectRoot="/tmp/run-switch-race" />);
    fireEvent.click(await findButton(/generate report/i));

    mockForest.current = {
      ...(mockForest.current as object),
      activeRunId: "run_a",
      setActiveRunId,
    };
    view.rerender(<ReportView projectRoot="/tmp/run-switch-race" />);
    resolveGenerate?.({ text: "Run C async report", model: "model-c" });

    await waitFor(() => expect(mockSaveAiReport).toHaveBeenCalledTimes(1));
    expect(mockSaveAiReport.mock.calls[0][0]).toMatchObject({ runId: "run_c" });
    expectNoText("Run C async report");
    expect(queryByTestId("report-body")).not.toBeInTheDocument();
  });

  it("does not generate a report when the run figure inventory cannot load", async () => {
    mockFigureArtifactsError.current = new Error("artifact inventory unavailable");
    await showProjectEvidence();

    await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
    expect(screen.getByRole("alert").textContent).toContain("figure inventory");
    expectDisabledButton(/generate report/i);
    expect(mockGenerate.current).not.toHaveBeenCalled();
  });

  it("starts with a generic report prompt and separates regression from report evidence", async () => {
    showProject();
    await waitForGeneration();

    const reportView = getByTestId("report-view");
    expect(reportView).toHaveClass("report-page");
    const instruction = screen.getByRole("textbox", { name: "Report instruction" });
    expect(instruction).toHaveValue("");
    expect(instruction).toHaveAttribute(
      "placeholder",
      "What should the report explain?",
    );
    expectContent("report-evidence-divider", "Evidence to send");
    expect(screen.getByRole("button", { name: "About evidence to send" })).toBeInTheDocument();
  });

  it("opens the shared report review with a prose-only revision prompt after generation", async () => {
    mockGenerate.current = vi.fn().mockResolvedValue({
      text: "# Draft report\n\nResult [[c:c1]]",
      model: "m",
    });
    showProject();

    await waitForGeneration();
    requestGeneration();
    await waitFor(() => expect(mockGenerate.current).toHaveBeenCalledTimes(1));
    await waitFor(() => expectTestId("report-review-panel"));
    expect(screen.getByRole("textbox", { name: "Report revision instruction" }))
      .toHaveAttribute("placeholder", "What should the report explain?");
  });

  it("sends a revision request with the current draft while preserving the evidence packet", async () => {
    mockGenerate.current = vi.fn()
      .mockResolvedValueOnce({ text: "# Original\n\nResult [[c:c1]]", model: "m" })
      .mockResolvedValueOnce({ text: "# Revised\n\nResult [[c:c1]]", model: "m" });
    await showProjectEvidence();

    await waitForGeneration();
    requestGeneration();
    await waitFor(() => expectTestId("report-review-panel"));

    fireEvent.click(screen.getByRole("checkbox", { name: "Include fact c1" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Report revision instruction" }), {
      target: { value: "Explain the limitation more clearly" },
    });
    clickButton("Revise draft");
    await waitFor(() => expect(mockGenerate.current).toHaveBeenCalledTimes(2));

    const revisionRequest = mockGenerate.current.mock.calls[1][0] as {
      instruction: string;
      facts: Array<{ id: string; value: unknown }>;
      excludedFactIds: string[];
    };
    expect(revisionRequest.instruction).toContain("Explain the limitation more clearly");
    expect(revisionRequest.instruction).toContain("# Original");
    expect(revisionRequest.facts).toEqual(expect.arrayContaining([
      expect.objectContaining({ id: "c1", value: "HC1" }),
    ]));
    expect(revisionRequest.excludedFactIds).not.toContain("c1");

    await waitFor(() => expect(mockSaveAiReport).toHaveBeenCalledTimes(2));
    const original = mockSaveAiReport.mock.calls[0][0].record as {
      id: string;
      generatedText?: string;
      facts: unknown[];
      revision?: { revision_id: string; revision_number: number; source: { source_record_id: string } };
    };
    const revised = mockSaveAiReport.mock.calls[1][0].record as {
      generatedText?: string;
      facts: unknown[];
      revision?: {
        parent_revision_id?: string;
        revision_number: number;
        source: { source_record_id: string };
      };
    };
    expect(revised.revision?.source.source_record_id).toBe(original.id);
    expect(revised.revision?.parent_revision_id).toBe(original.revision?.revision_id);
    expect(revised.revision?.revision_number).toBe((original.revision?.revision_number ?? 0) + 1);
    expect(revised.generatedText).toBe(original.generatedText);
    expect(revised.facts).toEqual(original.facts);
  });

  it("keeps the revision instruction after a failed revision so it can be retried", async () => {
    mockGenerate.current = vi.fn()
      .mockResolvedValueOnce({ text: "# Original\n\nResult [[c:c1]]", model: "m" })
      .mockRejectedValueOnce(new Error("temporary writer failure"));
    await showProjectEvidence();

    await waitForGeneration();
    requestGeneration();
    await waitFor(() => expectTestId("report-review-panel"));

    const revisionInput = screen.getByRole("textbox", { name: "Report revision instruction" });
    fireEvent.change(revisionInput, { target: { value: "Clarify the data limitation" } });
    clickButton("Revise draft");

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("temporary writer failure"));
    expect(revisionInput).toHaveValue("Clarify the data limitation");
    expectContent("report-body", "Original");
  });
});

describe("ReportView curation & history (C-3)", () => {
  beforeEach(() => {
    resetReportProject();
    mockGenerate.current = vi.fn().mockResolvedValue({ text: "ok [[c:c1]]", model: "m" });
    mockFigureArtifacts.groups = [];
    mockFigureArtifactsError.current = null;
    mockFigureContext.mockReset();
    mockFetchAiReports.mockReset();
    mockFetchAiReports.mockResolvedValue([]);
    mockRunDetail.current = vi.fn().mockResolvedValue({
      model_results: [],
      post_estimation_results: [],
      prediction_evidence: null,
    });
  });

  it("groups evidence rows and keeps raw fields behind the evidence details disclosure", async () => {
    showProject();
    await waitForGeneration();

    expectText("Model and estimation");
    expect(screen.getByText("Model and estimation").closest("details")).not.toHaveAttribute("open");
    expectText("Covariance");
    expectNoText("param:covariance");
    const details = screen.getByLabelText("Evidence details for fact c1").closest("details");
    expect(details).toBeInTheDocument();
    expect(details).toHaveTextContent("field: param:covariance");
  });

  it("unticking a fact excludes it from generation and discloses the exclusion", async () => {
    await showProjectEvidence();
    fireEvent.click(screen.getByRole("checkbox", { name: "Include fact c1" }));

    expect(getByTestId("report-provenance").textContent).toContain(
      "excluded by user",
    );

    await waitFor(() =>
      expect(getButton(/generate report/i)).toBeEnabled(),
    );
    requestGeneration();
    await waitForReport();

    const sent = mockGenerate.current.mock.calls[0][0] as {
      facts: Array<{ id: string }>;
      reportStandard: string;
      capabilityManifest: Array<{ provider_id: string }>;
    };
    expect(sent.facts.length).toBe(1);
    expect(sent.reportStandard).toBe("journal_full_v1");
    expect(sent.capabilityManifest[0].provider_id).toBe("evidence.estimation.v1");
    expect(getByTestId("report-provenance").textContent).toContain(
      "facts were excluded",
    );
  });

  it("there is no UI to edit a fact's value (omit-only curation)", async () => {
    showProject();
    await waitForGeneration();
    const preview = getByTestId("report-fact-preview");
    expect(preview.querySelectorAll("input[type=text], textarea").length).toBe(0);
  });

  it("generated reports persist to history and reopen from it", async () => {
    await showProjectEvidence();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitForGeneration();
    fireEvent.click(screen.getByRole("checkbox", { name: "Include fact c1" }));
    await waitFor(() =>
      expect(getButton(/generate report/i)).toBeEnabled(),
    );
    await act(async () => {
      requestGeneration();
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => expectTestId("report-history"));

    clickButton(/new report/i);
    expectTestId("report-fact-preview");
    expect(screen.getByRole("checkbox", { name: "Include fact c1" })).toBeChecked();
    const historyLinks = screen
      .getByTestId("report-history")
      .querySelectorAll("button");
    fireEvent.click(historyLinks[0]);
    expectTestId("report-body");
    expect(getByTestId("report-provenance").textContent).toMatch(/Facts sent1 of \d+/);
    expect(getByTestId("report-provenance").textContent).toContain("facts were excluded");

    const again = render(<ReportView projectRoot="/tmp/projA" />);
    await waitFor(() => expect(again.getAllByTestId("report-history").length).toBeGreaterThan(0));
  });

  it("starts a new report with all facts included", async () => {
    await showProjectEvidence();
    fireEvent.click(screen.getByRole("checkbox", { name: "Include fact c1" }));
    await waitFor(() =>
      expect(getButton(/generate report/i)).toBeEnabled(),
    );
    requestGeneration();
    await waitForReport();

    clickButton(/new report/i);
    expect(screen.getByRole("checkbox", { name: "Include fact c1" })).toBeChecked();
  });

  it("deleting a history record removes it", async () => {
    render(<ReportView projectRoot="/tmp/projB" />);
    await showEvidence();
    await waitFor(() =>
      expect(getButton(/generate report/i)).toBeEnabled(),
    );
    requestGeneration();
    await waitFor(() => expectTestId("report-history"));
    clickButton(/delete report/i);
    expectNoTestId("report-history");
  });
});
