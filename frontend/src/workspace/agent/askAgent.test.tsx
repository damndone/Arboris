import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { AgentSurfaceContext, type AgentSurfaceContextValue } from "../../workbench/agent/AgentSurfaceContext";
import { WorkspaceCommandsContext } from "../workspaceCommands";
import { useAskAgent } from "./askAgent";

function ask(over: Record<string, unknown> = {}) {
  const agent = {
    prompt: "",
    setPrompt: vi.fn(),
    sendPrompt: vi.fn().mockResolvedValue(undefined),
    attachFile: vi.fn(async (file: File) => ({ id: file.name })),
    isSubmitting: false,
    sessionStatus: "idle",
    model: "vision-1",
    modelOptions: [{ request_model: "vision-1", display_name: "Vision One", supports_vision: true }],
    ...over,
  };
  const showAgent = vi.fn();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <AgentSurfaceContext.Provider value={agent as unknown as AgentSurfaceContextValue}>
      <WorkspaceCommandsContext.Provider value={{ analyze: () => {}, showAgent }}>{children}</WorkspaceCommandsContext.Provider>
    </AgentSurfaceContext.Provider>
  );
  return { agent, showAgent, hook: renderHook(() => useAskAgent(), { wrapper }).result };
}

describe("asking the Agent from a button", () => {
  it("shows the Agent and sends the question", async () => {
    const { agent, showAgent, hook } = ask();
    await act(() => hook.current!.send("Explain"));
    expect(showAgent).toHaveBeenCalled();
    expect(agent.sendPrompt).toHaveBeenCalledWith("Explain", []);
    expect(agent.setPrompt).not.toHaveBeenCalled();
  });

  it("keeps what was being typed", async () => {
    const { agent, hook } = ask({ prompt: "half a thought" });
    await act(() => hook.current!.send("Explain"));
    expect(agent.setPrompt).toHaveBeenLastCalledWith("half a thought");
  });

  it("uploads files first, and sends nothing when one cannot be uploaded", async () => {
    const file = new File(["x"], "plot.png");
    const { agent, hook } = ask();
    await act(() => hook.current!.send("Explain", [file]));
    expect(agent.sendPrompt).toHaveBeenCalledWith("Explain", [{ id: "plot.png" }]);

    const failing = ask({ attachFile: vi.fn().mockRejectedValue(new Error("too large")) });
    await expect(failing.hook.current!.send("Explain", [file])).rejects.toThrow("too large");
    expect(failing.agent.sendPrompt).not.toHaveBeenCalled();
  });

  it("reports a running turn, the model's name and whether it reads images", () => {
    expect(ask().hook.current).toMatchObject({ busy: false, model: "Vision One", readsImages: true });
    expect(ask({ sessionStatus: "running" }).hook.current).toMatchObject({ busy: true });
    expect(ask({ model: "other" }).hook.current).toMatchObject({ model: "other", readsImages: false });
    expect(renderHook(() => useAskAgent()).result.current).toBeNull();
  });
});
