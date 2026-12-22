import { findButton, clickButton } from "../../fixtures/testControls";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AgentSurfaceContext, type AgentSurfaceContextValue } from "../../workbench/agent/AgentSurfaceContext";
import { ProjectRootProvider } from "../../workbench/ProjectRootContext";
import * as api from "../../workbench/agent/agentApi";
import { ConversationMenu } from "./ConversationMenu";
import { agentMessageFixture } from "../../apiFixtures";
import { rootToSlug } from "../../workbench/projectSlug";

vi.mock("../../workbench/agent/agentApi", () => ({
  listAgentConversations: vi.fn(),
  updateAgentConversation: vi.fn(),
  deleteAgentConversation: vi.fn(),
  moveAgentConversation: vi.fn(),
  getAgentSession: vi.fn(),
  forkAgentSession: vi.fn(),
}));

const conversation = (session_id: string, title: string, extra: Record<string, unknown> = {}) => ({
  session_id, role: "chain", title, titled: false, about: "ols_robust", focus: null,
  created_at: "2026-10-14T09:00:00Z", last_active: "2026-10-14T09:30:00Z",
  messages: 4, replies: 2, archived: false, status: "idle", forked_from: null, ...extra,
});

function renderMenu(agent: Partial<AgentSurfaceContextValue>) {
  const value = { messages: [], isSubmitting: false, ...agent } as unknown as AgentSurfaceContextValue;
  return render(
    <ProjectRootProvider projectRoot="/p">
      <AgentSurfaceContext.Provider value={value}>
        <ConversationMenu />
      </AgentSurfaceContext.Provider>
    </ProjectRootProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
  vi.mocked(api.listAgentConversations).mockResolvedValue({
    conversations: [conversation("s1", "Is the effect robust?"), conversation("s2", "Forecast GDP", { about: "Project" })],
  });
  vi.mocked(api.updateAgentConversation).mockResolvedValue(conversation("s2", "x"));
  vi.mocked(api.deleteAgentConversation).mockResolvedValue({ session_id: "s1", deleted: true });
});

