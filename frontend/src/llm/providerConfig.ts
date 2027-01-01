import type { ProviderUpsertInput } from "./llmTypes";
import type { ModelInput } from "./modelDraft";

export const API_FORMATS = {
  "openai-chat-completions": "OpenAI Chat Completions",
  "anthropic-messages": "Anthropic Messages",
} satisfies Record<NonNullable<ProviderUpsertInput["api_format"]>, string>;

/** Everything about a provider that can be written as text; the key is not part of it. */
export interface ProviderConfig {
  id: string;
  name: string;
  icon: string;
  notes: string;
  website_url: string;
  base_url: string;
  api_format: keyof typeof API_FORMATS;
  data_location: "local" | "remote";
  model: string;
  timeout_s: number;
  models: ModelInput[];
}

type Check = { accepts: (value: unknown) => boolean; expected: string };
type Fields<T> = { [Field in keyof Required<T>]: Check };

const EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const isEffort = (value: unknown) => EFFORTS.includes(value as string);

const text: Check = { accepts: (value) => typeof value === "string", expected: "text in quotes" };
const flag: Check = { accepts: (value) => typeof value === "boolean", expected: "true or false" };
const tokens: Check = {
  accepts: (value) => value === null || (Number.isInteger(value) && (value as number) > 0),
  expected: "a whole number of tokens or null",
};

const MODEL_FIELDS: Fields<ModelInput> = {
  display_name: text,
  request_model: text,
  context_window_tokens: tokens,
  supports_1m: flag,
  supports_named_tool_choice: { accepts: (value) => value === null || flag.accepts(value), expected: "true, false or null" },
  supports_vision: flag,
  reasoning_efforts: {
    accepts: (value) => value === null || (Array.isArray(value) && value.every(isEffort)),
    expected: `null or a list of ${EFFORTS.join(", ")}`,
  },
  reasoning_effort: {
    accepts: (value) => value === null || isEffort(value),
    expected: `null or one of ${EFFORTS.join(", ")}`,
  },
  context_limit_tokens: tokens,
};

const PROVIDER_FIELDS: Fields<ProviderConfig> = {
  id: text,
  name: text,
  icon: text,
  notes: text,
  website_url: text,
  api_format: { accepts: (value) => typeof value === "string" && Object.keys(API_FORMATS).includes(value), expected: Object.keys(API_FORMATS).join(" or ") },
  base_url: text,
  data_location: { accepts: (value) => value === "local" || value === "remote", expected: '"local" or "remote"' },
  model: text,
  timeout_s: { accepts: (value) => typeof value === "number" && value > 0, expected: "a number of seconds" },
  models: { accepts: Array.isArray, expected: "a list" },
};

function fieldProblem(record: Record<string, unknown>, fields: Record<string, Check>, where: string): string | null {
  for (const [field, value] of Object.entries(record)) {
    if (!Object.keys(fields).includes(field)) return `${where}${field} is not a setting`;
    if (!fields[field].accepts(value)) return `${where}${field} must be ${fields[field].expected}`;
  }
  return null;
}

/** Reads a config written by hand. A setting it leaves out is not changed. */
export function readProviderConfig(source: string): { config: Partial<ProviderConfig> } | { problem: string } {
  let value: unknown;
  try {
    value = JSON.parse(source);
  } catch {
    return { problem: "This is not valid JSON" };
  }
  if (!isRecord(value)) return { problem: "Write the config as one JSON object" };
  if ("api_key" in value || "clear_api_key" in value) return { problem: "Enter the API key in its own field, not here" };
  const problem = fieldProblem(value, PROVIDER_FIELDS, "");
  if (problem) return { problem };
  for (const [index, model] of ((value.models as unknown[] | undefined) ?? []).entries()) {
    const where = `models[${index}]`;
    if (!isRecord(model)) return { problem: `${where} must be an object` };
    if (typeof model.request_model !== "string") return { problem: `${where} needs a request_model` };
    const wrong = fieldProblem(model, MODEL_FIELDS, `${where}.`);
    if (wrong) return { problem: wrong };
    model.display_name ??= model.request_model;
  }
  return { config: value as Partial<ProviderConfig> };
}
