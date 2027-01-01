import { render, screen } from "@testing-library/react";
import { DCDHResultCard, type DCDHResult } from "./DCDHResultCard";

const base: DCDHResult = {
  estimator: "dcdh",
  event_study: {
    label_kind: "event_time",
    event_time: [-2, 0, 1],
    estimate: [0.02, 0.8, 1.0],
    se: [0.1, 0.1, 0.1],
    pointwise_ci: [[-0.2, 0.2], [0.6, 1.0], [0.8, 1.2]],
    uniform_band: [[-0.3, 0.3], [0.5, 1.1], [0.7, 1.3]],
    uniform_crit: 2.4,
    kind: ["placebo", "effect", "effect"],
    n_switchers: [72, 72, 72],
  },
  overall_att: { estimate: 0.9, se: 0.1, experimental: true },
  diagnostics: { risk_set_by_ell: [], excluded_units: [] },
  honest_did: null,
  honest_did_supported: false,
  interpretation_restrictions: [],
};

test("renders event study rows + experimental overall ATT", () => {
  render(<DCDHResultCard result={base} />);
  expect(screen.getByLabelText("dcdh-event-study-table")).toBeInTheDocument();
  expect(screen.getByLabelText("dcdh-experimental")).toBeInTheDocument();
});

test("does NOT render a Honest-DID block when honest_did_supported is false", () => {
  render(<DCDHResultCard result={base} />);
  expect(screen.queryByLabelText("dcdh-honest-did")).toBeNull();
  expect(screen.queryByText(/honest/i)).toBeNull();
});

test("renders nothing when result is undefined", () => {
  const { container } = render(<DCDHResultCard result={undefined} />);
  expect(container.firstChild).toBeNull();
});

test("reports both kinds of limits and preserves unreported bounds", () => {
  const event_study = {...base.event_study, confidence_level: .9, uniform_band: [[.7, .4], [.1, 1.6], [.3, 1.8]] as [number, number][]};
  const {container} = render(<DCDHResultCard result={{...base, event_study}}/>);
  expect(screen.getByRole("columnheader", {name: /90% pointwise/i})).toBeTruthy();
  expect(screen.getByRole("columnheader", {name: /90% simultaneous/i})).toBeTruthy();
  expect(container.querySelector("tbody tr")?.textContent).toContain("—");
});

test("identifies the period unit, actual controls and excluded cohorts for a common sample", () => {
  const result = {...base,
    diagnostics: {risk_set_by_ell: [{ell: 0, n_controls: 35}, {ell: -2, n_controls: 44}, {ell: 1, n_controls: 31}]},
    metadata: {method_version: 2, period_step: .5}, warnings: ["Late cohort excluded."]};
  const {container} = render(<DCDHResultCard result={result}/>);
  expect(screen.getByText(/Late cohort excluded/)).toBeTruthy();
  expect(screen.getByText(/One period spans 0\.5 time units/)).toBeTruthy();
  expect(screen.getByRole("columnheader", {name: /controls/i})).toBeTruthy();
  expect(Array.from(container.querySelectorAll("tbody tr"), row => row.lastChild?.textContent)).toEqual(["44", "35", "31"]);
});
