import { expectContent, expectNoTestId, getByTestId } from "../fixtures/testControls";
import "@testing-library/jest-dom/vitest";
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { OptionCard } from "./OptionCard";
import type { ArtifactContractOutcome, NotebookOptionRevision } from "./contracts";
import { canonicalOptionRevision } from "./fixtures/canonicalMocks";

function option(overrides: Partial<NotebookOptionRevision> = {}): NotebookOptionRevision {
  return { ...canonicalOptionRevision(), ...overrides };
}

describe("OptionCard — the canonical option, rendered as the packet states it", () => {
  it.each([
    ["low", "Low risk"],
    ["medium", "Medium risk"],
    ["high", "High risk"],
  ] as const)("exposes %s risk as text and a semantic styling hook", (risk, label) => {
    render(<OptionCard option={option({ risk_level: risk })} />);

    expect(getByTestId("option-risk")).toHaveTextContent(label);
    expect(getByTestId("option-risk")).toHaveAttribute("data-risk", risk);
  });

  it("renders the packet's own rationale, assumptions and pinned revisions", () => {
    render(<OptionCard option={option()} />);

    expectContent("option-rationale", "The residual ACF from the ARMA fit still shows structure at lag 12");
    expectContent("option-assumptions", "the series is observed on a regular calendar");
    expectContent("option-assumptions", "no interior gaps after complete-case filtering");
    expectContent("option-pins", "option opt_7f3a1c rev 2");
    expectContent("option-pins", "proposal prop_51de90 rev 1");
    expectContent("option-pins", "context ctx_9c21ab");
    expectContent("option-pins", "supersedes rev 1");
  });

  it("makes a server-applied memory default visible with its immutable source", () => {
    render(
      <OptionCard
        option={option({
          contract_version: "1.3",
          memory_default_sources: [
            {
              memory_id: "memory-ols-covariance",
              revision: 2,
              target_ref: "model.genesis.ols.covariance.robust",
            },
          ],
        })}
      />,
    );

    expectContent("option-memory-default-sources", "memory-ols-covariance · rev 2 · model.genesis.ols.covariance.robust");
  });

  it("renders server-owned target metadata and the safe restore value for a memory default", () => {
    const memoryOption = {
      ...option(),
      contract_version: "1.4",
      memory_default_sources: [
        {
          memory_id: "memory-panel-covariance",
          revision: 4,
          target_ref: "model.genesis.panel_ols.covariance.robust",
          target_label: "Covariance estimator",
          method_risk: "medium",
          restore_value: null,
        },
      ],
    } as unknown as NotebookOptionRevision;

    render(<OptionCard option={memoryOption} />);

    expectContent("option-memory-default-sources", "Covariance estimator · rev 4 · Medium method risk · Restore: use the model default");
  });

  it("uses the batch decision instead of display rank for recommendation styling", () => {
    const v11 = (overrides: Partial<NotebookOptionRevision> = {}) =>
      option({
        contract_version: "1.1",
        lifecycle_projection: "proposed",
        materializable: true,
        evidence_refs: [],
        comparative_claims: [],
        recommendation_decision_id: "rec_1",
        recommendation_status: "recommended",
        ...overrides,
      });
    const { unmount } = render(<OptionCard option={v11({ rank: 2 })} />);
    expectContent("option-rank", "Recommended");
    expect(getByTestId("option-card-opt_7f3a1c")).toHaveAttribute(
      "data-recommended",
      "true",
    );
    unmount();

    render(<OptionCard option={v11({ rank: 1, recommendation_status: "tied" })} />);
    expectContent("option-rank", "Near-equivalent candidates");
    expect(getByTestId("option-card-opt_7f3a1c")).toHaveAttribute(
      "data-recommended",
      "false",
    );
  });

  it("does not use recommendation vocabulary for an Action-mode Draft", () => {
    const specified = option({
      contract_version: "1.1",
      lifecycle_projection: "proposed",
      materializable: true,
      evidence_refs: [],
      comparative_claims: [],
      recommendation_decision_id: "rec_3",
      recommendation_status: "recommended",
    });

    // Action mode returns one Draft built from what the user specified. Calling
    // it "Recommended" claims the agent preferred it over alternatives it was
    // never asked to weigh.
    const { unmount } = render(<OptionCard option={specified} interactionMode="action" />);
    expectContent("option-rank", "Prepared from your specification");
    expect(getByTestId("option-rank")).not.toHaveTextContent("Recommended");
    expect(getByTestId("option-card-opt_7f3a1c")).toHaveAttribute(
      "data-recommended",
      "false",
    );
    unmount();

    // Ineligibility belongs to the Draft, not to a ranking, so it survives.
    render(
      <OptionCard
        option={{ ...specified, validation_status: "invalid" }}
        interactionMode="action"
      />,
    );
    expectContent("option-rank", "Not eligible");
  });

  it("does not create a primary recommendation when evidence is insufficient", () => {
    render(
      <OptionCard
        option={option({
          contract_version: "1.1",
          lifecycle_projection: "proposed",
          materializable: true,
          evidence_refs: [],
          comparative_claims: [],
          recommendation_decision_id: "rec_2",
          recommendation_status: "insufficient_evidence",
        })}
      />,
    );
    expectContent("option-rank", "More evidence required");
    expect(getByTestId("option-card-opt_7f3a1c")).toHaveAttribute(
      "data-recommended",
      "false",
    );
  });
});

