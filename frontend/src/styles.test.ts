import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { contrastRatio, customProperties, parseCss } from "./testing/css";

const rules = parseCss(readFileSync(new URL("./styles.css", import.meta.url), "utf8"));
const schemes = ["light", "dark"] as const;
const rule = (selector: string, media: string | null = null) =>
  rules.filter((r) => r.media === media && r.selectors.includes(selector));
const narrow = [...new Set(rules.map((r) => r.media).filter((m): m is string => m !== null && m.includes("max-width")))];

describe("the stylesheet reader", () => {
  it("reads rules, media blocks and both colour schemes", () => {
    expect(contrastRatio("#000000", "#ffffff")).toBeCloseTo(21, 5);
    expect(contrastRatio("#777777", "#777777")).toBe(1);
    expect(customProperties(rules, "light")["--bg"]).toBe("#f4f2ee");
    expect(customProperties(rules, "dark")["--bg"]).toBe("#15171a");
    expect(narrow).toContain("(max-width: 820px)");
  });
});

describe("non-text contrast (WCAG 1.4.11, at least 3:1)", () => {
  it("draws the edge of a typed field in a colour that stands out from the field and from the card", () => {
    // The reported case: field borders used --border, about 1.4:1 against the page.
    const field = rule('input[type="number"]').find((r) => "border" in r.declarations);
    expect(field?.declarations.border).toBe("1px solid var(--field-border)");
    expect(field?.declarations.background).toBe("var(--bg)");
    for (const scheme of schemes) {
      const colours = customProperties(rules, scheme);
      const edge = colours["--field-border"] as string;
      expect(contrastRatio(edge, colours["--bg"] as string)).toBeGreaterThanOrEqual(3);
      expect(contrastRatio(edge, colours["--surface"] as string)).toBeGreaterThanOrEqual(3);
      // The ordinary border colour would not do, which is why fields have their own.
      expect(contrastRatio(colours["--border"] as string, colours["--bg"] as string)).toBeLessThan(3);
    }
  });

  it("draws the playhead in a colour that stands out from the background it is outlined with", () => {
    for (const scheme of schemes) {
      const colours = customProperties(rules, scheme);
      expect(contrastRatio(colours["--wave-cursor"] as string, colours["--bg"] as string)).toBeGreaterThanOrEqual(3);
    }
  });
});

describe("sections that are not built yet", () => {
  it("keep the word 'planned' visible at every width; only the phase number is dropped on narrow screens", () => {
    // The reported case: at 820 px and below the marker was hidden, leaving colour as the only cue.
    for (const media of [null, ...narrow]) {
      for (const selector of [".planned", ".section-planned"]) {
        for (const r of rule(selector, media)) {
          expect(r.declarations.display).not.toBe("none");
          expect(r.declarations.visibility).not.toBe("hidden");
          expect(r.declarations["font-size"]).not.toBe("0");
        }
      }
    }
    expect(rule(".planned-phase", "(max-width: 820px)")[0]?.declarations.display).toBe("none");
    expect(rule(".planned-phase")).toEqual([]);
  });
});
