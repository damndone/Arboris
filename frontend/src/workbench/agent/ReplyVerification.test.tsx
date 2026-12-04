import "@testing-library/jest-dom/vitest";
import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ReplyVerification } from "./AgentPanel";

describe("ReplyVerification", () => {
  it("states a verified reply with its saved result count", () => {
    render(<ReplyVerification verification={{ status: "verified", unverified: [], verified_results: 2 }} />);
    expect(screen.getByTestId("agent-verification")).toHaveTextContent("Verified against 2 saved results");
  });

  it("lists what is not verified without hiding it in the reply", () => {
    render(<ReplyVerification verification={{
      status: "unverified", verified_results: 0,
      unverified: ["This answer is not yet tied to a result computed from this dataset."],
    }} />);
    const line = screen.getByTestId("agent-verification");
    expect(line).toHaveAttribute("data-status", "unverified");
    expect(within(line).getByText("Not verified · 1")).toBeInTheDocument();
    expect(within(line).getByText("This answer is not yet tied to a result computed from this dataset.")).toBeInTheDocument();
  });

  it("marks evidence that changed after the reply", () => {
    render(<ReplyVerification verification={{ status: "verified", unverified: [], verified_results: 1, evidence_changed: true }} />);
    expect(screen.getByText("Results changed after this reply")).toBeInTheDocument();
  });
});
