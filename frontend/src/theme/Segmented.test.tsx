import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Segmented } from "./Segmented";

const WIDTHS: Record<string, number> = { Home: 50, Analysis: 80, Tables: 60 };

function layOut() {
  const names = Object.keys(WIDTHS);
  const leftOf = (name: string) => names.slice(0, names.indexOf(name)).reduce((sum, item) => sum + WIDTHS[item], 2);
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(function (this: HTMLElement) {
    return this.className === "segmented__thumb" ? parseFloat(this.style.width) || 0 : WIDTHS[this.textContent ?? ""] ?? 0;
  });
  vi.spyOn(HTMLElement.prototype, "offsetLeft", "get").mockImplementation(function (this: HTMLElement) {
    return this.className === "segmented__thumb" ? parseFloat(this.style.left) || 0 : leftOf(this.textContent ?? "");
  });
  const writes: string[] = [];
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    writes.push(this.style.transform);
    const left = parseFloat(this.style.left) || 0;
    const width = parseFloat(this.style.width) || 0;
    return { left, top: 0, width, height: 26, right: left + width, bottom: 26, x: left, y: 0, toJSON: () => ({}) };
  });
  return writes;
}

function Views({ view }: { view: string | null }) {
  return (
    <Segmented role="tablist" aria-label="View">
      {Object.keys(WIDTHS).map((name) => <button key={name} type="button" role="tab" aria-selected={name === view}>{name}</button>)}
    </Segmented>
  );
}

const thumb = () => screen.getByRole("tablist").querySelector<HTMLElement>(".segmented__thumb")!;

afterEach(() => vi.restoreAllMocks());

describe("Segmented", () => {
  it("starts under the chosen segment without moving", () => {
    const writes = layOut();
    render(<Views view="Home" />);
    expect(thumb()).toHaveAttribute("data-shown", "true");
    expect(thumb().style.left).toBe("2px");
    expect(thumb().style.width).toBe("50px");
    expect(writes.some((value) => value.startsWith("translate"))).toBe(false);
  });

  it("slides from the old segment to the new one by transform alone", () => {
    const writes = layOut();
    const { rerender } = render(<Views view="Home" />);
    rerender(<Views view="Analysis" />);
    expect(thumb().style.left).toBe("52px");
    expect(thumb().style.width).toBe("80px");
    expect(writes).toContain("translate(-50px, 0px) scaleX(0.625)");
    expect(thumb().style.transform).toBe("");
    expect(thumb().style.transition).toBe("");
  });

  it("does not measure again while the choice stays the same", () => {
    const writes = layOut();
    const { rerender } = render(<Views view="Tables" />);
    const before = writes.length;
    rerender(<Views view="Tables" />);
    expect(writes).toHaveLength(before);
  });

  it("fades out when nothing is chosen and comes back in place", () => {
    const writes = layOut();
    const { rerender } = render(<Views view="Home" />);
    rerender(<Views view={null} />);
    expect(thumb()).toHaveAttribute("data-shown", "false");
    rerender(<Views view="Tables" />);
    expect(thumb()).toHaveAttribute("data-shown", "true");
    expect(thumb().style.left).toBe("132px");
    expect(writes.some((value) => value.startsWith("translate"))).toBe(false);
  });

  it("follows the chosen segment when the row changes size", () => {
    layOut();
    const callbacks: (() => void)[] = [];
    const original = globalThis.ResizeObserver;
    vi.stubGlobal("ResizeObserver", class { constructor(callback: () => void) { callbacks.push(callback); } observe() {} unobserve() {} disconnect() {} });
    try {
      render(<Views view="Analysis" />);
      WIDTHS.Analysis = 120;
      act(() => callbacks.forEach((callback) => callback()));
      expect(thumb().style.width).toBe("120px");
    } finally {
      WIDTHS.Analysis = 80;
      vi.stubGlobal("ResizeObserver", original);
    }
  });
});
