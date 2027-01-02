import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { touchRecent } from "../launcher/recents";
import { LlmProviderEditor } from "../llm/LlmProviderEditor";
import { ThemeProvider } from "../theme";
import { WorkspaceTopbar } from "../workspace/WorkspaceTopbar";
import { SettingsFrame } from "./SettingsFrame";

const provider = {
  id: "openai", name: "OpenAI", icon: "", notes: "", website_url: null, base_url: "https://api.openai.com/v1",
  api_format: "openai-chat-completions" as const, data_location: "remote" as const, model: "m", timeout_s: 60, key_present: true,
  models: [],
};

function open() {
  const out = { onBack: vi.fn(), onView: vi.fn(), onOpenSettings: vi.fn(), onNewAnalysis: vi.fn() };
  render(
    <ThemeProvider>
      <MemoryRouter>
        <SettingsFrame
          bar={<WorkspaceTopbar projectRoot="/work/a" view={null} actions={null} onHome={vi.fn()} onView={out.onView} onOpenSettings={out.onOpenSettings} onNewAnalysis={out.onNewAnalysis} />}
        >
          <LlmProviderEditor provider={provider} onSaved={vi.fn()} onBack={out.onBack} />
        </SettingsFrame>
      </MemoryRouter>
    </ThemeProvider>,
  );
  return out;
}

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const type = (value: string) => fireEvent.change(screen.getByLabelText(/provider name/i), { target: { value } });
const question = () => screen.queryByRole("alertdialog", { name: "Discard unsaved changes?" });
const warnsOnClose = () => {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
};

beforeEach(() => localStorage.clear());

describe("leaving a settings form", () => {
  it("goes at once when nothing was changed, or a change was undone", () => {
    const { onBack, onView } = open();
    press("Back to LLM providers");
    expect(onBack).toHaveBeenCalledTimes(1);
    type("Other");
    expect(warnsOnClose()).toBe(true);
    type("OpenAI");
    expect(warnsOnClose()).toBe(false);
    fireEvent.click(screen.getByRole("tab", { name: "Home" }));
    expect(onView).toHaveBeenCalledWith("home");
    expect(question()).toBeNull();
  });

  it.each([
    ["Back to LLM providers", "onBack"],
    ["Settings", "onOpenSettings"],
    ["New analysis", "onNewAnalysis"],
  ] as const)("asks once before '%s' drops what was typed", (name, exit) => {
    const out = open();
    type("Other");
    press(name);
    expect(out[exit]).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Keep editing" })).toHaveFocus();
    press("Keep editing");
    expect(question()).toBeNull();
    expect(out[exit]).not.toHaveBeenCalled();
    expect(screen.getByLabelText(/provider name/i)).toHaveValue("Other");
    press(name);
    press("Discard");
    expect(out[exit]).toHaveBeenCalledTimes(1);
    expect(question()).toBeNull();
  });

  it("asks before another view or project opens", () => {
    touchRecent("/work/b");
    const { onView } = open();
    type("Other");
    fireEvent.click(screen.getByRole("tab", { name: "Tables" }));
    expect(onView).not.toHaveBeenCalled();
    fireEvent.keyDown(question()!, { key: "Escape" });
    expect(question()).toBeNull();
    fireEvent.click(screen.getByTestId("project-switcher"));
    fireEvent.click(screen.getByRole("menuitem", { name: "b" }));
    expect(question()).toBeInTheDocument();
  });

  it("counts a typed key as a change, and keeps the keyboard in the question", () => {
    open();
    fireEvent.change(screen.getByLabelText(/^api key/i), { target: { value: "k" } });
    press("Settings");
    const keep = screen.getByRole("button", { name: "Keep editing" });
    fireEvent.keyDown(keep, { key: "Tab" });
    expect(screen.getByRole("button", { name: "Discard" })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: "Tab" });
    expect(keep).toHaveFocus();
  });

  it("Cancel already says the changes are not wanted", () => {
    const { onBack } = open();
    type("Other");
    press("Cancel");
    expect(onBack).toHaveBeenCalledTimes(1);
    expect(question()).toBeNull();
  });
});
