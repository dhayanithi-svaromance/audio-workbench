import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { elements, fire, named } from "../testing/elements";
import type { View } from "../timeline";
import type { Player } from "../usePlayer";
import { Transport } from "./Transport";
import type { ViewUpdate } from "./Waveform";

function player(overrides: Partial<Player> = {}): Player {
  return { status: "ready", playing: false, getTime: () => 0, subscribe: () => () => undefined, toggle: vi.fn(), seek: vi.fn(), ...overrides };
}

type TransportProps = Parameters<typeof Transport>[0];

function props(overrides: Partial<TransportProps> = {}) {
  const onLoopChange = vi.fn<(loop: boolean) => void>();
  const onViewChange = vi.fn<(update: ViewUpdate) => void>();
  const all: TransportProps = {
    player: player(),
    duration: 20,
    view: { start: 0, end: 20 },
    selection: null,
    loop: false,
    onLoopChange,
    onViewChange,
    ...overrides,
  };
  return { ...all, onLoopChange, onViewChange };
}

const html = (overrides: Partial<TransportProps> = {}) => renderToStaticMarkup(createElement(Transport, props(overrides)));
const apply = (update: ViewUpdate | undefined, view: View): View => {
  if (typeof update !== "function") throw new Error("expected a function of the latest view");
  return update(view);
};

describe("the playback clock", () => {
  it("is a timer that screen readers are not asked to announce", () => {
    // The reported case: the clock was a polite live region rewritten on every animation frame.
    const markup = html();
    expect(markup).toMatch(/<span class="clock"[^>]*role="timer"/);
    expect(markup).toMatch(/<span class="clock"[^>]*aria-live="off"/);
    expect(markup).not.toContain('aria-live="polite"');
    expect(markup).not.toContain('aria-live="assertive"');
    expect(markup).not.toContain('role="status"');
    expect(markup).not.toContain("<output");
  });

  it("shows the length of the file, with more decimals for a file shorter than 10 ms", () => {
    expect(html()).toContain("/ 0:20.000</span>");
    expect(html({ duration: 1 / 44100, view: { start: 0, end: 1 / 44100 } })).toContain("/ 0:00.0000227</span>");
  });
});

describe("the play button", () => {
  it("says what it will do and stays disabled until the audio is ready", () => {
    expect(html()).toMatch(/<button[^>]*class="button button-primary play"[^>]*>Play<\/button>/);
    expect(html({ selection: { start: 1, end: 2 } })).toContain(">Play selection</button>");
    expect(html({ player: player({ playing: true }) })).toContain(">Pause</button>");
    expect(html({ player: player({ status: "loading" }) })).toMatch(/<button[^>]*disabled=""[^>]*>Play<\/button>/);
    expect(html()).not.toMatch(/<button[^>]*disabled=""[^>]*>Play<\/button>/);
    expect(html()).not.toContain("aria-pressed");
  });

  it("toggles the player", () => {
    const p = props();
    fire(named(elements(Transport(p)), "button", "Play"), "onClick");
    expect(p.player.toggle).toHaveBeenCalledTimes(1);
  });
});

describe("view controls", () => {
  it("zoom around the playhead while it is visible", () => {
    const p = props({ player: player({ getTime: () => 5 }) });
    fire(named(elements(Transport(p)), "button", "Zoom in"), "onClick");
    expect(apply(p.onViewChange.mock.calls[0]?.[0], { start: 0, end: 20 })).toEqual({ start: 2.5, end: 12.5 });
  });

  it("zoom around the centre of the view when the playhead is off screen, so the view does not jump to it", () => {
    // The reported case: playhead at 0, view 100..110 of 600 s; Zoom in jumped to the start of the file.
    const p = props({ duration: 600, view: { start: 100, end: 110 }, player: player({ getTime: () => 0 }) });
    const tree = elements(Transport(p));
    fire(named(tree, "button", "Zoom in"), "onClick");
    expect(apply(p.onViewChange.mock.calls[0]?.[0], { start: 100, end: 110 })).toEqual({ start: 102.5, end: 107.5 });
    fire(named(tree, "button", "Zoom out"), "onClick");
    expect(apply(p.onViewChange.mock.calls[1]?.[0], { start: 100, end: 110 })).toEqual({ start: 95, end: 115 });
  });

  it("scroll by half a view, and fit the whole file", () => {
    const p = props({ duration: 600, view: { start: 100, end: 110 } });
    const tree = elements(Transport(p));
    fire(named(tree, "button", "Scroll the view later"), "onClick");
    expect(apply(p.onViewChange.mock.calls[0]?.[0], { start: 100, end: 110 })).toEqual({ start: 105, end: 115 });
    fire(named(tree, "button", "Scroll the view earlier"), "onClick");
    expect(apply(p.onViewChange.mock.calls[1]?.[0], { start: 100, end: 110 })).toEqual({ start: 95, end: 105 });
    fire(named(tree, "button", "Fit"), "onClick");
    expect(p.onViewChange.mock.calls[2]?.[0]).toEqual({ start: 0, end: 600 });
  });

  it("disable what cannot do anything", () => {
    const whole = elements(Transport(props()));
    expect(named(whole, "button", "Scroll the view earlier").props.disabled).toBe(true);
    expect(named(whole, "button", "Scroll the view later").props.disabled).toBe(true);
    expect(named(whole, "button", "Zoom out").props.disabled).toBe(true);
    const zoomed = elements(Transport(props({ view: { start: 5, end: 10 } })));
    expect(named(zoomed, "button", "Scroll the view earlier").props.disabled).toBe(false);
    expect(named(zoomed, "button", "Zoom out").props.disabled).toBe(false);
  });

  it("switch looping from the checkbox", () => {
    const p = props();
    const box = elements(Transport(p)).find((element) => element.type === "input");
    if (!box) throw new Error("no checkbox");
    fire(box, "onChange", { target: { checked: true } });
    expect(p.onLoopChange).toHaveBeenCalledWith(true);
  });
});
