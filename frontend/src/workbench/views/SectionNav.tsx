import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { Segmented } from "../../theme/Segmented";

export type PageSection = { id: string; label: string };

const READING_LINE = 72;

/** The section under the top of the page: the last one that starts above the reading line. */
export function sectionInView(tops: { id: string; top: number }[], atEnd: boolean): string | null {
  if (atEnd && tops.length > 0) return tops[tops.length - 1].id;
  const passed = tops.filter((section) => section.top <= READING_LINE);
  return (passed[passed.length - 1] ?? tops[0])?.id ?? null;
}

/** Jumps to a section, and marks the one being read as the page scrolls. */
export function SectionNav({ sections, scroller, children }: {
  sections: PageSection[];
  scroller: RefObject<HTMLElement>;
  children?: ReactNode;
}) {
  const nav = useRef<HTMLElement>(null);
  const jumpedTo = useRef<number | null>(null);
  const [current, setCurrent] = useState<string | null>(null);
  const ids = sections.map((section) => section.id).join(" ");

  useEffect(() => {
    const page = scroller.current;
    if (!page || !ids) return undefined;
    let frame = 0;
    const read = () => {
      frame = 0;
      if (jumpedTo.current !== null && Math.abs(page.scrollTop - jumpedTo.current) < 2) return;
      jumpedTo.current = null;
      const pageTop = page.getBoundingClientRect().top;
      const tops = ids.split(" ").flatMap((id) => {
        const element = document.getElementById(id);
        return element ? [{ id, top: element.getBoundingClientRect().top - pageTop }] : [];
      });
      const atEnd = page.scrollTop > 0 && page.scrollTop + page.clientHeight >= page.scrollHeight - 2;
      setCurrent(sectionInView(tops, atEnd));
    };
    const onScroll = () => { frame ||= requestAnimationFrame(read); };
    read();
    page.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      cancelAnimationFrame(frame);
      page.removeEventListener("scroll", onScroll);
    };
  }, [ids, scroller]);

  useEffect(() => {
    const bar = nav.current;
    const tab = bar?.querySelector<HTMLElement>('[aria-current="location"]');
    if (!bar || !tab) return;
    const left = tab.offsetLeft - bar.offsetLeft;
    if (left < bar.scrollLeft) bar.scrollLeft = left;
    else if (left + tab.offsetWidth > bar.scrollLeft + bar.clientWidth) bar.scrollLeft = left + tab.offsetWidth - bar.clientWidth;
  }, [current]);

  const jump = (id: string) => {
    document.getElementById(id)?.scrollIntoView({ block: "start" });
    jumpedTo.current = scroller.current?.scrollTop ?? null;
    setCurrent(id);
  };

  return (
    <Segmented as="nav" variant="bar" trackRef={nav} className="wb-tables__jump" aria-label="Results on this page">
      {sections.map((section) => (
        <button key={section.id} type="button" aria-current={section.id === current ? "location" : undefined} onClick={() => jump(section.id)}>
          {section.label}
        </button>
      ))}
      {children}
    </Segmented>
  );
}
