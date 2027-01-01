import { getButton, clickButton, clickByTestId, getByTestId, findByTestId, queryByTestId } from "../../fixtures/testControls";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { LineageContext } from "../../lineage/LineageContext";
import type { LineageContextValue } from "../../lineage/LineageContext";
import { ForestContext } from "../ForestContext";
import { WorkbenchStateProvider } from "../WorkbenchStateProvider";
import type { GraphViewModel } from "../../lineage/api/graphViewTypes";
import type { ArtifactsResponse, RunDetail } from "../../api";
import { completePublicModelResult } from "../repeatedMeasures/__fixtures__/publicModelResults";
import { figureReference } from "../../workspace/agent/figureQuestion";
import { TableView } from "./TableView";

const mockDetail = vi.hoisted(() => ({ current: null as unknown }));
const mockArtifacts = vi.hoisted(() => ({ current: null as unknown }));
const figureImageMock = vi.hoisted(() => vi.fn());
const askSend = vi.hoisted(() => vi.fn());
const askAgent = vi.hoisted(() => ({ current: null as unknown }));
const artifactJsonMock = vi.hoisted(() => vi.fn());

vi.mock("./figureAi", () => ({
  fetchFigureImage: (...args: unknown[]) => figureImageMock(...args),
}));
vi.mock("../../workspace/agent/askAgent", () => ({ useAskAgent: () => askAgent.current }));
const waitChild = vi.hoisted(() => vi.fn());
const detailCalls = vi.hoisted(() => ({ current: [] as unknown[][] }));
const artifactCalls = vi.hoisted(() => ({ current: [] as unknown[][] }));

vi.mock("../../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api")>();
  return {
    ...actual,
    waitForRunTerminal: waitChild,
    fetchRunDetail: (...args: unknown[]) => {
      detailCalls.current.push(args);
      return Promise.resolve(mockDetail.current as RunDetail);
    },
    fetchRunArtifacts: (...args: unknown[]) => {
      artifactCalls.current.push(args);
      return Promise.resolve((mockArtifacts.current ?? { groups: [] }) as ArtifactsResponse);
    },
    fetchArtifactJson: (...args: unknown[]) => artifactJsonMock(...args),
  };
});

function model(runId = "run-1"): GraphViewModel {
  return {
    schemaVersion: 1,
    runId,
    legacy: false,
    nodes: [],
    edges: [],
    stats: {} as GraphViewModel["stats"],
  };
}

function renderTable(
  m: GraphViewModel = model(),
  options: { initialPath?: string; projectRoot?: string } = {},
) {
  const ctx: LineageContextValue = {
    model: m,
    selectedKey: null,
    select: () => {},
  };
  return render(
    <MemoryRouter
      initialEntries={[
        options.initialPath ?? "/runs/run-1?project_root=/tmp/demo",
      ]}
    >
      <LineageContext.Provider value={ctx}>
        <TableView projectRoot={options.projectRoot} />
      </LineageContext.Provider>
    </MemoryRouter>,
  );
}

const emptyDetail = { model_results: [], artifact_counts: {} } as unknown as RunDetail;

function artifactGroup(artifact_type: string, artifact_id: string, path: string, step: string, sha256: string) {
  return { artifact_type, items: [{ artifact_type, artifact_id, path, step, sha256 }] };
}

function seriesGroup(digest: string) {
  return artifactGroup("time_series_json", "ts.chart.series_transform",
    "artifacts/time_series/ts.chart.series_transform.json", "time_series_diagnostics", digest);
}

function explorationGroup(artifactId: string, digest: string) {
  return artifactGroup("statistical_exploration", artifactId,
    `artifacts/statistical_exploration/${artifactId}.json`, "statistical_exploration", digest);
}

function showFigure(agent: Record<string, unknown> = {}) {
  mockArtifacts.current = { groups: [artifactGroup("figure", "coef_plot", "figures/coef_plot.png", "viz", "a")] };
  askSend.mockReset().mockResolvedValue(undefined);
  figureImageMock.mockReset();
  askAgent.current = { send: askSend, put: vi.fn(), busy: false, model: "vmodel", readsImages: false, ...agent };
}

