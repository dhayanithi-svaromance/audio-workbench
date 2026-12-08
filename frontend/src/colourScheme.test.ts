import { describe, expect, it, vi } from "vitest";
import { watchColourScheme, type MediaQueryLike } from "./colourScheme";

function fakeMatchMedia() {
  const listeners = new Set<() => void>();
  const asked: string[] = [];
  const query: MediaQueryLike = {
    addEventListener: (_type, listener) => void listeners.add(listener),
    removeEventListener: (_type, listener) => void listeners.delete(listener),
  };
  return {
    asked,
    listeners,
    matchMedia: (text: string) => {
      asked.push(text);
      return query;
    },
    flip: () => listeners.forEach((listener) => listener()),
  };
}

describe("colour scheme changes", () => {
  it("tells the canvas every time the system switches between light and dark", () => {
    // The reported case: the waveform kept the old theme's colours until something else redrew it.
    const media = fakeMatchMedia();
    const repaint = vi.fn();
    watchColourScheme(media.matchMedia, repaint);
    expect(media.asked).toEqual(["(prefers-color-scheme: dark)"]);
    expect(repaint).not.toHaveBeenCalled();
    media.flip();
    media.flip();
    expect(repaint).toHaveBeenCalledTimes(2);
  });

  it("stops watching when asked", () => {
    const media = fakeMatchMedia();
    const repaint = vi.fn();
    const stop = watchColourScheme(media.matchMedia, repaint);
    stop();
    media.flip();
    expect(repaint).not.toHaveBeenCalled();
    expect(media.listeners.size).toBe(0);
  });
});
