import { getButton, findButton, clickButton, clickByTestId, getByTestId, findByTestId, queryByTestId } from "../fixtures/testControls";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LlmProviderManager } from "./LlmProviderManager";
import {
  activateLlmProvider,
  createLlmProvider,
  deleteLlmProvider,
  detectLlmProviderModels,
  fetchLlmProviders,
  probeLlmProvider,
  refreshLlmProviderModels,
  updateLlmProvider,
} from "./llmApi";
import {
  fetchDomainMemorySettings,
  listDomainMemoryLibrary,
} from "../notebook/domainMemoryApi";
import type { LlmProvider, LlmProvidersResponse } from "./llmTypes";
import { ThemeProvider } from "../theme";
import { modelFields, llmModelFixture } from "../apiFixtures";
import * as agentApi from "../workbench/agent/agentApi";

vi.mock("./llmApi", () => ({
  activateLlmProvider: vi.fn(),
  createLlmProvider: vi.fn(),
  deleteLlmProvider: vi.fn(),
  detectLlmProviderModels: vi.fn(),
  fetchLlmProviders: vi.fn(),
  probeLlmProvider: vi.fn(),
  refreshLlmProviderModels: vi.fn(),
  updateLlmProvider: vi.fn(),
}));

vi.mock("../notebook/domainMemoryApi", () => ({
  fetchDomainMemorySettings: vi.fn(),
  listDomainMemoryLibrary: vi.fn(),
  issueMemorySettingsConfirmation: vi.fn(),
  updateGlobalMemorySettings: vi.fn(),
  updateProjectMemorySetting: vi.fn(),
  issueArchiveMemoryConfirmation: vi.fn(),
  archiveMemoryLibraryEntries: vi.fn(),
}));

vi.mock("../workbench/agent/agentApi", async (importOriginal) => ({
  ...await importOriginal<typeof agentApi>(),
  getProjectAgentPermissions: vi.fn(),
  saveProjectAgentPermissions: vi.fn(),
}));

const providers: LlmProvider[] = [
  {
    id: "deepseek",
    name: "DeepSeek",
    icon: "deepseek-mark",
    notes: "Primary research provider",
    website_url: "https://deepseek.com",
    base_url: "https://api.deepseek.com",
    model: "deepseek-chat",
    timeout_s: 60,
    models: [
      llmModelFixture(modelFields("DeepSeek Chat", "deepseek-chat", 128000)),
      llmModelFixture(modelFields("DeepSeek V4 Flash", "deepseek-v4-flash", null)),
      llmModelFixture(modelFields("DeepSeek V4 Pro", "deepseek-v4-pro", null)),
    ],
    key_present: true,
  },
  {
    id: "openai",
    name: "OpenAI",
    icon: "",
    notes: "",
    website_url: null,
    base_url: "https://api.openai.com/v1",
    model: "gpt-4o",
    timeout_s: 45,
    models: [],
    key_present: false,
  },
];

const chooseMore = (provider: string, action: string) => {
  clickButton(`More actions for ${provider}`);
  fireEvent.click(screen.getByRole("menuitem", { name: action }));
};

const response = (active_provider_id: string | null = "deepseek"): LlmProvidersResponse => ({
  active_provider_id,
  providers,
});

