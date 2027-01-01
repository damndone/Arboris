import "@testing-library/jest-dom/vitest";
import {act, render, screen, waitFor} from "@testing-library/react";
import type {ReactNode} from "react";
import {afterEach, beforeEach, expect, it, vi} from "vitest";
import {ModelResultView} from "./ModelResultView";
import {fetchArtifactJson, fetchRunDetail, type RunDetail} from "../../api";
import type {GraphViewNode} from "../../lineage/api/graphViewTypes";
import type {IVDiagnostics} from "../../runResult/IVDiagnosticsCard";

vi.mock("../../api", () => ({fetchRunDetail: vi.fn(), fetchArtifactJson: vi.fn()}));
vi.mock("../../workbench/agent/useCompletedOperation", () => ({useCompletedOperation: () => null}));
vi.mock("./ResultActions", () => ({ResultActions: () => null}));
vi.mock("./ResultSelection", () => ({ResultSelection: ({children}: {children: ReactNode}) => children}));
afterEach(() => vi.clearAllMocks());
beforeEach(() => {
  vi.mocked(fetchRunDetail).mockReset();
  vi.mocked(fetchArtifactJson).mockReset().mockRejectedValue(new Error("HTTP 404: completion artifact not found"));
});

const node = {id: "model:iv_1", stage: "model", kind: "model", decisions: [], raw: null} as unknown as GraphViewNode;
const model = {model_id: "iv_1", model_type: "iv_2sls", coefficients: {d: {estimate: 1, std_error: 0.2}}};
const diagnostics: IVDiagnostics = {
  identification: "over",
  weak_instruments: {first_stage_f: 24.3, threshold: null, verdict: "unassessed", message: "Strength is not certified."},
  endogeneity: {test: "wu_hausman", statistic: 1.25, pvalue: 0.31437263764701706, verdict: "does_not_reject", message: "Bound Wu for selected model."},
  overidentification: {applicable: true, test: "sargan", statistic: 1.9, pvalue: 0.168, verdict: "not_rejected", message: "Validity is not certified."},
};
const completion = (iv = diagnostics) => ({contract: "analysis-completion.evidence.v2", model_id: "iv_1", model_type: "iv_2sls", diagnostics: {iv}});
const detail = (models = [model]) => ({model_results: models} as unknown as RunDetail);

it("shows the selected third model's actual reference fallback from its owner run", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue({model_results: [
    {...model, model_id: "sibling_1"}, {...model, model_id: "sibling_2"},
    {...model, engine_provenance: {requested: "fast", used: "reference", reason: "native engine is not built"}},
  ]} as unknown as RunDetail);
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByText("Actual engine: reference")).toBeInTheDocument();
  expect(screen.getByText("native engine is not built")).toBeInTheDocument();
  expect(screen.getByText(/Experimental fast IV; resource acceptance pending/)).toBeInTheDocument();
  expect(fetchRunDetail).toHaveBeenCalledWith("/project", "owner-run");
});

it("leaves default results without an engine receipt", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue({model_results: [model]} as unknown as RunDetail);
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  await waitFor(() => expect(screen.getByRole("article", {name: "Result"})).toBeInTheDocument());
  expect(screen.queryByText(/Actual engine:/)).not.toBeInTheDocument();
});

it("shows the selected modern model's registered completion IV card", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue(detail([{...model, model_id: "sibling"}, model]));
  vi.mocked(fetchArtifactJson).mockResolvedValue(completion());
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByRole("region", {name: "IV diagnostics"})).toHaveTextContent("Wu-Hausman stat=1.25");
  expect(screen.getByText("Bound Wu for selected model.")).toBeInTheDocument();
  expect(fetchArtifactJson).toHaveBeenCalledTimes(1);
  expect(fetchArtifactJson).toHaveBeenCalledWith("/project", "owner-run", "iv_1.completion");
});

it("keeps unavailable Wu reason and null probability visible on the modern page", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue(detail());
  vi.mocked(fetchArtifactJson).mockResolvedValue(completion({...diagnostics, endogeneity: {
    test: "wu_hausman", statistic: null, pvalue: null, verdict: "unavailable", reason: "insufficient_residual_df",
    message: "IV_WU_HAUSMAN_UNAVAILABLE: insufficient_residual_df: positive residual degrees of freedom required.",
  }}));
  render(<ModelResultView projectRoot="/project" runId="small-run" node={node}/>);
  expect(await screen.findByText("Wu-Hausman unavailable: insufficient_residual_df")).toBeInTheDocument();
  expect(screen.queryByText(/Wu-Hausman stat=/)).not.toBeInTheDocument();
  expect(screen.getByText(/IV_WU_HAUSMAN_UNAVAILABLE:/)).toBeInTheDocument();
});

