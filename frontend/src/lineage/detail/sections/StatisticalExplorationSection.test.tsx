import {
  clickButton, clickByTestId, expectButton, expectContent,
  expectTestId, findByTestId, getByTestId, queryByTestId,
} from "../../../fixtures/testControls";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { StatisticalExplorationSection } from "./StatisticalExplorationSection";
import type { GraphViewNode } from "../../api/graphViewTypes";

const { resolvedMock, contextMock, schemaMock, previewMock, confirmMock, olsMock } = vi.hoisted(() => ({
  resolvedMock: { current: null as unknown },
  contextMock: { current: null as unknown },
  schemaMock: vi.fn(),
  previewMock: vi.fn(),
  confirmMock: vi.fn(),
  olsMock: vi.fn(),
}));

vi.mock("../NodeOperationContextProvider", () => ({
  useResolvedNodeOperationContext: () => resolvedMock.current,
}));
vi.mock("../../../workbench/ProjectRootContext", () => ({
  useProjectRootOptional: () => contextMock.current,
}));
vi.mock("../../dataOperations", () => ({
  fetchDataColumnCastContext: (...args: unknown[]) => schemaMock(...args),
}));
vi.mock("../../statisticalExploration", () => ({
  previewStatisticalExploration: (...args: unknown[]) => previewMock(...args),
  confirmStatisticalExploration: (...args: unknown[]) => confirmMock(...args),
  createStatisticalOlsContext: (...args: unknown[]) => olsMock(...args),
}));

function node(): GraphViewNode {
  return {
    id: "stage:raw",
    nodeKey: "stage:raw",
    raw: { id: "stage:raw", payload_ref: "data.csv" },
    stage: "source",
    kind: "dataset_stage",
    title: "Raw data",
    parentStageId: null,
    trust: "ok",
    decisions: [],
  };
}

