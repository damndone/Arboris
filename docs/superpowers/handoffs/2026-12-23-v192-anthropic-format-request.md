# Interface request: native Anthropic format for LLM providers

From: UI lane (`feat/v192-ui-manual-flow`). To: the backend lane.
The UI lane changes no contract (ADR-PD-001); nothing below is implemented.

## What works today

`backend/workbench/llm/client.py` speaks OpenAI Chat Completions with a Bearer key.
The Anthropic preset in Add provider uses Anthropic's own OpenAI-compatible
endpoint, `https://api.anthropic.com/v1`. That rests on Anthropic's documentation;
no live request with a real key has been made.

Anthropic documents that layer mainly for testing. It ignores `reasoning_effort`
and `strict`, and has no prompt caching.

## R1. Do not force a tool on models that reject it

`supports_named_tool_choice()` (`backend/workbench/agent/model.py`) answers yes for
every Claude model, so the initial plan request names `update_plan`. Anthropic
documents a 400 for a forced tool on Claude Fable 5.1 and 5.2, Mythos 5.1 and 5.2,
Opus 5.5 and 5.6, and Sonnet 5.5 and 5.6. Opus 5, Sonnet 5 and Haiku 5.5 accept it,
so the preset lists only those three.

- Scenario: choose Claude Opus 5.6, ask for an analysis, and get a plan, not a 400.
- Declare it as a model property instead of matching names in shared code.
- Check `deepseek-flash` too: the rule covers only IDs that start with `deepseek-v4`.
- After this lands, the UI lane adds the newer Claude models to the preset.

## R2. `api_format`

| Contract | Field | Values | Default |
| --- | --- | --- | --- |
| `ProviderUpsertRequest`, `ModelsDiscoveryRequest` | `api_format` | `openai-chat-completions`, `anthropic-messages` | `openai-chat-completions` |
| `PublicProvider`, `LlmConfig` | `api_format` | same | stored providers read as the default |

- Scenario: choose Anthropic, see the API format change to Anthropic Messages, paste
  a key, see the models, save, and run a turn with tools.
- Scenario: point Anthropic Messages at a compatible gateway with another Base URL.
- Until the field exists, the UI shows the format as plain text and offers no choice.

The adapter for `/v1/messages` needs:

- `x-api-key` and `anthropic-version` headers, and a required `max_tokens`;
- streaming, `tool_use` and `tool_result` blocks, and images;
- thinking blocks sent back unchanged, in an append-only history;
- effort, and prompt caching;
- the stop reasons `refusal` and `schema_enforcement_failed` shown as what they are;
- the same egress checkpoint, usage accounting and limits as the current adapter.

An SDK is a new dependency and needs the user's approval first.

## R3. Discovery keeps what the provider reports

`/models/discover` returns only IDs. Return the display name, context window, image
support and effort levels when the provider reports them. The editor already shows
or keeps these fields.

- Scenario: paste a key for a provider without a preset and see each context window
  filled in where the provider states it.

## R4. OpenAI models that need the Responses API

`gpt-6.1-terra` is documented as needing the Responses API for tools, so the preset
lists only `gpt-6-luna` with reasoning effort `none`. This is lower priority than
R1 to R3.