describe("OptionCard — three orthogonal status axes stay three", () => {
  it("shows lifecycle, freshness and validation as separately named axes", () => {
    render(
      <OptionCard
        option={option({
          lifecycle_status: "deferred",
          freshness_status: "stale",
          validation_status: "valid",
        })}
      />,
    );

    expectContent("option-axis-lifecycle", "lifecycle deferred");
    expectContent("option-axis-freshness", "freshness stale");
    expectContent("option-axis-validation", "validation valid");
  });

  it("keeps validation=valid visible even while the option is stale (it was valid for the old context)", () => {
    render(
      <OptionCard
        option={option({ freshness_status: "stale", validation_status: "valid" })}
      />,
    );
    expectContent("option-axis-validation", "validation valid");
    expectContent("option-axis-validation", "valid for the context it was generated against");
  });
});

describe("OptionCard — a stale option is never directly executable", () => {
  it("disables execution and says revalidation is required", () => {
    render(<OptionCard option={option({ freshness_status: "stale" })} />);

    expect(getByTestId("option-execute")).toBeDisabled();
    expectContent("option-blocked-reason", "Upstream context changed — revalidate this option before it can run");
    expect(getByTestId("option-revalidate")).toBeEnabled();
    expectContent("option-revalidate", "Revalidate");
    expectNoTestId("option-changed-dependencies");
  });

  it("names the premises that changed so the person can judge whether the reasoning still holds", () => {
    render(
      <OptionCard
        option={option({ freshness_status: "stale" })}
        changedDependencies={["dataset_profile", "user_focus"]}
      />,
    );

    expectContent("option-changed-dependencies", "Changed: data, goal or mode");
  });

  it("does not list changed premises for a fresh option", () => {
    render(<OptionCard option={option()} changedDependencies={["user_focus"]} />);
    expectNoTestId("option-changed-dependencies");
  });

  it("does not offer execution while revalidating", () => {
    render(<OptionCard option={option({ freshness_status: "revalidating" })} />);
    expect(getByTestId("option-execute")).toBeDisabled();
    expectContent("option-blocked-reason", "Revalidating against the current context");
  });

  it("blocks an invalid option even when it is fresh", () => {
    render(
      <OptionCard option={option({ freshness_status: "fresh", validation_status: "invalid" })} />,
    );
    expect(getByTestId("option-execute")).toBeDisabled();
    expectContent("option-blocked-reason", "The proposal validator rejected this option");
  });

  it("allows execution only for a fresh, valid, proposed/selected option", () => {
    render(<OptionCard option={option()} />);
    expect(getByTestId("option-execute")).toBeEnabled();
    expectContent("option-execute", "Review plan");
    expectNoTestId("option-blocked-reason");
  });

  it("keeps an executed option terminal even when the active head makes its old context stale", () => {
    render(
      <OptionCard
        option={option({ lifecycle_status: "executed", freshness_status: "stale" })}
      />,
    );

    expect(getByTestId("option-execute")).toBeDisabled();
    expectContent("option-blocked-reason", "This option has already been executed");
    expect(getByTestId("option-revalidate")).toBeDisabled();
  });
});

describe("OptionCard — required artifact expectations", () => {
  it("lists each expected artifact with its id, type, requirement, count and step", () => {
    render(<OptionCard option={option()} />);

    expectContent("option-expected-ets_1", "ets_1 · model_result · required · count 1 · step estimation");
    expectContent("option-expected-ts_residual_acf", "ts_residual_acf · figure · optional · count 1 · step diagnostics");
  });

  it("states which dimensions were checked and which were not evaluated", () => {
    render(<OptionCard option={option()} />);
    expectContent("option-contract-dimensions", "Checked: artifact_id, artifact_type, count, step");
    expectContent("option-contract-dimensions", "Not checked: payload_schema");
    expect(getByTestId("option-contract-dimensions")).not.toHaveTextContent(
      "fully verified",
    );
  });

  it("reports the backend's contract outcome after execution without recomputing it", () => {
    const outcome: ArtifactContractOutcome = {
      execution_status: "succeeded",
      validation_status: "failed",
      validation_profile: "artifact-identity-type-count/v1",
      checked_dimensions: ["artifact_id", "artifact_type", "count", "step"],
      not_evaluated_dimensions: ["payload_schema"],
      observed: [
        { artifact_id: "ets_1", observed_count: 0, satisfied: false, issue_code: "ARTIFACT_MISSING" },
        { artifact_id: "ts_residual_acf", observed_count: 1, satisfied: true, issue_code: null },
      ],
    };

    render(<OptionCard option={option({ lifecycle_status: "selected" })} outcome={outcome} />);

    expectContent("option-contract-outcome", "execution succeeded · output contract failed");
    expectContent("option-observed-ets_1", "ets_1 · expected 1 · observed 0 · not satisfied · ARTIFACT_MISSING");
    expectContent("option-observed-ts_residual_acf", "ts_residual_acf · expected 1 · observed 1 · satisfied");
    expect(getByTestId("option-contract-outcome")).not.toHaveTextContent("RUN_FAILED");
  });
});
