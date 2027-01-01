import { expectContent } from "../fixtures/testControls";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import {
  FamilyEvidence,
  type FamilyModelResult,
} from "./FamilyEvidence";

const ordinalResult = {
  contract: "workbench.ordinal_logit.result.v1",
  schema_version: 1,
  model_id: "ordinal_logit_1",
  model_type: "ordinal_logit",
  outcome_levels: ["low", "middle", "high"],
  link: "logit",
  coefficients: {},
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
} as unknown as FamilyModelResult;

const multinomialResult = {
  contract: "workbench.multinomial_logit.result.v1",
  schema_version: 1,
  model_id: "multinomial_logit_1",
  model_type: "multinomial_logit",
  outcome_levels: ["blue", "red", "green"],
  base_category: "green",
  coefficients: {},
  relative_risk_ratios: {
    "red:education": { relative_risk_ratio: 1.8, ci_lower: 1.1, ci_upper: 2.9 },
  },
  predicted_probabilities: {
    blue: [0.2],
    red: [0.5],
    green: [0.3],
  },
  marginal_effects: [{
    variable: "education",
    "red:education": 0.08,
    "blue:education": -0.03,
  }],
} as unknown as FamilyModelResult;

const survivalResult = {
  schema_version: 1,
  model_id: "survival_cox_1",
  model_type: "survival_cox",
  coefficients: {},
  hazard_ratios: { treatment: 0.72 },
  survival_evidence_artifact: "survival_evidence",
} as unknown as FamilyModelResult;

const survivalEvidence = {
  contract: "workbench.survival.v1",
  model_type: "survival_cox",
  duration_column: "duration",
  event_column: "event",
  entry_column: null,
  nobs: 8,
  censoring: { events: 5, censored: 3 },
  time_to_event: { duration_column: "duration", event_column: "event", entry_column: null },
  kaplan_meier: [{ group: "all", time: 2, survival: 0.875, n_at_risk: 8 }],
  log_rank: { status: "computed", statistic: 3.2, p_value: 0.07, groups: ["control", "treated"] },
  risk_set: [{ time: 2, at_risk: 8, events: 1, censored: 0 }],
  schoenfeld: [{ variable: "treatment", time_correlation: -0.12, status: "computed", residuals: [] }],
} as const;

const quantileResult = {
  contract: "workbench.quantile_regression.result.v1",
  schema_version: 1,
  model_id: "quantile_regression_1",
  model_type: "quantile_regression",
  quantiles: [0.25, 0.5, 0.75],
  reference_quantile: 0.5,
  coefficients: {},
  fits: {
    "0.25": { quantile: 0.25, coefficients: { education: { estimate: 0.4, ci_lower: 0.2, ci_upper: 0.6 } } },
    "0.5": { quantile: 0.5, coefficients: { education: { estimate: 0.6, ci_lower: 0.3, ci_upper: 0.9 } } },
    "0.75": { quantile: 0.75, coefficients: { education: { estimate: 0.8, ci_lower: 0.4, ci_upper: 1.2 } } },
  },
  confidence_intervals: {
    "0.5": { education: [0.3, 0.9] },
  },
  bootstrap: {
    repetitions: 100,
    random_state: 7,
    successful_repetitions: { "0.5": 96 },
    intervals: { "0.5": { education: [0.35, 0.88] } },
  },
  cross_quantile_comparisons: [{
    term: "education",
    lower_quantile: 0.25,
    upper_quantile: 0.75,
    difference: 0.4,
    std_error: 0.16,
    p_value: 0.012,
  }],
} as unknown as FamilyModelResult;

describe("FamilyEvidence", () => {
  it("consumes serialized ordered and multinomial model packets plus ordinal diagnostics", () => {
    render(
      <FamilyEvidence
        modelResults={[ordinalResult, multinomialResult]}
        artifacts={{
          diagnostics_ordinal_logit_1: {
            contract: "workbench.ordinal_logit.diagnostics.v1",
            parallel_lines: {
              status: "computed",
              method: "cumulative_logit_slope_range",
              slope_ranges: { education: 0.31 },
              comparisons: [{ threshold: 1, coefficients: { education: 0.9 } }],
            },
          },
        }}
      />,
    );

    expectContent("family-evidence-ordinal_logit_1", "Odds ratios");
    expectContent("family-evidence-ordinal_logit_1", "2.15");
    expectContent("family-evidence-ordinal_logit_1", "Marginal effects");
    expectContent("family-evidence-ordinal_logit_1", "Predicted probabilities");
    expectContent("family-evidence-ordinal_logit_1", /parallel-lines/i);
    expectContent("family-evidence-multinomial_logit_1", "Base category: green");
    expectContent("family-evidence-multinomial_logit_1", "Relative risk ratios");
    expectContent("family-evidence-multinomial_logit_1", "Predicted probabilities");
    expectContent("family-evidence-multinomial_logit_1", "Marginal effects");
  });

  it("consumes serialized survival and quantile packets without calculating missing evidence", () => {
    render(
      <FamilyEvidence
        modelResults={[survivalResult, quantileResult]}
        artifacts={{ survival_evidence: survivalEvidence }}
      />,
    );

    expectContent("family-evidence-survival_cox_1", "Events: 5");
    expectContent("family-evidence-survival_cox_1", "Censored: 3");
    expectContent("family-evidence-survival_cox_1", "Kaplan-Meier");
    expectContent("family-evidence-survival_cox_1", "Log-rank");
    expectContent("family-evidence-survival_cox_1", "Risk set");
    expectContent("family-evidence-survival_cox_1", "Schoenfeld");
    expectContent("family-evidence-quantile_regression_1", "Quantile 0.5");
    expectContent("family-evidence-quantile_regression_1", "Bootstrap");
    expectContent("family-evidence-quantile_regression_1", "100");
    expectContent("family-evidence-quantile_regression_1", "Cross-quantile");
  });

  it("shows an explicit degradation when a required survival artifact is absent", () => {
    render(<FamilyEvidence modelResults={[survivalResult]} artifacts={{}} />);

    expectContent("family-evidence-survival_cox_1", "Survival evidence unavailable");
    expectContent("family-evidence-survival_cox_1", "generic coefficient table remains available");
  });
});

