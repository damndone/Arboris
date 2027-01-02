import "@testing-library/jest-dom/vitest";
import {render, screen, within} from "@testing-library/react";
import {expect, it} from "vitest";
import {buildEstimatedEquation} from "../../lineage/detail/sections/EstimatedEquationSection";
import {FamilyEvidence} from "../../report/FamilyEvidence";
import {buildRegressionTablePacket} from "../../report/RegressionTable";
import {CoefficientTable} from "../../workbench/views/TableViewTables";
import {keyCoefficient} from "../runOverview";

const ordinal = {
  model_id: "ordinal_logit_1", model_type: "ordinal_logit", model_label: "Ordinal probit regression",
  fit_policy_version: 5, coefficient_scale: "ordered_probit", link: "probit", outcome_levels: ["1","2","3"],
  coefficients: {const: {estimate: 2}, "1/2": {estimate: -.5}, "2/3": {estimate: 1.3}},
  coefficient_roles: {const: "slope", "1/2": "cut_point", "2/3": "cut_point"},
};

const count = {
  model_id: "response", model_type: "unknown", coefficient_scale: "log_count", fit_policy_version: 5,
  coefficients: {base: {estimate: -.3}, tiny: {estimate: .00000254}},
  coefficient_roles: {base: "intercept", tiny: "slope"},
  irr: {tiny: {irr: 1.0000025424489, irr_ci_lower: 1.00000222027, irr_ci_upper: 1.0000028646, ratio_unit: 1}},
};

it("names the fitted link and cut points in the table and its family panel", () => {
  render(<><CoefficientTable model={ordinal}/><FamilyEvidence modelResults={[ordinal]}/></>);
  expect(screen.getByRole("region", {name: "Ordinal probit regression evidence"})).toBeVisible();
  expect(screen.queryByText("Ordered logit")).not.toBeInTheDocument();
  expect(screen.queryByText("Odds ratios")).not.toBeInTheDocument();
  expect(screen.getByRole("rowheader", {name: "Cut point · 1/2"})).toBeVisible();
  expect(screen.getByRole("rowheader", {name: "Cut point · 2/3"})).toBeVisible();
});

it("keeps a threshold distinct from a predictor with the same name when comparing fits", () => {
  const other = {...ordinal, model_id: "second", coefficient_roles: {...ordinal.coefficient_roles, "1/2": "slope"}};
  const packet = buildRegressionTablePacket([ordinal, other]);
  expect(packet.rows.filter(r => r.term === "1/2").map(r => r.label)).toEqual(["Cut point · 1/2", "1/2"]);
});

it("a saved slope called const can be selected on a graph without selecting a threshold", () => {
  const card = {detail:"First saved non-intercept coefficient", report:{default_term:"const", coefficients:[
    {term:"1/2", estimate:.9, parameter_role:"cut_point"}, {term:"const", estimate:1, parameter_role:"slope"},
  ]}};
  expect(keyCoefficient(card as never, ["1/2","const"])?.term).toBe("const");
});

it.each([["ordered_probit", "Φ"], ["ordered_log_odds", "logistic"]])("shows a cumulative equation for %s", (scale, cdf) => {
  const result = {...ordinal, coefficient_scale:scale, model_label:scale === "ordered_probit" ? "Ordinal probit regression" : "Ordinal logistic regression"};
  const eq = buildEstimatedEquation(result, "grade");
  expect(eq?.lhs).toBe("η");
  expect(eq?.intercept).toBeNull();
  expect(eq?.terms.map(t => t.term)).toEqual(["const"]);
  expect(eq?.meta).toContain("P(grade ≤ j) = " + cdf + "(cut point j − η)");
  expect(eq?.meta).not.toContain("ordinal_logit");
});

it.each([
  ["log_count", "log(E[visits])"], ["probit_index", "probit(E[visits])"], ["log_odds", "logit(E[visits])"],
])("uses the fitted scale %s independently of the operation id", (scale, lhs) => {
  const result = {...count, coefficient_scale:scale};
  const eq = buildEstimatedEquation(result, "visits");
  expect(eq?.lhs).toBe(lhs);
  expect(eq?.intercept?.term).toBe("base");
  expect(eq?.terms.map(t => t.term)).toEqual(["tiny"]);
});

