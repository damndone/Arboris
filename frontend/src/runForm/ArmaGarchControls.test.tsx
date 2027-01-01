import { columnFixture } from "../apiFixtures";
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { FilePreview } from "../api";
import {
  ArmaGarchControls,
  armaGarchValidationErrors,
  buildArmaGarchModelOptions,
  createDefaultArmaGarchValue,
} from "./ArmaGarchControls";

const preview: FilePreview = {
  fileName: "vix.csv",
  sheetNames: [],
  selectedSheet: "",
  rowCount: 120,
  columnCount: 2,
  columns: [
    columnFixture("date", "datetime", 120, "time"),
    columnFixture("vix", "numeric", 115, "x"),
  ],
  previewRows: [
    { date: "2025-01-02", vix: 12.1 },
    { date: "2025-01-03", vix: 13.4 },
    { date: "2025-01-06", vix: 35.2 },
  ],
  suggestedY: "vix",
  suggestedX: [],
  excludedColumns: [],
};

describe("ArmaGarchControls", () => {
  it("keeps mixed columns available for a full audit and blocks an invalid transform", () => {
    render(<ArmaGarchControls columns={["date", "price"]}
      preview={{ ...preview, columns: [preview.columns[0], columnFixture("price", "string", 99, "x")] }}
      value={{ ...createDefaultArmaGarchValue(), timeColumn: "date", valueColumn: "price" }}
      onChange={() => {}} transformPreflightError="Correct price at source row 17." />);
    expect(screen.getByLabelText("value column")).toHaveValue("price");
    expect(screen.getByText(/Correct price at source row 17/)).toBeInTheDocument();
    expect(screen.getByLabelText("confirm transform")).toBeDisabled();
  });

  it("reports the audited exclusions separately from the gaps they bridge", () => {
    render(<ArmaGarchControls columns={["date", "vix"]} preview={preview}
      value={{ ...createDefaultArmaGarchValue(), timeColumn: "date", valueColumn: "vix" }}
      onChange={() => {}} transformPreflight={{
        schema_version: 1, source_row_count: 120, analysis_row_count: 114,
        diagnostics: [{ code: "MISSING_OBSERVATIONS_EXCLUDED",
          evidence: { excluded_blank_count: 5, excluded_declared_count: 1, bridged_gaps: 2 } }],
        transform_profiles: {}, transform_confirmation_required: true,
        recommendation: { transform_id: "diff_1", score: 1, reason: "Change." },
      }} />);
    expect(screen.getByText(/5 blank.*1 declared.*2 gaps/i)).toBeInTheDocument();
  });

  it("shows the five review steps and immutable-source boundary", () => {
    render(
      <ArmaGarchControls
        columns={["date", "vix"]}
        preview={preview}
        value={createDefaultArmaGarchValue()}
        onChange={() => {}}
      />,
    );

    expect(screen.getByText(/1\. Select time and value/i)).toBeInTheDocument();
    expect(screen.getByText(/2\. Review time index and data quality/i)).toBeInTheDocument();
    expect(screen.getByText(/3\. Review and confirm transform/i)).toBeInTheDocument();
    expect(screen.getByText(/4\. Configure bounded search/i)).toBeInTheDocument();
    expect(screen.getByText(/5\. Review execution graph/i)).toBeInTheDocument();
    expect(screen.getByText(/source table will not be modified/i)).toBeInTheDocument();
    expect(screen.getByLabelText("time column")).toContainHTML("date");
    expect(screen.getByLabelText("value column")).not.toContainHTML("date");
  });

  it("requires a user action to confirm the selected transform", () => {
    const onChange = vi.fn();
    const value = {
      ...createDefaultArmaGarchValue(),
      timeColumn: "date",
      valueColumn: "vix",
    };
    const { rerender } = render(
      <ArmaGarchControls
        columns={["date", "vix"]}
        preview={preview}
        value={value}
        onChange={onChange}
      />,
    );

    fireEvent.change(screen.getByLabelText("transform"), {
      target: { value: "log_level" },
    });
    expect(onChange).toHaveBeenLastCalledWith({
      ...value,
      transform: "log_level",
      transformConfirmed: false,
    });

    const changed = {
      ...value,
      transform: "log_level" as const,
      transformConfirmed: false,
    };
    rerender(
      <ArmaGarchControls
        columns={["date", "vix"]}
        preview={preview}
        value={changed}
        onChange={onChange}
      />,
    );
    fireEvent.click(screen.getByLabelText(/confirm transform/i));
    expect(onChange).toHaveBeenLastCalledWith({
      ...changed,
      transformConfirmed: true,
    });
  });

  it("requires an explicit user choice before dropping missing values", () => {
    const onChange = vi.fn();
    const value = {
      ...createDefaultArmaGarchValue(),
      timeColumn: "date",
      valueColumn: "vix",
      transformConfirmed: true,
    };
    render(
      <ArmaGarchControls
        columns={["date", "vix"]}
        preview={preview}
        value={value}
        onChange={onChange}
      />,
    );

    expect(screen.getByLabelText("block missing values")).toBeChecked();
    fireEvent.click(screen.getByLabelText("confirm drop missing values"));

    expect(onChange).toHaveBeenLastCalledWith({
      ...value,
      missingValuePolicy: "drop_missing_confirmed",
      transformConfirmed: false,
    });
  });

  it("shows the full-data backend recommendation instead of inferring from preview rows", () => {
    render(
      <ArmaGarchControls
        columns={["date", "vix"]}
        preview={preview}
        transformPreflight={{
          schema_version: 1,
          source_row_count: 2610,
          analysis_row_count: 2542,
          diagnostics: [],
          transform_profiles: {},
          recommendation: {
            transform_id: "log_return_pct",
            score: 4.2,
            reason: "Full-series stationarity evidence favors changes.",
          },
          transform_confirmation_required: true,
        }}
        transformPreflightError={null}
        value={{
          ...createDefaultArmaGarchValue(),
          timeColumn: "date",
          valueColumn: "vix",
        }}
        onChange={() => {}}
      />,
    );

    expect(screen.getByText(/System suggestion: Log difference/)).toBeInTheDocument();
    expect(screen.getByText(/Full-series stationarity evidence/)).toBeInTheDocument();
    expect(screen.getByText(/2,542 of 2,610 source rows/)).toBeInTheDocument();
  });

  it("builds the exact backend contract for manual ARMA-GARCH", () => {
    const value = {
      ...createDefaultArmaGarchValue(),
      timeColumn: "date",
      valueColumn: "vix",
      transform: "log_return_pct" as const,
      transformConfirmed: true,
      missingValuePolicy: "drop_missing_confirmed" as const,
      selectionMode: "manual" as const,
      armaP: 2,
      armaQ: 1,
      constantMode: "include" as const,
      varianceModel: "garch" as const,
      garchP: 1,
      garchQ: 1,
      estimationStrategy: "sequential" as const,
      innovationDistribution: "student_t" as const,
      validationN: 24,
      refitEvery: 3,
    };

    expect(buildArmaGarchModelOptions(value, "upload:vix.csv")).toMatchObject({
      dataset_ref: "upload:vix.csv",
      time_column: "date",
      value_column: "vix",
      transform: "log_return_pct",
      transform_confirmed: true,
      missing_value_policy: "drop_missing_confirmed",
      selection_mode: "manual",
      arma: { p: 2, q: 1, constant_mode: "include" },
      variance: { model: "garch", garch_p: 1, garch_q: 1 },
      estimation_strategy: "sequential",
      innovation_distribution: "student_t",
      validation: { validation_n: 24, refit_every: 3 },
    });
  });

  it("blocks non-integer and out-of-range execution controls before submit", () => {
    const errors = armaGarchValidationErrors({
      ...createDefaultArmaGarchValue(),
      timeColumn: "date",
      valueColumn: "vix",
      transformConfirmed: true,
      selectionMode: "manual",
      armaP: 11,
      garchQ: 0,
      validationN: 0,
      refitEvery: 1.5,
      randomSeed: -1,
    });

    expect(errors).toEqual(expect.arrayContaining([
      expect.stringMatching(/AR order/),
      expect.stringMatching(/GARCH q/),
      expect.stringMatching(/Validation observations/),
      expect.stringMatching(/Refit frequency/),
      expect.stringMatching(/Random seed/),
    ]));
  });
});

