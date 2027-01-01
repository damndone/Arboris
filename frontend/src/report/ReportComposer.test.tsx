import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { modelFields } from "../apiFixtures";
import { ReportComposer, type ReportComposerProps } from "./ReportComposer";

const mockAgent = vi.hoisted(() => ({ current: null as unknown }));
const llm = vi.hoisted(() => ({ config: vi.fn(), providers: vi.fn(), update: vi.fn() }));

vi.mock("../workbench/agent/AgentSurfaceContext", () => ({
  useAgentSurfaceOptional: () => mockAgent.current,
}));
vi.mock("../llm/llmApi", () => ({
  fetchLlmConfig: llm.config,
  fetchLlmProviders: llm.providers,
  updateLlmProvider: llm.update,
}));

const models = [modelFields("Model A", "model-a", 128_000), modelFields("Model B", "model-b", 64_000)];

function show(overrides: Partial<ReportComposerProps> = {}) {
  const props: ReportComposerProps = {
    value: "", onChange: vi.fn(), onSubmit: vi.fn(), submitLabel: "Generate report", placeholder: "What should the report explain?",
    contextParts: [], ...overrides,
  };
  render(<ReportComposer {...props} />);
  return props;
}

async function chooseModel(from: string, to: string) {
  fireEvent.click(await screen.findByRole("button", { name: `Model: ${from}` }));
  fireEvent.click(screen.getByRole("radio", { name: new RegExp(to) }));
}

describe("ReportComposer", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockAgent.current = { model: "model-a", modelOptions: models, setModel: vi.fn().mockResolvedValue(true) };
  });

  it("offers a stop button in place of the send button while a draft is written", () => {
    const { onStop } = show({ busy: true, onStop: vi.fn() });
    expect(screen.getByRole("status")).toHaveTextContent("Drafting");
    expect(screen.queryByRole("button", { name: "Generate report" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Stop drafting" }));
    expect(onStop).toHaveBeenCalledOnce();
  });

  it("starts empty, with a hint instead of a pre-filled recipe", () => {
    show({ allowEmptySubmit: true });
    const input = screen.getByRole("textbox", { name: "Report instruction" });
    expect(input).toHaveValue("");
    expect(input).toHaveAttribute("placeholder", "What should the report explain?");
  });

  it("says what the writer gets, leads to where it is chosen, and splits the context by kind", () => {
    const onOpen = vi.fn();
    show({
      evidence: [{ label: "72 facts", onOpen }],
      contextParts: [{ label: "Figures", tokens: 2_000 }, { label: "Facts", tokens: 14_000 }],
    });
    fireEvent.click(screen.getByRole("button", { name: "72 facts" }));
    expect(onOpen).toHaveBeenCalledOnce();
    const ring = screen.getByTestId("agent-context-ring");
    expect(ring).toHaveAccessibleName(/13%, 112,000 tokens remaining out of 128,000/);
    fireEvent.mouseEnter(ring);
    const rows = screen.getAllByRole("listitem").map((row) => row.textContent);
    expect(rows[0]).toContain("Facts14K");
    expect(rows[1]).toContain("Figures2K");
  });

  it("switches the model the Agent uses, and waits for the switch before sending", async () => {
    let finish: (() => void) | undefined;
    const setModel = vi.fn().mockReturnValue(new Promise<void>((resolve) => { finish = resolve; }));
    mockAgent.current = { model: "model-a", modelOptions: models, setModel };
    const { onSubmit } = show({ value: "Explain the robustness checks" });
    await chooseModel("Model A", "Model B");
    expect(setModel).toHaveBeenCalledWith("model-b");
    expect(screen.getByRole("button", { name: "Generate report" })).toBeDisabled();
    finish?.();
    await waitFor(() => expect(screen.getByRole("button", { name: "Generate report" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Generate report" }));
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("still lists and switches models when the Agent is not loaded", async () => {
    mockAgent.current = null;
    const provider = { id: "p1", model: "model-a", models };
    llm.config.mockResolvedValue({ configured: true, provider_id: "p1", model: "model-a", context_window_tokens: 128_000 });
    llm.providers.mockResolvedValue({ providers: [provider] });
    llm.update.mockResolvedValue({ ...provider, model: "model-b" });
    show();
    await chooseModel("Model A", "Model B");
    expect(await screen.findByRole("button", { name: "Model: Model B" })).toBeEnabled();
    expect(llm.update).toHaveBeenCalledWith("p1", { model: "model-b" });
  });

  it("focuses the composer when an Open Report action requests it", async () => {
    show({ allowEmptySubmit: true, focusRequest: 1 });
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Report instruction" })).toHaveFocus());
  });
});
