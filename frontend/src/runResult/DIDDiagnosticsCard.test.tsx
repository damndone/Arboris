import "@testing-library/jest-dom/vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { describe, it, expect } from "vitest";
import { DIDDiagnosticsCard, type DIDDiagnostics } from "./DIDDiagnosticsCard";

const diag: DIDDiagnostics = {
  att: { estimate: 2.13, std_error: 0.41, pvalue: 0.0, ci: [1.33, 2.93],
    spec: "twfe", covariance: "robust" },
  event_study: { applicable: true, event_time: [-2, 0, 1], coef: [0.0, 1.8, 2.4],
    se: [0.3, 0.4, 0.5], ci_lower: [-0.6, 1.0, 1.4], ci_upper: [0.6, 2.6, 3.4],
    ref_period: -1 },
  parallel_trends: { test: "joint_pre_leads_f", statistic: 0.62, pvalue: 0.71,
    n_pre_leads: 1, verdict: "not_rejected", message: "ok" },
  goodman_bacon: { applicable: true, components: [
    { type: "treated_vs_untreated", weight: 0.7, estimate: 2.3 },
    { type: "later_vs_earlier", weight: 0.3, estimate: 1.1 }],
    weighted_avg: 2.06, forbidden_weight: 0.3, message: "..." },
  spec: { entity: "id", time: "year", cohort: "_did_cohort", n_treated_units: 4,
    n_never_treated: 2, staggered: true, mode: "cohort" },
};

describe("DIDDiagnosticsCard", () => {
  it("names the omitted controls and explains why a decomposition cannot stand in for the fit", () => {
    render(<DIDDiagnosticsCard diagnostics={{ ...diag,
      event_study: { ...diag.event_study, excluded_controls: ["education"], nobs: 200 },
      goodman_bacon: { applicable: false, message: "Check id=4 year=2001. Use the fitted TWFE coefficient directly.",
        weighted_avg: null, forbidden_weight: null, components: [] },
    }} />);
    expect(screen.getByText(/unadjusted.*education.*200/i)).toBeInTheDocument();
    expect(screen.getByText(/Check id=4 year=2001/)).toBeInTheDocument();
    expect(screen.queryByText(/weighted mean/i)).not.toBeInTheDocument();
    expect(screen.getByText("2.13")).toBeInTheDocument();
  });

  it("does not invent a zero estimate from an incomplete comparison record", () => {
    render(<DIDDiagnosticsCard diagnostics={{ ...diag, goodman_bacon: { ...diag.goodman_bacon, weighted_avg: null } }} />);
    expect(screen.queryByText(/weighted mean/i)).not.toBeInTheDocument();
  });

  it("does not label a missing pre-trend test as rejected or not rejected", () => {
    const unavailable: DIDDiagnostics = { ...diag, parallel_trends: { test: "joint_pre_leads_f",
      statistic: null, pvalue: null, n_pre_leads: 0, verdict: "unavailable", message: "No estimable pre-period leads." } };
    render(<DIDDiagnosticsCard diagnostics={unavailable} />);
    expect(screen.getByText(/not testable/)).toBeInTheDocument();
    expect(screen.queryByText(/^not rejected$/)).not.toBeInTheDocument();
  });

  it("shows chi-square for a Wald test without a finite denominator df", () => {
    render(<DIDDiagnosticsCard diagnostics={{ ...diag, parallel_trends: { ...diag.parallel_trends,
      statistic: 2, distribution: "chi2", statistic_definition: "wald_chi_square", df_num: 2, df_den: null } }} />);
    expect(screen.getByText(/χ²\(2\) = 2.00/)).toBeInTheDocument();
    expect(screen.queryByText(/F\(2/)).not.toBeInTheDocument();
  });

  it("shows ATT headline and verdict pill collapsed", () => {
    render(<DIDDiagnosticsCard diagnostics={diag} />);
    expect(screen.getByText(/2\.13/)).toBeInTheDocument();
    expect(screen.getByText(/not rejected/)).toBeInTheDocument();
  });

  it("reveals the full event-study table on expand", () => {
    render(<DIDDiagnosticsCard diagnostics={diag} />);
    expect(screen.queryByLabelText("did-event-study-table")).toBeNull();
    fireEvent.click(screen.getByText(/Expand full data/));
    expect(screen.getByLabelText("did-event-study-table")).toBeInTheDocument();
  });

  it("renders an 'not identified' note when event study is not applicable", () => {
    const skipped: DIDDiagnostics = { ...diag, event_study: {
      applicable: false, message: "DID_EVENT_STUDY_UNIDENTIFIED: ...",
      event_time: [], coef: [], se: [], ci_lower: [], ci_upper: [], ref_period: -1 } };
    render(<DIDDiagnosticsCard diagnostics={skipped} />);
    expect(screen.getByText(/Event study not identified/)).toBeInTheDocument();
    // ATT still shown
    expect(screen.getByText(/2\.13/)).toBeInTheDocument();
    fireEvent.click(screen.getByText(/Expand full data/));
    expect(screen.queryByLabelText("did-event-study-table")).toBeNull();
  });

  it("does not crash when event-study values contain nulls", () => {
    const withNull: DIDDiagnostics = { ...diag, event_study: {
      applicable: true, event_time: [-2, 0, 1],
      coef: [0.0, null as unknown as number, 2.4],
      se: [0.3, null as unknown as number, 0.5],
      ci_lower: [-0.6, null as unknown as number, 1.4],
      ci_upper: [0.6, 2.6, 3.4], ref_period: -1 } };
    expect(() => render(<DIDDiagnosticsCard diagnostics={withNull} />)).not.toThrow();
    fireEvent.click(screen.getByText(/Expand full data/));
    const table = screen.getByLabelText("did-event-study-table");
    expect(table).toBeInTheDocument();
    // the null cell renders an em-dash placeholder
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    // a non-null row still renders its value
    expect(screen.getByText("2.400")).toBeInTheDocument();
  });
});

it("draws event estimates at their actual times even when their interval is unavailable", () => {
  const event_study = {...diag.event_study, event_time: [-3, 0, 1], confidence_level: .925,
    ci_lower: [-1, null, 5], ci_upper: [1, 2, 2]};
  render(<DIDDiagnosticsCard diagnostics={{...diag, event_study}}/>);
  const chart = screen.getByLabelText("did-event-study-chart");
  const points = [...chart.querySelectorAll("circle")];
  expect(points.map((point) => Number(point.getAttribute("cx")))).toEqual([8, 191, 252]);
  expect(chart.querySelectorAll("line[data-interval=pointwise]")).toHaveLength(1);
  expect(screen.getByText("92.5% pointwise CI")).toBeInTheDocument();
  expect(screen.getByText(/intervals unavailable/i)).toBeInTheDocument();
  fireEvent.click(screen.getByText(/Expand full data/));
  expect(screen.getByRole("columnheader", {name: "92.5% CI"})).toBeInTheDocument();
});
