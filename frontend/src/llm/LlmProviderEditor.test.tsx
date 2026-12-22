import { changeField, clickButton, findByTestId, getButton, getByTestId, queryByTestId } from "../fixtures/testControls";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LlmProviderEditor } from "./LlmProviderEditor";
import {
  createLlmProvider,
  discoverLlmProviderModels,
  probeLlmProvider,
  refreshLlmProviderModels,
  updateLlmProvider,
} from "./llmApi";
import { providerPresets } from "./providerPresets";
import type { LlmProvider } from "./llmTypes";
import { modelFields, llmModelFixture } from "../apiFixtures";

vi.mock("./llmApi", () => ({
  activateLlmProvider: vi.fn(),
  createLlmProvider: vi.fn(),
  discoverLlmProviderModels: vi.fn(),
  deleteLlmProvider: vi.fn(),
  fetchLlmProviders: vi.fn(),
  probeLlmProvider: vi.fn(),
  refreshLlmProviderModels: vi.fn(),
  updateLlmProvider: vi.fn(),
}));

const provider: LlmProvider = {
  id: "openai",
  name: "OpenAI",
  icon: "openai-mark",
  notes: "Primary coding provider",
  website_url: "https://openai.com",
  base_url: "https://api.openai.com/v1",
  model: "gpt-4o",
  timeout_s: 60,
  models: [
    llmModelFixture(modelFields("GPT-4o", "gpt-4o", 128000)),
  ],
  key_present: true,
};

const savedProvider = { ...provider, name: "Saved provider" };

