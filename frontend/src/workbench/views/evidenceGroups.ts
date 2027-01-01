import type { StatisticalEvidenceResult } from "./tableViewData";

const BY_GROUP_TESTS = new Set([
  "cohens_d", "levene", "bartlett", "shapiro_wilk", "anova_posthoc", "eta_squared", "omega_squared",
]);

export type EvidenceGroup = {
  key: string;
  outcome: string;
  by: string;
  /** Every recorded result for this outcome and grouping, in recorded order. */
  results: StatisticalEvidenceResult[];
  /** The test that compares all groups at once, or the only pair when there are two groups. */
  main: StatisticalEvidenceResult | null;
  levene: StatisticalEvidenceResult | null;
  shapiro: StatisticalEvidenceResult | null;
};

/** `type:outcome:group` or `type:outcome:group:a:b`; any other id is left alone. */
export function parseEvidenceId(result: StatisticalEvidenceResult): { outcome: string; by: string; pair: [string, string] | null } | null {
  const parts = (result.test_id ?? "").split(":");
  if (!BY_GROUP_TESTS.has(result.test_type ?? "") || parts[0] !== result.test_type) return null;
  if (parts.length !== 3 && parts.length !== 5) return null;
  const [, outcome, by, a, b] = parts;
  if (!outcome || !by) return null;
  return { outcome, by, pair: parts.length === 5 ? [a, b] : null };
}

/** Results sorted into one entry per outcome and grouping variable. Recorded
 *  order is kept: nothing is ranked or hidden by its p-value. */
export function groupEvidence(results: readonly StatisticalEvidenceResult[]): { groups: EvidenceGroup[]; other: StatisticalEvidenceResult[] } {
  const groups = new Map<string, EvidenceGroup>();
  const other: StatisticalEvidenceResult[] = [];
  for (const result of results) {
    const parsed = parseEvidenceId(result);
    if (!parsed) {
      other.push(result);
      continue;
    }
    const key = JSON.stringify([parsed.outcome, parsed.by]);
    const group = groups.get(key) ?? { key, outcome: parsed.outcome, by: parsed.by, results: [], main: null, levene: null, shapiro: null };
    group.results.push(result);
    groups.set(key, group);
  }
  for (const group of groups.values()) {
    const first = (type: string) => group.results.find((result) => result.test_type === type) ?? null;
    const pairs = group.results.filter((result) => result.test_type === "cohens_d");
    group.main = first("anova_posthoc") ?? first("eta_squared") ?? (pairs.length === 1 ? pairs[0] : null);
    group.levene = first("levene");
    group.shapiro = first("shapiro_wilk");
  }
  return { groups: [...groups.values()], other };
}
