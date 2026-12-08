/**
 * The exported technical report: a JSON array of result envelopes, each exactly as
 * the service returned it (see docs/result-schema.md). Nothing is added to or
 * removed from an envelope, so every element matches the type it declares.
 */

/** The envelopes to export: header inspection first, then the decode check when it produced a result. */
export function technicalReportExport<A, B>(technical: A, decodeCheck: B | null): (A | B)[] {
  return decodeCheck === null ? [technical] : [technical, decodeCheck];
}

const NUMBER_ARRAY = /\[\s*(-?\d[\d.eE+-]*(?:,\s*-?\d[\d.eE+-]*)*)\s*\]/g;

/** Indented JSON with arrays of numbers kept on one line (peak arrays have thousands of values). */
export function toReportJson(value: unknown): string {
  return JSON.stringify(value, null, 2).replace(NUMBER_ARRAY, (_match, inner: string) => `[${inner.replace(/\s+/g, " ")}]`);
}