it("classical mode is explicit and enforces a refit at every origin", () => {
  const onChange = vi.fn();
  const value = { ...createDefaultArmaGarchValue(), evaluationMode: "classical_replication" as const, refitEvery: 1 };
  render(<ArmaGarchControls columns={["date", "vix"]} preview={preview} value={value} onChange={onChange} />);
  expect(screen.getByLabelText("evaluation mode")).toHaveValue("classical_replication");
  expect(screen.getByLabelText("refit every")).toBeDisabled();
  expect(screen.getByText(/retrospective.*independent/i)).toBeInTheDocument();
  expect(armaGarchValidationErrors({ ...value, timeColumn: "date", valueColumn: "vix", transformConfirmed: true, validationN: 509 })).toEqual([]);
  expect(armaGarchValidationErrors({ ...value, refitEvery: 2 })).toContain("Classical replication requires a refit at every origin");
});

it.each(["joint", "auto"] as const)("accepts normal manual MA orders with %s estimation", (estimationStrategy) => {
  const value = {...createDefaultArmaGarchValue(),timeColumn:"date",valueColumn:"vix",
    transformConfirmed:true,selectionMode:"manual" as const,armaQ:1,estimationStrategy};
  expect(armaGarchValidationErrors(value)).toEqual([]);
  expect(armaGarchValidationErrors({...value,innovationDistribution:"student_t"})).toContain(
    "Joint estimation with MA terms requires normal innovations",
  );
  expect(armaGarchValidationErrors({...value,innovationDistribution:"student_t",estimationStrategy:"sequential"})).toEqual([]);
});
