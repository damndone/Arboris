import type { Choice } from "../settings/ChoiceInput";
import type { ModelInput } from "./modelDraft";

/** What a provider's own documentation states, checked 2026-12-23. A fact it leaves out stays out. */
export interface ProviderPreset {
  name: string;
  /** The page where the person creates a key. */
  website: string;
  endpoints: readonly Choice[];
  /** The first one becomes the default model. */
  models: readonly ModelInput[];
}

const MILLION = 1_000_000;

const model = (display_name: string, request_model: string, window: number | null, more: Partial<ModelInput> = {}): ModelInput => ({
  display_name,
  request_model,
  context_window_tokens: window,
  supports_1m: window !== null && window >= MILLION,
  ...more,
});

const SEES = { supports_vision: true };

export const providerPresets: readonly ProviderPreset[] = [
  {
    name: "Anthropic",
    website: "https://platform.claude.com/keys/api-keys",
    endpoints: [{ value: "https://api.anthropic.com/v1" }],
    models: [
      model("Claude Opus 5", "claude-opus-5", MILLION, SEES),
      model("Claude Sonnet 5", "claude-sonnet-5", MILLION, SEES),
      model("Claude Haiku 5.5", "claude-haiku-5-5", MILLION, SEES),
    ],
  },
  {
    name: "OpenAI",
    website: "https://platform.openai.com/api-keys",
    endpoints: [{ value: "https://api.openai.com/v1" }],
    models: [
      model("GPT-6 Luna", "gpt-6-luna", 1_050_000, { ...SEES, reasoning_efforts: ["none"], reasoning_effort: "none" }),
    ],
  },
  {
    name: "DeepSeek",
    website: "https://platform.deepseek.com/api_keys",
    endpoints: [{ value: "https://api.deepseek.com" }],
    models: [
      model("DeepSeek V4.1 Flash", "deepseek-flash", MILLION, SEES),
      model("DeepSeek V4 Pro", "deepseek-v4-pro", MILLION),
    ],
  },
  {
    name: "Google Gemini",
    website: "https://aistudio.google.com/apikey",
    endpoints: [{ value: "https://generativelanguage.googleapis.com/v1beta/openai" }],
    models: [model("Gemini 3.8 Flash", "gemini-3.8-flash", 1_048_576, SEES)],
  },
  {
    name: "Moonshot",
    website: "https://platform.kimi.com/console/api-keys",
    endpoints: [
      { value: "https://api.moonshot.cn/v1", label: "China" },
      { value: "https://api.moonshot.ai/v1", label: "International" },
    ],
    models: [
      model("Kimi K3.1 Pro", "kimi-k3.1-pro", MILLION, SEES),
      model("Kimi K3", "kimi-k3", MILLION, SEES),
    ],
  },
  {
    name: "GLM",
    website: "https://open.bigmodel.cn",
    endpoints: [
      { value: "https://open.bigmodel.cn/api/paas/v4", label: "China" },
      { value: "https://api.z.ai/api/paas/v4", label: "International" },
    ],
    models: [
      model("GLM-5.4", "glm-5.4", MILLION, SEES),
      model("GLM-5.3 Flash", "glm-5.3-flash", MILLION, SEES),
    ],
  },
  {
    name: "Qwen",
    website: "https://bailian.console.aliyun.com",
    endpoints: [
      { value: "https://dashscope.aliyuncs.com/compatible-mode/v1", label: "Beijing" },
      { value: "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", label: "Singapore" },
      { value: "https://dashscope-us.aliyuncs.com/compatible-mode/v1", label: "Virginia" },
      { value: "https://cn-hongkong.dashscope.aliyuncs.com/compatible-mode/v1", label: "Hong Kong" },
    ],
    models: [
      model("Qwen4 Max", "qwen4-max", MILLION, SEES),
      model("Qwen3.7 Plus", "qwen3.7-plus", null, SEES),
      model("Qwen3.8 Flash", "qwen3.8-flash", MILLION),
    ],
  },
  {
    name: "NVIDIA NIM",
    website: "https://build.nvidia.com/settings/api-keys",
    endpoints: [{ value: "https://integrate.api.nvidia.com/v1" }],
    models: [
      model("Nemotron 3.5 Super VL", "nvidia/nemotron-3.5-super-vl-120b-a12b", 262_144, SEES),
      model("GLM 5.3 Flash", "z-ai/glm-5.3-flash", null),
      model("Nemotron 3.5 Lightning", "nvidia/nemotron-3.5-lightning-30b-a3b", 1_048_576),
    ],
  },
];

const bare = (url: string) => url.trim().replace(/\/+$/, "");

export function presetForUrl(baseUrl: string): ProviderPreset | undefined {
  const url = bare(baseUrl);
  return providerPresets.find((preset) => preset.endpoints.some((endpoint) => endpoint.value === url));
}