it("shows the joint method, standard error and reason for a missing comparison", () => {
  const result = {
    ...quantileResult,
    fits: {
      "0.25": { comparison_to_next: { hours: { upper_quantile: .5, bootstrap_interval: [.1, .6] } } },
      "0.5": { inference_method: "Joint Gaussian kernel sandwich", comparison_to_next: {
        hours: { upper_quantile: .75, inference_unavailable_reason: "Insufficient residual variation for hours." },
      } },
    },
    cross_quantile_comparisons: [
      { term: "hours", lower_quantile: .25, upper_quantile: .5, difference: .4, std_error: .1681, p_value: .017 },
      { term: "hours", lower_quantile: .5, upper_quantile: .75, difference: .3, std_error: null, p_value: null },
    ],
  } as unknown as FamilyModelResult;
  render(<FamilyEvidence modelResults={[result]} artifacts={{}} />);
  for (const text of ["Joint Gaussian kernel sandwich", "Std. error", "0.1681", "Paired bootstrap", "[0.1, 0.6]", "Insufficient residual variation for hours."]) {
    expectContent("family-evidence-quantile_regression_1", text);
  }
});

it("shows the saved probability bound for a test below numeric range", () => {
  const log_rank = { status: "computed", statistic: 1737.8494, p_value: null, log_p_value: -872.88127, p_value_display: "< 5e-324" };
  render(<FamilyEvidence modelResults={[survivalResult]} artifacts={{ survival_evidence: { ...survivalEvidence, log_rank } }} />);
  expectContent("family-evidence-survival_cox_1", "< 5e-324");
});


it("preserves all origin digits and distinguishes centered intercepts in reopened results", () => {
  const origin = "36028797018963971";
  const nominal = {
    ...multinomialResult, linear_origins: { hours: origin },
    coefficients: { "red:const": { estimate: -1e16, centered_intercept: .375 } },
    relative_risk_ratios: { "red:const": { relative_risk_ratio: null, unavailable_reason: "Rebase hours." } },
  };
  const quantile = {
    ...quantileResult, linear_origins: { wages: origin },
    fits: { "0.5": { coefficients: { const: { estimate: 3.6e16, centered_intercept: 0 } } } },
  };
  render(<FamilyEvidence modelResults={[nominal, quantile] as unknown as FamilyModelResult[]} />);
  for (const value of [origin, "Centered intercept", "0.375", "Rebase hours."]) {
    expectContent("family-evidence-multinomial_logit_1", value);
  }
  for (const value of [origin, "Centered intercept", "0.5 · const"]) {
    expectContent("family-evidence-quantile_regression_1", value);
  }
});

it("formats results to table precision without rounding requested quantiles", () => {
  const result = {
    ...quantileResult, quantiles: [0.501234,0.51],
    fits: {"0.501234": { coefficients: {hours: { estimate: .5062360403466464,
      ci_lower: .21920017, ci_upper: .7932719 }} }},
    cross_quantile_comparisons: [{term:"hours",lower_quantile:.501234,upper_quantile:.51,
      difference:.006236040346, std_error:.02914467947, p_value:.8305717020137}],
  };
  const {container} = render(<FamilyEvidence modelResults={[result] as unknown as FamilyModelResult[]} />);
  for (const value of ["0.501234", "0.5062", "[0.2192, 0.7933]", "0.006236", "0.02914", "0.831"]) {
    expectContent("family-evidence-quantile_regression_1", value);
  }
  expect(container.innerText ?? container.textContent).not.toContain("0.02914467947");
});

it("the comparison displays a supported tail only and preserves full numbers for inspection", () => {
  const result = {
    ...quantileResult,
    cross_quantile_comparisons: [
      {term: "first", lower_quantile: .05, upper_quantile: .5, difference: 1.6234044,
       p_value: 0.43212, p_value_display: "< 5e-324", log_p_value: -800},
      {term: "second", lower_quantile: .05, upper_quantile: .5,
       p_value: 5.7708567e-316, p_value_display: "5.770857e-316", log_p_value: -725.8640688382604},
    ],
  };
  const {container} = render(<FamilyEvidence modelResults={[result] as unknown as FamilyModelResult[]} />);
  expect(container.querySelector('[title="1.6234044"]')).toHaveTextContent("1.623");
  expectContent("family-evidence-quantile_regression_1", "0.432");
  expectContent("family-evidence-quantile_regression_1", "5.770857e-316");
  expect(container.textContent).not.toContain("< 5e-324");
});

it("separates the fitted and paired bootstrap uncertainty without printing nested data", () => {
  const result = {
    ...quantileResult,
    fits: { "0.25": { comparison_to_next: {
      education: { upper_quantile: .75, bootstrap_interval: [.11822443, .67384292], bootstrap_std_error: .14329423 },
    } } },
  };
  render(<FamilyEvidence modelResults={[result] as unknown as FamilyModelResult[]} />);
  const pane = screen.getByTestId("family-evidence-quantile_regression_1");
  for (const text of ["Quantile 0.5", "96 of 100", "Seed 7", "[0.35, 0.88]", "0.16", "0.1433", "[0.1182, 0.6738]"]) {
    expect(pane).toHaveTextContent(text);
  }
  expect(pane.textContent).not.toMatch(/\{|successful_repetitions/);
});
