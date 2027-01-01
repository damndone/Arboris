import { afterEach, expect, it, vi } from "vitest";
import { toolStatusLine } from "./AgentPanel";
import { resultLines } from "./transcript/ActivityLog";

const cases = [
  ["ToolVisibleError", { message: "model_options rejected by the model pack (PANEL_MODEL_OPTIONS_UNKNOWN_FIELD): panel_ols model_options contains unsupported field(s): time_effects." }, "time effects"],
  ["PlanValidationError", { message: "COMPARISON_TARGET_REQUIRED: the source names no primary estimate; pass the coefficient to compare as target.result_id" }, "which coefficient"],
  ["invalid_tool_arguments", { path: "changes", message: "Additional properties are not allowed ('at', 'model_ref', 'variables' were unexpected)" }, "marginal effects"],
  ["invalid_tool_arguments", { path: "changes", allowed_fields: ["steps"], message: "Additional properties are not allowed ('source' was unexpected)" }, "input dataset"],
  ["invalid_tool_arguments", { path: "changes", allowed_fields: ["steps"], message: "Additional properties are not allowed ('expected_artifacts' was unexpected)" }, "expected outputs"],
  ["invalid_tool_arguments", { retry_hint: { tool_id: "inspect_operation_contract", arguments_patch: { operation_id: "operation.multi_step", step_operation_ids: ["postestimation.margins"] } } }, "workflow step"],
] as const;

afterEach(() => vi.restoreAllMocks());

it.each(cases)("explains %s in English whatever the page or browser language", (error, detail, words) => {
  const content = JSON.stringify({ tool_id: "run_operation", ok: false, error, error_details: [detail] });
  vi.spyOn(navigator, "language", "get").mockReturnValue("zh-CN");
  for (const language of ["en", "zh-CN"]) {
    document.documentElement.lang = language;
    expect(toolStatusLine(content)).toContain(words);
    expect(toolStatusLine(content)).not.toMatch(/\p{Script=Han}/u);
    expect(resultLines(content)).toEqual([]);
  }
  document.documentElement.lang = "";
});

it("does not infer a margins request from an old receipt that only identifies missing context", () => {
  const content = JSON.stringify({ tool_id: "run_operation", ok: false, error: "invalid_tool_arguments",
    error_details: ["context_version", "context_fingerprint", "owner_resolution"].map(field => (
      { path: "preconditions", message: `'${field}' is a required property` }
    )) });
  expect(toolStatusLine(content)).toContain("current analysis context");
  expect(toolStatusLine(content)).not.toContain("marginal effects");
});
