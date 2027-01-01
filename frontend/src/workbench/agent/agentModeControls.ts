import type { KeyboardEvent } from "react";

export function isAgentModeShortcut(event: KeyboardEvent<HTMLTextAreaElement>): boolean {
  return event.key === "Tab" && event.shiftKey && !event.altKey && !event.ctrlKey && !event.metaKey
    && !event.defaultPrevented && !event.repeat && !event.nativeEvent.isComposing;
}
