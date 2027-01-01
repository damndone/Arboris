import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SectionNav, sectionInView } from "./SectionNav";

const sections = [{ id: "one", label: "One" }, { id: "two", label: "Two" }, { id: "three", label: "Three" }];

function Page() {
  const scroller = useRef<HTMLDivElement>(null);
  return (
    <>
      <SectionNav sections={sections} scroller={scroller} />
      <div ref={scroller} data-testid="page">{sections.map(({ id }) => <div key={id} id={id} />)}</div>
    </>
  );
}

function layOut(scrollTop: number) {
  const page = screen.getByTestId("page");
  Object.defineProperties(page, {
    scrollTop: { configurable: true, writable: true, value: scrollTop },
    clientHeight: { configurable: true, value: 300 },
    scrollHeight: { configurable: true, value: 1200 },
  });
  sections.forEach(({ id }, index) => {
    document.getElementById(id)!.getBoundingClientRect = () => ({ top: index * 400 - page.scrollTop }) as DOMRect;
  });
  return page;
}

const current = () => screen.getAllByRole("button").find((button) => button.getAttribute("aria-current"))?.textContent;

afterEach(() => vi.restoreAllMocks());

describe("the section bar on Tables", () => {
  it("picks the last section above the reading line, and the last one at the end", () => {
    const tops = [{ id: "one", top: -500 }, { id: "two", top: 40 }, { id: "three", top: 300 }];
    expect(sectionInView(tops, false)).toBe("two");
    expect(sectionInView(tops, true)).toBe("three");
    expect(sectionInView([{ id: "one", top: 120 }], false)).toBe("one");
    expect(sectionInView([], false)).toBeNull();
  });

  it("follows the page as it scrolls", async () => {
    render(<Page />);
    fireEvent.scroll(layOut(420));
    await waitFor(() => expect(current()).toBe("Two"));
    fireEvent.scroll(layOut(900));
    await waitFor(() => expect(current()).toBe("Three"));
    fireEvent.scroll(layOut(0));
    await waitFor(() => expect(current()).toBe("One"));
  });

  it("keeps the section that was chosen even when the page cannot scroll it to the top", async () => {
    render(<Page />);
    const page = layOut(0);
    Element.prototype.scrollIntoView = vi.fn(() => { page.scrollTop = 900; });
    fireEvent.click(screen.getByRole("button", { name: "Two" }));
    fireEvent.scroll(page);
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(current()).toBe("Two");
    fireEvent.scroll(layOut(0));
    await waitFor(() => expect(current()).toBe("One"));
  });
});
