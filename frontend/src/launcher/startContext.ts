import { modelWindow, ASSUMED_WINDOW } from "../workspace/agent/AgentModelMenu";
import type { LlmModel } from "../llm/llmTypes";
import type { LauncherMessage } from "./launcherAgentApi";

const CJK = /[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]/g;
const LATIN_CHARACTERS_PER_TOKEN = 3.5;
const MESSAGE_OVERHEAD_TOKENS = 4;

/** The server's own estimate (agent/compaction.py estimate_text_tokens). */
export function estimateTextTokens(text: string): number {
  const cjk = text.match(CJK)?.length ?? 0;
  return cjk + Math.ceil((text.length - cjk) / LATIN_CHARACTERS_PER_TOKEN);
}

export interface StartContext {
  used: number;
  remaining: number;
  total: number;
  assumed: boolean;
  breakdown: { label: string; tokens: number }[];
}

/** What the next message sends: the conversation kept here and the text being written. */
export function startContext(model: LlmModel | undefined, history: readonly LauncherMessage[], draft: string): StartContext {
  const window = model ? modelWindow(model) : null;
  const total = Math.min(window ?? ASSUMED_WINDOW, model?.context_limit_tokens ?? Infinity);
  const conversation = history.reduce((sum, message) => sum + estimateTextTokens(message.content) + MESSAGE_OVERHEAD_TOKENS, 0);
  const writing = estimateTextTokens(draft);
  const used = conversation + writing;
  return {
    used,
    remaining: Math.max(0, total - used),
    total,
    assumed: window === null,
    breakdown: [
      { label: "Conversation", tokens: conversation },
      { label: "Your message", tokens: writing },
    ].filter((part) => part.tokens > 0),
  };
}
