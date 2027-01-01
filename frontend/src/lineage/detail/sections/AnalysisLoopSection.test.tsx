import { expectContent, expectNoTestId, expectTestId } from "../../../fixtures/testControls";
import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ProjectRootProvider } from "../../../workbench/ProjectRootContext";
import { ForestContext } from "../../../workbench/ForestContext";
import type { GraphViewNode } from "../../api/graphViewTypes";
import { fetchAnalysisLoopPackets } from "../../api/analysisLoop";
import { AgentAvailability } from "../../../workbench/featureFlags";
import { AnalysisLoopSection } from "./AnalysisLoopSection";

vi.mock("../../api/analysisLoop", () => ({
  fetchAnalysisLoopPackets: vi.fn(),
}));

const fetchPackets = vi.mocked(fetchAnalysisLoopPackets);

function node(
  overrides: Partial<GraphViewNode> & { runs?: string[] } = {},
): GraphViewNode {
  return {
    id: "node-child",
    nodeKey: "node-child",
    raw: null,
    stage: "model",
    kind: "model",
    title: "Clustered OLS",
    summary: "OLS",
    parentStageId: null,
    trust: "ok",
    decisions: [],
    runs: ["run-child"],
    ...overrides,
  } as GraphViewNode;
}

function response(): Record<string, unknown> {
  return {
    status: "complete",
    run: {
      run_id: "run-child",
      status: "completed",
      model: "ols",
      contract_version: "ols_result_contract_v1",
      covariance: "clustered",
      covariance_wire: "clustered",
      entity_col: "company_id",
      stable_result_ids: ["coef:treatment"],
      primary_estimand: { result_id: "coef:treatment", role: "primary" },
      analysis_sample: { row_count: 428, row_order: [] },
      fingerprints: {},
    },
    source_run: {
      run_id: "run-source",
      status: "completed",
      model: "ols",
      contract_version: "ols_result_contract_v1",
      covariance: "unadjusted",
      covariance_product: "conventional",
      covariance_wire: "unadjusted",
      entity_col: null,
      stable_result_ids: ["coef:treatment"],
      primary_estimand: { result_id: "coef:treatment", role: "primary" },
      analysis_sample: { row_count: 428, row_order: [] },
      fingerprints: {},
    },
    packet: {
      child_run_id: "run-child",
      source_run_id: "run-source",
      plan_diff: {
        product_patch: { covariance: "clustered", cluster_variable: "company_id" },
        wire_patch: { covariance: "clustered", entity_col: "company_id" },
        plan_hash: "plan-hash-1",
        canonical_patch_hash: "patch-hash-1",
        invariants: { sample: "unchanged", point_estimation: "unchanged" },
      },
      validation_packet: {
        status: "complete",
        overall_status: "warning",
        checks: [
          {
            check_id: "model.standard_errors",
            status: "warning",
            severity: "warning",
            reason_code: "SMALL_CLUSTER_COUNT",
            expected: "pass",
            observed: "warning",
            evidence_refs: ["diagnostic:cluster-count"],
          },
        ],
      },
      compare_packet: {
        compare_status: "complete",
        source_run_id: "run-source",
        child_run_id: "run-child",
        target: { result_id: "coef:treatment", role: "primary" },
        data_diff: { changed: false },
        parameter_diff: { inference_config: { changed: true } },
        result_diff: { "coef:treatment": { status: "complete" } },
        conclusion_diff: {
          status: "complete",
          classification: "SIGNIFICANCE_LOST",
          target_result_id: "coef:treatment",
        },
        validation_status: "complete",
        integrity_findings: [],
      },
    },
    children: [],
  };
}

function renderSection() {
  return render(
    <ProjectRootProvider projectRoot="/tmp/project">
      <AnalysisLoopSection node={node()} />
    </ProjectRootProvider>,
  );
}

function renderSectionForActiveRun(activeRunId: string) {
  const selected = node({ runs: ["run-older", activeRunId] });
  return render(
    <ProjectRootProvider projectRoot="/tmp/project">
      <ForestContext.Provider
        value={{
          forest: {
            schemaVersion: 4,
            legacy: false,
            nodes: [selected as never],
            edges: [],
            heads: [],
            familyCount: 0,
            familyRunCount: 2,
          },
          activeRunId,
          setActiveRunId: vi.fn(),
        }}
      >
        <AnalysisLoopSection node={selected} />
      </ForestContext.Provider>
    </ProjectRootProvider>,
  );
}

