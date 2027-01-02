import { describe, expect, it } from "vitest";
import type { ForestViewModel } from "../lineage/api/graphViewTypes";
import { datasetOverviews, failureReason, formulaText, keyCoefficient, projectSummary, runOverviews } from "./runOverview";

const coefficient = (term: string, estimate: number, p_value: number) =>
  ({ term, label: term, estimate, p_value, intervals: [], saved_interval: { level: 0.95, lower: estimate - 1, upper: estimate + 1 } });

const forest = {
  heads: [{ runId: "b", createdAt: "2026-12-23T10:00:00Z" }, { runId: "a", createdAt: "2026-12-22T10:00:00Z" }],
  nodes: [
    { kind: "dataset_stage", opNodeId: "stage:raw", nodeKey: "raw", title: "Raw input data", summary: "Raw: 3908 rows × 19 cols", runs: ["a", "b"], cardPreview: { title: "panel.csv", lines: [] } },
    { kind: "model", nodeKey: "m", title: "negative_binomial (primary)", runs: ["b"], cardPreview: { title: "Negative binomial", lines: ["n=3,796 · y=sick_days", "Covariance: nonrobust"] } },
    { kind: "report", nodeKey: "r", title: "HTML report", runs: ["b"], cardPreview: { title: "", lines: [], detail: "First saved non-intercept coefficient: region.", report: { model_id: "m", default_term: "region", coefficients: [coefficient("Intercept", 9, 0), coefficient("region", 4, 0.001), coefficient("trained", -3, 0.6)] } } },
  ],
} as unknown as ForestViewModel;

const run = (run_id: string, started_at: string, status = "completed") => ({ run_id, started_at, status, mode: "auto", y: "sick_days", x: ["trained", "region"] });

describe("what an analysis did, on one line", () => {
  it("joins the run list with the map, newest first, and numbers from the oldest", () => {
    const [newest, oldest] = runOverviews([run("a", "2026-12-22T10:00:00Z", "failed"), run("b", "2026-12-23T10:00:00Z")], forest);
    expect(newest).toMatchObject({ runId: "b", number: 2, model: "Negative binomial", observations: "3,796", covariance: "nonrobust", modelNodeKey: "m" });
    expect(newest.result).toEqual({ label: "trained", estimate: -3, lower: -4, upper: -2, p: 0.6 });
    expect(oldest).toMatchObject({ runId: "a", number: 1, status: "failed", model: null, result: null });
  });

  it("shows the predictor the user listed first when the graph has no main coefficient, whatever its p-value", () => {
    const card = (coefficients: ReturnType<typeof coefficient>[]) =>
      ({ detail: "First saved non-intercept coefficient: educ.", report: { model_id: "m", default_term: "educ", coefficients } }) as never;
    const saved = [coefficient("Intercept", 1, 0), coefficient("educ", 2, 0.0001), coefficient("trained", 3, 0.9)];
    expect(keyCoefficient(card(saved), ["trained", "educ"])?.term).toBe("trained");
    expect(keyCoefficient(card(saved), ["absent"])?.term).toBe("educ");
    expect(keyCoefficient(card([coefficient("const", 1, 0)]), ["trained"])).toBeNull();
  });

  it("follows the graph's main coefficient, such as the instrumented variable, and shows none when that one is missing", () => {
    const coefficients = [coefficient("exper", 1, 0), coefficient("educ", 2, 0.4)];
    const instrumented = { detail: "First saved endogenous coefficient: educ.", report: { model_id: "m", default_term: "educ", coefficients } } as never;
    const missing = { detail: "The recorded primary coefficient is unavailable. Choose a saved coefficient.", report: { model_id: "m", default_term: null, coefficients } } as never;
    expect(keyCoefficient(instrumented, ["exper"])?.term).toBe("educ");
    expect(keyCoefficient(missing, ["exper"])).toBeNull();
  });

  it("lists the imported files with their size and use", () => {
    expect(datasetOverviews(forest)).toEqual([{ nodeKey: "raw", name: "panel.csv", size: "3,908 rows × 19 columns", runIds: ["a", "b"] }]);
  });

  it("shortens long formulas and long failures without losing the full text", () => {
    expect(formulaText({ outcome: "y", predictors: ["a", "b", "c", "d"], mode: null }, 2)).toBe("y on a, b +2");
    expect(formulaText({ outcome: "y", predictors: ["a", "b", "c"], mode: null }, 2)).toBe("y on a, b, c");
    expect(formulaText({ outcome: null, predictors: [], mode: "notebook_source" })).toBe("Imported data");
    expect(formulaText({ outcome: null, predictors: [], mode: "time_series" })).toBe("Time series");
    const message = "\nNot full rank. Set check_rank=False.\nMore";
    expect(failureReason({ issues: [{ severity: "BLOCKER", code: "X", message }] } as never)).toEqual({ short: "Not full rank.", full: message.trim() });
    expect(failureReason({ issues: [] } as never)).toBeNull();
  });

  it("names the newest estimate for the folded bottom bar", () => {
    expect(projectSummary(forest)).toMatch(/^Latest: Negative binomial for sick_days · .* · 2 analyses$/);
    expect(projectSummary(null)).toBeNull();
  });
});
