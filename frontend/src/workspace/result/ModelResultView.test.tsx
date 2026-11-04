import "@testing-library/jest-dom/vitest";
import {render, screen, waitFor} from "@testing-library/react";
import type {ReactNode} from "react";
import {afterEach, expect, it, vi} from "vitest";
import {ModelResultView} from "./ModelResultView";
import {fetchRunDetail, type RunDetail} from "../../api";
import type {GraphViewNode} from "../../lineage/api/graphViewTypes";

vi.mock("../../api", () => ({fetchRunDetail: vi.fn()}));
vi.mock("../../workbench/agent/useCompletedOperation", () => ({useCompletedOperation: () => null}));
vi.mock("./ResultActions", () => ({ResultActions: () => null}));
vi.mock("./ResultSelection", () => ({ResultSelection: ({children}: {children: ReactNode}) => children}));
afterEach(() => vi.clearAllMocks());

const node = {id: "model:iv_1", stage: "model", kind: "model", decisions: [], raw: null} as unknown as GraphViewNode;
const model = {model_id: "iv_1", model_type: "iv_2sls", coefficients: {d: {estimate: 1, std_error: 0.2}}};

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
