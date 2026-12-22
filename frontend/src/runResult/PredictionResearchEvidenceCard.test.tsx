import { expectNoText, expectText } from "../fixtures/testControls";
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { PredictionResearchEvidenceCard } from "./PredictionResearchEvidenceCard";

describe("PredictionResearchEvidenceCard", () => {
  it("shows the validated structure, OOS baseline, and control receipts", () => {
    render(<PredictionResearchEvidenceCard evidence={{
      status: "validated",
      consumer: "table",
      model_id: "prediction_ridge_1",
      sample_spec_hash: "sha256:sample",
      dataset_sha256: null,
      split_plan_hash: "sha256:split",
      development: { cv: [] },
      payload_versions: {},
      structure: { kind: "grouped" },
      split_parameters: { random_seed: 7 },
      oos: { n: 4, metrics: { r2: 0.42, rmse: 1.25 } },
      baseline: { metrics: { r2: 0.10 } },
      controls: [
        { control: "permuted_target", status: "CONTROL_BEHAVED_AS_EXPECTED", metrics: { r2: -0.2, rmse: 4.1 } },
        { control: "seeded_noise_features", status: "NOISE_NOT_STABLE", metrics: { r2: 0.41, rmse: 1.3 } },
      ],
      limits: ["final holdout is not sealed across reruns"],
    }} />);
    expectText("grouped");
    expectText("0.420");
    expectText("2 receipt(s)");
    expectText(/CONTROL_BEHAVED_AS_EXPECTED/);
    expectText(/NOISE_NOT_STABLE/);
    expectText(/final holdout is not sealed/i);
  });

  it("does not present unavailable packets as model evidence", () => {
    render(<PredictionResearchEvidenceCard evidence={{ status: "unavailable" }} />);
    expectText(/failed contract validation/i);
  });

  it("labels a readable historical result as legacy and not comparable", () => {
    render(<PredictionResearchEvidenceCard evidence={{
      status: "legacy",
      consumer: "table",
      model_id: "prediction_ridge_1",
      protocol: "legacy_random_split_v0",
      validation: "payload_not_evaluated",
      comparability: "legacy_only",
      message: "Legacy evaluation — split protocol was not persisted. The result remains readable but is not comparable with v1.8.6 predictive-research results.",
      legacy_artifacts: [{
        artifact_id: "prediction_ridge_1",
        model_id: "prediction_ridge_1",
        model_type: "prediction_ridge",
        status: "completed",
        nobs: 20,
        cv_folds: 5,
        sampling_method: null,
        metrics: { test_r2: 0.31, test_rmse: 1.4 },
      }],
    }} />);

    expectText(/Legacy evaluation — split protocol was not persisted\./);
    expectText("legacy_random_split_v0");
    expectText("legacy_only");
    expectNoText(/Final OOS R²/);
  });
});
