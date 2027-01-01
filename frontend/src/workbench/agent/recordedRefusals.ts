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
    return "Several estimates are available. Choose which coefficient to compare, then retry.";
  }
  if (payload.error === "ToolVisibleError" && message.includes("PANEL_MODEL_OPTIONS_UNKNOWN_FIELD") && /\btime_effects\b/.test(message)) {
    return "This model cannot apply time effects using the requested setting. Check the supported ways to specify those effects before rerunning.";
  }
  if (payload.error !== "invalid_tool_arguments") return null;
  const patch = detail.retry_hint?.arguments_patch;
  if (detail.retry_hint?.tool_id === "inspect_operation_contract" && patch?.operation_id === "operation.multi_step"
    && Array.isArray(patch.step_operation_ids) && patch.step_operation_ids.includes("postestimation.margins")) {
    return "Marginal effects must run as a workflow step. Add that step after the fitted model.";
  }
  if (detail.path === "changes" && message.startsWith("Additional properties are not allowed")) {
    if (Array.isArray(detail.allowed_fields) && detail.allowed_fields.includes("steps")) {
      if (message.includes("'source'")) return "Specify the input dataset on the step that uses it, then retry.";
      if (message.includes("'expected_artifacts'")) return "List the expected outputs on the step that produces them, then retry.";
    }
    if (["'model_ref'", "'at'", "'variables'"].every(field => message.includes(field))) {
      return "These settings do not apply to this operation. Check whether you meant to refit the model or calculate marginal effects, then choose that operation.";
    }
  }
  if (["context_version", "context_fingerprint", "owner_resolution"].every(field => details.some(
    item => item.path === "preconditions" && item.message === `'${field}' is a required property`,
  ))) return "The request lacks the current analysis context. Reopen the intended analysis and retry.";
  return null;
}