it.each([
  ["owner model", {model_id: "sibling"}, /does not match the selected model/],
  ["model type", {model_type: "ols"}, /model type/],
  ["contract", {contract: "analysis-completion.evidence.v1"}, /contract/],
  ["missing diagnostics", {diagnostics: {}}, /no IV diagnostics/],
  ["malformed diagnostics", {diagnostics: {iv: {}}}, /malformed IV diagnostics/],
] as const)("refuses %s evidence with an explicit notice", async (_, override, message) => {
  vi.mocked(fetchRunDetail).mockResolvedValue(detail());
  vi.mocked(fetchArtifactJson).mockResolvedValue({...completion(), ...override});
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(screen.queryByRole("region", {name: "IV diagnostics"})).not.toBeInTheDocument();
});

it("shows HTTP/missing-artifact errors without using run-level standalone diagnostics", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue({...detail(), iv_diagnostics: diagnostics} as unknown as RunDetail);
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByRole("alert")).toHaveTextContent("HTTP 404: completion artifact not found");
  expect(screen.queryByRole("region", {name: "IV diagnostics"})).not.toBeInTheDocument();
  expect(fetchArtifactJson).toHaveBeenCalledTimes(1);
  expect(fetchArtifactJson).toHaveBeenCalledWith("/project", "owner-run", "iv_1.completion");
});

it.each([
  ["weak verdict object", {verdict: {value: "unassessed"}}],
  ["weak reference object", {reference_distribution: {name: "F(2,60)"}}],
  ["AR components object", {anderson_rubin_95: {kind: "disjoint", components: {}}}],
  ["null AR component", {anderson_rubin_95: {kind: "disjoint", components: [null]}}],
] as const)("reports %s as a bad artifact while preserving the primary result", async (_, override) => {
  vi.mocked(fetchRunDetail).mockResolvedValue(detail());
  vi.mocked(fetchArtifactJson).mockResolvedValue({...completion(), diagnostics: {iv: {
    ...diagnostics, weak_instruments: {...diagnostics.weak_instruments, ...override},
  }}});
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByRole("alert")).toHaveTextContent("malformed IV diagnostics");
  expect(screen.getByRole("article", {name: "Result"})).toBeInTheDocument();
  expect(screen.getByRole("table")).toHaveTextContent("d");
  expect(screen.queryByRole("region", {name: "IV diagnostics"})).not.toBeInTheDocument();
});

it("discards a previous run's late completion response", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue(detail());
  let resolveOld!: (value: unknown) => void;
  const oldResponse = new Promise(resolve => {resolveOld = resolve;});
  vi.mocked(fetchArtifactJson).mockImplementation((_, runId) => runId === "old-run"
    ? oldResponse as Promise<never> : Promise.resolve(completion()) as Promise<never>);
  const view = render(<ModelResultView projectRoot="/project" runId="old-run" node={node}/>);
  await waitFor(() => expect(fetchArtifactJson).toHaveBeenCalledWith("/project", "old-run", "iv_1.completion"));
  view.rerender(<ModelResultView projectRoot="/project" runId="current-run" node={node}/>);
  expect(await screen.findByText("Bound Wu for selected model.")).toBeInTheDocument();
  await act(async () => {resolveOld(completion({...diagnostics, endogeneity: {...diagnostics.endogeneity, message: "Wrong old run Wu."}}));});
  expect(screen.queryByText("Wrong old run Wu.")).not.toBeInTheDocument();
  expect(screen.getByText("Bound Wu for selected model.")).toBeInTheDocument();
  expect(fetchArtifactJson).toHaveBeenCalledWith("/project", "current-run", "iv_1.completion");
});

it("fetches the newly selected sibling's evidence instead of retaining the previous card", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue(detail([model, {...model, model_id: "iv_2"}]));
  vi.mocked(fetchArtifactJson).mockResolvedValueOnce(completion()).mockResolvedValueOnce({...completion(), model_id: "iv_2",
    diagnostics: {iv: {...diagnostics, endogeneity: {...diagnostics.endogeneity, message: "Second model Wu."}}}});
  const view = render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  await screen.findByText("Bound Wu for selected model.");
  view.rerender(<ModelResultView projectRoot="/project" runId="owner-run" node={{...node, id: "model:iv_2"}}/>);
  expect(screen.queryByText("Bound Wu for selected model.")).not.toBeInTheDocument();
  expect(await screen.findByText("Second model Wu.")).toBeInTheDocument();
  expect(fetchArtifactJson).toHaveBeenLastCalledWith("/project", "owner-run", "iv_2.completion");
});

it("does not load IV evidence for other model families", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue(detail([{...model, model_type: "ols"}]));
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  await screen.findByRole("article", {name: "Result"});
  expect(fetchArtifactJson).not.toHaveBeenCalled();
});

it("shows a method notice on a model that has only one method version", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue({model_results: [
    {...model, model_type: "ols", method_notice: "Dates are counted in days, so an effect of day is per day."},
  ]} as unknown as RunDetail);
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByText(/an effect of day is per day/)).toBeInTheDocument();
  expect(screen.queryByText(/Method version/)).toBeNull();
});

it("shows the selected model's method version and disclosure without leaking sibling counts", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue({model_results: [
    {...model, model_id: "other", method_version: 2, always_treated_excluded: 8},
    {...model, method_version: 1, method_notice: "Never-treated units were excluded."},
  ]} as unknown as RunDetail);
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByText("Method version 1")).toBeInTheDocument();
  expect(screen.getByText("Never-treated units were excluded.")).toBeInTheDocument();
  expect(screen.queryByText(/Always-treated/)).toBeNull();
});

