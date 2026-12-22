import { describe, expect, it } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { InfoHint } from "./InfoHint";

describe("InfoHint", () => {
  it("keeps the explanation closed until hover, focus or tap, and describes its button", () => {
    const { container } = render(<InfoHint label="About weights">Weights are recorded.</InfoHint>);
    const hint = container.querySelector(".info-hint")!;
    const button = screen.getByRole("button", { name: "About weights" });
    const tooltip = screen.getByRole("tooltip", { hidden: true });

    expect(tooltip).toHaveTextContent("Weights are recorded.");
    expect(button).toHaveAttribute("aria-describedby", tooltip.id);
    expect(hint).not.toHaveAttribute("data-open");

    fireEvent.mouseEnter(hint);
    expect(hint).toHaveAttribute("data-open", "true");
    fireEvent.mouseLeave(hint);
    expect(hint).not.toHaveAttribute("data-open");

    fireEvent.focus(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(button, { key: "Escape" });
    expect(button).toHaveAttribute("aria-expanded", "false");

    fireEvent.click(button);
    expect(hint).toHaveAttribute("data-open", "true");
    fireEvent.click(button);
    expect(hint).not.toHaveAttribute("data-open");

    fireEvent.mouseEnter(hint);
    fireEvent.scroll(window);
    expect(hint).not.toHaveAttribute("data-open");
  });
});
