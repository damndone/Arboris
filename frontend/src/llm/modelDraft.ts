import type { Schema } from "../apiTypes";

export type ModelInput = Schema<"ProviderModelRequest">;

/** A model while it is being edited; `window` is the context size as the person wrote it. */
export type ModelDraft = ModelInput & { window: string };

const UNITS = { k: 1_000, m: 1_000_000 };

/** Reads "128K", "1.05M" or "1,048,576"; null when the text names no whole number of tokens. */
export function parseWindow(text: string): number | null {
  const match = /^(\d+(?:\.\d+)?)\s*([km])?$/i.exec(text.trim().replace(/,/g, ""));
  if (!match) return null;
  const unit = match[2]?.toLowerCase() as keyof typeof UNITS | undefined;
  const tokens = Math.round(Number(match[1]) * (unit ? UNITS[unit] : 1) * 1_000) / 1_000;
  return Number.isInteger(tokens) && tokens > 0 ? tokens : null;
}

export function formatWindow(tokens: number | null | undefined): string {
  if (!tokens) return "";
  if (tokens % 10_000 === 0 && tokens >= UNITS.m) return `${tokens / UNITS.m}M`;
  if (tokens % UNITS.k === 0) return `${tokens / UNITS.k}K`;
  return tokens.toLocaleString("en-US");
}

export function toDraft(model: ModelInput): ModelDraft {
  return { ...model, window: formatWindow(model.context_window_tokens ?? (model.supports_1m ? UNITS.m : null)) };
}

export function fromDraft({ window, ...model }: ModelDraft): ModelInput {
  const tokens = parseWindow(window);
  return {
    ...model,
    display_name: model.display_name.trim() || model.request_model.trim(),
    request_model: model.request_model.trim(),
    context_window_tokens: tokens,
    supports_1m: tokens !== null && tokens >= UNITS.m,
  };
}

/** What stops this list from being saved, or null. */
export function modelsProblem(models: readonly ModelDraft[]): string | null {
  const ids = models.map((model) => model.request_model.trim());
  if (ids.includes("")) return "Every model needs a model ID";
  const repeated = ids.find((id, index) => ids.indexOf(id) !== index);
  if (repeated) return `${repeated} is listed twice`;
  const unread = models.find((model) => model.window.trim() && parseWindow(model.window) === null);
  return unread ? `Write the context window of ${unread.request_model} as a number, 128K or 1M` : null;
}

/** An unused ID made from the provider's name. */
export function providerIdFor(name: string, taken: readonly string[]): string {
  const base = name.normalize("NFKD").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "provider";
  return firstFree(base, taken);
}

export function firstFree(base: string, taken: readonly string[]): string {
  let id = base;
  for (let suffix = 2; taken.includes(id); suffix += 1) id = `${base}-${suffix}`;
  return id;
}