it("uses the exposure in a rate equation", () => {
  const equation = buildEstimatedEquation({...count, exposure_col:"time"} as typeof count, "visits");
  expect(equation?.lhs).toBe("log(E[visits] / time)");
});

it("reports the aggregate by name without multiplying it by its own coefficient", () => {
  const result = {model_id: "effect", model_type: "unknown", aggregate_label:"Effect on the treated",
    coefficients:{ATT:{estimate:.45}}, coefficient_roles:{ATT:"aggregate"}};
  const eq = buildEstimatedEquation(result,"amount");
  expect(eq?.lhs).toBe("Effect on the treated");
  expect(eq?.terms).toEqual([]);
  expect(eq?.intercept).toBeNull();
  expect(eq?.scalar?.coef).toBe(.45);
});

it("distinguishes a declared treatment contrast from a predictor named ATT", () => {
  const result = {model_id:"effect", model_type:"unknown", coefficients:{_did_D:{estimate:.2}, ATT:{estimate:2}},
    coefficient_roles:{_did_D:"treatment_contrast",ATT:"slope"}};
  const eq = buildEstimatedEquation(result, "amount");
  expect(eq?.terms.map(t=>t.label)).toEqual(["Treatment indicator","ATT"]);
  expect(eq?.meta).toContain("fixed effects absorbed");
});

it("names a term omitted before fitting", () => {
  const result = {...count, omitted_terms:[{variable:"fixed",reason:"zero_variance"}, {variable:"also",reason:"perfect_collinearity"}]};
  render(<CoefficientTable model={result}/>);
  expect(screen.getByText(/fixed.*constant/)).toBeVisible();
  expect(screen.getByText(/also.*collinear/)).toBeVisible();
});

it("shows one-unit ratios only from a complete declared transformation, keeping tiny limits distinct", () => {
  const {rerender}=render(<CoefficientTable model={count}/>);
  const ratios=screen.getByText("Expected count ratios · per unit").closest("details")!;
  expect(within(ratios).getByRole("row", {name:/tiny 1\.000002542.*1\.00000222.*1\.000002865/})).toBeInTheDocument();
  const malformed={...count, irr:{tiny:{...count.irr.tiny,ratio_unit:100}}};
  rerender(<CoefficientTable model={malformed}/>);
  expect(screen.queryByText(/ratios · per unit/)).toBeNull();
  const off={...count, coefficient_scale:"probit_index"};
  rerender(<CoefficientTable model={off}/>);
  expect(screen.queryByText(/ratios · per unit/)).toBeNull();
});

it("presents the log odds coefficient and the per-unit odds separately", () => {
  const result={...count, coefficient_scale:"log_odds", odds_ratios:{
    tiny:{odds_ratio:1.0000025424489, ci_lower:1.00000222027, ci_upper:1.0000028646, ratio_unit:1}
  }};
  render(<CoefficientTable model={result}/>);
  expect(screen.getByText("Log-odds")).toBeVisible();
  expect(screen.getByText("Odds ratios · per unit")).toBeVisible();
  expect(screen.queryByText("Expected count ratios · per unit")).toBeNull();
});

it("does not round away a close difference in full-likelihood BIC", () => {
  const model={...count, bic:3903.514125170662, information_criteria:{parameter_count:2, basis:"full_log_likelihood"}};
  render(<CoefficientTable model={model}/>);
  expect(screen.getByText(/3,903\.514/)).toBeVisible();
});

it("keeps a named slope beside a real intercept and refuses an unknown link scale", () => {
  const model={...count, coefficient_scale:"unrecognized"};
  expect(buildEstimatedEquation(model,"y")).toBeNull();
  const known={...count, coefficients:{Intercept:{estimate:3}, constant:{estimate:2}, const:{estimate:1}},
    coefficient_roles:{Intercept:"intercept",constant:"slope",const:"slope"}};
  const equation=buildEstimatedEquation(known,"y");
  expect(equation?.terms.map(t=>t.term)).toEqual(["constant","const"]);
  expect(equation?.intercept?.coef).toBe(3);
});

