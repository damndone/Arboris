import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import { ResultActions } from "./ResultActions";
import { WorkspaceCommandsContext } from "../workspaceCommands";

vi.mock("../../workbench/WorkbenchStateProvider", () => ({ useWorkbench: () => ({ dispatch: { setView: vi.fn() } }) }));
vi.mock("../../manual/manualApi", async (original) => ({
  ...await original<typeof import("../../manual/manualApi")>(),
  catalog: async () => ({ operations: [{
    id: "postestimation.test", name: "Open diagnostic", category: "diagnostics", summary: "Test this model",
    target_requirements: ["model_node"], availability: { status: "available" }, execution: { kind: "dedicated", surface: "table" },
  }] }),
}));
vi.mock("../../dataView/dataViewApi", () => ({ listDatasets: async () => [] }));

it.each(["New test", "Diagnostics"])("opens %s on the displayed model and keeps failed navigation visible", async label => {
  const dedicated = vi.fn().mockResolvedValueOnce("Source changed").mockResolvedValue(null);
  render(<WorkspaceCommandsContext.Provider value={{ analyze: vi.fn(), showAgent: vi.fn(), dedicated }}>
    <ResultActions projectRoot="/p" runId="source" modelId="example" label="Fit" onRefresh={() => {}} />
  </WorkspaceCommandsContext.Provider>);
  fireEvent.click(screen.getByRole("button", { name: label }));
  const choice = await screen.findByRole("button", { name: "Open diagnostic" });
  await waitFor(() => expect(choice).toBeEnabled());
  fireEvent.click(choice);
  expect(await screen.findByRole("alert")).toHaveTextContent("Source changed");
  expect(dedicated).toHaveBeenCalledWith(expect.objectContaining({ id: "postestimation.test" }),
    { kind: "model_node", run_id: "source", node_id: "model:example" });
  fireEvent.click(choice);
  await waitFor(() => expect(choice).not.toBeInTheDocument());
  expect(dedicated).toHaveBeenCalledTimes(2);
});
