import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { compileSource, openSource, saveSource } from "../manual/manualApi";
import { ReportSourceEditor } from "./ReportSourceEditor";

vi.mock("../manual/manualApi", async (original) => ({
    ...await original<typeof import("../manual/manualApi")>(),
    compileSource: vi.fn(), openSource: vi.fn(), saveSource: vi.fn(),
}));
const address = {root: "/project", run: "run-7", kind: "manual" as const, id: "mrpt_test"};
const fact = {id: "f_12345678", field: "education/estimate", label: "Education coefficient",
    value: 0.089668, metadata: {source: {run_id: "run-original", result_ref: "models/iv.json", artifact_ids: ["iv"]}}};
beforeEach(() => {
    vi.mocked(openSource).mockImplementation(async (_a, fmt) => ({fingerprint: "snap", revision: null,
        source: fmt === "tex" ? "\\begin{document}A\\end{document}" : "# Summary\n\nEstimate [[v:f_12345678]]", facts: [fact]}));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.clearAllMocks(); });

it("opens a saved claim's exact value and metadata and saves a user source edition", async () => {
    vi.mocked(saveSource).mockResolvedValue({revision_id: "r1", revision_number: 1, created_at: "today"});
    render(<ReportSourceEditor {...address} />);
    fireEvent.click(screen.getByRole("button", {name: "Edit source and preview"}));
    fireEvent.click(await screen.findByRole("button", {name: "0.089668"}));
    expect(screen.getByRole("region", {name: "Original saved evidence"})).toHaveTextContent("models/iv.json");
    expect(screen.getByText("Open original artifact · iv")).toHaveAttribute("href", expect.stringContaining("/runs/run-original/artifacts/iv"));
    expect(screen.getByRole("region", {name: "Original saved evidence"})).toHaveTextContent("Run run-original");
    expect(screen.getByText("Source for selected passage").parentElement?.querySelector("blockquote")).toHaveTextContent("Estimate");
    const unload = new Event("beforeunload", {cancelable: true});
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(false);
    fireEvent.change(screen.getByLabelText("Document source"), {target: {value: "My interpretation"}});
    const dirtyUnload = new Event("beforeunload", {cancelable: true});
    window.dispatchEvent(dirtyUnload);
    expect(dirtyUnload.defaultPrevented).toBe(true);
    fireEvent.click(screen.getByRole("button", {name: "Save source revision"}));
    await screen.findByText("Version 1");
    expect(saveSource).toHaveBeenCalledWith(address, expect.objectContaining({source: "My interpretation", parent_revision_id: null}));
    expect(screen.getByText("No explicit source marker on this line.")).toBeInTheDocument();
});

it("previews PDF bytes and keeps the previous PDF visibly stale on a TeX error", async () => {
    vi.stubGlobal("URL", Object.assign(class extends URL {}, {createObjectURL: () => "blob:saved-pdf", revokeObjectURL: vi.fn()}));
    vi.mocked(compileSource).mockResolvedValueOnce(new Blob(["%PDF-1.7"], {type: "application/pdf"}))
        .mockRejectedValueOnce(new Error("Undefined control sequence"));
    render(<ReportSourceEditor {...address} />);
    fireEvent.click(screen.getByRole("button", {name: "Edit source and preview"}));
    await screen.findByLabelText("Document source");
    fireEvent.change(screen.getByLabelText("Source format"), {target: {value: "tex"}});
    await waitFor(() => expect(screen.getByLabelText("PDF preview")).toHaveAttribute("src", "blob:saved-pdf#navpanes=0&view=FitH"), {timeout: 2500});
    fireEvent.change(screen.getByLabelText("Document source"), {target: {value: "\\unknown"}});
    await screen.findByText(/Undefined control sequence/, {}, {timeout: 2500});
    expect(screen.getByText("Showing the last successful compilation.")).toBeInTheDocument();
    expect(screen.getByLabelText("PDF preview")).toHaveAttribute("src", "blob:saved-pdf#navpanes=0&view=FitH");
});