it("identifies the displayed scale and chooses a declared slope over cut points and aliases", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue({model_results: [{
    model_id: model.model_id, model_type: "future", coefficient_scale: "ordered_probit",
    coefficient_roles: {"a/b": "cut_point", const: "slope", boundary: "log_spacing"},
    coefficients: {"a/b": {estimate: -1}, const: {estimate: 0.25}, boundary: {estimate: 0.1}},
  }]} as unknown as RunDetail);
  const view = render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByText(/Ordered probit index · const/i)).toBeInTheDocument();
  expect(screen.getByRole("rowheader", {name: "Cut point · a/b"})).toBeInTheDocument();
  expect(screen.getByRole("rowheader", {name: "Log spacing · boundary"})).toBeInTheDocument();
  expect(view.container.querySelector(".ws-result__key")).toHaveTextContent("0.25");
  expect(screen.queryByText(/Effect of/)).toBeNull();
});

it("presents an aggregate as a recorded treatment estimate", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue({model_results: [{
    model_id: model.model_id, model_type: "future", coefficient_roles: {ATT: "aggregate"},
    aggregate_label: "Average treatment effect on the treated", coefficients: {ATT: {estimate: 1}},
  }]} as unknown as RunDetail);
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByText("Average treatment effect on the treated")).toBeInTheDocument();
  expect(screen.queryByText(/Effect of ATT/)).toBeNull();
});

it("shows the recorded reason when fit criteria are unavailable", async () => {
  const reason = "AIC and BIC withheld for purchases because the count support could not be verified.";
  vi.mocked(fetchRunDetail).mockResolvedValue({model_results: [{
    model_id: model.model_id, coefficients: {cost: {estimate: .2}}, criteria_unavailable: reason,
  }]} as unknown as RunDetail);
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByText(reason)).toBeInTheDocument();
  expect(screen.queryByText("BIC")).toBeNull();
});

it("shows the recorded level, and draws only complete ordered intervals", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue({model_results: [{
    ...model, inference_config: {confidence_level: .925},
    coefficients: {d: {estimate: 2, ci_lower: 3, ci_upper: 1}, height: {estimate: 2, ci_lower: 1},
      weight: {estimate: 1.5, ci_lower: -.5, ci_upper: 7.5}},
  }]} as unknown as RunDetail);
  const {container} = render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByRole("columnheader", {name: "92.5% CI"})).toBeInTheDocument();
  expect(container.querySelectorAll(".ws-interval__dot")).toHaveLength(3);
  expect(container.querySelectorAll(".ws-interval__bar")).toHaveLength(1);
  expect(container.querySelector(".ws-result__interval")).toHaveTextContent(/interval unavailable/i);
  expect(container.textContent).not.toContain("— to");
  expect(container.textContent).not.toContain("3 to 1");
});

it("keeps finite interval coordinates for very large positive and negative bounds", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue({model_results: [{
    ...model, coefficients: {d: {estimate: 1e307, ci_lower: -1.3e308, ci_upper: 1.2e308}},
  }]} as unknown as RunDetail);
  const {container} = render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  await screen.findByRole("img");
  const bar = container.querySelector(".ws-interval__bar")!;
  expect(Number(bar.getAttribute("x1"))).toBeLessThan(Number(bar.getAttribute("x2")));
  expect(container.querySelector("svg")?.outerHTML).not.toMatch(/NaN|Infinity/);
});

it("separates the rate derivative from the coefficient and a discrete change", async () => {
  const updated = {...model, coefficient_scale: "log_count", exposure_col: "duration",
    average_derivatives: [{term: "d", target: "rate per unit of exposure", basis: "average_derivative",
      estimate: 0.002554, std_error: 0.000175, ci_lower: 0.002212, ci_upper: 0.002896, p_value: 0.01}]};
  vi.mocked(fetchRunDetail).mockResolvedValue(detail([updated]));
  render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  const title = await screen.findByText("Average derivatives · rate per unit of exposure");
  expect(title.closest("details")).toHaveTextContent("0.002554");
  expect(screen.getByText("Log rate · d")).toBeInTheDocument();
});

it("retains estimates and shows the reason when inference is withheld for the whole fit", async () => {
  vi.mocked(fetchRunDetail).mockResolvedValue({model_results: [{
    ...model, coefficients: {d: {estimate: 2}},
    inference_suppressed: {check_id: "design", reason: "No residual information."},
  }]} as unknown as RunDetail);
  const {container} = render(<ModelResultView projectRoot="/project" runId="owner-run" node={node}/>);
  expect(await screen.findByRole("heading", {name: "Coefficients"})).toBeVisible();
  expect(container.querySelector(".ws-result__key")).toHaveTextContent("2");
  expect(container.querySelector(".ws-interval__dot")).toBeNull();
  expect(screen.getByText("Inference not shown: No residual information.")).toBeVisible();
  expect(container).not.toHaveTextContent("Interval unavailable");
});
