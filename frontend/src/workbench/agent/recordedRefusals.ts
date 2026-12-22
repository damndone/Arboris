import { agentText } from "./agentModeControls";

type RefusalDetail = {
  path?: unknown;
  message?: string;
  allowed_fields?: unknown;
  retry_hint?: { tool_id?: string; arguments_patch?: { operation_id?: string; step_operation_ids?: unknown } };
};

/** Recognize the server receipts recorded in A15, including their pre-correction forms. */
export function recordedRefusal(payload: { ok?: unknown; error?: unknown; error_details?: unknown }): string | null {
  if (payload.ok !== false || !Array.isArray(payload.error_details)) return null;
  const details = payload.error_details.filter((item): item is RefusalDetail => item && typeof item === "object");
  const detail = details[0];
  if (!detail) return null;
  const message = typeof detail.message === "string" ? detail.message : "";
  if (payload.error === "PlanValidationError" && message.startsWith("COMPARISON_TARGET_REQUIRED:")) {
    return agentText("Several estimates are available. Choose which coefficient to compare, then retry.",
      "当前有多个估计结果。请选择要比较哪个系数，然后重试。");
  }
  if (payload.error === "ToolVisibleError" && message.includes("PANEL_MODEL_OPTIONS_UNKNOWN_FIELD") && /\btime_effects\b/.test(message)) {
    return agentText("This model cannot apply time effects using the requested setting. Check the supported ways to specify those effects before rerunning.",
      "当前模型不支持用此设置指定时间效应。请先确认模型支持的设定方式，再重新拟合。");
  }
  if (payload.error !== "invalid_tool_arguments") return null;
  const patch = detail.retry_hint?.arguments_patch;
  if (detail.retry_hint?.tool_id === "inspect_operation_contract" && patch?.operation_id === "operation.multi_step"
    && Array.isArray(patch.step_operation_ids) && patch.step_operation_ids.includes("postestimation.margins")) {
    return agentText("Marginal effects must run as a workflow step. Add that step after the fitted model.",
      "边际效应需要作为工作流步骤执行。请在模型拟合之后添加该步骤。");
  }
  if (detail.path === "changes" && message.startsWith("Additional properties are not allowed")) {
    if (Array.isArray(detail.allowed_fields) && detail.allowed_fields.includes("steps")) {
      if (message.includes("'source'")) return agentText("Specify the input dataset on the step that uses it, then retry.",
        "请在使用该输入数据的步骤中指定数据来源，然后重试。");
      if (message.includes("'expected_artifacts'")) return agentText("List the expected outputs on the step that produces them, then retry.",
        "请在生成结果的步骤中列出预期输出，然后重试。");
    }
    if (["'model_ref'", "'at'", "'variables'"].every(field => message.includes(field))) {
      return agentText("These settings do not apply to this operation. Check whether you meant to refit the model or calculate marginal effects, then choose that operation.",
        "这些设置不适用于当前操作。请先确认是要重新拟合模型，还是要计算边际效应，再选择对应操作。");
    }
  }
  if (["context_version", "context_fingerprint", "owner_resolution"].every(field => details.some(
    item => item.path === "preconditions" && item.message === `'${field}' is a required property`,
  ))) return agentText("The request lacks the current analysis context. Reopen the intended analysis and retry.",
    "请求缺少当前分析的上下文。请重新打开目标分析后再试。");
  return null;
}
