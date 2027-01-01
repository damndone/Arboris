import { expect, it } from "vitest";
import { formatWindow, fromDraft, modelsProblem, parseWindow, providerIdFor, toDraft } from "./modelDraft";

it.each([
  ["128K", 128_000], ["1m", 1_000_000], ["1.05M", 1_050_000], ["1,048,576", 1_048_576], ["8192", 8_192],
  ["", null], ["0", null], ["-5", null], ["a lot", null], ["1.5", null], ["12 KB", null],
])("reads %j as %j tokens", (text, tokens) => expect(parseWindow(text)).toBe(tokens));

it.each([128_000, 1_000_000, 1_050_000, 1_048_576, 1_010_100, 8_192, 200_000])(
  "writes %d so that it reads back unchanged", (tokens) => expect(parseWindow(formatWindow(tokens))).toBe(tokens));

it("keeps the fields it does not show", () => {
  const model = {
    display_name: "M", request_model: "m", context_window_tokens: 200_000, supports_1m: false, supports_vision: true,
    reasoning_efforts: ["none" as const], reasoning_effort: "none" as const, context_limit_tokens: 90_000,
  };
  expect(fromDraft(toDraft(model))).toEqual(model);
  expect(fromDraft({ ...toDraft(model), display_name: " ", window: "" })).toMatchObject({ display_name: "m", context_window_tokens: null });
});

it("names the model that is listed twice", () => {
  const row = toDraft({ display_name: "A", request_model: "a" });
  expect(modelsProblem([row])).toBeNull();
  expect(modelsProblem([row, row])).toBe("a is listed twice");
});

it("makes a free ID from any name", () => {
  expect(providerIdFor("Google Gemini", [])).toBe("google-gemini");
  expect(providerIdFor("OpenAI", ["openai", "openai-2"])).toBe("openai-3");
  expect(providerIdFor("通义", [])).toBe("provider");
});