describe("AnalysisLoopSection", () => {
  it("asks for nothing and shows nothing while the Agent is off", () => {
    const { container } = render(
      <AgentAvailability.Provider value={false}>
        <ProjectRootProvider projectRoot="/tmp/project"><AnalysisLoopSection node={node()} /></ProjectRootProvider>
      </AgentAvailability.Provider>,
    );
    expect(container).toBeEmptyDOMElement();
    expect(fetchAnalysisLoopPackets).not.toHaveBeenCalled();
  });

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders backend source facts, PlanDiff, validation checks, and four-layer compare", async () => {
    fetchPackets.mockResolvedValue(response() as never);
    renderSection();

    expectTestId("analysis-loop-loading");
    expect(await screen.findByTestId("analysis-loop-section")).toBeInTheDocument();
    expect(fetchPackets).toHaveBeenCalledWith("/tmp/project", "run-child");
    expectContent("analysis-loop-run-facts", "OLS contract ols_result_contract_v1");
    expectContent("analysis-loop-source-facts", "conventional");
    expectContent("analysis-loop-plan-diff", "company_id");
    expectContent("analysis-loop-validation", "warning");
    expectContent("analysis-loop-validation", "SMALL_CLUSTER_COUNT");
    expectContent("analysis-loop-compare", "complete");
    expectContent("analysis-loop-compare", "SIGNIFICANCE_LOST");
    expectContent("analysis-loop-compare", "run-source");
  });

  it("keeps an absent packet visible without inventing a target or result", async () => {
    fetchPackets.mockResolvedValue({
      ...(response() as object),
      status: "absent",
      packet: null,
      children: [],
    } as never);
    renderSection();

    expect(await screen.findByTestId("analysis-loop-section")).toBeInTheDocument();
    expectContent("analysis-loop-status", "absent");
    expectContent("analysis-loop-primary-target", "Not selected");
    expectNoTestId("analysis-loop-compare");
  });

  it("does not mislabel a non-OLS run as an OLS contract", async () => {
    fetchPackets.mockResolvedValue({
      ...(response() as object),
      status: "absent",
      run: {
        ...(response() as { run: object }).run,
        model: "linear_mixed_effects",
        contract_version: null,
      },
      packet: null,
      children: [],
    } as never);
    renderSection();

    expect(await screen.findByTestId("analysis-loop-run-facts")).toHaveTextContent(
      "linear_mixed_effects contract —",
    );
    expect(screen.getByTestId("analysis-loop-run-facts")).not.toHaveTextContent(
      "OLS contract",
    );
  });

  it("uses the selected graph model label when no analysis-loop contract exists", async () => {
    fetchPackets.mockResolvedValue({
      ...(response() as object),
      status: "absent",
      run: {
        ...(response() as { run: object }).run,
        model: null,
        contract_version: null,
      },
      packet: null,
      children: [],
    } as never);
    render(
      <ProjectRootProvider projectRoot="/tmp/project">
        <AnalysisLoopSection node={node({ title: "linear_mixed_effects (primary)" })} />
      </ProjectRootProvider>,
    );

    expect(await screen.findByTestId("analysis-loop-run-facts")).toHaveTextContent(
      "linear_mixed_effects (primary) contract —",
    );
  });

  it("fetches the packet for the active run when a forest node is shared", async () => {
    fetchPackets.mockResolvedValue(response() as never);
    renderSectionForActiveRun("run-child");

    expect(await screen.findByTestId("analysis-loop-section")).toBeInTheDocument();
    expect(fetchPackets).toHaveBeenCalledWith("/tmp/project", "run-child");
  });

  it("shows a stable backend error instead of silently hiding the section", async () => {
    fetchPackets.mockRejectedValue(new Error("RUN_CONTRACT_UNSUPPORTED"));
    renderSection();

    expect(await screen.findByTestId("analysis-loop-error")).toHaveTextContent(
      "RUN_CONTRACT_UNSUPPORTED",
    );
  });
});
