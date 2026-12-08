/**
 * The exported technical report: a JSON array of result envelopes, each exactly as
 * the service returned it (see docs/result-schema.md). Nothing is added to or
 * removed from an envelope, so every element matches the type it declares.
 */

/** The envelopes to export: header inspection first, then the decode check when it produced a result. */
export function technicalReportExport<A, B>(technical: A, decodeCheck: B | null): (A | B)[] {
  return decodeCheck === null ? [technical] : [technical, decodeCheck];
}

/** A value JSON can hold; anything else (undefined, a function) is left out of objects, as JSON.stringify does. */
function isWritable(value: unknown): boolean {
  return value !== undefined && typeof value !== "function" && typeof value !== "symbol";
}

function write(value: unknown, indent: string): string {
  if (Array.isArray(value)) {
    if (value.length === 0) return "[]";
    // Only a real array holding nothing but numbers is put on one line. Text is
    // never inspected, so a file name or tag that looks like a list is left alone.
    if (value.every((item) => typeof item === "number")) return `[${value.map((item) => JSON.stringify(item)).join(", ")}]`;
    const inner = `${indent}  `;
    return `[\n${value.map((item) => inner + (isWritable(item) ? write(item, inner) : "null")).join(",\n")}\n${indent}]`;
  }
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value).filter(([, item]) => isWritable(item));
    if (entries.length === 0) return "{}";
    const inner = `${indent}  `;
    return `{\n${entries.map(([key, item]) => `${inner}${JSON.stringify(key)}: ${write(item, inner)}`).join(",\n")}\n${indent}}`;
  }
  return JSON.stringify(value) ?? "null";
}

/**
 * Indented JSON, exactly what JSON.stringify(value, null, 2) gives, except that an
 * array of numbers is kept on one line (peak arrays have thousands of values). The
 * value is written structurally; the finished text is never edited, so every string
 * in it reads back exactly as it went in.
 */
export function toReportJson(value: unknown): string {
  return write(value, "");
}
