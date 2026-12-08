/**
 * Test helper: read the stylesheet as rules, without a browser, so that what the
 * CSS promises (contrast of a field edge, what is hidden on a narrow screen) can be
 * checked by the test suite. It understands plain rules and one level of @media.
 */

export interface CssRule {
  /** The @media condition the rule sits in, or null for a top-level rule. */
  media: string | null;
  selectors: string[];
  declarations: Record<string, string>;
}

function declarationsOf(body: string): Record<string, string> {
  const declarations: Record<string, string> = {};
  for (const part of body.split(";")) {
    const colon = part.indexOf(":");
    if (colon < 0) continue;
    declarations[part.slice(0, colon).trim()] = part.slice(colon + 1).trim();
  }
  return declarations;
}

export function parseCss(css: string, media: string | null = null): CssRule[] {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const rules: CssRule[] = [];
  let position = 0;
  while (position < text.length) {
    const open = text.indexOf("{", position);
    if (open < 0) break;
    let depth = 1;
    let close = open + 1;
    while (close < text.length && depth > 0) {
      if (text[close] === "{") depth++;
      else if (text[close] === "}") depth--;
      close++;
    }
    const prelude = text.slice(position, open).trim();
    const body = text.slice(open + 1, close - 1);
    if (prelude.startsWith("@media")) rules.push(...parseCss(body, prelude.slice("@media".length).trim()));
    else rules.push({ media, selectors: prelude.split(",").map((s) => s.trim()), declarations: declarationsOf(body) });
    position = close;
  }
  return rules;
}

/** Custom properties in force for a colour scheme: those of :root, then those of the scheme's @media block. */
export function customProperties(rules: CssRule[], scheme: "light" | "dark"): Record<string, string> {
  const properties: Record<string, string> = {};
  const applies = (rule: CssRule) =>
    rule.selectors.includes(":root") &&
    (rule.media === null || (scheme === "dark" && rule.media.replace(/\s+/g, "") === "(prefers-color-scheme:dark)"));
  for (const rule of rules.filter(applies)) {
    for (const [name, value] of Object.entries(rule.declarations)) if (name.startsWith("--")) properties[name] = value;
  }
  return properties;
}

function channel(value: number): number {
  const c = value / 255;
  return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function luminance(hex: string): number {
  const match = /^#([0-9a-f]{6})$/i.exec(hex.trim());
  if (!match?.[1]) throw new Error(`not a six-digit hex colour: ${hex}`);
  const n = parseInt(match[1], 16);
  return 0.2126 * channel((n >> 16) & 255) + 0.7152 * channel((n >> 8) & 255) + 0.0722 * channel(n & 255);
}

/** WCAG 2 contrast ratio of two opaque colours, from 1 (none) to 21. */
export function contrastRatio(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}
