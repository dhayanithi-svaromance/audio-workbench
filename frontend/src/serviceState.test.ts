import { describe, expect, it } from "vitest";
import type { Health } from "./api";
import { serviceAnswered, serviceUnreachable, type ServiceState } from "./serviceState";

const health: Health = {
  status: "ok",
  version: "0.1.0",
  schema_version: "1",
  tools: { ffmpeg: "7.1", ffprobe: "7.1" },
  max_upload_bytes: 1024,
  processing: "local",
};

describe("serviceAnswered", () => {
  it("moves from checking or down to ok with the answer", () => {
    expect(serviceAnswered({ status: "checking" }, health)).toEqual({ status: "ok", health });
    expect(serviceAnswered({ status: "down" }, health)).toEqual({ status: "ok", health });
  });

  it("keeps the same state object when the answer has not changed", () => {
    const current: ServiceState = { status: "ok", health };
    expect(serviceAnswered(current, { ...health, tools: { ...health.tools } })).toBe(current);
  });

  it("takes a changed answer, for example after the service was restarted with other tools", () => {
    const current: ServiceState = { status: "ok", health };
    const next = serviceAnswered(current, { ...health, tools: { ffmpeg: "8.0", ffprobe: "8.0" } });
    expect(next).not.toBe(current);
    expect(next).toEqual({ status: "ok", health: { ...health, tools: { ffmpeg: "8.0", ffprobe: "8.0" } } });
  });
});

describe("serviceUnreachable", () => {
  it("marks the service as down", () => {
    expect(serviceUnreachable({ status: "ok", health })).toEqual({ status: "down" });
    expect(serviceUnreachable({ status: "checking" })).toEqual({ status: "down" });
  });

  it("keeps the same state object while the service stays down", () => {
    const current: ServiceState = { status: "down" };
    expect(serviceUnreachable(current)).toBe(current);
  });
});
