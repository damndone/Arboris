import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { expect, test } from "vitest";

type Rule = { file: string; selectors: string[]; body: string };

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) walk(path, out);
    else if (path.endsWith(".css")) out.push(path);
  }
  return out;
}

function rules(): Rule[] {
  return walk("src").flatMap((file) => {
    const css = readFileSync(file, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
    return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((match) => ({
      file: relative("src", file),
      selectors: match[1].split(",").map((selector) => selector.trim().replace(/\s+/g, " ")),
      body: match[2],
    }));
  });
}

const declares = (body: string, property: string, value: RegExp) =>
  [...body.matchAll(new RegExp(`(?:^|;|\\s)${property}\\s*:\\s*([^;]+)`, "g"))].some((match) => value.test(match[1].trim()));

test("a hidden absolutely positioned control stays inside a positioned parent", () => {
  const all = rules();
  const positioned = new Set(all.filter((rule) => declares(rule.body, "position", /^(relative|absolute|fixed|sticky)$/))
    .flatMap((rule) => rule.selectors));
  const escaping = all
    .filter((rule) => declares(rule.body, "position", /^absolute$/) && declares(rule.body, "opacity", /^0$/))
    .flatMap((rule) => rule.selectors.map((selector) => ({ file: rule.file, selector })))
    .filter(({ selector }) => /\s/.test(selector))
    .filter(({ selector }) => !positioned.has(selector.slice(0, selector.lastIndexOf(" ")).replace(/\s*>$/, "")))
    .map(({ file, selector }) => `${file} ${selector}: give its parent position: relative, or the hidden control `
      + "is placed against a distant ancestor, overflows the app frame, and focusing it scrolls the whole interface");
  expect(escaping).toEqual([]);
});

test("the app frames clip their content and cannot be scrolled by focus or scrollIntoView", () => {
  const frames = [
    ".wb-forest-frame",
    ".workbench-shell--lineage",
    ".workbench-shell--lineage .workbench-outlet",
    ".workbench-shell.workbench-shell--workspace",
    ".workbench-shell.workbench-shell--workspace > .workbench-outlet",
  ];
  const all = rules();
  const scrollable = frames.filter((frame) => !all.some((rule) => rule.selectors.includes(frame)
    && declares(rule.body, "overflow", /^clip$/)))
    .map((frame) => `${frame}: declare overflow: clip after overflow: hidden; a hidden frame is still a scroll `
      + "container, so focusing an overflowing descendant shifts the whole interface");
  expect(scrollable).toEqual([]);
});

test("a table in the conversation keeps each header on one line and scrolls sideways", () => {
  const table = ".wb-agent-terminal-markdown table";
  const header = ".wb-agent-terminal-markdown th";
  const all = rules();
  const declared = (selector: string, property: string, value: RegExp) =>
    all.some((rule) => rule.selectors.includes(selector) && declares(rule.body, property, value));
  expect(declared(header, "white-space", /^nowrap$/), `${header}: declare white-space: nowrap, or a narrow panel splits "p-value"`).toBe(true);
  expect(declared(table, "overflow-x", /^auto$/), `${table}: declare overflow-x: auto so the wide table scrolls`).toBe(true);
});

test("the map's legend leaves room for the folded Agent in its corner", () => {
  const legend = readFileSync("src/workspace/agentWindow.css", "utf8")
    .match(/\[data-mode="bubble"\][^{]*\.ln-canvas-legend\s*\{\s*margin-right:\s*(\d+)px/);
  expect(Number(legend?.[1] ?? 0), "agentWindow.css: keep the legend clear of the 48px Agent button").toBeGreaterThanOrEqual(48);
});