describe("StatisticalExplorationSection", () => {
  beforeEach(() => {
    contextMock.current = "/tmp/project";
    resolvedMock.current = {
      ok: true,
      context: {
        ownership: { owner_run_id: "run-1" },
        operation_target: { op_node_id: "stage:raw" },
      },
    };
    schemaMock.mockResolvedValue({
      source_run_id: "run-1",
      source_node_id: "stage:raw",
      source_artifact_id: "source_data",
      row_count: 12,
      columns: [
        { name: "year", dtype: "int64" },
        { name: "middle", dtype: "int64" },
        { name: "bdsnew", dtype: "int64" },
        { name: "pfl", dtype: "float64" },
      ],
    });
    previewMock.mockResolvedValue({
      spec: { operation: "summarize" },
      preview: {
        status: "ready",
        fingerprint: "fp-1",
        source_sha256: "sha-1",
        source_artifact_id: "source_data",
        result: {
          filtered_row_count: 2,
          missing_policy: "variablewise",
          variables: { bdsnew: { obs: 2, mean: 316045, std_dev: 304098.34, min: 101015, max: 531075 } },
        },
      },
    });
  confirmMock.mockResolvedValue({
      status: "completed",
      exploration: { artifact_id: "statistical_exploration_fp-1" },
    });
    olsMock.mockResolvedValue({
      status: "draft_created",
      draft: { draft_id: "draft_ols_1" },
      draft_hash: "hash-1",
      exploration: { artifact_id: "statistical_exploration_fp-1" },
    });
  });

  it("supports multiple typed filters combined with AND before preview and confirm", async () => {
    render(<StatisticalExplorationSection node={node()} />);

    await waitFor(() => expectTestId("statistical-exploration-section"));
    expectContent("statistical-exploration-source", "source_data");

    clickByTestId("statistical-exploration-add-filter");
    clickByTestId("statistical-exploration-add-filter");
    fireEvent.change(getByTestId("statistical-filter-column-0"), { target: { value: "year" } });
    fireEvent.change(getByTestId("statistical-filter-value-0"), { target: { value: "1998" } });
    fireEvent.change(getByTestId("statistical-filter-column-1"), { target: { value: "middle" } });
    fireEvent.change(getByTestId("statistical-filter-value-1"), { target: { value: "0" } });

    clickByTestId("statistical-exploration-preview");
    await waitFor(() => expectTestId("statistical-exploration-result"));
    const request = previewMock.mock.calls[0][1] as { filters: Array<{ column: string; value: number }> };
    expect(request.filters).toEqual([
      { column: "year", operator: "eq", value: 1998 },
      { column: "middle", operator: "eq", value: 0 },
    ]);
    expectContent("statistical-exploration-result", "Rows after filters: 2");

    clickByTestId("statistical-exploration-confirm");
    await waitFor(() => expectTestId("statistical-exploration-complete"));
    expect(confirmMock).toHaveBeenCalledWith("/tmp/project", expect.objectContaining({
      preview_fingerprint: "fp-1",
    }));
  });

  it("does not render for a model node", () => {
    render(<StatisticalExplorationSection node={{ ...node(), kind: "model" }} />);
    expect(queryByTestId("statistical-exploration-section")).not.toBeInTheDocument();
  });

  it("creates a reviewable OLS Draft without running a model", async () => {
    render(<StatisticalExplorationSection node={node()} />);
    await waitFor(() => expectTestId("statistical-exploration-section"));
    clickByTestId("statistical-exploration-preview");
    await waitFor(() => expectTestId("statistical-ols-context"));
    expect(getByTestId("statistical-ols-predictors")).toHaveClass("statistical-ols-predictors-grid");
    expect(getByTestId("statistical-ols-predictor-pfl").parentElement).toHaveClass("statistical-ols-predictor-option");
    fireEvent.change(getByTestId("statistical-ols-outcome"), { target: { value: "bdsnew" } });
    clickByTestId("statistical-ols-predictor-pfl");
    clickByTestId("statistical-ols-context-submit");
    await waitFor(() => expectTestId("statistical-ols-context-link"));
    expect(olsMock).toHaveBeenCalledWith("/tmp/project", expect.objectContaining({
      outcome_column: "bdsnew",
      predictor_columns: ["pfl"],
      preview_fingerprint: "fp-1",
    }));
    expect(getByTestId("statistical-ols-context-link")).toHaveAttribute(
      "href",
      "/pipeline-drafts/draft_ols_1?project_root=%2Ftmp%2Fproject",
    );
  });

  it("builds a typed year-wise summarize request without code", async () => {
    render(<StatisticalExplorationSection node={node()} />);
    await waitFor(() => expectTestId("statistical-exploration-section"));
    fireEvent.change(getByTestId("statistical-exploration-group-by"), { target: { value: "year" } });
    fireEvent.change(getByTestId("statistical-exploration-group-values"), { target: { value: "1998, 2002, 2006, 2010, 2014, 2016" } });
    clickByTestId("statistical-exploration-preview");
    await waitFor(() => expectTestId("statistical-exploration-result"));
    const request = previewMock.mock.calls[previewMock.mock.calls.length - 1]?.[1] as { options: { group_by: string; group_values: number[] } };
    expect(request.options).toEqual({
      group_by: "year",
      group_values: [1998, 2002, 2006, 2010, 2014, 2016],
    });
  });

  it("passes compact picker changes into the typed preview request", async () => {
    render(<StatisticalExplorationSection node={node()} />);
    await waitFor(() => expectTestId("statistical-exploration-section"));

    clickButton(/4 variables selected/i);
    fireEvent.click(screen.getByRole("checkbox", { name: "pfl" }));
    expectButton(/3 variables selected/i);

    clickByTestId("statistical-exploration-preview");
    await waitFor(() => expectTestId("statistical-exploration-result"));
    const request = previewMock.mock.calls[previewMock.mock.calls.length - 1]?.[1] as { selected_columns: string[] };
    expect(request.selected_columns).toEqual(["year", "middle", "bdsnew"]);
  });

  it("keeps grouped result details out of the right panel", async () => {
    previewMock.mockResolvedValueOnce({
      spec: { operation: "summarize" },
      preview: {
        status: "ready",
        fingerprint: "fp-grouped",
        source_sha256: "sha-1",
        source_artifact_id: "source_data",
        result: {
          filtered_row_count: 4110,
          groups: [
            {
              value: 1998,
              filtered_row_count: 685,
              variables: { bdsnew: { obs: 685, mean: 314738.1 } },
            },
          ],
        },
      },
    });
    render(<StatisticalExplorationSection node={node()} />);
    await waitFor(() => expectTestId("statistical-exploration-section"));
    fireEvent.change(getByTestId("statistical-exploration-group-by"), { target: { value: "year" } });
    fireEvent.change(getByTestId("statistical-exploration-group-values"), { target: { value: "1998" } });
    clickByTestId("statistical-exploration-preview");
    const result = await findByTestId("statistical-exploration-result");
    expect(result).toHaveTextContent("1 group");
    expect(result).not.toHaveTextContent("bdsnew");
    expect(queryByTestId("statistical-exploration-group-0")).not.toBeInTheDocument();
  });

  it("sends the chosen standard errors with the OLS handoff", async () => {
    // The genesis Draft carries no editable_schema, so this select is the only
    // place on the whole path where the covariance can be chosen at all.
    render(<StatisticalExplorationSection node={node()} />);
    await waitFor(() => expectTestId("statistical-exploration-section"));
    clickByTestId("statistical-exploration-preview");
    await waitFor(() => expectTestId("statistical-ols-context"));
    fireEvent.change(getByTestId("statistical-ols-outcome"), { target: { value: "bdsnew" } });
    clickByTestId("statistical-ols-predictor-pfl");
    fireEvent.change(getByTestId("statistical-ols-covariance"), { target: { value: "unadjusted" } });
    clickByTestId("statistical-ols-context-submit");

    await waitFor(() => expectTestId("statistical-ols-context-link"));
    expect(olsMock).toHaveBeenCalledWith(
      "/tmp/project",
      expect.objectContaining({ covariance: "unadjusted" }),
    );
  });

  it("types a boolean filter value as a boolean, not the string 'true'", async () => {
    // A derived percentile indicator is a boolean column. Sending "true" made
    // every row compare unequal and produced a silently empty group.
    schemaMock.mockResolvedValue({
      source_run_id: "run-1",
      source_node_id: "stage:raw",
      source_artifact_id: "source_data",
      row_count: 12,
      columns: [
        { name: "year", dtype: "int64" },
        { name: "small_school", dtype: "boolean" },
      ],
    });
    render(<StatisticalExplorationSection node={node()} />);
    await waitFor(() => expectTestId("statistical-exploration-section"));
    clickByTestId("statistical-exploration-add-filter");
    fireEvent.change(getByTestId("statistical-filter-column-0"), { target: { value: "small_school" } });
    fireEvent.change(getByTestId("statistical-filter-value-0"), { target: { value: "true" } });
    clickByTestId("statistical-exploration-preview");

    await waitFor(() => expectTestId("statistical-exploration-result"));
    const request = previewMock.mock.calls[previewMock.mock.calls.length - 1]?.[1] as {
      filters: Array<{ value: unknown }>;
    };
    expect(request.filters[0].value).toBe(true);
    fireEvent.change(getByTestId("statistical-filter-column-0"), { target: { value: "year" } });
    fireEvent.change(getByTestId("statistical-filter-value-0"), { target: { value: "9007199254740993" } });
    clickByTestId("statistical-exploration-preview");
    await waitFor(() => expect(previewMock.mock.calls[previewMock.mock.calls.length - 1]?.[1]).toMatchObject({
      filters: [{ column: "year", value: "9007199254740993" }],
    }));
  });

  it("keeps scientific notation exact and blocks an invalid comparison before preview", async () => {
    render(<StatisticalExplorationSection node={node()} />);
    await waitFor(() => expectTestId("statistical-exploration-section"));
    clickByTestId("statistical-exploration-add-filter");
    fireEvent.change(getByTestId("statistical-filter-value-0"), { target: { value: "9.007199254740993e15" } });
    clickByTestId("statistical-exploration-preview");
    await waitFor(() => expectTestId("statistical-exploration-result"));
    expect(previewMock.mock.calls[previewMock.mock.calls.length - 1][1].filters[0].value).toBe("9007199254740993");
    fireEvent.change(getByTestId("statistical-filter-value-0"), { target: { value: "1e-400" } });
    expect(await screen.findByTestId("statistical-exploration-error")).toHaveTextContent(/year.*exact/i);
    expect(getByTestId("statistical-exploration-preview")).toBeDisabled();
  });

  it("warns when a typed group value matched no row", async () => {
    previewMock.mockResolvedValueOnce({
      spec: { operation: "summarize" },
      preview: {
        status: "ready",
        fingerprint: "fp-empty",
        source_sha256: "sha-1",
        source_artifact_id: "source_data",
        result: {
          filtered_row_count: 4110,
          groups: [
            { value: 1998, filtered_row_count: 685, variables: {} },
            { value: 2061, filtered_row_count: 0, variables: {} },
          ],
          empty_group_values: [2061],
        },
      },
    });
    render(<StatisticalExplorationSection node={node()} />);
    await waitFor(() => expectTestId("statistical-exploration-section"));
    fireEvent.change(getByTestId("statistical-exploration-group-by"), { target: { value: "year" } });
    fireEvent.change(getByTestId("statistical-exploration-group-values"), { target: { value: "1998, 2061" } });
    clickByTestId("statistical-exploration-preview");

    const warning = await findByTestId("statistical-exploration-empty-groups");
    expect(warning).toHaveTextContent("2061");
  });
});
