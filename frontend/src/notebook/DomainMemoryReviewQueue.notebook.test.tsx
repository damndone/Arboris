import { lessonFixture } from "../apiFixtures";
import "@testing-library/jest-dom/vitest";

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { DomainMemoryReviewQueue } from "./DomainMemoryReviewQueue";


describe("DomainMemoryReviewQueue", () => {
  it("keeps candidate review explicit and never presents approval as execution", () => {
    const onReview = vi.fn();
    render(
      <DomainMemoryReviewQueue
        heading="Review memory candidates"
        candidates={[lessonFixture("candidate-1", 2, "Inspect the registered assumption.")]}
        onReview={onReview}
      />,
    );
    expect(screen.getByText(/no automatic execution/i)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("domain-memory-review-approve-candidate-1"));
    expect(onReview).toHaveBeenCalledWith("candidate-1", "approved", 2);
    expect(screen.queryByText(/run analysis/i)).not.toBeInTheDocument();
  });

  it("does not present a proposed candidate as ready for user approval", () => {
    render(
      <DomainMemoryReviewQueue
        candidates={[lessonFixture("candidate-proposed", 1, "Await independent readiness review.", "proposed")]}
        onReview={vi.fn()}
      />,
    );

    expect(screen.getByText(/awaiting readiness review/i)).toBeInTheDocument();
    expect(screen.queryByTestId("domain-memory-review-approve-candidate-proposed")).not.toBeInTheDocument();
    expect(screen.getByTestId("domain-memory-review-reject-candidate-proposed")).toHaveTextContent("Discard candidate");
  });
});
