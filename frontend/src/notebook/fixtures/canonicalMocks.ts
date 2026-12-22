/**
 * Loader for the canonical v1.8.1 contract mocks.
 *
 * `tests/fixtures/contracts/v181/` is the UI lane's only data source for the
 * three locked packets (work order C, `read_only_contracts`). The files live
 * outside `frontend/`, and this repo's tsconfig does not enable
 * `resolveJsonModule` — and tsconfig.json is not a file this lane owns — so the
 * fixtures are read from disk rather than imported. That keeps the assertion
 * honest in a second way: the tests fail if the canonical mock changes shape,
 * instead of testing a hand-copied duplicate that has drifted.
 *
 * Test support only. No production module imports this file.
 */

import { readFileSync } from "node:fs";
import type { Schema } from "../../apiTypes";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import {
  parseEtsResult,
  parseNotebookOptionRevision,
  parseOptionExecution,
  type EtsResult,
  type NotebookOptionRevision,
  type OptionExecution,
  type OptionMaterialization,
} from "../contracts";

const FIXTURE_DIR = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../../../../tests/fixtures/contracts/v181",
);

export type CanonicalFixtureName =
  | "notebook_option_revision"
  | "notebook_option_revision_v11"
  | "option_execution"
  | "ets_result";

/** Each fixture's wire shape (tests/test_canonical_wire_fixtures.py checks
 * the files against these declared responses). */
type CanonicalWire = {
  notebook_option_revision: Schema<"OptionRevisionV10">;
  notebook_option_revision_v11: Schema<"OptionRevisionV11">;
  option_execution: Schema<"ExecutionView">;
  ets_result: Record<string, unknown>;
};

export function readCanonicalFixture<N extends CanonicalFixtureName>(name: N): CanonicalWire[N] {
  const text = readFileSync(resolve(FIXTURE_DIR, `${name}.json`), "utf8");
  return JSON.parse(text) as CanonicalWire[N];
}

export function draftReceiptFixture(overrides: Partial<OptionMaterialization> = {}): OptionMaterialization {
  return {
    contract_version: "1.0",
    materialization_id: "mat_genesis_01",
    option_id: "opt_7f3a1c",
    option_revision: 2,
    proposal_id: "prop_51de90",
    proposal_revision: 1,
    freshness_dependency_fingerprint: "fresh1:premises",
    generation_context_id: "ctx_1",
    draft_id: "draft_genesis_01",
    draft_hash: `sha256:${"d".repeat(64)}`,
    draft_execution_mode: "genesis",
    source_run_id: null,
    source_model_node_id: null,
    source_op_node_id: null,
    source_node_hash: null,
    source_forest_node_key: null,
    source_context_fingerprint: null,
    dataset_upload_sha256: `sha256:${"1".repeat(64)}`,
    run_family_id: "family_1",
    ...overrides,
  };
}

export function canonicalOptionRevision(): NotebookOptionRevision {
  return parseNotebookOptionRevision(readCanonicalFixture("notebook_option_revision"));
}

export function canonicalOptionExecution(): OptionExecution {
  return parseOptionExecution(readCanonicalFixture("option_execution"));
}

export function canonicalEtsResult(): EtsResult {
  return parseEtsResult(readCanonicalFixture("ets_result"));
}