describe("LlmProviderEditor", () => {
  it("keeps model ID editing focused and saves the full eighteen-model mapping", async () => {
    const models = Array.from({ length: 18 }, (_, index) => llmModelFixture({
      display_name: `Model ${index}`,
      request_model: `nvidia/${"long-model-name-".repeat(12)}${index}`,
      context_window_tokens: 1_048_576,
      supports_1m: true,
      reasoning_efforts: ["none", "high"],
      reasoning_effort: "none",
      context_limit_tokens: 512_000,
    }));
    render(<LlmProviderEditor provider={{ ...provider, models, model: models[0].request_model }} onSaved={vi.fn()} onBack={vi.fn()} />);
    const last = screen.getByLabelText(`request model ${models[17].request_model}`);
    last.focus();
    fireEvent.change(last, { target: { value: "nvidia/renamed-model" } });
    expect(screen.getByLabelText("request model nvidia/renamed-model")).toHaveFocus();
    clickButton(/^save$/i);
    await waitFor(() => expect(updateLlmProvider).toHaveBeenCalledWith(provider.id, expect.objectContaining({
      models: models.map((entry, index) => index === 17 ? { ...entry, request_model: "nvidia/renamed-model" } : entry),
    })));
    expect(refreshLlmProviderModels).not.toHaveBeenCalled();
    expect(discoverLlmProviderModels).not.toHaveBeenCalled();
  });

  it("defaults loopback gateways to remote and saves explicit local inference", async () => {
    render(<LlmProviderEditor provider={{ ...provider, base_url: "http://127.0.0.1:3425/v1" }} onSaved={vi.fn()} onBack={vi.fn()} />);
    const location = screen.getByLabelText("Data processing location");
    expect(location).toHaveValue("remote");
    clickButton(/^save$/i);
    await waitFor(() => expect(updateLlmProvider).toHaveBeenCalledWith("openai", expect.objectContaining({ data_location: "remote" })));
    fireEvent.change(location, { target: { value: "local" } });
    clickButton(/^save$/i);
    await waitFor(() => expect(updateLlmProvider).toHaveBeenLastCalledWith("openai", expect.objectContaining({ data_location: "local" })));
  });

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(createLlmProvider).mockResolvedValue(savedProvider);
    vi.mocked(updateLlmProvider).mockResolvedValue(savedProvider);
    vi.mocked(probeLlmProvider).mockResolvedValue(provider);
    vi.mocked(discoverLlmProviderModels).mockResolvedValue({
      models: [llmModelFixture(modelFields("deepseek-flash", "deepseek-flash", null))],
      message: "Models discovered",
    });
    vi.mocked(refreshLlmProviderModels).mockResolvedValue({
      ...provider,
      model: "gpt-4.1",
      models: [
        llmModelFixture(modelFields("GPT-4.1", "gpt-4.1", 1048576, true)),
      ],
    });
  });

  it("renders the full-height editor with basic, advanced, mapping, and sanitized preview sections", () => {
    render(<LlmProviderEditor provider={provider} onSaved={vi.fn()} onBack={vi.fn()} />);

    expect(getByTestId("llm-provider-editor")).toHaveAttribute("role", "dialog");
    expect(getByTestId("llm-provider-editor")).toHaveStyle({
      height: "100%",
      flex: "1 1 0",
      maxHeight: "100%",
      overflowY: "auto",
    });
    expect(getButton(/back/i)).toBeInTheDocument();
    expect(getButton(/cancel/i)).toBeInTheDocument();
    expect(getButton(/save/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/provider name/i)).toHaveValue("OpenAI");
    expect(screen.getByLabelText(/website url/i)).toHaveValue("https://openai.com");
    expect(screen.getByLabelText("api key")).toHaveAttribute("type", "password");
    expect(screen.getByText("Advanced options")).toBeInTheDocument();
    expect(getByTestId("llm-provider-model-row-gpt-4o")).toHaveTextContent("128,000");
    expect(getByTestId("llm-provider-model-row-gpt-4o")).toHaveTextContent("No");
    expect(screen.getByLabelText("icon")).toHaveValue("openai-mark");
    expect(screen.getByLabelText("notes")).toHaveValue("Primary coding provider");
    expect(screen.getByRole("combobox", { name: "api format" })).toBeDisabled();
    expect(getByTestId("llm-provider-config-preview")).toHaveTextContent("Primary coding provider");
    expect(getByTestId("llm-provider-config-preview")).not.toHaveTextContent("api_key");
    expect(getByTestId("llm-provider-config-preview")).not.toHaveTextContent("secret");
  });

  it("sanitizes a newly typed API key in the config preview", () => {
    const secret = "new-secret-value";
    render(<LlmProviderEditor onSaved={vi.fn()} onBack={vi.fn()} />);

    fireEvent.change(screen.getByLabelText("api key"), { target: { value: secret } });

    const preview = getByTestId("llm-provider-config-preview");
    expect(preview).not.toHaveTextContent(secret);
    expect(preview).not.toHaveTextContent("api_key");
  });

  it("requires name, absolute HTTP(S) Base URL, and model", async () => {
    render(<LlmProviderEditor onSaved={vi.fn()} onBack={vi.fn()} />);
    clickButton(/save/i);

    expect(await screen.findByText("Provider name is required")).toBeInTheDocument();
    expect(screen.getByText("Provider ID is required")).toBeInTheDocument();
    expect(screen.getByText("Base URL is required")).toBeInTheDocument();
    expect(screen.getByText("Default model is required")).toBeInTheDocument();

    changeField(/provider name/i, "Custom");
    changeField(/provider id/i, "custom-provider");
    changeField(/base url/i, "localhost:9000");
    changeField(/default model/i, "model");
    clickButton(/save/i);
    expect(await screen.findByText("Base URL must be an absolute http(s) URL")).toBeInTheDocument();
    expect(createLlmProvider).not.toHaveBeenCalled();
  });

  it("validates a new provider id and includes it with management metadata", async () => {
    const onSaved = vi.fn();
    render(<LlmProviderEditor onSaved={onSaved} onBack={vi.fn()} />);

    changeField(/provider id/i, "bad/id");
    changeField(/provider name/i, "Custom");
    changeField(/icon/i, "custom-mark");
    changeField(/notes/i, "Context notes");
    changeField(/base url/i, "https://example.com");
    changeField(/default model/i, "model");
    clickButton(/save/i);

    expect(await screen.findByText("Provider ID must be a route-safe slug")).toBeInTheDocument();
    expect(createLlmProvider).not.toHaveBeenCalled();

    changeField(/provider id/i, "custom-provider");
    clickButton(/save/i);
    await waitFor(() => expect(createLlmProvider).toHaveBeenCalledWith(expect.objectContaining({
      id: "custom-provider",
      icon: "custom-mark",
      notes: "Context notes",
    })));
    expect(vi.mocked(createLlmProvider).mock.calls[0][0]).not.toHaveProperty("api_key");
  });

  it("fills only name and Base URL from each preset", () => {
    render(<LlmProviderEditor onSaved={vi.fn()} onBack={vi.fn()} />);
    fireEvent.change(screen.getByLabelText(/provider preset/i), { target: { value: providerPresets[0].name } });

    expect(screen.getByLabelText(/provider name/i)).toHaveValue("DeepSeek");
    expect(screen.getByLabelText(/base url/i)).toHaveValue("https://api.deepseek.com");
    expect(screen.getByLabelText(/default model/i)).toHaveValue("");
  });

  it("offers NVIDIA NIM as a remote provider without replacing the person's model or key", () => {
    render(<LlmProviderEditor provider={provider} onSaved={vi.fn()} onBack={vi.fn()} />);
    expect(screen.getByRole("option", { name: "NVIDIA NIM" })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("api key", { exact: true }), { target: { value: "local-test-key" } });
    changeField("Data processing location", "local");
    changeField(/provider preset/i, "NVIDIA NIM");
    expect(screen.getByLabelText(/provider name/i)).toHaveValue("NVIDIA NIM");
    expect(screen.getByLabelText(/base url/i)).toHaveValue("https://integrate.api.nvidia.com/v1");
    expect(screen.getByLabelText("Data processing location")).toHaveValue("remote");
    expect(screen.getByLabelText(/default model/i)).toHaveValue(provider.model);
    expect(screen.getByLabelText("api key", { exact: true })).toHaveValue("local-test-key");
    expect(discoverLlmProviderModels).not.toHaveBeenCalled();
    expect(probeLlmProvider).not.toHaveBeenCalled();
  });

  it("refreshes actual DeepSeek mappings without versioned built-in presets", async () => {
    const deepSeekProvider = { ...provider, id: "deepseek", name: "DeepSeek", base_url: "https://api.deepseek.com" };
    render(<LlmProviderEditor provider={deepSeekProvider} onSaved={vi.fn()} onBack={vi.fn()} />);

    expect(queryByTestId("add-deepseek-v4-models")).not.toBeInTheDocument();
    vi.mocked(refreshLlmProviderModels).mockResolvedValueOnce({
      ...deepSeekProvider,
      models: [llmModelFixture(modelFields("deepseek-flash", "deepseek-flash", null))],
    });
    clickButton(/refresh models/i);
    expect(await findByTestId("llm-provider-model-row-deepseek-flash")).toBeInTheDocument();

    clickButton(/save/i);
    await waitFor(() => expect(updateLlmProvider).toHaveBeenCalledWith(
      "deepseek",
      expect.objectContaining({
        models: expect.arrayContaining([
          expect.objectContaining({ request_model: "deepseek-flash" }),
        ]),
      }),
    ));
  });

  it("discovers a new provider before saving while leaving the default model to the user", async () => {
    render(<LlmProviderEditor onSaved={vi.fn()} onBack={vi.fn()} />);
    changeField("base url", "https://api.deepseek.com");
    changeField("api key", "draft-secret");
    fireEvent.blur(screen.getByLabelText("api key"));
    expect(await findByTestId("llm-provider-model-row-deepseek-flash")).toBeInTheDocument();
    expect(discoverLlmProviderModels).toHaveBeenCalledWith({
      base_url: "https://api.deepseek.com", api_key: "draft-secret", timeout_s: 60,
    });
    expect(screen.getByLabelText("default model")).toHaveValue("");
    expect(screen.getByLabelText("default model")).toHaveAttribute("list", "llm-discovered-models");
    expect(createLlmProvider).not.toHaveBeenCalled();
  });

  it("keeps manual input available when model discovery fails", async () => {
    vi.mocked(discoverLlmProviderModels).mockRejectedValueOnce(new Error("Network unavailable"));
    render(<LlmProviderEditor onSaved={vi.fn()} onBack={vi.fn()} />);
    changeField("base url", "https://provider.example");
    changeField("api key", "draft-secret");
    changeField("default model", "my-manual-model");
    clickButton(/refresh models/i);
    expect(await screen.findByText(/Unable to fetch models; enter a model manually/)).toBeInTheDocument();
    expect(screen.getByLabelText("default model")).toHaveValue("my-manual-model");
    expect(getByTestId("llm-provider-config-preview")).not.toHaveTextContent("draft-secret");
  });

  it("ignores discovery responses for credentials edited while the request was pending", async () => {
    let resolve: (value: Awaited<ReturnType<typeof discoverLlmProviderModels>>) => void = () => undefined;
    vi.mocked(discoverLlmProviderModels).mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    render(<LlmProviderEditor onSaved={vi.fn()} onBack={vi.fn()} />);
    changeField("base url", "https://old.example");
    changeField("api key", "draft-secret");
    clickButton(/refresh models/i);
    await waitFor(() => expect(discoverLlmProviderModels).toHaveBeenCalled());
    changeField("base url", "https://new.example");
    resolve({ models: [llmModelFixture(modelFields("old-model", "old-model", null))], message: "Models discovered" });
    await waitFor(() => expect(getButton(/refresh models/i)).not.toBeDisabled());
    expect(queryByTestId("llm-provider-model-row-old-model")).not.toBeInTheDocument();
  });

  it("allows model mappings to be added and removed", () => {
    render(<LlmProviderEditor provider={provider} onSaved={vi.fn()} onBack={vi.fn()} />);

    clickButton("Add model");
    expect(getByTestId("llm-provider-model-row-new-model-2")).toBeInTheDocument();
    clickButton("Remove model new-model-2");
    expect(queryByTestId("llm-provider-model-row-new-model-2")).not.toBeInTheDocument();
  });

  it("reveals a masked key and supports an explicit clear action", () => {
    render(<LlmProviderEditor provider={provider} onSaved={vi.fn()} onBack={vi.fn()} />);
    const key = screen.getByLabelText("api key");
    clickButton(/show api key/i);
    expect(key).toHaveAttribute("type", "text");
    clickButton(/clear api key/i);
    expect(getByTestId("llm-provider-key-cleared")).toHaveTextContent("will be cleared");
  });

  it("omits a blank api_key when updating an existing provider", async () => {
    render(<LlmProviderEditor provider={provider} onSaved={vi.fn()} onBack={vi.fn()} />);
    clickButton(/save/i);

    await waitFor(() => expect(updateLlmProvider).toHaveBeenCalledWith(
      "openai",
      expect.not.objectContaining({ api_key: expect.anything(), clear_api_key: expect.anything() }),
    ));
  });

  it("sends clear_api_key only for an explicit clear", async () => {
    render(<LlmProviderEditor provider={provider} onSaved={vi.fn()} onBack={vi.fn()} />);
    clickButton(/clear api key/i);
    clickButton(/save/i);

    await waitFor(() => expect(updateLlmProvider).toHaveBeenCalledWith(
      "openai",
      expect.objectContaining({ clear_api_key: true }),
    ));
    expect(vi.mocked(updateLlmProvider).mock.calls[0][1]).not.toHaveProperty("api_key");
  });

  it("probes the provider and refreshes model mappings including context and 1M", async () => {
    render(<LlmProviderEditor provider={provider} onSaved={vi.fn()} onBack={vi.fn()} />);
    clickButton(/test connection/i);
    await waitFor(() => expect(probeLlmProvider).toHaveBeenCalledWith("openai"));
    expect(await screen.findByText("Connection successful")).toBeInTheDocument();

    clickButton(/refresh models/i);
    await waitFor(() => expect(refreshLlmProviderModels).toHaveBeenCalledWith("openai"));
    expect(await findByTestId("llm-provider-model-row-gpt-4.1")).toHaveTextContent("1,048,576");
    expect(getByTestId("llm-provider-model-row-gpt-4.1")).toHaveTextContent("Yes");
    expect(screen.getByLabelText(/default model/i)).toHaveValue("gpt-4.1");
  });

  it("shows loading, API errors, and success feedback", async () => {
    let resolve: (value: LlmProvider) => void = () => undefined;
    vi.mocked(createLlmProvider).mockImplementationOnce(
      () => new Promise<LlmProvider>((res) => { resolve = res; }),
    );
    render(<LlmProviderEditor onSaved={vi.fn()} onBack={vi.fn()} />);
    changeField(/provider id/i, "custom");
    changeField(/provider name/i, "Custom");
    changeField(/base url/i, "https://example.com");
    changeField(/default model/i, "model");
    clickButton(/save/i);
    expect(getButton(/saving/i)).toBeDisabled();
    resolve(savedProvider);
    expect(await screen.findByText("Provider saved")).toBeInTheDocument();

    vi.mocked(createLlmProvider).mockRejectedValueOnce(new Error("save failed"));
    clickButton(/save/i);
    expect(await screen.findByRole("alert")).toHaveTextContent("save failed");
  });
});
