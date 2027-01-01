import "@testing-library/jest-dom/vitest";
import {fireEvent, render, screen, within} from "@testing-library/react";
import {expect, it, vi} from "vitest";
import {nobsBasis} from "../../format/inference";
import {buildEstimatedEquation} from "../../lineage/detail/sections/EstimatedEquationSection";
import {buildRegressionTablePacket, RegressionTable} from "../../report/RegressionTable";
import {CrossRunTable} from "./CrossRunTable";
import {fitStats} from "./resultModel";

const fetchDetail = vi.hoisted(() => vi.fn());
vi.mock("../../api", () => ({fetchRunDetail: fetchDetail}));

const treated = {
  model_id: "first", model_type: "weighted", aggregate_label: "Effect on the treated (ATT)",
  coefficients: {ATT: {estimate: .4}}, coefficient_roles: {ATT: "aggregate"}, fit_policy_version: 5,
  nobs_basis: "units", nobs: 60, n_rows: 480,
};
const switching = {...treated, model_id: "second", aggregate_label: "Switchers (experimental)",
  nobs: 120, n_rows: 960, method_version: 2, always_treated_excluded: 0, method_notice: "Unused controls: x"};
const rows = {model_id: "third", model_type: "linear", coefficients: {ATT: {estimate: .1}}, nobs: 480};

it("prints structural labels once and keeps original column names on genuine predictors", () => {
  render(<RegressionTable packet={buildRegressionTablePacket([treated, switching, rows], undefined, {ATT:"Age"})}/>);
  for (const model of [treated, switching]) {
    const header = screen.getByRole("rowheader", {name: "Aggregate · " + model.aggregate_label});
    expect(header).not.toHaveAttribute("title", "ATT");
  }
  expect(screen.getByRole("rowheader", {name: "Age (ATT)"})).toBeVisible();
});

it("aligns panel units with units and rows with rows across the table, equation and fit", () => {
  render(<RegressionTable packet={buildRegressionTablePacket([treated, switching, rows])}/>);
  expect(screen.getByRole("row", {name: "Units 60 120 —"})).toBeVisible();
  expect(screen.getByRole("row", {name: "Rows 480 960 480"})).toBeVisible();
  expect(screen.queryByText("Observations")).toBeNull();
  expect(fitStats(treated)).toEqual([{label:"Units", value:60}, {label:"Rows", value:480}]);
  expect(buildEstimatedEquation(treated, "y")?.meta).toContain("n=60 units (480 rows)");
});

it.each([0, 59, 130.5, Infinity, Number.MAX_SAFE_INTEGER + 1])("withholds impossible row counts (%s)", n_rows => {
  const broken = {...treated, n_rows};
  render(<RegressionTable packet={buildRegressionTablePacket([broken])}/>);
  expect(nobsBasis(broken)).toBe(" units");
  expect(screen.getByRole("row", {name:"Units 60"})).toBeVisible();
  expect(screen.queryByText("Rows")).toBeNull();
  expect(fitStats(broken)).toEqual([{label:"Units", value:60}]);
});

it("does not invent a row basis for an unverified historical sample", () => {
  const old = {...treated, nobs_basis:undefined, fit_review:[{code:"sample_basis", message:"Verify counts."}]};
  const unknown = {...switching, nobs_basis:"other"};
  render(<RegressionTable packet={buildRegressionTablePacket([old, unknown])}/>);
  expect(screen.getByRole("row", {name:"Sample size (basis unverified) 60 120"})).toBeVisible();
  expect(screen.queryByText(/^(Observations|Units|Rows)$/)).toBeNull();
  expect(nobsBasis(old)).toBe(" (basis unverified)");
  expect(fitStats(old)).toEqual([{label:"Sample size (basis unverified)", value:60}]);
});

it.each([
  [treated, rows, false],
  [{...treated, n_rows:undefined}, rows, false],
  [treated, {...switching, nobs:60}, true],
  [treated, switching, true],
] as const)("checks comparable counts and groups the method notes under their own model", async (first, second, different) => {
  fetchDetail.mockImplementation(async (_root:string, run:string) => ({model_results:[run === "a" ? first : second]}));
  render(<CrossRunTable projectRoot="/project" runIds={["a","b"]} compareFirstPair/>);
  fireEvent.click(screen.getByText("Compare saved models side by side"));
  const notice = await screen.findByLabelText("Method for a:first");
  const note = screen.queryByText("These models were estimated on different samples.");
  expect(Boolean(note)).toBe(different);
  expect(notice.closest(".wb-result-table-scroll")).toBeNull();
  expect(within(notice).getByText("weighted · a")).toBeVisible();
  expect(within(notice).getByText("Fit policy 5")).toBeVisible();
  if ("method_version" in second) {
    const method = within(screen.getByLabelText("Method for b:second"));
    expect(method.getByText("weighted · b")).toBeVisible();
    expect(method.getByText("Method version 2")).toBeVisible();
    expect(method.getByText("Unused controls: x")).toBeVisible();
    expect(method.getByText("Always-treated units excluded: 0")).toBeVisible();
  }
});

it("uses declared targets only for a new comparison of old runs and keeps the saved column intact", () => {
  const old = [treated, switching].map(({model_id, model_type, aggregate_label, coefficients}) =>
    ({model_id, model_type, aggregate_label, coefficients}));
  const original = JSON.stringify(old);
  expect(buildRegressionTablePacket([old[1]]).rows[0].label).toBe("ATT");
  const comparison = buildRegressionTablePacket([...old, rows]);
  expect(comparison.rows.map(row => row.label)).toEqual(["Aggregate · Effect on the treated (ATT)",
    "Aggregate · Switchers (experimental)", "ATT"]);
  expect(JSON.stringify(old)).toBe(original);
});
