/** A figure asked about in the conversation. The last line names it, so the
 * Agent can look its numbers up and the conversation can show the picture from
 * this computer without sending it. */

export type FigureReference = { artifactId: string; runId: string };

const SAFE_ID = "[A-Za-z0-9][A-Za-z0-9_.-]{0,199}";
const REFERENCE = new RegExp(`(?:^|\\n)Figure: (${SAFE_ID}) · run (${SAFE_ID})$`);

export function figureQuestion(title: string, { artifactId, runId }: FigureReference, withImage: boolean): string {
  return [
    `Explain the figure "${title}": what does it show, and what should I watch out for?`,
    withImage
      ? "Take every number from this run's saved results, and use the attached image only for visual structure."
      : "Take every number from this run's saved results.",
    `Figure: ${artifactId} · run ${runId}`,
  ].join("\n");
}

export function figureReference(text: string): FigureReference | null {
  const match = REFERENCE.exec(text);
  return match ? { artifactId: match[1], runId: match[2] } : null;
}