describe("LlmProviderManager", () => {
  it("detects capabilities on demand and leaves the mapped model list intact", async () => {
    vi.mocked(detectLlmProviderModels).mockResolvedValue({
      ...providers[0],
      models: providers[0].models.map((model, index) => index === 0
        ? { ...model, context_window_tokens: 256000 } : model),
    });
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    const card = await screen.findByRole("group", { name: "Models of DeepSeek" });
    expect(detectLlmProviderModels).not.toHaveBeenCalled();
    chooseMore("DeepSeek", "Detect capabilities");
    expect(await screen.findByText("DeepSeek model capabilities checked")).toBeVisible();
    expect(detectLlmProviderModels).toHaveBeenCalledWith("deepseek");
    expect(within(card).getByRole("button", { name: "Use model DeepSeek Chat" }))
      .toHaveAttribute("title", expect.stringContaining("256,000 tokens"));
    expect(within(card).getAllByRole("button")).toHaveLength(3);
    expect(refreshLlmProviderModels).not.toHaveBeenCalled();
  });

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchLlmProviders).mockResolvedValue(response());
    vi.mocked(activateLlmProvider).mockResolvedValue(providers[1]);
    vi.mocked(deleteLlmProvider).mockResolvedValue(providers[0]);
    vi.mocked(probeLlmProvider).mockResolvedValue(providers[0]);
    vi.mocked(refreshLlmProviderModels).mockResolvedValue({
      ...providers[0],
      models: [
        llmModelFixture(modelFields("DeepSeek V4 Flash", "deepseek-v4-flash", null)),
        llmModelFixture(modelFields("DeepSeek V4 Pro", "deepseek-v4-pro", null)),
      ],
    });
    vi.mocked(updateLlmProvider).mockResolvedValue({
      ...providers[0],
      model: "deepseek-v4-pro",
    });
    vi.mocked(fetchDomainMemorySettings).mockResolvedValue({
      global: { revision: 0, library_enabled: false },
      project: { revision: 0, library_enabled: false, inherit_global: false, candidate_generation_enabled: false },
      memory_authority: "server_owned",
    });
    vi.mocked(listDomainMemoryLibrary).mockResolvedValue({ library: "global", entries: [], memory_authority: "server_owned" });
  });

  it("renders provider status rows in a full-height manager dialog", async () => {
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);

    const manager = await findByTestId("llm-provider-manager");
    expect(manager).toHaveAttribute("role", "dialog");
    expect(manager).toHaveStyle({
      height: "100%",
      flex: "1 1 0",
      maxHeight: "100%",
      overflowY: "auto",
    });
    expect(manager).toHaveTextContent("LLM providers");
    expect(getByTestId("llm-provider-list")).toBeInTheDocument();
    expect(getByTestId("llm-provider-active-deepseek")).toHaveTextContent("Active");
    expect(queryByTestId("llm-provider-active-openai")).toBeNull();
    expect(screen.getAllByText("API key missing")).toHaveLength(1);
    expect(getButton("Use model DeepSeek Chat")).toHaveAttribute("aria-pressed", "true");
    expect(getButton("Use model gpt-4o")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText(/https:\/\/api\.deepseek\.com/)).toBeInTheDocument();
    expect(getButton(/add provider/i)).toBeInTheDocument();
  });

  it("lists the sections side by side and opens each one behind its entry", async () => {
    const onBack = vi.fn();
    render(<ThemeProvider initial="light"><LlmProviderManager projectRoot="/project-a" onBack={onBack} /></ThemeProvider>);
    expect(await findButton(/^LLM providers\s*DeepSeek$/)).toBeInTheDocument();
    expect(getButton(/^Appearance\s*Light$/)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "This project" })).toHaveTextContent("Memory");
    expect(screen.queryByRole("button", { name: "Reload DeepSeek" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Add provider" })).toBeNull();

    clickButton(/^LLM providers/);
    expect(getButton("Reload DeepSeek")).toBeInTheDocument();
    expect(getButton("Add provider")).toBeInTheDocument();
    clickButton("Back to Settings");

    clickButton("Memory");
    expect(await findByTestId("memory-settings-panel")).toBeInTheDocument();
    expect(queryByTestId("llm-provider-list")).not.toBeInTheDocument();
    clickButton("Back to Settings");
    expect(onBack).not.toHaveBeenCalled();
    clickButton("Back");
    expect(onBack).toHaveBeenCalledOnce();
  });

  it("edits the selected project's Agent permissions and saves all rule groups", async () => {
    vi.mocked(agentApi.getProjectAgentPermissions)
      .mockResolvedValueOnce({
        revision: "revision-a",
        rules: { allow: [{ class: "analyze" }], ask: [{ class: "high" }], deny: [] },
      })
      .mockResolvedValueOnce({ revision: "revision-c", rules: { allow: [], ask: [], deny: [] } });
    vi.mocked(agentApi.saveProjectAgentPermissions).mockImplementation(async (_root, body) => ({
      revision: "revision-b", rules: body.rules,
    }));
    const settings = (projectRoot?: string) => <ThemeProvider><LlmProviderManager projectRoot={projectRoot} onBack={vi.fn()} /></ThemeProvider>;
    const { rerender } = render(settings());
    expect(screen.queryByRole("button", { name: "Agent permissions" })).not.toBeInTheDocument();
    rerender(settings("/project-a"));
    clickButton("Agent permissions");
    const addDeny = await findButton("Add deny rule");
    const save = getButton("Save rules");
    expect(save).toBeDisabled();
    fireEvent.click(addDeny);
    fireEvent.change(screen.getByLabelText("Deny rule 1 permission class"), { target: { value: "derive" } });
    fireEvent.change(screen.getByLabelText("Deny rule 1 operation ID"), { target: { value: "model.genesis" } });
    fireEvent.click(save);
    expect(await screen.findByText("Rules saved.")).toBeVisible();
    expect(agentApi.getProjectAgentPermissions).toHaveBeenCalledWith("/project-a");
    expect(agentApi.saveProjectAgentPermissions).toHaveBeenCalledWith("/project-a", {
      expected_revision: "revision-a",
      rules: {
        allow: [{ class: "analyze" }], ask: [{ class: "high" }],
        deny: [{ class: "derive", operation_id: "model.genesis" }],
      },
    });
    expect(save).toBeDisabled();
    rerender(settings("/project-b"));
    await findButton("Add deny rule");
    expect(agentApi.getProjectAgentPermissions).toHaveBeenLastCalledWith("/project-b");
    expect(screen.queryByLabelText("Deny rule 1 operation ID")).not.toBeInTheDocument();
  });

  it("keeps unsaved permission changes visible when saving fails", async () => {
    vi.mocked(agentApi.getProjectAgentPermissions).mockResolvedValue({
      revision: "revision-a", rules: { allow: [], ask: [], deny: [{ class: "derive" }] },
    });
    vi.mocked(agentApi.saveProjectAgentPermissions).mockRejectedValue(new Error("The project rules changed."));
    render(<LlmProviderManager projectRoot="/project-a" openAt="permissions" onBack={vi.fn()} />);
    fireEvent.click(await findButton("Remove deny rule 1"));
    clickButton("Save rules");
    expect(await screen.findByRole("alert")).toHaveTextContent("The project rules changed.");
    expect(screen.queryByRole("button", { name: "Remove deny rule 1" })).not.toBeInTheDocument();
    expect(getButton("Reload rules")).toBeEnabled();
  });

  it("backs out and opens the editor for add and edit", async () => {
    const onBack = vi.fn();
    render(<LlmProviderManager openAt="providers" onBack={onBack} />);
    await findByTestId("llm-provider-manager");

    clickButton(/back/i);
    expect(onBack).toHaveBeenCalledOnce();

    clickButton(/add provider/i);
    expect(getByTestId("llm-provider-editor")).toBeInTheDocument();
    clickButton(/cancel/i);
    expect(getByTestId("llm-provider-manager")).toBeInTheDocument();

    clickByTestId("llm-provider-edit-openai");
    expect(getByTestId("llm-provider-editor")).toHaveTextContent("Edit provider");
  });

  it("activates through the API and refreshes the provider list", async () => {
    vi.mocked(fetchLlmProviders)
      .mockResolvedValueOnce(response())
      .mockResolvedValueOnce(response("openai"));
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    await findByTestId("llm-provider-manager");

    clickByTestId("llm-provider-activate-openai");

    await waitFor(() => expect(activateLlmProvider).toHaveBeenCalledWith("openai"));
    await waitFor(() => expect(fetchLlmProviders).toHaveBeenCalledTimes(2));
    expect(await findByTestId("llm-provider-active-openai")).toHaveTextContent("Active");
  });

  it("reloads externally updated provider settings and all mapped models without switching the default", async () => {
    const nvidia = {
      ...providers[0],
      id: "nvidia",
      name: "NVIDIA · Nemotron 3 Ultra (Free Trial)",
      model: "nvidia/nemotron-3-ultra-550b-a55b",
      models: [llmModelFixture(modelFields("Nemotron 3 Ultra", "nvidia/nemotron-3-ultra-550b-a55b", 1048576, true))],
    };
    const updated = {
      ...nvidia,
      name: "NVIDIA NIM",
      models: [
        ...nvidia.models,
        llmModelFixture(modelFields("GLM 5.3", "z-ai/glm-5.3", 1048576, true)),
        llmModelFixture(modelFields("DeepSeek V4.1 Flash", "deepseek-ai/deepseek-v4.1-flash", 1048576, true)),
        llmModelFixture(modelFields("GLM 5.3 Flash", "z-ai/glm-5.3-flash", 1048576, true)),
      ],
    };
    vi.mocked(fetchLlmProviders)
      .mockResolvedValueOnce({ active_provider_id: nvidia.id, providers: [nvidia] })
      .mockResolvedValueOnce({ active_provider_id: nvidia.id, providers: [updated] });
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    await screen.findByText(nvidia.name);

    clickButton(`Reload ${nvidia.name}`);

    await screen.findByText(updated.name);
    expect(fetchLlmProviders).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(nvidia.name)).not.toBeInTheDocument();
    const modelList = getByTestId("llm-provider-models-nvidia");
    expect(within(modelList).getAllByRole("button")).toHaveLength(4);
    expect(within(modelList).getByRole("button", { pressed: true })).toHaveAccessibleName("Use model Nemotron 3 Ultra");
    for (const model of updated.models) {
      expect(within(modelList).getByRole("button", { name: `Use model ${model.display_name}` }))
        .toHaveAttribute("title", expect.stringContaining(model.request_model));
    }
    expect(getByTestId("llm-provider-active-nvidia")).toHaveTextContent("Active");
    expect(refreshLlmProviderModels).not.toHaveBeenCalled();
    expect(probeLlmProvider).not.toHaveBeenCalled();
    expect(activateLlmProvider).not.toHaveBeenCalled();
    expect(updateLlmProvider).not.toHaveBeenCalled();
  });

  it("says how a connection test went on the card it belongs to", async () => {
    vi.mocked(probeLlmProvider).mockResolvedValueOnce(providers[0]).mockRejectedValueOnce(new Error("refused"));
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    const deepseek = within(await screen.findByRole("article", { name: "DeepSeek provider" }));
    const openai = within(screen.getByRole("article", { name: "OpenAI provider" }));
    fireEvent.click(deepseek.getByRole("button", { name: "Test connection" }));
    expect(await deepseek.findByText("Reachable")).toBeInTheDocument();
    expect(openai.queryByText("Reachable")).toBeNull();
    fireEvent.click(openai.getByRole("button", { name: "Test connection" }));
    expect(await openai.findByText("Connection failed")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("refused");
  });

  it("deletes only after confirmation and refreshes after deletion", async () => {
    const confirm = vi.spyOn(window, "confirm");
    confirm.mockReturnValueOnce(false);
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    await findByTestId("llm-provider-manager");

    chooseMore("OpenAI", "Delete");
    expect(confirm).toHaveBeenCalled();
    expect(deleteLlmProvider).not.toHaveBeenCalled();

    confirm.mockReturnValueOnce(true);
    chooseMore("OpenAI", "Delete");
    await waitFor(() => expect(deleteLlmProvider).toHaveBeenCalledWith("openai"));
    await waitFor(() => expect(fetchLlmProviders).toHaveBeenCalledTimes(2));
    confirm.mockRestore();
  });

  it("shows API errors in the status region", async () => {
    vi.mocked(activateLlmProvider).mockRejectedValueOnce(new Error("activation failed"));
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    await findByTestId("llm-provider-manager");

    clickByTestId("llm-provider-activate-openai");
    expect(await screen.findByRole("alert")).toHaveTextContent("activation failed");
  });

  it("offers another try when the list cannot be read, and no reload without a provider", async () => {
    vi.mocked(fetchLlmProviders)
      .mockRejectedValueOnce(new Error("store unavailable"))
      .mockResolvedValueOnce({ active_provider_id: null, providers: [] });
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("store unavailable");
    clickButton("Try again");
    expect(await screen.findByText("No providers configured.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Reload/ })).toBeNull();
  });

  it("refreshes and persists the provider model mapping from the manager", async () => {
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    await findByTestId("llm-provider-manager");

    chooseMore("DeepSeek", "Refresh models");

    await waitFor(() => expect(refreshLlmProviderModels).toHaveBeenCalledWith("deepseek"));
    expect(await findByTestId("llm-provider-models-deepseek")).toHaveTextContent("DeepSeek V4 Pro");
    expect(getByTestId("llm-provider-manager-status")).toHaveTextContent("models refreshed");
  });

  it("switches the active provider model directly", async () => {
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    await findByTestId("llm-provider-manager");

    clickButton("Use model DeepSeek Chat");
    expect(updateLlmProvider).not.toHaveBeenCalled();
    clickButton("Use model DeepSeek V4 Pro");

    await waitFor(() => expect(updateLlmProvider).toHaveBeenCalledWith("deepseek", {
      model: "deepseek-v4-pro",
    }));
    expect(await findByTestId("llm-provider-manager-status")).toHaveTextContent(
      /model switched/i,
    );
  });

  it("lets each of eighteen model cards select a default without probing or activating another provider", async () => {
    const models = Array.from({ length: 18 }, (_, index) => llmModelFixture(modelFields(`Nemotron variant ${index + 1}`, `nvidia/variant-${index + 1}`, 1_048_576, true)));
    vi.mocked(fetchLlmProviders).mockResolvedValue({ active_provider_id: "deepseek", providers: [{ ...providers[0], models, model: models[0].request_model }] });
    vi.mocked(updateLlmProvider).mockResolvedValue({ ...providers[0], models, model: models[17].request_model });
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    const list = await findByTestId("llm-provider-models-deepseek");
    expect(within(list).getAllByRole("button")).toHaveLength(18);
    expect(within(list).getByRole("button", { name: "Use model Nemotron variant 18" }))
      .toHaveAttribute("title", `Nemotron variant 18\nnvidia/variant-18\nContext: 1,048,576 tokens`);
    expect(within(list).getByRole("button", { name: "Use model Nemotron variant 1" })).toHaveAttribute("aria-pressed", "true");
    expect(updateLlmProvider).not.toHaveBeenCalled();
    fireEvent.click(within(list).getByRole("button", { name: "Use model Nemotron variant 18" }));
    await waitFor(() => expect(updateLlmProvider).toHaveBeenCalledWith("deepseek", { model: models[17].request_model }));
    await waitFor(() => expect(within(list).getByRole("button", { name: "Use model Nemotron variant 18" })).toHaveAttribute("aria-pressed", "true"));
    expect(activateLlmProvider).not.toHaveBeenCalled();
    expect(probeLlmProvider).not.toHaveBeenCalled();
    expect(refreshLlmProviderModels).not.toHaveBeenCalled();
  });

  it("opens a fresh create editor for copy without carrying the API key", async () => {
    vi.mocked(createLlmProvider).mockResolvedValue({ ...providers[0], id: "deepseek-copy", name: "DeepSeek Copy", key_present: false });
    render(<LlmProviderManager openAt="providers" onBack={vi.fn()} />);
    await findByTestId("llm-provider-manager");

    chooseMore("DeepSeek", "Copy");

    expect(screen.getByText("Add provider")).toBeInTheDocument();
    expect(screen.getByLabelText(/provider id/i)).toHaveValue("deepseek-copy");
    expect(screen.getByLabelText(/provider name/i)).toHaveValue("DeepSeek Copy");
    expect(screen.getByLabelText("api key")).toHaveValue("");
    clickButton(/save/i);
    await waitFor(() => expect(createLlmProvider).toHaveBeenCalledWith(expect.objectContaining({
      id: "deepseek-copy",
      name: "DeepSeek Copy",
      icon: "deepseek-mark",
      notes: "Primary research provider",
    })));
    expect(vi.mocked(createLlmProvider).mock.calls[0][0]).not.toHaveProperty("api_key");
  });
});
