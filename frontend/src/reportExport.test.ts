import { describe, expect, it } from "vitest";
import { technicalReportExport, toReportJson } from "./reportExport";

const technical = {
  schema_version: "1.0",
  generator: { name: "audio-workbench", version: "0.1.0" },
  source: { file_id: "abc", file_name: "take [1].wav" },
  analysis: { type: "technical_probe", results: { size_bytes: 44, tags: {} }, warnings: [], errors: [] },
};
const decode = {
  schema_version: "1.0",
  generator: { name: "audio-workbench", version: "0.1.0" },
  source: { file_id: "abc", file_name: "take [1].wav" },
  analysis: {
    type: "waveform_peaks",
    results: { decoded_frames: 4, peaks: [{ min: [-0.5, -1, 0, -1e-7], max: [0.5, 1, 0, 0.25] }] },
    warnings: [],
    errors: [],
  },
};

describe("exported technical report", () => {
  it("is a list of unmodified envelopes: no extra top-level keys, peaks left in place", () => {
    const exported = technicalReportExport(technical, decode);
    expect(exported).toEqual([technical, decode]);
    expect(exported[0]).toBe(technical);
    expect(Object.keys(exported[0] as object)).toEqual(["schema_version", "generator", "source", "analysis"]);
    expect(exported[1]).toBe(decode);
  });

  it("holds only the header inspection when the decode produced no result", () => {
    expect(technicalReportExport(technical, null)).toEqual([technical]);
  });

  it("serialises to JSON that reads back identically", () => {
    const exported = technicalReportExport(technical, decode);
    expect(JSON.parse(toReportJson(exported))).toEqual(exported);
  });

  it("keeps each peak array on one line and leaves other text alone", () => {
    const text = toReportJson(technicalReportExport(technical, decode));
    expect(text).toContain('"min": [-0.5, -1, 0, -1e-7]');
    expect(text).toContain('"max": [0.5, 1, 0, 0.25]');
    expect(text).toContain('"file_name": "take [1].wav"');
    expect(text.split("\n").length).toBeLessThan(60);
  });

  it("never changes text, even text that looks like a list of numbers", () => {
    const tricky = {
      ...technical,
      source: { file_id: "abc", file_name: "take [1,  2].wav" },
      analysis: {
        ...technical.analysis,
        results: { size_bytes: 44, tags: { title: "Mix [ 3 ]", comment: "[ 7 ]\n[1,\t2]", "key [ 1,  2 ]": "[-1e5 ,  2.5]" } },
      },
    };
    const text = toReportJson([tricky, decode]);
    expect(JSON.parse(text)).toEqual([tricky, decode]);
    expect(text).toContain('"file_name": "take [1,  2].wav"');
    expect(text).toContain('"title": "Mix [ 3 ]"');
  });

  it("matches JSON.stringify wherever there is no list of numbers", () => {
    const value = {
      text: "a [1,  2] b",
      nothing: null,
      flag: true,
      number: -1.5e-7,
      missing: undefined,
      emptyList: [],
      emptyObject: {},
      mixed: [1, "two", null, [3, "x"], { deep: [{ deeper: "[ 4 ]" }] }],
      nested: { list: ["[1, 2]", "[ 3 ]"] },
    };
    expect(toReportJson(value)).toBe(JSON.stringify(value, null, 2));
    expect(toReportJson("[1,  2]")).toBe('"[1,  2]"');
    expect(toReportJson(null)).toBe("null");
  });

  it("writes a number JSON cannot hold as null, as JSON.stringify does", () => {
    expect(toReportJson({ peaks: [1, NaN, Infinity] })).toBe('{\n  "peaks": [1, null, null]\n}');
    expect(JSON.parse(toReportJson({ peaks: [1, NaN] }))).toEqual(JSON.parse(JSON.stringify({ peaks: [1, NaN] })));
  });
});
