// @vitest-environment node
/**
 * Cross-layer import boundaries, written in the shape of ESLint's `no-restricted-imports`
 * (`files`, `ignores`, `patterns: [{ group, message }]`) so the table moves into an ESLint
 * config unchanged once ESLint is a dependency. The message is the fix: it names the public
 * interface to import instead. Add one entry per boundary a defect crossed, with its origin.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import ts from "typescript";
import { expect, test } from "vitest";

interface Boundary {
  origin: string;
  files: string[];
  ignores: string[];
  patterns: { group: string[]; message: string }[];
}

export const RESTRICTED_IMPORTS: Boundary[] = [
  {
    origin: "V1812-OPENAPI-TYPES: 66 hand-written response types drifted from the server; every client type now comes from the generated schema through apiTypes",
    files: ["src/**"],
    ignores: ["src/apiTypes.ts", "src/generated/**", "src/**/*.test.ts", "src/**/*.test.tsx"],
    patterns: [{
      group: ["**/generated/api-schema"],
      message: "Import Schema / ResponseOf from src/apiTypes.ts (or a named alias exported there); only apiTypes.ts reads the generated OpenAPI schema.",
    }],
  },
];

function glob(pattern: string): RegExp {
  const body = pattern.split("**/").map((part) =>
    part.split("**").map((piece) => piece.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, "[^/]*")).join(".*"),
  ).join("(?:.*/)?");
  return new RegExp(`^${body}$`);
}

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) walk(path, out);
    else if (/\.tsx?$/.test(name)) out.push(path);
  }
  return out;
}

export function importSpecifiers(path: string, text: string): { line: number; specifier: string }[] {
  const source = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true);
  const found: { line: number; specifier: string }[] = [];
  const add = (node: ts.Node, literal: ts.Expression | undefined) => {
    if (literal && ts.isStringLiteralLike(literal)) {
      found.push({ line: source.getLineAndCharacterOfPosition(node.getStart()).line + 1, specifier: literal.text });
    }
  };
  const visit = (node: ts.Node) => {
    if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) add(node, node.moduleSpecifier);
    else if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.ImportKeyword) add(node, node.arguments[0]);
    else if (ts.isImportTypeNode(node) && ts.isLiteralTypeNode(node.argument)) add(node, node.argument.literal);
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

export function violations(boundaries: Boundary[], files: { path: string; text: string }[]): string[] {
  const out: string[] = [];
  for (const boundary of boundaries) {
    const included = boundary.files.map(glob);
    const ignored = boundary.ignores.map(glob);
    for (const { path, text } of files) {
      if (!included.some((re) => re.test(path)) || ignored.some((re) => re.test(path))) continue;
      for (const { line, specifier } of importSpecifiers(path, text)) {
        for (const { group, message } of boundary.patterns) {
          if (group.map(glob).some((re) => re.test(specifier))) out.push(`${path}:${line}: "${specifier}" — ${message}`);
        }
      }
    }
  }
  return out;
}

test("no source file crosses a restricted import boundary", () => {
  const files = walk("src").map((path) => ({ path, text: readFileSync(path, "utf8") }));
  expect(violations(RESTRICTED_IMPORTS, files)).toEqual([]);
});

test("every boundary names where it came from and what to use instead", () => {
  for (const boundary of RESTRICTED_IMPORTS) {
    expect(boundary.origin.trim()).not.toBe("");
    for (const pattern of boundary.patterns) expect(pattern.message).toMatch(/\bfrom\b|\buse\b/i);
  }
});

test("the check catches static, re-export, dynamic and type-only imports and states the fix", () => {
  const files = [
    { path: "src/report/Bad.tsx", text: 'import type { components } from "../generated/api-schema";\n' },
    { path: "src/report/Reexport.ts", text: 'export type { paths } from "../generated/api-schema";\n' },
    { path: "src/report/Lazy.ts", text: 'const m = () => import("../generated/api-schema");\n' },
    { path: "src/report/TypeOnly.ts", text: 'type P = import("../generated/api-schema").paths;\n' },
    { path: "src/apiTypes.ts", text: 'import type { components } from "./generated/api-schema";\n' },
    { path: "src/report/Good.ts", text: 'import type { Schema } from "../apiTypes";\n' },
  ];
  const found = violations(RESTRICTED_IMPORTS, files);
  expect(found.map((line) => line.split(":")[0])).toEqual([
    "src/report/Bad.tsx", "src/report/Reexport.ts", "src/report/Lazy.ts", "src/report/TypeOnly.ts"]);
  expect(found.every((line) => line.includes("src/apiTypes.ts"))).toBe(true);
});