it("avoids synthesizing a misleading equation for a flagged historical result", () => {
  const prior = {model_type:"legacy", model_id:"prior", fit_review:[{code:"interpretation",message:"Check link"}],
    coefficients:{ATT:{estimate:2}}};
  expect(buildEstimatedEquation(prior, "y")).toBeNull();
});

it("requires declared roles for a cumulative equation and complete terms for an index", () => {
  const missing = {...ordinal, coefficient_roles:{}};
  const incomplete = {...ordinal, coefficients:{...ordinal.coefficients, const:{estimate: NaN}}};
  expect(buildEstimatedEquation(missing, "grade")).toBeNull();
  expect(buildEstimatedEquation(incomplete, "grade")).toBeNull();
});

it("applies variable labels to predictors without renaming a similarly named cut point", () => {
  const labels = {const: "Group", "1/2": "Area"};
  render(<CoefficientTable model={ordinal} termLabels={labels}/>);
  expect(screen.getByRole("rowheader", {name: "Group"})).toBeVisible();
  expect(screen.getByRole("rowheader", {name: "Cut point · 1/2"})).toBeVisible();
  expect(buildRegressionTablePacket([ordinal], undefined, labels).rows.map(r => r.label))
    .toEqual(["Group", "Cut point · 1/2", "Cut point · 2/3"]);
});

it.each(["constructor", "toString", "__proto__"])("keeps the raw variable name %s in all tables", term => {
  const result = {...count, coefficients: {[term]: {estimate: 2}}, coefficient_roles: {[term]: "slope"}};
  const packet = buildRegressionTablePacket([result]);
  expect(packet.rows[0].label).toBe(term);
  render(<CoefficientTable model={result}/>);
  expect(screen.getByRole("rowheader", {name: term})).toBeVisible();
});

it("does not turn unknown parameter roles into slopes", () => {
  const result = {...count, coefficient_roles: {base: "intercept", tiny: "unknown"}};
  expect(buildEstimatedEquation(result, "y")).toBeNull();
  expect(buildRegressionTablePacket([result]).rows[1].label).toBe("Unverified role · tiny");
});

it("keeps different aggregate estimands in distinct rows even with the same internal term", () => {
  const first = {model_id:"one", model_type:"any", aggregate_label:"Effect among recipients",
    coefficient_roles:{effect:"aggregate"}, coefficients:{effect:{estimate:.31}}};
  const second = {...first, model_id:"two", aggregate_label:"Switching effect (experimental)"};
  const third = {...second, model_id:"three"};
  const rows = buildRegressionTablePacket([first, second, third]).rows;
  expect(rows).toHaveLength(2);
  expect(rows[0].label).toContain(first.aggregate_label);
  expect(rows[1].label).toContain(second.aggregate_label);
  expect(rows[0].models.two).toBeNull();
  expect(rows[1].models.one).toBeNull();
  expect(rows[1].models.three?.estimate).toBe(.31);
  render(<CoefficientTable model={second}/>);
  expect(screen.getByRole("rowheader", {name:/Switching effect/})).toBeVisible();
});

it("puts one intercept row under every model, whether its result records the role or only names the constant", () => {
  const rows = (term: string) => ({[term]: {estimate: 1}, trained: {estimate: 2}});
  const declared = {model_id:"ols", model_type:"any", coefficients:rows("Intercept"), constant_term:"Intercept",
    coefficient_roles:{Intercept:"intercept", trained:"slope"}};
  const named = {model_id:"panel", model_type:"any", coefficients:rows("Intercept"), constant_term:"Intercept"};
  const predictor = {model_id:"raw", model_type:"any", coefficients:rows("Intercept")};
  for (const pair of [[declared, named], [named, declared]]) {
    const table = buildRegressionTablePacket(pair).rows;
    expect(table.map(row => row.label)).toEqual(["Intercept", "trained"]);
    expect(table.every(row => row.models.ols && row.models.panel)).toBe(true);
  }
  expect(buildRegressionTablePacket([declared, predictor]).rows.filter(row => row.term === "Intercept")).toHaveLength(2);
});
