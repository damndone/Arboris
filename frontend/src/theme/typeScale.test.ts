import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, test } from "vitest";

const TOKENS = "src/theme/tokens.css";

const CODE_AND_LOGS = [
  ".ai-panel__text",
  ".agt-result",
  ".dv-controls textarea",
  ".failure-card-cause",
  ".manual-panel .mr-editor textarea",
  ".nb-error-code",
  ".op-pre",
  ".op-result__raw pre",
  ".provider-form .provider-form__config > textarea:not([type=\"checkbox\"])",
  ".report-review-panel__editor textarea",
  ".report-source-columns textarea",
  ".run-log__raw",
  ".wb-agent-operation pre",
  ".wb-agent-proposal-change",
  ".wb-agent-proposal-editor textarea",
  ".wb-agent-terminal",
  ".wb-file-viewer__text",
  ".ws-timeline__details pre",
];

const PAGE_TITLES_AND_REPORT = [
  ".home__head h1",
  ".launcher__greeting",
  ".manual-panel input.mr-title:not([type=\"checkbox\"]):not([type=\"radio\"])",
  ".mr-paper .manual-reading",
  ".op-editor .op-head h2",
  ".plan-comparison-title",
  ".settings-page__head h1",
  ".ws-start__title",
];

const CODE_COMPONENTS = [
  "AgentExtensionsPanel.tsx",
  "CodeExecuteSection.tsx",
  "CodeSection.tsx",
  "DecisionExpanded.tsx",
  "EstimatedEquationSection.tsx",
  "ModelSpecBlocks.tsx",
  "RawJsonModal.tsx",
  "markdown.tsx",
];

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      if (name !== "generated") walk(path, out);
    } else out.push(path);
  }
  return out;
}

const files = walk("src");

const rules = files.filter((path) => path.endsWith(".css") && path !== TOKENS).flatMap((path) =>
  [...readFileSync(path, "utf8").replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{};]+)\{([^{}]*)\}/g)]
    .map(([, selector, body]) => ({ path, selector: selector.trim().replace(/\s+/g, " "), body })));

const code = files.filter((path) => /\.tsx?$/.test(path) && !/\.test\.tsx?$/.test(path))
  .map((path) => ({ path, text: readFileSync(path, "utf8") }));

const styled = (pattern: RegExp) => rules.filter(({ body }) => pattern.test(body)).map(({ path, selector }) => `${path} ${selector}`);
const inline = (pattern: RegExp) => code.flatMap(({ path, text }) => (text.match(pattern) ?? []).map((hit) => `${path} ${hit}`));
const selectorsOf = (pattern: RegExp) => rules.filter(({ body }) => pattern.test(body)).map(({ selector }) => selector).sort();

describe("one type scale", () => {
  test("every font size is a step of the scale", () => {
    const literal = [
      ...styled(/font-size:(?!\s*(?:var\(--|inherit\b))/),
      ...styled(/\bfont:(?!\s*inherit\b|[^;]*var\(--(?:text|glyph)-)/),
      ...inline(/\bfontSize:\s*(?:\d[\d.]*|"\d[\d.]*(?:px|rem)")/g),
    ];
    expect(literal, "use a --text-* step from theme/tokens.css (text glyphs use --glyph-size)").toEqual([]);
  });

  test("text has three weights", () => {
    const other = [
      ...styled(/font-weight:(?!\s*(?:400|500|600|inherit)\b)/),
      ...inline(/\bfontWeight:(?!\s*(?:400|500|600)\b|[^,}\n]*\?\s*[456]00\s*:\s*[456]00)[^,}\n]+/g),
    ];
    expect(other, "use 400 for text, 500 for controls or 600 for titles and key values").toEqual([]);
  });

  test("monospace is for code and logs only", () => {
    expect(selectorsOf(/mono(?:space)?\b/), "names, paths, times and identifiers use --font-sans; add a selector here only for code or a raw log")
      .toEqual([...CODE_AND_LOGS].sort());
    const components = new Set(code.filter(({ path, text }) => /--font-mono|monospace/.test(text) && path.endsWith(".tsx")).map(({ path }) => path.split("/").pop()));
    expect([...components].sort(), "names, paths, times and identifiers use the interface font").toEqual(CODE_COMPONENTS);
  });

  test("the serif face is for page titles and the report", () => {
    expect(selectorsOf(/--font-serif/), "section titles, labels and controls use --font-sans").toEqual([...PAGE_TITLES_AND_REPORT].sort());
  });

  test("a row of choices uses the shared sliding switch", () => {
    const ownThumb = styled(/background:\s*var\(--segment-track\)/).filter((entry) => !entry.startsWith("src/theme/segmented.css"));
    expect(ownThumb, "render the choices inside <Segmented> instead of styling another track").toEqual([]);
  });
});
