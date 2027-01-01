// Plain-text editing of value labels and missing codes, SPSS style:
//   value labels:  1 = North; 2 = South
//   missing codes: -99, 999, 900..999, NA

import { typedNumber } from "../exactIntegers";
import type { DatasetVariable, MissingCode } from "./dataViewApi";

export function formatValueLabels(labels: Record<string, string>): string {
  return Object.entries(labels)
    .map(([value, label]) => `${value} = ${label}`)
    .join("; ");
}

export function parseValueLabels(text: string): Record<string, string> {
  const labels: Record<string, string> = {};
  for (const part of text.split(";")) {
    const entry = part.trim();
    if (!entry) continue;
    const separator = entry.indexOf("=");
    if (separator <= 0) throw new Error(`"${entry}" is not "value = label"`);
    const value = entry.slice(0, separator).trim();
    const label = entry.slice(separator + 1).trim();
    if (!value || !label) throw new Error(`"${entry}" needs both a value and a label`);
    if (value in labels) throw new Error(`value ${value} is labelled twice`);
    labels[value] = label;
  }
  return labels;
}

function formatCode(code: MissingCode): string {
  if (typeof code === "object") return `${code.low}..${code.high}`;
  if (typeof code === "string" && (code !== code.trim() || /[",\n\r]/.test(code))) return JSON.stringify(code);
  return String(code);
}

export function formatMissingCodes(codes: MissingCode[]): string {
  return codes.map(formatCode).join(", ");
}

const RANGE = /^(\S+?)\s*\.\.\s*(\S+)$/;

function literalCodes(text: string, type: DatasetVariable["type"]): string[] {
  const tokens: string[] = [];
  const token = /\s*("(?:[^"\\]|\\.)*"|[^,"]*)\s*(?:,|$)/y;
  while (token.lastIndex < text.length) {
    const part = token.exec(text);
    if (!part) throw new Error("Quote codes containing commas or spaces, for example \"A,B\".");
    const raw = part[1].trim();
    if (!raw) continue;
    const value = raw.startsWith('"') ? JSON.parse(raw) as string : raw;
    if (!value) throw new Error("An empty value is already missing. Remove the empty code.");
    if (type === "boolean" && !/^(true|false)$/i.test(value)) throw new Error("Use True or False for boolean codes.");
    tokens.push(type === "boolean" ? (value.toLowerCase() === "true" ? "True" : "False") : value);
  }
  return tokens;
}

export function parseMissingCodes(text: string, type: DatasetVariable["type"] = "numeric"): MissingCode[] {
  if (type !== "numeric") return literalCodes(text, type);
  const codes: MissingCode[] = [];
  for (const part of text.split(",")) {
    const token = part.trim();
    if (!token) continue;
    const range = RANGE.exec(token);
    if (range) {
      const low = typedNumber(range[1]);
      const high = typedNumber(range[2]);
      if (typeof low !== "number" || typeof high !== "number") {
        throw new Error(`Cannot enter range ${token} exactly. Enter individual missing codes instead.`);
      }
      if (low > high) throw new Error(`range ${token} runs backwards`);
      codes.push({ low, high });
    } else {
      codes.push(typedNumber(token));
    }
  }
  return codes;
}

export function matchesMissingCode(value: unknown, codes: MissingCode[]): boolean {
  if (value === null || value === undefined) return false;
  return codes.some((code) => {
    if (typeof code === "object") {
      return typeof value === "number" && value >= code.low && value <= code.high;
    }
    return String(value) === String(code);
  });
}

/** The label for a stored value, matching "2" to 2 and 2.0 as the server does. */
export function valueLabelFor(value: unknown, labels: Record<string, string>): string | undefined {
  if (value === null || value === undefined) return undefined;
  return Object.prototype.hasOwnProperty.call(labels, String(value)) ? labels[String(value)] : undefined;
}
