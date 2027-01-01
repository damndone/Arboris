import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { StatisticalEvidenceTable } from "./StatisticalEvidence";
import { groupEvidence } from "./evidenceGroups";
import { rawFileName } from "./RawFiles";
import { normalizeStatisticalEvidence } from "./tableViewData";

const result = (test_id: string, more: object = {}) => ({
  test_id, test_type: test_id.split(":")[0], nobs: 100, statistic: 2, p_value: 0.03, p_value_corrected: 0.06, correction_method: "fdr_bh", effect_size: null, ...more,
});
const packet = (results: object[]) => normalizeStatisticalEvidence({
  payload_schema: "workbench.statistics.evidence-packet", schema_version: 1, multiple_comparison_policy: "Benjamini-Hochberg.", results,
})!;

const three = [
  result("cohens_d:wage:region:1:2"),
  result("cohens_d:wage:region:1:3"),
  result("levene:wage:region", { p_value: 0.2 }),
  result("shapiro_wilk:wage:region", { p_value: 0.4 }),
  result("anova_posthoc:wage:region", {
    p_value: 0.01, effect_size: { effect_size_name: "eta_squared", value: 0.25 }, correction: "tukey",
    comparisons: [{ group1: "1", group2: "2", mean_difference: 0.5, p_value: 0.04, ci_low: 0.1, ci_high: 0.9 }],
  }),
];

it("keeps every result once, in recorded order, and leaves ids it cannot read alone", () => {
  const odd = [result("paired_t_test:before:after"), result("cohens_d:a:b:c"), { test_type: "levene" }];
  const { groups, other } = groupEvidence(packet([...three, ...odd, result("cohens_d:wage:female:0:1")]).results);
  expect(groups.map((group) => [group.by, group.results.length])).toEqual([["region", 5], ["female", 1]]);
  expect(other).toHaveLength(3);
  expect(groups[0].main?.test_type).toBe("anova_posthoc");
  expect(groups[1].main?.test_type).toBe("cohens_d");
});

it("shows one row per grouping and every test behind it on request", () => {
  render(<StatisticalEvidenceTable packet={packet([...three, result("cohens_d:wage:female:0:1")])} />);
  const row = screen.getByRole("button", { name: "All tests of wage by region" }).closest("tr")!;
  expect([...row.cells].map((cell) => cell.textContent)).toEqual(["wage", "region", "100", "η² = 0.25", "0.010", "0.060", "0.200", "0.400"]);
  expect(screen.queryByText(/1 vs 3/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "All tests of wage by region" }));
  const detail = within(screen.getByRole("region", { name: "Tests of wage by region" }));
  expect(detail.getByText("Cohen's d · 1 vs 3")).toBeInTheDocument();
  expect(detail.getByText("Pair (tukey)")).toBeInTheDocument();
  expect(detail.getByText("[0.1, 0.9]")).toBeInTheDocument();
});

it("shows no single p-value for pairs that were never tested together", () => {
  render(<StatisticalEvidenceTable packet={packet([result("cohens_d:wage:region:1:2"), result("cohens_d:wage:region:1:3")])} />);
  const row = screen.getByRole("button", { name: "All tests of wage by region" }).closest("tr")!;
  expect(row.cells[4]).toHaveTextContent("—");
});

it("starts with ten groupings, shows the rest on request and filters by outcome", () => {
  const many = Array.from({ length: 12 }, (_, index) => result(`levene:${index < 11 ? "wage" : "hours"}:g${index}`));
  render(<StatisticalEvidenceTable packet={packet(many)} />);
  expect(screen.getAllByRole("button", { name: /^All tests of/ })).toHaveLength(10);
  fireEvent.click(screen.getByRole("button", { name: "Show all 12" }));
  expect(screen.getAllByRole("button", { name: /^All tests of/ })).toHaveLength(12);
  fireEvent.change(screen.getByRole("combobox", { name: "Outcome" }), { target: { value: "hours" } });
  expect(screen.getAllByRole("button", { name: /^All tests of/ })).toHaveLength(1);
});

it("names raw files without their hashes but keeps two of a kind apart", () => {
  const file = (artifact_id: string, path: string) => ({ artifact_id, path, artifact_type: "derived_data", sha256: "", step: "" });
  const hash = "be6643fb22909b6a47db1575228d71ac";
  expect(rawFileName(file(`aggregate_sha256:${hash}`, `derived/aggregate/sha256:${hash}/data.csv`))).toEqual({ name: "Aggregate", mark: "be6643", format: "CSV" });
  expect(rawFileName(file("ols_1", "model_results/ols_1.json"))).toEqual({ name: "Ols 1", mark: null, format: "JSON" });
});


it("retains verified range tails and tells the reader why a comparison has no test", () => {
  const reason = "No within-group variation in amount by group. Compare the group means descriptively.";
  const bound = { p_value: null, log_p_value: -920, p_value_display: "< 5e-324" };
  const corrected = { p_value_corrected: null, log_p_value_corrected: -919, p_value_corrected_display: "< 5e-324" };
  const pairs = [
    { group1: "A", group2: "B", ...bound },
    { group1: "B", group2: "C", ...bound, log_p_value: -5 },
    { group1: "C", group2: "D", p_value: 0.3, p_value_display: "incorrect" },
  ];
  render(<StatisticalEvidenceTable packet={packet([
    result("anova_posthoc:hours:region", { ...bound, ...corrected, comparisons: pairs }),
    result("anova_posthoc:amount:group", { statistic: null, p_value: null, warnings: [reason], inference_unavailable_reason: reason }),
  ])} />);
  for (const label of ["hours by region", "amount by group"]) {
    const button = screen.getByRole("button", { name: "All tests of " + label });
    if (button.getAttribute("aria-expanded") !== "true") fireEvent.click(button);
  }
  expect(screen.getAllByText("< 5e-324")).toHaveLength(5);
  const summary = screen.getByRole("button", { name: "All tests of hours by region" }).closest("tr")!;
  expect(summary.cells[4]).toHaveTextContent("< 5e-324");
  expect(summary.cells[5]).toHaveTextContent("< 5e-324");
  expect(screen.getByText("B vs C").closest("tr")!.cells[3]).toHaveTextContent("—");
  expect(screen.getByText("C vs D").closest("tr")!.cells[3]).toHaveTextContent("0.3");
  expect(screen.getByText(reason)).toBeVisible();
  const detail = screen.getByRole("region", { name: "Tests of amount by group" });
  const note = within(detail).getByRole("note");
  expect(note).toHaveTextContent(reason);
  expect(note.closest("caption")).toBeVisible();
  expect(screen.queryByText("incorrect")).toBeNull();
});