describe("conversation picker", () => {
  it("keeps Mac notifications off until the user explicitly saves the preference", async () => {
    vi.mocked(api.updateAgentConversation).mockClear();
    renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation: vi.fn() });
    fireEvent.click(await findButton(/Is the effect robust\?/));
    const toggle = screen.getByRole("checkbox", { name: "Notify on this Mac" });
    expect(toggle).not.toBeChecked();
    expect(api.updateAgentConversation).not.toHaveBeenCalled();
    expect(screen.getByText(/backend keeps running/i)).toBeInTheDocument();
    fireEvent.click(toggle);
    await waitFor(() => expect(api.updateAgentConversation).toHaveBeenCalledWith("/p", "s1", { desktop_notifications: true }));
  });

  it("shows a failed notification without claiming delivery or retrying", async () => {
    vi.mocked(api.listAgentConversations).mockResolvedValue({ conversations: [conversation("s1", "Question", {
      desktop_notifications: true, desktop_notification_status: "failed",
    })] });
    vi.mocked(api.updateAgentConversation).mockClear();
    renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation: vi.fn() });
    fireEvent.click(await findButton(/Question/));
    expect(await screen.findByRole("alert")).toHaveTextContent(/failed.*no automatic retry/i);
    expect(api.updateAgentConversation).not.toHaveBeenCalled();
  });

  it("keeps the preference off when saving it fails", async () => {
    vi.mocked(api.updateAgentConversation).mockRejectedValueOnce(new Error("Notification preference could not be saved"));
    renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation: vi.fn() });
    fireEvent.click(await findButton(/Is the effect robust\?/));
    const toggle = screen.getByRole("checkbox", { name: "Notify on this Mac" });
    fireEvent.click(toggle);
    expect(await screen.findByRole("alert")).toHaveTextContent("Notification preference could not be saved");
    expect(toggle).not.toBeChecked();
  });

  it("shows the current conversation's title, switches and starts new ones", async () => {
    const openConversation = vi.fn();
    const newConversation = vi.fn();
    renderMenu({ sessionId: "s1", openConversation, newConversation });
    const current = await findButton(/Is the effect robust\?/);
    fireEvent.click(current);
    clickButton(/^Forecast GDP/);
    expect(openConversation).toHaveBeenCalledWith("s2");
    clickButton("New conversation");
    expect(newConversation).toHaveBeenCalled();
  });

  it("searches, renames and archives", async () => {
    renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation: vi.fn() });
    fireEvent.click(await findButton(/Is the effect robust\?/));
    fireEvent.change(screen.getByLabelText("Search conversations"), { target: { value: "gdp" } });
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
    clickButton("Actions for Forecast GDP");
    clickButton("Rename");
    fireEvent.change(screen.getByLabelText("Conversation title"), { target: { value: "GDP forecast" } });
    clickButton("Save");
    await waitFor(() => expect(api.updateAgentConversation).toHaveBeenCalledWith("/p", "s2", { title: "GDP forecast" }));
    clickButton("Actions for Forecast GDP");
    clickButton("Archive");
    await waitFor(() => expect(api.updateAgentConversation).toHaveBeenCalledWith("/p", "s2", { archived: true }));
  });

  it("deletes only after confirming, and starts fresh when the current one goes", async () => {
    const newConversation = vi.fn();
    renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation });
    fireEvent.click(await findButton(/Is the effect robust\?/));
    clickButton("Actions for Is the effect robust?");
    clickButton("Delete…");
    expect(api.deleteAgentConversation).not.toHaveBeenCalled();
    expect(screen.getByRole("alertdialog", { name: "Delete conversation" })).toHaveTextContent("analysis ledger stay");
    clickButton("Delete");
    await waitFor(() => expect(api.updateAgentConversation).toHaveBeenCalledWith("/p", "s1", { trashed: true }));
    expect(api.deleteAgentConversation).not.toHaveBeenCalled();
    await waitFor(() => expect(newConversation).toHaveBeenCalled());
  });

  it("keeps working, waiting, completed and failed distinct and small", async () => {
    vi.mocked(api.listAgentConversations).mockResolvedValue({ conversations: [
      conversation("s1", "User task", { activity: "completed" }),
      conversation("s2", "Review", { activity: "waiting" }),
      conversation("s3", "Done", { activity: "completed" }),
      conversation("s4", "Missing", { activity: "failed" }),
    ] });
    renderMenu({ sessionId: "s1", isSubmitting: true, openConversation: vi.fn(), newConversation: vi.fn() });
    fireEvent.click(await findButton(/User task/));
    for (const name of ["Working", "Needs input", "Completed", "Stopped"]) {
      expect(screen.getByRole("img", { name })).toBeInTheDocument();
    }
    fireEvent.contextMenu(screen.getByRole("button", { name: /^User task .*ols_robust/ }));
    expect(await screen.findByRole("button", { name: "Delete…" })).toBeDisabled();
  });

  it("offers the full context menu and keeps a pinned section without storing messages", async () => {
    renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation: vi.fn() });
    fireEvent.click(await findButton(/Is the effect robust/));
    fireEvent.contextMenu(screen.getByRole("button", { name: /^Forecast GDP/ }));
    for (const name of ["Pin", "Rename", "Share", "Copy", "Mark as unread", "Move to project", "Move to section", "Fork", "Open in new window", "Archive", "Delete…"]) {
      expect(screen.getByRole("button", { name })).toBeEnabled();
    }
    fireEvent.keyDown(screen.getByRole("button", { name: "Pin" }), { key: "p" });
    await screen.findByText("Pinned");
    clickButton("Actions for Forecast GDP");
    clickButton("Move to section");
    fireEvent.change(screen.getByLabelText("New section"), { target: { value: "Estimates" } });
    clickButton("Save");
    await screen.findByText("Estimates");
    clickButton("Actions for Forecast GDP");
    clickButton("Mark as unread");
    await waitFor(() => expect(screen.getByRole("button", { name: /^Forecast GDP/ }).closest("li")).toHaveAttribute("data-unread", "true"));
    expect(localStorage.getItem("workbench:agent-list:/p")).not.toContain("Forecast GDP");
  });

  it("uses the owning project for moved sessions and can restore their original placement", async () => {
    vi.mocked(api.listAgentConversations).mockResolvedValue({ conversations: [
      conversation("s1", "Native"), conversation("s1", "Linked", { origin_root: "/other", origin_session_id: "s1" }),
    ] });
    renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation: vi.fn() });
    fireEvent.click(await findButton(/Native/));
    clickButton("Actions for Linked");
    clickButton("Move to project");
    clickButton("/other");
    await waitFor(() => expect(api.moveAgentConversation).toHaveBeenCalledWith("/other", "s1", "/other"));
    expect(api.updateAgentConversation).not.toHaveBeenCalled();
  });

  it("can restore deleted items without permanent removal", async () => {
    vi.mocked(api.listAgentConversations).mockImplementation(async (_, archived) => ({
      conversations: [conversation("s1", "Visible"), ...(archived ? [conversation("s2", "Restorable", { trashed: true })] : [])],
    }));
    renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation: vi.fn() });
    fireEvent.click(await findButton(/Visible/));
    clickButton("Deleted");
    fireEvent.click(await findButton("Actions for Restorable"));
    clickButton("Restore");
    await waitFor(() => expect(api.updateAgentConversation).toHaveBeenCalledWith("/p", "s2", { trashed: false, archived: false }));
  });

  it("opens a clean local link and does not read private messages when copying a title", async () => {
    const write = vi.fn().mockResolvedValue(undefined);
    const open = vi.spyOn(window, "open").mockReturnValue(null);
    const previous = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: write } });
    try {
      renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation: vi.fn() });
      fireEvent.contextMenu(await findButton(/Is the effect robust/));
      clickButton("Copy");
      clickButton("Copy title");
      expect(write).toHaveBeenCalledWith("Is the effect robust?");
      fireEvent.click(await findButton("Actions for Forecast GDP"));
      clickButton("Open in new window");
      expect(open).toHaveBeenCalledWith(location.origin + "/p/" + rootToSlug("/p") + "/graph?agent_session=s2", "_blank", expect.stringContaining("noopener"));
      expect(api.getAgentSession).not.toHaveBeenCalled();
    } finally {
      open.mockRestore();
      if (previous) Object.defineProperty(navigator, "clipboard", previous);
      else Reflect.deleteProperty(navigator, "clipboard");
    }
  });

  it("forks a chosen message without copying a tool receipt, draft or hidden thought into the picker", async () => {
    const openConversation = vi.fn();
    const setPrompt = vi.fn();
    const sendPrompt = vi.fn();
    const messages = [
      agentMessageFixture({ entry_id: "u", role: "user", content: "Please review" }),
      agentMessageFixture({ entry_id: "t", role: "tool", content: "private receipt" }),
      agentMessageFixture({ entry_id: "d", role: "assistant", content: "withdrawn draft", stop_reason: "revised" }),
      agentMessageFixture({ entry_id: "a", role: "assistant", content: "Reviewed", reasoning: "hidden thought", stop_reason: "stop" }),
    ];
    const session = { session_id: "s1", messages } as Awaited<ReturnType<typeof api.getAgentSession>>;
    vi.mocked(api.getAgentSession).mockResolvedValue(session);
    vi.mocked(api.forkAgentSession).mockResolvedValue({ session: { ...session, session_id: "fork" }, restored_prompt: "Please review" });
    renderMenu({ sessionId: "s1", openConversation, newConversation: vi.fn(), setPrompt, sendPrompt });
    fireEvent.contextMenu(await findButton(/Is the effect robust/));
    clickButton("Fork");
    const source = await findButton(/You · Please review/);
    expect(screen.getByRole("button", { name: "Arboris · Reviewed" })).toBeVisible();
    expect(screen.queryByText(/private receipt|withdrawn draft|hidden thought/)).toBeNull();
    fireEvent.click(source);
    await waitFor(() => expect(api.forkAgentSession).toHaveBeenCalledWith("/p", "s1", "u"));
    await waitFor(() => expect(openConversation).toHaveBeenCalledWith("fork"));
    expect(setPrompt).toHaveBeenCalledWith("Please review");
    expect(sendPrompt).not.toHaveBeenCalled();
  });

  it("shares only a local link or explicitly exported public messages", async () => {
    const write = vi.fn().mockResolvedValue(undefined);
    const previous = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: write } });
    const session = { session_id: "s1", messages: [
      agentMessageFixture({ entry_id: "public-0", role: "user", content: "Check the data" }),
      agentMessageFixture({ entry_id: "public-1", role: "tool", content: "private" }),
      agentMessageFixture({ entry_id: "public-2", role: "assistant", content: "pending", stop_reason: "tool_calls" }),
      agentMessageFixture({ entry_id: "public-3", role: "assistant", content: "withdrawn", stop_reason: "revised" }),
      agentMessageFixture({ entry_id: "redacted", role: "assistant", content: "retracted", withdrawn_by: "number_check" }),
      agentMessageFixture({ entry_id: "public-4", role: "assistant", content: "error", error: "provider_failed" }),
      agentMessageFixture({ entry_id: "public-5", role: "assistant", content: "Checked", reasoning: "hidden", stop_reason: "stop" }),
    ] } as Awaited<ReturnType<typeof api.getAgentSession>>;
    vi.mocked(api.getAgentSession).mockResolvedValue(session);
    const save = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const create = vi.fn(() => "blob:local");
    const OriginalUrl = globalThis.URL;
    vi.stubGlobal("URL", class extends OriginalUrl {
      static createObjectURL = create;
      static revokeObjectURL = vi.fn();
    });
    try {
      renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation: vi.fn() });
      fireEvent.contextMenu(await findButton(/Is the effect robust/));
      clickButton("Share");
      clickButton("Copy local link");
      expect(write).toHaveBeenCalledWith(location.origin + "/p/" + rootToSlug("/p") + "/graph?agent_session=s1");
      expect(api.getAgentSession).not.toHaveBeenCalled();
      fireEvent.click(await findButton("Actions for Is the effect robust?"));
      clickButton("Copy");
      clickButton("Copy messages");
      await waitFor(() => expect(write).toHaveBeenCalledWith("You\nCheck the data\n\nArboris\nChecked"));
      fireEvent.click(await findButton("Actions for Is the effect robust?"));
      clickButton("Share");
      clickButton("Save messages as text");
      await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
      expect(create).toHaveBeenCalledWith(expect.objectContaining({ size: "You\nCheck the data\n\nArboris\nChecked".length }));
    } finally {
      save.mockRestore();
      vi.unstubAllGlobals();
      if (previous) Object.defineProperty(navigator, "clipboard", previous);
      else Reflect.deleteProperty(navigator, "clipboard");
    }
  });

  it("moves a local listing only after a valid project accepts it", async () => {
    const newConversation = vi.fn();
    vi.mocked(api.moveAgentConversation).mockRejectedValueOnce(new Error("Unknown project"));
    renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation });
    fireEvent.contextMenu(await findButton(/Is the effect robust/));
    clickButton("Move to project");
    fireEvent.change(screen.getByLabelText("Project folder"), { target: { value: "/p" } });
    expect(screen.getByRole("button", { name: "Move" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Project folder"), { target: { value: "/bad" } });
    clickButton("Move");
    expect(await screen.findByRole("alert")).toHaveTextContent("Unknown project");
    expect(newConversation).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Project folder"), { target: { value: "/valid" } });
    clickButton("Move");
    await waitFor(() => expect(newConversation).toHaveBeenCalledTimes(1));
    expect(api.moveAgentConversation).toHaveBeenLastCalledWith("/p", "s1", "/valid");
    expect(api.getAgentSession).not.toHaveBeenCalled();
  });

  it("rejects a mismatched session before opening a fork", async () => {
    vi.mocked(api.getAgentSession).mockResolvedValue({ session_id: "wrong" } as Awaited<ReturnType<typeof api.getAgentSession>>);
    renderMenu({ sessionId: "s1", openConversation: vi.fn(), newConversation: vi.fn() });
    fireEvent.contextMenu(await findButton(/Is the effect robust/));
    clickButton("Fork");
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not verify");
    expect(api.forkAgentSession).not.toHaveBeenCalled();
  });

  it("does not restore an old fork over another workspace after leaving the menu", async () => {
    const source = { session_id: "s1", messages: [agentMessageFixture({ entry_id: "u", role: "user", content: "Edit me" })] } as Awaited<ReturnType<typeof api.getAgentSession>>;
    vi.mocked(api.getAgentSession).mockResolvedValue(source);
    let finish!: () => void;
    vi.mocked(api.forkAgentSession).mockImplementation(() => new Promise(resolve => {
      finish = () => resolve({ session: { ...source, session_id: "late" }, restored_prompt: "Edited elsewhere" });
    }));
    const openConversation = vi.fn();
    const setPrompt = vi.fn();
    const page = renderMenu({ sessionId: "s1", openConversation, newConversation: vi.fn(), setPrompt });
    fireEvent.contextMenu(await findButton(/Is the effect robust/));
    clickButton("Fork");
    fireEvent.click(await findButton(/You · Edit me/));
    page.unmount();
    await act(async () => finish());
    expect(openConversation).not.toHaveBeenCalled();
    expect(setPrompt).not.toHaveBeenCalled();
  });

  it("keeps the server title when a moved link is viewed in its source project", async () => {
    vi.mocked(api.listAgentConversations).mockResolvedValue({ conversations: [] });
    renderMenu({ sessionId: "linked", conversationTitle: "Effect estimates", openConversation: vi.fn(), newConversation: vi.fn() });
    expect(await findButton(/Effect estimates/)).toBeVisible();
  });

  it("a refusal is shown, not swallowed", async () => {
    vi.mocked(api.updateAgentConversation).mockRejectedValueOnce(new Error("Other conversations continue from this one. Archive it, or delete those first."));
    renderMenu({ sessionId: "s2", openConversation: vi.fn(), newConversation: vi.fn() });
    fireEvent.click(await findButton(/Forecast GDP/));
    clickButton("Actions for Is the effect robust?");
    clickButton("Delete…");
    clickButton("Delete");
    expect(await screen.findByRole("alert")).toHaveTextContent("Archive it");
  });
});
