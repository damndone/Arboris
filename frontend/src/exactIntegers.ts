const LONG_INTEGER = /^-?\d{16,}$/;
const LONG_INTEGER_CELL = /[:[,]\s*-?\d{16,}\s*[,\]}]/;
const STRING_OR_NUMBER = /"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g;

/** A whole number JavaScript would round, such as a 19-digit identifier. */
export function roundsInBrowser(text: string): boolean {
  return /^[+-]?\d+$/.test(text) && !Number.isSafeInteger(Number(text));
}

/** JSON with every whole number JavaScript would round kept as its digits. */
export function parseExactJson(text: string): unknown {
  return JSON.parse(
    LONG_INTEGER_CELL.test(text)
      ? text.replace(STRING_OR_NUMBER, (part) => (LONG_INTEGER.test(part) && roundsInBrowser(part) ? `"${part}"` : part))
      : text,
  );
}

export function summaryValue(value: unknown): string | number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  return typeof value === "string" && /^-?\d+(?:\.\d+)?$/.test(value) && Number.isFinite(Number(value)) ? value : null;
}

function decimal(text: string) {
  const parts = /^([+-]?)(\d+(?:\.\d*)?|\.\d+)(?:[eE]([+-]?\d+))?$/.exec(text);
  if (!parts) return null;
  const [whole, fraction = ""] = parts[2].split(".");
  const digits = (whole + fraction).replace(/^0+/, "");
  let place = digits.length;
  while (place && digits[place - 1] === "0") place -= 1;
  const significant = digits.slice(0, place);
  const power = Number(parts[3] ?? 0) - fraction.length + (digits.length - significant.length);
  return { sign: parts[1] === "-" ? "-" : "", significant, power };
}

export function typedNumber(text: string): number | string {
  const raw = text.trim();
  const input = decimal(raw);
  if (!input) return text;
  const { sign, significant, power } = input;
  if (!significant) return 0;
  const number = Number(raw);
  if (Number.isFinite(number) && number !== 0) {
    if (power >= 0 && significant.length + power <= 309) {
      return Number.isSafeInteger(number) ? number : sign + significant + "0".repeat(power);
    }
    const stored = decimal(String(number));
    if (stored?.significant === significant && stored.power === power) return number;
  }
  throw new Error("Cannot represent this number exactly. Rescale the values or use a text column.");
}

export function columnValue(text: string, column: string, type: string): string | number | boolean {
  if (!text.trim()) throw new Error(`give a value for ${column}`);
  if (type === "boolean") {
    if (/^(true|1)$/i.test(text.trim())) return true;
    if (/^(false|0)$/i.test(text.trim())) return false;
    throw new Error(`${column}: use True or False.`);
  }
  if (type !== "numeric") return text;
  try {
    const value = typedNumber(text);
    if (typeof value === "number" || roundsInBrowser(value)) return value;
  } catch (error) {
    throw new Error(`${column}: ${String(error instanceof Error ? error.message : error)}`);
  }
  throw new Error(`${column}: enter a decimal number or use a text column.`);
}
