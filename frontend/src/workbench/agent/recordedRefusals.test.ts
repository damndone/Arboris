import { afterEach, expect, it, vi } from "vitest";
import { toolStatusLine } from "./AgentPanel";
import { resultLines } from "./transcript/ActivityLog";

// A15 recovery round v192-a02-recovery-k-20261121 and A01 QR368/380.
// Match only receipt fields the transcript really receives.
const cases = [
  ["ToolVisibleError", { message: "model_options rejected by the model pack (PANEL_MODEL_OPTIONS_UNKNOWN_FIELD): panel_ols model_options contains unsupported field(s): time_effects." }, "time effects", "时间效应"],
  ["PlanValidationError", { message: "COMPARISON_TARGET_REQUIRED: the source names no primary estimate; pass the coefficient to compare as target.result_id" }, "which coefficient", "哪个系数"],
  ["invalid_tool_arguments", { path: "changes", message: "Additional properties are not allowed ('at', 'model_ref', 'variables' were unexpected)" }, "marginal effects", "边际效应"],
  ["invalid_tool_arguments", { path: "changes", allowed_fields: ["steps"], message: "Additional properties are not allowed ('source' was unexpected)" }, "input dataset", "输入数据"],
  ["invalid_tool_arguments", { path: "changes", allowed_fields: ["steps"], message: "Additional properties are not allowed ('expected_artifacts' was unexpected)" }, "expected outputs", "预期输出"],
  ["invalid_tool_arguments", { retry_hint: { tool_id: "inspect_operation_contract", arguments_patch: { operation_id: "operation.multi_step", step_operation_ids: ["postestimation.margins"] } } }, "workflow step", "工作流步骤"],
] as const;

afterEach(() => vi.restoreAllMocks());

it.each(cases)("explains %s from the recorded receipt in both languages", (error, detail, en, zh) => {
  const content = JSON.stringify({ tool_id: "run_operation", ok: false, error, error_details: [detail] });
  for (const [language, words] of [["en-US", en], ["zh-CN", zh]]) {
    vi.spyOn(navigator, "language", "get").mockReturnValue(language);
    expect(toolStatusLine(content)).toContain(words);
    expect(resultLines(content)).toEqual([]);
  }
});

it("does not infer a margins request from an old receipt that only identifies missing context", () => {
  const content = JSON.stringify({ tool_id: "run_operation", ok: false, error: "invalid_tool_arguments",
    error_details: ["context_version", "context_fingerprint", "owner_resolution"].map(field => (
      { path: "preconditions", message: `'${field}' is a required property` }
    )) });
  expect(toolStatusLine(content)).toContain("current analysis context");
  expect(toolStatusLine(content)).not.toContain("marginal effects");
});
