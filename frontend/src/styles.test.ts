import { readFileSync, readdirSync } from "node:fs";
import { expect, test } from "vitest";

const stylesheet = readFileSync("src/styles.css", "utf8");
const lineageStylesheet = readFileSync("src/lineage/tokens/lineage.css", "utf8");
const panelHostStylesheet = readFileSync("src/workbench/panelHost.css", "utf8");

test("checkboxes do not inherit text-field dimensions from the global input rule", () => {
  expect(stylesheet).toMatch(
    /input:not\(\[type="checkbox"\]\):not\(\[type="radio"\]\),\s*select\s*\{[\s\S]*?min-height: 36px;[\s\S]*?width: 100%;/,
  );
  expect(stylesheet).toContain(
    ':where(input[type="checkbox"], input[type="radio"])',
  );
});

test("a boxed field needs no line under it, and every step of a new analysis spaces its parts by one gap", () => {
  const rule = (selector: string) => stylesheet.split("\n").filter((line) => line.startsWith(`${selector} {`)).join(" ");
  expect(rule(".ios-field"), "the field's own border is its edge").not.toMatch(/border/);
  expect(rule(".genesis-wizard .ios-group")).toMatch(/display: grid;.*gap: var\(--space-3\)/);
  expect(rule(".genesis-wizard .ios-group, .genesis-wizard .ios-group > *"), "margins add to the gap").toContain("margin: 0;");
  expect(rule(".ios-field select, .ios-field input:not([type=\"checkbox\"]):not([type=\"radio\"])"), "a checkbox keeps its own size").toContain("width: 100%;");
});

test("details use one centered, compact tab treatment and leave the version picker independent", () => {
  expect(lineageStylesheet).not.toContain(".workbench-shell .wb-run-version-picker");
  const picker = readFileSync("src/workbench/runVersionPicker.css", "utf8").match(/\.wb-run-version-picker \{([\s\S]*?)\n\}/)?.[1] ?? "";
  expect(picker).toContain("min-height: 44px;");
  expect(picker).not.toContain("flex-wrap");
  const strip = lineageStylesheet.match(/\.detail-tabs__strip--compact \{([\s\S]*?)\n\}/)?.[1] ?? "";
  expect(strip).toContain("block-size: 40px;");
  const controls = lineageStylesheet.match(/\.detail-tabs__strip--compact \.detail-tabs__close \{([\s\S]*?)\n\}/)?.[1] ?? "";
  expect(controls).toContain("block-size: 28px;");
  expect(controls).toContain("line-height: 28px;");
  expect(controls).toContain("padding-block: 0;");
  const active = lineageStylesheet.match(/\.detail-tabs__item\[data-active="true"\] \{([\s\S]*?)\n\}/)?.[1] ?? "";
  expect(active).toContain("background: var(--bg-card);");
  expect(active).not.toContain("var(--tint-fill)");
  const panel = lineageStylesheet.match(/\.panel-host-tabs \.detail-tabs__strip--compact \{([\s\S]*?)\n\}/)?.[1] ?? "";
  expect(panel).not.toContain("block-size");
  expect(panel).toContain("padding: 0 44px 0 6px;");
});

test("branch toggles sit inside full-width map cards without narrowing the text into an extra column", () => {
  const tree = readFileSync("src/workspace/mapTree.css", "utf8");
  const card = tree.match(/\.ws-map-tree__card \{([\s\S]*?)\n\}/)?.[1] ?? "";
  const fold = tree.match(/\n\.ws-map-tree__fold \{([\s\S]*?)\n\}/g)?.join("") ?? "";
  expect(card).toContain("width: 100%;");
  expect(card).toContain("grid-template-columns: auto minmax(0, 1fr);");
  expect(fold).toContain("position: absolute;");
  expect(fold).toContain("inset-inline-end: 1px;");
  expect(tree).toContain(".ws-map-tree__card:has(+ .ws-map-tree__fold)");
  expect(tree).toContain("@media (pointer: coarse)");
});

test("center the stacked inspector toggle away from the floating Agent in the bottom corners", () => {
  const workspace = readFileSync("src/workspace/workspace.css", "utf8");
  const stacked = workspace.split("@container stage (max-width: 820px)")[1] ?? "";
  expect(stacked).toMatch(/\.ws-document-inspector > \[data-collapsed="true"\] \{\s*align-self: center;/);
});

test("floating node controls use the Report review header baseline", () => {
  const floatingDrawer = panelHostStylesheet.match(
    /\.node-panel-floating \.detail-drawer \{([\s\S]*?)\n\}/,
  )?.[1] ?? "";
  const floatingToolbar = panelHostStylesheet.match(
    /\.node-panel-floating \.detail-header-toolbar \{([\s\S]*?)\n\}/,
  )?.[1] ?? "";

  expect(floatingDrawer).toContain("padding-top: 12px !important;");
  expect(floatingToolbar).toContain("align-items: flex-start !important;");
});

test("scrollbars share one treatment and stay hidden until something scrolls", () => {
  const tokens = readFileSync("src/theme/tokens.css", "utf8");
  const scrollbars = readFileSync("src/theme/scrollbars.css", "utf8");
  expect(tokens).toMatch(/--scrollbar-thumb: #C9C8C3;/);
  expect(tokens).toMatch(/--scrollbar-thumb: rgba\(196, 200, 206, 0\.72\);/);
  expect(scrollbars).toContain("scrollbar-color: transparent transparent;");
  expect(scrollbars).toContain("[data-scrolling] {");
  expect(scrollbars).toContain("scrollbar-color: var(--scrollbar-thumb) var(--scrollbar-track);");
  // No second, always-visible treatment left behind.
  expect(lineageStylesheet).not.toContain("scrollbar-color");
});

test("floating node chrome uses compact square controls and four resize corners", () => {
  expect(panelHostStylesheet).toContain("resize: none;");
  expect(panelHostStylesheet).toContain(".node-action-menu__trigger");
  expect(panelHostStylesheet).toContain("min-width: 27px;");
  expect(panelHostStylesheet).toContain("min-height: 27px;");
  expect(panelHostStylesheet).toContain(".node-panel-floating .panel-window-drag-handle");
  for (const corner of ["top-left", "top-right", "bottom-left", "bottom-right"]) {
    expect(panelHostStylesheet).toContain(
      `.node-panel-floating__resize-handle--${corner}`,
    );
  }
});

test("every drop-down keeps the shared chevron: set background-color on a select, not background", () => {
  const sheets = readdirSync("src", { recursive: true, encoding: "utf8" }).filter((path) => path.endsWith(".css"));
  const offenders = sheets.flatMap((path) => [...readFileSync(`src/${path}`, "utf8").replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, selector, body]) => /(?<![\w-])select(?![\w-])/.test(selector.replace(/:has\([^)]*\)|::picker\(select\)/g, "")) && !/\boption\b/.test(selector) && /(?:^|[;\s])background\s*:/.test(body))
    .map(([, selector]) => `${path}: ${selector.trim()}`));
  expect(offenders).toEqual([]);
  expect(stylesheet).toContain("background-image: var(--select-chevron);");
  expect(stylesheet).toContain("@supports (appearance: base-select)");
});

test("the report page is centered whichever stylesheet loads last", () => {
  const manual = readFileSync("src/manual/manual.css", "utf8").match(/\.mr \.mr-doc \{([\s\S]*?)\n\}/)?.[1] ?? "";
  const report = readFileSync("src/report/report.css", "utf8");
  expect(manual, "manual.css and report.css set the same margin with equal weight: keep both on auto").toContain("margin: 0 auto;");
  expect(report).toContain(".manual-panel .report-document { margin-inline: auto; }");
});
