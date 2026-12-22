import { render, screen } from "@testing-library/react";
import { DraftGraphCanvas } from "./DraftGraphCanvas";
import { editableModelFixture, rerunDraftFixture } from "../apiFixtures";

const draft = rerunDraftFixture(editableModelFixture({ editable_schema_hash: "h" }));

test("renders fixed InputNode → ModelNode as node cards with a connector", () => {
  render(
    <DraftGraphCanvas
      draft={draft}
      selectedNodeId="input_1"
      onSelectNode={() => {}}
    />,
  );

  expect(screen.getByText("Input Dataset")).toBeInTheDocument();
  expect(screen.getByText("Model")).toBeInTheDocument();
  // model card surfaces the model_type + schema id
  expect(screen.getByText("ols")).toBeInTheDocument();
  // a visual connector between the two cards (replaces the raw "a -> b" text)
  expect(screen.getByTestId("draft-edge")).toBeInTheDocument();
  // selected input card reflects selection
  const inputCard = screen.getByRole("button", { name: /Input Dataset/i });
  expect(inputCard).toHaveAttribute("aria-pressed", "true");
});
