import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { MoreMenu } from "./MoreMenu";

function open() {
  const first = vi.fn();
  const last = vi.fn();
  const outer = vi.fn();
  render(
    <div onKeyDown={outer}>
      <MoreMenu label="More" actions={[
        { label: "First", onSelect: first },
        { label: "Off", onSelect: vi.fn(), disabled: true },
        { label: "Last", onSelect: last },
      ]} />
    </div>,
  );
  const trigger = screen.getByRole("button", { name: "More" });
  fireEvent.click(trigger);
  return { trigger, first, last, outer };
}

const item = (name: string) => screen.getByRole("menuitem", { name });
const press = (key: string) => fireEvent.keyDown(document.activeElement!, { key });

it("moves through the enabled actions with the keyboard", () => {
  open();
  expect(item("First")).toHaveFocus();
  press("ArrowDown");
  expect(item("Last")).toHaveFocus();
  press("ArrowDown");
  expect(item("First")).toHaveFocus();
  press("ArrowUp");
  expect(item("Last")).toHaveFocus();
  press("Home");
  expect(item("First")).toHaveFocus();
});

it("closes on Escape alone, without closing what is around it", () => {
  const { trigger, first, outer } = open();
  press("Escape");
  expect(screen.queryByRole("menu")).toBeNull();
  expect(trigger).toHaveFocus();
  expect(first).not.toHaveBeenCalled();
  expect(outer).not.toHaveBeenCalled();
});

it("closes on a press outside and after an action", () => {
  const { trigger, last } = open();
  fireEvent.pointerDown(document.body);
  expect(screen.queryByRole("menu")).toBeNull();
  fireEvent.click(trigger);
  fireEvent.click(item("Last"));
  expect(last).toHaveBeenCalledOnce();
  expect(screen.queryByRole("menu")).toBeNull();
});
