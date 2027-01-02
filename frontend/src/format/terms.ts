const TERM_NAMES: Readonly<Record<string, string>> = { _did_D: "Treatment effect (ATT)" };

/** A coefficient term as a reader sees it; the engine's internal names never show. */
export function displayTerm(term: string): string {
  return Object.prototype.hasOwnProperty.call(TERM_NAMES, term) ? TERM_NAMES[term] : term;
}

export function fittedLabel(model: object): string | null {
  const label = (model as {model_label?: unknown}).model_label;
  return typeof label === "string" && label.trim() ? label : null;
}

export function parameterRole(model: object, term: string): string | undefined {
  const roles = (model as {coefficient_roles?: Record<string, unknown>}).coefficient_roles;
  if (roles == null) return undefined;
  const role = roles[term];
  return typeof role === "string" && ["slope", "intercept", "cut_point", "log_spacing", "treatment_contrast", "aggregate"].includes(role)
    ? role : "unverified";
}

export function aggregateTarget(model: object): string | undefined {
  const label = (model as {aggregate_label?: unknown}).aggregate_label;
  return typeof label === "string" && label.trim() ? label : undefined;
}

/** The role that puts a term in one row across models; older results and some families record none for it. */
export function sharedRole(model: object, term: string): string | undefined {
  const role = parameterRole(model, term);
  if (role) return role;
  if (aggregateTarget(model)) return "aggregate";
  return (model as {constant_term?: unknown}).constant_term === term ? "intercept" : undefined;
}

export function parameterLabel(label: string, role?: string, variableLabel?: unknown, model?: object): string {
  if (role === "unverified") return `Unverified role · ${label}`;
  if (role === "cut_point") return `Cut point · ${label}`;
  if (role === "log_spacing") return `Log spacing · ${label}`;
  if (role === "treatment_contrast") return "Treatment contrast";
  if (role === "aggregate") return `Aggregate · ${(model && aggregateTarget(model)) ?? label}`;
  if (typeof variableLabel === "string" && variableLabel && (!role || role === "slope")) label = variableLabel;
  return role ? label : displayTerm(label);
}
