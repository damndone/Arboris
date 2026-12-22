import type { KeyboardEvent } from "react";

export function isAgentModeShortcut(event: KeyboardEvent<HTMLTextAreaElement>): boolean {
  return event.key === "Tab" && event.shiftKey && !event.altKey && !event.ctrlKey && !event.metaKey
    && !event.defaultPrevented && !event.repeat && !event.nativeEvent.isComposing;
}

/**
 * Picks the interface string for the page's declared language (`<html lang>`), not the browser's.
 * The page is English until the Chinese edition sets `lang="zh-CN"`.
 */
export function agentText(english: string, chinese: string): string {
  return /^zh(?:-|$)/i.test(document.documentElement.lang) ? chinese : english;
}
