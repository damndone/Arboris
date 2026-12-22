import { apiUrl, readResponse, jsonInit } from "../api";
import type {
  LlmConfigInfo,
  LlmProvider,
  LlmProvidersResponse,
  ModelsDiscoveryInput,
  ModelsDiscoveryResult,
  ProviderUpsertInput,
} from "./llmTypes";

function providerPath(providerId: string, suffix = ""): string {
  return `/llm/providers/${encodeURIComponent(providerId)}${suffix}`;
}

function sanitizedUpsertInput(input: ProviderUpsertInput): ProviderUpsertInput {
  const body = { ...input };
  if (body.api_key != null && body.api_key.trim() === "") {
    delete body.api_key;
  }
  if (body.clear_api_key !== true) {
    delete body.clear_api_key;
  }
  return body;
}

async function readLlmResponse<T>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(apiUrl(path), init);
  return readResponse<T>(response);
}

export async function fetchLlmProviders(): Promise<LlmProvidersResponse> {
  const result = await readLlmResponse<LlmProvidersResponse>("/llm/providers");
  if (!Array.isArray(result?.providers) || result.providers.some(p =>
    typeof p?.id !== "string" || !Array.isArray(p.models) || p.models.some(m => typeof m?.request_model !== "string")
  )) throw new Error("Invalid provider list");
  return result;
}

export function createLlmProvider(
  input: ProviderUpsertInput,
): Promise<LlmProvider> {
  return readLlmResponse<LlmProvider>("/llm/providers", jsonInit("POST", sanitizedUpsertInput(input)));
}

export function updateLlmProvider(
  providerId: string,
  input: ProviderUpsertInput,
): Promise<LlmProvider> {
  return readLlmResponse<LlmProvider>(providerPath(providerId), jsonInit("PUT", sanitizedUpsertInput(input)));
}

/** Read the provider's model list and update what it reports about the configured models. */
export function detectLlmProviderModels(providerId: string): Promise<LlmProvider> {
  return readLlmResponse<LlmProvider>(providerPath(providerId, "/models/detect"), { method: "POST" });
}

export function activateLlmProvider(providerId: string): Promise<LlmProvider> {
  return readLlmResponse<LlmProvider>(providerPath(providerId, "/activate"), {
    method: "POST",
  });
}

export function deleteLlmProvider(providerId: string): Promise<LlmProvider> {
  return readLlmResponse<LlmProvider>(providerPath(providerId), {
    method: "DELETE",
  });
}

export function refreshLlmProviderModels(
  providerId: string,
): Promise<LlmProvider> {
  return readLlmResponse<LlmProvider>(
    providerPath(providerId, "/models/refresh"),
    { method: "POST" },
  );
}

export function discoverLlmProviderModels(input: ModelsDiscoveryInput): Promise<ModelsDiscoveryResult> {
  return readLlmResponse<ModelsDiscoveryResult>("/llm/providers/models/discover", jsonInit("POST", input));
}

export function probeLlmProvider(providerId: string): Promise<LlmProvider> {
  return readLlmResponse<LlmProvider>(providerPath(providerId, "/probe"), {
    method: "POST",
  });
}

export function fetchLlmConfig(): Promise<LlmConfigInfo> {
  return readLlmResponse<LlmConfigInfo>("/llm/config");
}
