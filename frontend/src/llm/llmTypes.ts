/**
 * LLM provider API shapes, as the backend declares them (see apiTypes.ts).
 */
import type { Schema } from "../apiTypes";

export type LlmModel = Schema<"ProviderModel">;
export type LlmProvider = Schema<"PublicProvider">;
export type LlmProvidersResponse = Schema<"ProviderList">;
export type LlmConfigInfo = Schema<"LlmConfig">;
export type ProviderUpsertInput = Schema<"ProviderUpsertRequest">;
export type ModelsDiscoveryInput = Schema<"ModelsDiscoveryRequest">;
export type ModelsDiscoveryResult = Schema<"DiscoveredModels">;
