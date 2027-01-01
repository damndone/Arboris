import { expect, it } from "vitest";
import { readProviderConfig } from "./providerConfig";

it.each([
  ["{", "This is not valid JSON"],
  ["[]", "Write the config as one JSON object"],
  ['{"api_key":"x"}', "Enter the API key in its own field, not here"],
  ['{"toString":1}', "toString is not a setting"],
  ['{"name":1}', "name must be text in quotes"],
  ['{"data_location":"moon"}', 'data_location must be "local" or "remote"'],
  ['{"timeout_s":0}', "timeout_s must be a number of seconds"],
  ['{"models":{}}', "models must be a list"],
  ['{"models":[null]}', "models[0] must be an object"],
  ['{"models":[{}]}', "models[0] needs a request_model"],
  ['{"models":[{"request_model":"a","context_window_tokens":"1M"}]}', "models[0].context_window_tokens must be a whole number of tokens or null"],
  ['{"models":[{"request_model":"a","reasoning_efforts":["huge"]}]}', "models[0].reasoning_efforts must be null or a list of none, minimal, low, medium, high, xhigh, max"],
])("refuses %s", (source, problem) => expect(readProviderConfig(source)).toEqual({ problem }));

it("reads only what is written and names a model after its ID", () => {
  expect(readProviderConfig('{"name":"A","models":[{"request_model":"a"}]}'))
    .toEqual({ config: { name: "A", models: [{ request_model: "a", display_name: "a" }] } });
});

it("accepts the declared protocol and preserves explicit false or unknown tool support", () => {
  for (const supported of [false, true, null]) {
    const config = { api_format: "anthropic-messages", models: [{ request_model: "custom", display_name: "Custom", supports_named_tool_choice: supported }] };
    expect(readProviderConfig(JSON.stringify(config))).toEqual({ config });
  }
  expect(readProviderConfig('{"api_format":"guess"}')).toHaveProperty("problem");
  expect(readProviderConfig('{"models":[{"request_model":"m","supports_named_tool_choice":"no"}]}')).toHaveProperty("problem");
});