describe("TableView", () => {
  beforeEach(() => {
    mockDetail.current = emptyDetail;
    showFigure();
    mockArtifacts.current = null;
    mockArtifacts.current = { groups: [] };
    detailCalls.current = [];
    artifactCalls.current = [];
    artifactJsonMock.mockReset();
  });

  it.each(["", "model_id", "run_id", "artifact_id", "sha256"])("binds the risk set to its exact receipt %s", async key => {
    const ref = {run_id: "run-1", model_id: "m", artifact_id: "survival_evidence", sha256: "a".repeat(64)};
    mockDetail.current = {run_id: "run-1", model_results: [{model_id: "m", model_type: "survival_cox",
      survival_evidence_artifact: ref.artifact_id, hazard_ratios: {x: 2.38}, coefficients: {}}],
      family_evidence: {model_id: "m", model_type: "survival_cox", duration_column: "days",
        evidence_ref: key ? {...ref, [key]: "other"} : ref, risk_set_omitted: 8,
        risk_set: [{time: 2, at_risk: 27, events: 4, censored: 2}]}};
    renderTable();
    const card = within(await findByTestId("family-evidence-m"));
    if (key) expect(card.getByText(/Survival evidence unavailable/)).toBeVisible();
    else {
      expect(card.getByRole("row", {name: "2 27 4 2"})).toBeVisible();
      expect(card.getByText("2.38")).toBeVisible();
      expect(card.getByText("days")).toBeVisible();
      expect(card.getByText(/8 more.*Raw files/)).toBeVisible();
    }
  });

  it("shows required actions above the completed estimate, without unrelated notices", async () => {
    const message = "Prediction was not run. Set prediction_data_structure.";
    mockDetail.current = {
      ...emptyDetail,
      model_results: [{model_id: "study", model_type: "study", coefficients: {}, method_version: 2}],
      errors: {issues: [
        {message, is_user_action_required: true},
        {message: "Only a suggestion", is_user_action_required: false},
        {message: "   ", is_user_action_required: true},
      ]},
    };
    renderTable();
    expect(await screen.findByText("Method version 2")).toBeVisible();
    const notice = screen.getByRole("status", {name: "Settings to review"});
    expect(notice).toHaveTextContent(message);
    expect(screen.queryByText("Only a suggestion")).toBeNull();
    expect(notice.compareDocumentPosition(getByTestId("table-view-coefficients")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it.each([0, 50])("reports the method version and excluded units including %i", async (count) => {
    mockDetail.current = {model_results: [{model_id: "study", model_type: "study", coefficients: {},
      method_version: 2, always_treated_excluded: count}], artifact_counts: {}};
    renderTable();
    expect(await screen.findByText("Method version 2")).toBeTruthy();
    expect(screen.getByText("Always-treated units excluded: " + count)).toBeTruthy();
  });

  it("shows each model's actual engine with its bounded receipt", async () => {
    mockDetail.current = {model_results: [{model_id: "iv_1", model_type: "iv_2sls", coefficients: {},
      engine_provenance: {requested: "fast", used: "reference", reason: "native engine is not built"}}], artifact_counts: {}};
    renderTable();
    expect(await screen.findByText("Actual engine: reference")).toBeTruthy();
    expect(screen.getByText("native engine is not built")).toBeTruthy();
  });

  it("shows the fitted likelihood and its null comparison together on the coefficient page", async () => {
    mockDetail.current = {model_results: [{model_id: "m", model_type: "study", coefficients: {}, nobs: 40,
      llf: -90, llnull: -101, llr: 22, df_model: 2, llr_pvalue: 1e-5, aic: 188, bic: 195, pseudo_r2: .109}],
      artifact_counts: {}};
    renderTable();
    const table = within(await findByTestId("table-view-coefficients"));
    for (const [label, value] of [["Log likelihood", "-90"], ["Null log likelihood", "-101"],
      ["LR χ²(2)", "22"], ["LR p-value", "< 0.001"], ["AIC", "188"], ["BIC", "195"], ["Pseudo R²", "0.109"]]) {
      expect(table.getByText(label).nextElementSibling).toHaveTextContent(value);
    }
    expect(table.getAllByText(/n=40/)).toHaveLength(1);
  });

  it("distinguishes the observed sample from design-based inference", async () => {
    mockDetail.current = {model_results: [{model_id: "m", coefficients: {}, nobs: 80, fit_policy_version: 4,
      survey_design: {weight_column: "weights", inference_degf: 8, df_convention: "design"}}],
      table_1: [{column: "x", count: 80, mean: 2}], artifact_counts: {}};
    renderTable();
    expect(await screen.findByText(/Design-based.*Sampling weight weights.*t\(8\)/)).toBeTruthy();
    expect(within(getByTestId("table-view-table-1")).getByText(/unweighted sample/i)).toBeTruthy();
    expect(screen.queryByText("LR p-value")).toBeNull();
  });

  it("calls fetchRunDetail + fetchRunArtifacts with (projectRoot, runId) in that order", async () => {
    renderTable(model("run-1"));
    await waitFor(() => expect(detailCalls.current.length).toBeGreaterThan(0));
    await waitFor(() => expect(artifactCalls.current.length).toBeGreaterThan(0));
    // Both signatures are (projectRoot, runId) — guard against swapping.
    expect(detailCalls.current[0]).toEqual(["/tmp/demo", "run-1"]);
    expect(artifactCalls.current[0]).toEqual(["/tmp/demo", "run-1"]);
  });

  it("uses the shell projectRoot prop when the slug route has no project_root query", async () => {
    renderTable(model("run-slug"), {
      initialPath: "/p/encoded/graph?view=table",
      projectRoot: "/tmp/from-slug",
    });
    await waitFor(() => expect(detailCalls.current.length).toBeGreaterThan(0));
    expect(detailCalls.current[0]).toEqual(["/tmp/from-slug", "run-slug"]);
    expect(artifactCalls.current[0]).toEqual(["/tmp/from-slug", "run-slug"]);
  });

  it("uses the recorded confidence level and leaves incomplete or reversed intervals blank", async () => {
    mockDetail.current = {model_results: [{
      model_id: "m1", model_type: "ols", nobs: 100, inference_config: {confidence_level: .9},
      coefficients: {
        hours: {estimate: 3.5, ci_lower: 4, ci_upper: 2},
        income: {estimate: 4, ci_lower: 2, confidence_interval: [3, 5]},
      },
    }], artifact_counts: {}};
    renderTable();
    const table = within(await findByTestId("table-view-coefficients"));
    expect(table.getByRole("columnheader", {name: "90% CI"})).toBeTruthy();
    expect(table.queryByText("[4, 2]")).toBeNull();
    expect(table.queryByText("[2, 5]")).toBeNull();
  });

  it("renders a coefficient table from model_results", async () => {
    mockDetail.current = {
      model_results: [
        {
          model_id: "m1",
          model_type: "ols",
          r_squared: 0.42,
          r_squared_adj: 0.41,
          nobs: 100,
          coefficients: {
            education: { estimate: 0.08, std_error: 0.01, p_value: 0.001, p_value_display: "<0.001", ci_lower: 0.0604, ci_upper: 0.0996 },
            age: { estimate: 0.02, std_error: 0.005, p_value: 0.04, p_value_display: "0.04" },
          },
        },
      ],
      artifact_counts: {},
    } as unknown as RunDetail;

    renderTable();

    await waitFor(() => expect(getByTestId("table-view-coefficients")).toBeTruthy());
    expect(screen.getByText("education")).toBeTruthy();
    expect(screen.getByText("age")).toBeTruthy();
    expect(screen.getByText("0.08")).toBeTruthy();
    const coefficientDetails = within(getByTestId("table-view-coefficients"));
    expect(coefficientDetails.getByRole("columnheader", { name: "95% CI" })).toBeTruthy();
    expect(coefficientDetails.getByText("[0.0604, 0.0996]")).toBeTruthy();
    expect(getByTestId("table-view-coefficient-scroll")).toHaveAttribute("tabindex", "0");
    // Stata `reg` prints Adj R-squared; a reader must not have to compute it.
    expect(screen.getByText(/adj\. R²=0\.41/)).toBeTruthy();
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
  });

  it("shows server-rendered term labels and keeps the raw term as a tooltip", async () => {
    mockDetail.current = {
      model_results: [
        {
          model_id: "m1",
          model_type: "ols",
          nobs: 100,
          coefficients: {
            "C(Q('region'))[T.2]": { estimate: 0.3, std_error: 0.1, p_value: 0.01 },
            educ: { estimate: 0.08, std_error: 0.01, p_value: 0.001 },
          },
        },
      ],
      term_labels: { "C(Q('region'))[T.2]": "地区: 南方", educ: "受教育年限" },
      artifact_counts: {},
    } as unknown as RunDetail;

    renderTable();

    await waitFor(() => expect(getByTestId("table-view-coefficients")).toBeTruthy());
    const region = screen.getByText("地区: 南方");
    expect(region).toHaveAttribute("title", "C(Q('region'))[T.2]");
    expect(screen.getByText("受教育年限")).toBeTruthy();
    expect(screen.queryByText("C(Q('region'))[T.2]")).toBeNull();
  });

  it("renders multiple model_results side-by-side with configurable stars, labels, CI, and source ids", async () => {
    mockDetail.current = {
      model_results: [
        {
          model_id: "ols_1",
          model_type: "Baseline",
          nobs: 100,
          coefficients: {
            education: {
              estimate: 1.25,
              std_error: 0.2,
              p_value: 0.15,
              ci_lower: 0.8,
              ci_upper: 1.7,
              source_id: "model_results.ols_1.coefficients.education",
            },
          },
        },
        {
          model_id: "ols_2",
          model_type: "With control",
          nobs: 95,
          coefficients: {
            education: {
              estimate: 1.1,
              std_error: 0.18,
              p_value: 0.04,
              ci_lower: 0.75,
              ci_upper: 1.45,
              source_id: "model_results.ols_2.coefficients.education",
            },
          },
        },
      ],
      // This is the optional run-level presentation configuration consumed by
      // the Table view; it must not silently fall back to a different legend.
      significance_levels: { "*": 0.2, "**": 0.05, "***": 0.01 },
      variable_labels: { education: "Education years" },
      artifact_counts: {},
    } as unknown as RunDetail;

    renderTable();

    const table = await findByTestId("table-view-regression-table");
    expect(table).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: /Baseline \(ols_1\)/ })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: /With control \(ols_2\)/ })).toBeInTheDocument();
    const regressionTable = within(table);
    expect(regressionTable.getByText("Education years (education)")).toBeInTheDocument();
    expect(regressionTable.getByText("1.25 *")).toBeInTheDocument();
    expect(regressionTable.getByText("1.1 **")).toBeInTheDocument();
    expect(regressionTable.getByText("[0.8, 1.7]")).toBeInTheDocument();
    expect(regressionTable.getByText("[0.75, 1.45]")).toBeInTheDocument();
    expect(regressionTable.getByText("source: model_results.ols_1.coefficients.education")).toBeInTheDocument();
    expect(regressionTable.getByText("source: model_results.ols_2.coefficients.education")).toBeInTheDocument();
    expect(regressionTable.getByText("Significance: *** p < 0.01; ** p < 0.05; * p < 0.2")).toBeInTheDocument();

    const oneStarCutoff = screen.getByRole("spinbutton", { name: "One-star cutoff" });
    expect(oneStarCutoff).toHaveValue(0.2);
    fireEvent.change(oneStarCutoff, { target: { value: "0.1" } });
    await waitFor(() => {
      expect(regressionTable.getByText("Significance: *** p < 0.01; ** p < 0.05; * p < 0.1")).toBeInTheDocument();
    });
  });

  it("consumes typed model-family evidence in the Table view", async () => {
    mockDetail.current = {
      model_results: [
        {
          model_id: "ordinal_1",
          model_type: "ordinal_logit",
          outcome_levels: ["low", "medium", "high"],
          odds_ratios: {
            education: { odds_ratio: 1.4, ci_lower: 1.1, ci_upper: 1.8 },
          },
          marginal_effects: [
            { variable: "education", average_effect_by_category: { low: -0.1, high: 0.1 } },
          ],
          predicted_probabilities: [
            { row: 0, probabilities: { low: 0.2, medium: 0.5, high: 0.3 } },
          ],
        },
      ],
      artifact_counts: {},
    } as unknown as RunDetail;

    renderTable();

    const evidence = await findByTestId("model-family-evidence");
    expect(evidence).toHaveTextContent("Ordered logit");
    expect(evidence).toHaveTextContent("Odds ratios");
    expect(evidence).toHaveTextContent("1.4");
    expect(evidence).toHaveTextContent("Predicted probabilities");
  });

  it("consumes the persisted statistical evidence packet when the artifact is present", async () => {
    mockDetail.current = {
      model_results: [
        {
          model_id: "ols_1",
          coefficients: { education: { estimate: 1.25, p_value: 0.04 } },
        },
      ],
      artifact_counts: {},
    } as unknown as RunDetail;
    mockArtifacts.current = { groups: [artifactGroup("statistical_test", "statistical_tests_evidence",
      "statistical_tests/evidence.json", "statistical_tests", "evidence-sha")] };
    artifactJsonMock.mockResolvedValue({
      payload_schema: "workbench.statistics.evidence-packet",
      schema_version: 1,
      results: [
        {
          test_id: "cohens_d:y:group:a:b",
          test_type: "cohens_d",
          nobs: 20,
          statistic: 2.3,
          p_value: 0.01,
          effect_size: { effect_size_name: "cohens_d", value: 1.2 },
          assumptions: ["independent observations"],
          warnings: [],
          source_id: "statistical_tests.evidence.cohens_d.y.group",
        },
      ],
    });

    const warned = vi.spyOn(console, "error").mockImplementation(() => {});
    renderTable();

    const evidence = await findByTestId("table-view-statistical-evidence");
    expect(evidence).toHaveTextContent("Cohen's d");
    expect(evidence).toHaveTextContent("1.2");
    expect(evidence).toHaveTextContent("statistical_tests.evidence.cohens_d.y.group");
    expect(artifactJsonMock).toHaveBeenCalledWith(
      "/tmp/demo",
      "run-1",
      "statistical_tests_evidence",
    );
    clickButton("Export dataset…");
    expect(warned.mock.calls.filter(([text]) => /same key/.test(String(text)))).toEqual([]);
    warned.mockRestore();
  });

  it("renders declared post-estimation results so the answer is on screen", async () => {
    mockDetail.current = {
      model_results: [],
      artifact_counts: {},
      post_estimation_results: [
        {
          artifact_id: "workflow_model_quadratic_stationary_point_abc",
          artifact_type: "post_estimation",
          operation_id: "model.quadratic_stationary_point",
          run_id: "run-source",
          model_run_id: "run-1",
          workflow_id: "wf-1",
          workflow_step_id: "stationary_point",
          result: {
            schema_version: "workbench.model.quadratic-stationary-point/v1",
            column: "experience",
            stationary_point: 211.59338521178753,
            observed_min: 1,
            observed_max: 25,
            stationary_point_within_observed_range: false,
            curvature: "maximum",
          },
        },
      ],
    } as unknown as RunDetail;

    renderTable(model("run-1"));

    await waitFor(() =>
      expect(getByTestId("table-view-post-estimation")).toBeTruthy(),
    );
    expect(screen.getByText("Quadratic stationary point")).toBeTruthy();
    expect(screen.getByText("stationary point")).toBeTruthy();
    expect(screen.getByText("211.6")).toBeTruthy();
    // The out-of-range flag is the difference between a number and a claim.
    expect(screen.getByText("stationary point within observed range")).toBeTruthy();
    expect(screen.getByText("No")).toBeTruthy();
    // Provenance, not decoration: it says which model the result describes.
    expect(screen.getByTitle(/stationary_point/)).toBeTruthy();
    // Internal schema tags are not reader-facing.
    expect(screen.queryByText(/workbench\.model\.quadratic/)).toBeNull();
  });

  it("omits the post-estimation section when a run declared none", async () => {
    mockDetail.current = {
      model_results: [],
      artifact_counts: {},
      post_estimation_results: [],
    } as unknown as RunDetail;

    renderTable(model("run-1"));
    await waitFor(() => expect(detailCalls.current.length).toBeGreaterThan(0));
    expect(queryByTestId("table-view-post-estimation")).toBeNull();
  });

  it("renders the canonical LMM packet coefficient and diagnostic", async () => {
    mockDetail.current = {
      model_results: [completePublicModelResult()],
      artifact_counts: {},
    } as unknown as RunDetail;

    renderTable();

    await waitFor(() => expect(getByTestId("table-view-coefficients")).toBeTruthy());
    expect(screen.getByText("group_time_interaction")).toBeTruthy();
    expect(screen.getByText("0.8")).toBeTruthy();
    expect(getByTestId("table-view-lmm-diagnostics"))
      .toHaveTextContent("LMM_RANDOM_SLOPE_NEAR_ZERO");
  });

  it("renders every figure artifact as an <img> pointing at the artifact download URL", async () => {
    mockArtifacts.current = {
      groups: [
        {
          artifact_type: "figure",
          items: [
            { artifact_id: "correlation_heatmap", path: "figures/correlation_heatmap.png", artifact_type: "figure", step: "viz", sha256: "a" },
            { artifact_id: "qq_residuals", path: "figures/qq_residuals.png", artifact_type: "figure", step: "viz", sha256: "b" },
          ],
        },
      ],
    } as unknown as ArtifactsResponse;

    renderTable();

    await waitFor(() => expect(getByTestId("table-view-figures")).toBeTruthy());
    const imgs = screen.getAllByRole("img");
    expect(imgs).toHaveLength(2);
    // src must hit the artifact endpoint with the right run + artifact id.
    expect(imgs[0].getAttribute("src")).toContain("correlation_heatmap");
    expect(imgs[0].getAttribute("src")).toContain("run-1");
    expect(imgs[0].getAttribute("src")).toContain("project_root");
    // G2: each figure exposes an "Ask AI about this figure" entry (numbers, not pixels).
    expect(getByTestId("figure-ask-ai-button-correlation_heatmap")).toBeTruthy();
    // human-readable caption/alt
    expect(imgs[0].getAttribute("alt")).toContain("correlation_heatmap");

    fireEvent.contextMenu(imgs[0]);
    expect(screen.getByRole("menu", { name: "Chart actions" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Download chart" })).toHaveAttribute("download");

    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole("menu", { name: "Chart actions" })).toBeNull();
  });

  it("renders ARMA-GARCH JSON chart artifacts in Table alongside static figures", async () => {
    mockArtifacts.current = {
      groups: [
        {
          artifact_type: "figure",
          items: Array.from({ length: 4 }, (_, index) => ({
            artifact_id: `eda_${index + 1}`,
            path: `figures/eda_${index + 1}.png`,
            artifact_type: "figure",
            step: "viz",
            sha256: String(index),
          })),
        },
        seriesGroup("ts-series"),
      ],
    } as unknown as ArtifactsResponse;
    artifactJsonMock.mockResolvedValue({
      payload: {
        rows: [
          { row_id: "source-row:0", time: "2020-01-01", source_value: 20, transformed_value: 0.1 },
          { row_id: "source-row:1", time: "2020-01-02", source_value: 21, transformed_value: 0.2 },
        ],
      },
    });

    renderTable();

    expect(await screen.findByRole("heading", { name: /^Figures ?4$/ })).toBeInTheDocument();
    expect(await screen.findByRole("img", { name: "Source series" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Transformed series (the modelled quantity)" }))
      .toBeInTheDocument();
    expect(screen.getByText(/1 chart artifacts loaded · 2 displayed panels/)).toBeInTheDocument();
  });

  it("renders grouped statistical exploration results as a readable table", async () => {
    mockArtifacts.current = { groups: [explorationGroup("statistical_exploration_years", "exploration-sha")] };
    artifactJsonMock.mockResolvedValue({
      spec: { operation: "summarize", options: { group_by: "year" } },
      result: {
        operation: "summarize",
        source_row_count: 4110,
        filtered_row_count: 4110,
        group_by: "year",
        groups: [
          {
            value: 1998,
            filtered_row_count: 685,
            variables: {
              bdsnew: { obs: 685, mean: 314738.1, std_dev: 120738.7, min: 101015, max: 531075 },
            },
          },
          {
            value: 2002,
            filtered_row_count: 685,
            variables: {
              bdsnew: { obs: 685, mean: 314738.1, std_dev: 120738.7, min: 101015, max: 531075 },
            },
          },
        ],
      },
    });

    renderTable();

    const table = await findByTestId("table-view-statistical-exploration");
    expect(table).toHaveTextContent("Statistical exploration");
    expect(table).toHaveTextContent("1998");
    expect(table).toHaveTextContent("2002");
    expect(table).toHaveTextContent("bdsnew");
    expect(table).toHaveTextContent("314738.1");
    expect(artifactJsonMock).toHaveBeenCalledWith(
      "/tmp/demo",
      "run-1",
      "statistical_exploration_years",
    );
    expect(getByTestId("table-view-statistical-exploration-scroll"))
      .toHaveAttribute("tabindex", "0");
  });

  it("renders a pooled correlation matrix with variable names, not a download hint", async () => {
    // `corr` returns `variables` as a list; the mapping/group branches skipped
    // it and the whole matrix reached the user as
    // "Result is available as the downloadable artifact."
    mockArtifacts.current = { groups: [explorationGroup("statistical_exploration_corr", "corr-sha")] };
    artifactJsonMock.mockResolvedValue({
      spec: { operation: "corr" },
      result: {
        operation: "corr",
        source_row_count: 4110,
        filtered_row_count: 4110,
        correlation_n: 4055,
        variables: ["pfl", "pblack"],
        matrix: [
          [1.0, 0.3500236543],
          [0.3500236543, 1.0],
        ],
      },
    });

    renderTable();

    const table = await findByTestId("table-view-statistical-exploration");
    expect(table).not.toHaveTextContent("Result is available as the downloadable artifact.");
    expect(table).toHaveTextContent("pfl");
    expect(table).toHaveTextContent("pblack");
    expect(table).toHaveTextContent("0.35");
  });

  it("lists non-figure artifacts with download links", async () => {
    mockArtifacts.current = { groups: [artifactGroup("report", "html_report", "report.html", "report", "c")] };

    renderTable();

    await waitFor(() => expect(getByTestId("table-view-artifacts")).toBeTruthy());
    clickButton(/^Raw files ?1$/);
    const link = screen.getByRole("link", { name: "Open html_report" });
    expect(screen.getByRole("link", { name: "Download html_report" })).toHaveAttribute("download", "report.html");
    expect(link.getAttribute("href")).toContain("html_report");
  });

  it("shows an empty state when the run has no results, figures, or artifacts", async () => {
    renderTable();
    await waitFor(() => expect(getByTestId("table-view-empty")).toBeTruthy());
  });

  it("keeps the view=table switcher contract (data-view)", async () => {
    renderTable();
    expect(getByTestId("view-table").getAttribute("data-view")).toBe("table");
    await waitFor(() => expect(getByTestId("table-view-empty")).toBeTruthy());
  });

  it("shows a run header with the (short) run id so results are attributable", async () => {
    renderTable(model("20260703_010101_000000_deadbeef"));
    const header = getByTestId("table-view-run-header");
    expect(header.textContent).toContain("deadbeef");
    await waitFor(() => expect(getByTestId("table-view-empty")).toBeTruthy());
  });

  it("follows the forest active head (not the URL run) for header + fetch", async () => {
    const ctx: LineageContextValue = { model: model("url-run"), selectedKey: null, select: () => {} };
    render(
      <MemoryRouter initialEntries={["/runs/url-run?project_root=/tmp/demo"]}>
        <ForestContext.Provider
          value={{
            forest: {} as never,
            activeRunId: "20260703_020202_000000_ac71ve00",
            setActiveRunId: () => {},
          }}
        >
          <LineageContext.Provider value={ctx}>
            <TableView />
          </LineageContext.Provider>
        </ForestContext.Provider>
      </MemoryRouter>,
    );
    // header + the data fetch both use the active head, not "url-run"
    expect(getByTestId("table-view-run-header").textContent).toContain("ac71ve00");
    await waitFor(() => expect(detailCalls.current.length).toBeGreaterThan(0));
    expect(detailCalls.current[detailCalls.current.length - 1]).toEqual([
      "/tmp/demo",
      "20260703_020202_000000_ac71ve00",
    ]);
  });

  it("waits for an unindexed child without reading the previous sample", async () => {
    const refetch = vi.fn();
    let finish!: () => void;
    waitChild.mockReturnValueOnce(new Promise(resolve => {
      finish = () => resolve({ ...emptyDetail, status: "completed" });
    }));
    render(<MemoryRouter>
      <ForestContext.Provider value={{forest: {heads: [{runId: "old"}]} as never,
        activeRunId: "saved", setActiveRunId: vi.fn(), refetch}}>
        <LineageContext.Provider value={{model: model("old"), selectedKey: null, select: vi.fn()}}>
          <TableView projectRoot="/p"/>
        </LineageContext.Provider>
      </ForestContext.Provider>
    </MemoryRouter>);
    expect(getByTestId("table-view-run-header")).toHaveTextContent("saved");
    expect(artifactCalls.current).toEqual([]);
    finish();
    await findByTestId("table-view-empty");
    expect(refetch).toHaveBeenCalledOnce();
    expect(artifactCalls.current).toEqual([["/p", "saved"]]);
  });

  it("shows one active run at a time and lets the user choose another run", async () => {
    const setActiveRunId = vi.fn();
    mockDetail.current = {
      model_results: [
        {
          model_id: "active-model",
          model_type: "ols",
          coefficients: {},
        },
      ],
      artifact_counts: {},
    } as unknown as RunDetail;
    const ctx: LineageContextValue = { model: model("url-run"), selectedKey: null, select: () => {} };
    render(
      <MemoryRouter initialEntries={["/runs/url-run?project_root=/tmp/demo"]}>
        <ForestContext.Provider
          value={{
            forest: {
              heads: [
                { runId: "run_older", createdAt: "2026-07-29T00:00:00Z" },
                { runId: "run_current", createdAt: "2026-07-30T00:00:00Z" },
              ],
              nodes: [],
              edges: [],
              familyCount: 1,
              familyRunCount: 2,
            } as never,
            activeRunId: "run_current",
            setActiveRunId,
          }}
        >
          <LineageContext.Provider value={ctx}>
            <TableView />
          </LineageContext.Provider>
        </ForestContext.Provider>
      </MemoryRouter>,
    );

    await waitFor(() => expect(detailCalls.current.length).toBeGreaterThan(0));
    expect(screen.getAllByTestId("table-view-run-header")).toHaveLength(1);
    expect(getByTestId("table-view-run-header")).toHaveTextContent("current");
    expect(detailCalls.current.map((args) => args[1])).toEqual(["run_current"]);
    expect(getByTestId("table-view-run-picker")).toHaveClass("wb-run-version-picker");
    fireEvent.click(getButton(/^Choose a version/));
    expect(getButton(/^Show results for run run_current/)).toHaveClass(
      "wb-run-version-picker__button",
    );

    clickButton(/^Show results for run run_older/);
    expect(setActiveRunId).toHaveBeenCalledWith("run_older");
  });

  it("keeps the compact Run identifier visible for a single-run project", async () => {
    mockDetail.current = emptyDetail;
    const ctx: LineageContextValue = { model: model("only-run"), selectedKey: null, select: () => {} };
    render(
      <MemoryRouter initialEntries={["/runs/only-run?project_root=/tmp/demo"]}>
        <ForestContext.Provider
          value={{
            forest: {
              heads: [{ runId: "only-run", createdAt: "2026-07-30T00:00:00Z" }],
              nodes: [],
              edges: [],
              familyCount: 1,
              familyRunCount: 1,
            } as never,
            activeRunId: "only-run",
            setActiveRunId: () => {},
          }}
        >
          <LineageContext.Provider value={ctx}>
            <TableView />
          </LineageContext.Provider>
        </ForestContext.Provider>
      </MemoryRouter>,
    );

    await waitFor(() => expect(detailCalls.current.length).toBeGreaterThan(0));
    expect(getByTestId("table-view-run-picker")).toBeInTheDocument();
    fireEvent.click(getButton(/^Choose a version/));
    expect(getButton(/^Show results for run only-run/)).toHaveClass(
      "wb-run-version-picker__button",
    );
  });

  it("keeps every project Run pill available after a graph node is selected", async () => {
    const setActiveRunId = vi.fn();
    const ctx: LineageContextValue = { model: model("url-run"), selectedKey: null, select: () => {} };
    render(
      <MemoryRouter initialEntries={["/runs/url-run?project_root=/tmp/demo&tabs=node:older-only&active=node:older-only"]}>
        <WorkbenchStateProvider
          runId="run_current"
          validNodeKeys={new Set(["node:older-only"])}
        >
          <ForestContext.Provider
            value={{
              forest: {
                heads: [
                  { runId: "run_older", createdAt: "2026-07-29T00:00:00Z" },
                  { runId: "run_current", createdAt: "2026-07-30T00:00:00Z" },
                ],
                nodes: [{ nodeKey: "node:older-only", runs: ["run_older"] }],
                edges: [],
                familyCount: 1,
                familyRunCount: 2,
              } as never,
              activeRunId: "run_current",
              setActiveRunId,
            }}
          >
            <LineageContext.Provider value={ctx}>
              <TableView />
            </LineageContext.Provider>
          </ForestContext.Provider>
        </WorkbenchStateProvider>
      </MemoryRouter>,
    );

    await waitFor(() => expect(getByTestId("table-view-empty")).toBeInTheDocument());
    clickButton(/^Choose a version/);
    expect(getButton(/^Show results for run run_current/)).toBeInTheDocument();
    clickButton(/^Show results for run run_older/);
    expect(setActiveRunId).toHaveBeenCalledWith("run_older");
  });

  it("wraps fixed-width result charts in a horizontal scroll region", async () => {
    mockArtifacts.current = { groups: [seriesGroup("wide-chart")] };
    artifactJsonMock.mockResolvedValue({ payload: { rows: [] } });

    renderTable();

    const scrollRegion = await findByTestId("table-view-time-series-scroll");
    expect(scrollRegion).toHaveClass("wb-result-artifact-scroll");
    expect(scrollRegion).toHaveAttribute("tabindex", "0");
  });

  it("asks about a figure in the Agent conversation and leaves the page as it was", async () => {
    showFigure();
    renderTable();
    await waitFor(() => expect(getByTestId("figure-ask-ai-button-coef_plot")).toBeEnabled());
    const page = getByTestId("table-view-figures").textContent;
    clickByTestId("figure-ask-ai-button-coef_plot");

    await waitFor(() => expect(askSend).toHaveBeenCalledTimes(1));
    const [question, files] = askSend.mock.calls[0];
    expect(figureReference(question)).toEqual({ artifactId: "coef_plot", runId: "run-1" });
    expect(files).toEqual([]);
    expect(figureImageMock).not.toHaveBeenCalled();
    await waitFor(() => expect(getByTestId("figure-ask-ai-button-coef_plot")).toBeEnabled());
    expect(getByTestId("table-view-figures").textContent).toBe(page);
  });

  it("waits while the Agent is answering, and is hidden where there is no Agent", async () => {
    showFigure({ busy: true });
    const { unmount } = renderTable();
    await waitFor(() => expect(getByTestId("figure-ask-ai-button-coef_plot")).toBeDisabled());
    unmount();
    askAgent.current = null;
    renderTable();
    await waitFor(() => expect(getByTestId("table-view-figures")).toBeTruthy());
    expect(queryByTestId("figure-ask-ai-button-coef_plot")).toBeNull();
  });

  it("says why a figure question could not be sent", async () => {
    showFigure();
    askSend.mockRejectedValue(new Error("The Agent is not available."));
    renderTable();
    await waitFor(() => expect(getByTestId("figure-ask-ai-button-coef_plot")).toBeEnabled());
    clickByTestId("figure-ask-ai-button-coef_plot");
    expect(await screen.findByRole("alert")).toHaveTextContent("The Agent is not available.");
  });
});

describe("TableView — sending the figure image", () => {
  beforeEach(() => {
    mockDetail.current = emptyDetail;
    detailCalls.current = [];
    artifactCalls.current = [];
  });

  it("hides the choice when the model does not read images", async () => {
    showFigure();
    renderTable();
    await waitFor(() => expect(getByTestId("figure-ask-ai-button-coef_plot")).toBeTruthy());
    expect(queryByTestId("figure-send-image-coef_plot")).toBeNull();
  });

  it("is off until chosen, says where the image goes, then attaches it", async () => {
    const png = new Blob(["x"], { type: "image/png" });
    showFigure({ readsImages: true });
    figureImageMock.mockResolvedValue(png);
    renderTable();
    await waitFor(() => expect(getByTestId("figure-send-image-coef_plot")).toBeTruthy());
    expect(getByTestId("figure-send-image-coef_plot").textContent).toContain("vmodel");
    expect(getByTestId("figure-send-image-coef_plot").textContent).toContain("leaves your machine");
    expect(screen.getByRole("checkbox")).not.toBeChecked();

    clickByTestId("figure-ask-ai-button-coef_plot");
    await waitFor(() => expect(askSend).toHaveBeenCalledTimes(1));
    expect(askSend.mock.calls[0][1]).toEqual([]);

    await waitFor(() => expect(getByTestId("figure-ask-ai-button-coef_plot")).toBeEnabled());
    fireEvent.click(screen.getByRole("checkbox"));
    clickByTestId("figure-ask-ai-button-coef_plot");
    await waitFor(() => expect(askSend).toHaveBeenCalledTimes(2));
    const [image] = askSend.mock.calls[1][1] as File[];
    expect([image.name, image.type, image.size]).toEqual(["coef_plot.png", "image/png", png.size]);
  });
});
