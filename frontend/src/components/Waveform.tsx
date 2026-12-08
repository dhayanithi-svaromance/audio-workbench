import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { WaveformPeaks } from "../api";
import { decimalsForDuration, formatTime } from "../format";
import {
  bucketRange,
  clamp,
  contentX,
  followPlayhead,
  normalizeSelection,
  panView,
  pinchView,
  pointerTime,
  rangeExtrema,
  revealTime,
  timeTicks,
  timeToX,
  wheelPanSeconds,
  wheelZoomFactor,
  xToTime,
  zoomAnchor,
  zoomView,
  type Selection,
  type View,
} from "../timeline";
import type { Player } from "../usePlayer";

/** A new view, or a function from the latest view to the next one (never a stale copy). */
export type ViewUpdate = View | ((view: View) => View);

interface Props {
  peaks: WaveformPeaks;
  duration: number;
  view: View;
  /** The selection to draw: the committed one, or the one being dragged. */
  selection: Selection | null;
  player: Player;
  /** A finished selection (or null to clear it). */
  onSelect: (selection: Selection | null) => void;
  /**
   * The selection while a drag is in progress; `undefined` ends the preview without
   * changing anything (the drag was cancelled, for example by a page scroll).
   */
  onSelectionPreview: (selection: Selection | null | undefined) => void;
  onViewChange: (update: ViewUpdate) => void;
}

const AXIS_HEIGHT = 24;
const TICK_SPACING_PX = 96;
const DRAG_THRESHOLD_PX = 3;
/** A finger wobbles more than a mouse, and the first few pixels may be the start of a page scroll. */
const TOUCH_DRAG_THRESHOLD_PX = 10;

interface Theme {
  font: string;
  background: string;
  fill: string;
  zero: string;
  lane: string;
  grid: string;
  axisText: string;
  cursor: string;
  selection: string;
  selectionEdge: string;
}

function readTheme(element: Element): Theme {
  const css = getComputedStyle(element);
  const color = (name: string) => css.getPropertyValue(name).trim();
  return {
    font: `11px ${css.fontFamily}`,
    background: color("--bg"),
    fill: color("--wave-fill"),
    zero: color("--wave-zero"),
    lane: color("--wave-lane"),
    grid: color("--wave-grid"),
    axisText: color("--wave-axis-text"),
    cursor: color("--wave-cursor"),
    selection: color("--wave-selection"),
    selectionEdge: color("--wave-selection-edge"),
  };
}

function laneHeight(channels: number): number {
  if (channels <= 2) return 112;
  return channels <= 4 ? 80 : 56;
}

function channelLabel(index: number, channels: number): string {
  if (channels === 1) return "Mono";
  if (channels === 2) return index === 0 ? "L" : "R";
  return `Ch ${index + 1}`;
}

/** Changes whenever the OS colour scheme flips, so canvases repaint in the new palette. */
function useColourSchemeKey(): number {
  const [key, setKey] = useState(0);
  useEffect(() => {
    const query = window.matchMedia("(prefers-color-scheme: dark)");
    const bump = () => setKey((k) => k + 1);
    query.addEventListener("change", bump);
    return () => query.removeEventListener("change", bump);
  }, []);
  return key;
}

function useDevicePixelRatio(): number {
  const [dpr, setDpr] = useState(() => window.devicePixelRatio || 1);
  useEffect(() => {
    const query = window.matchMedia(`(resolution: ${dpr}dppx)`);
    const update = () => setDpr(window.devicePixelRatio || 1);
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, [dpr]);
  return dpr;
}

/** Size a canvas's backing store for `width` x `height` CSS pixels; returns a context scaled to CSS pixels. */
function prepareCanvas(canvas: HTMLCanvasElement, width: number, height: number, dpr: number): CanvasRenderingContext2D | null {
  const pixelWidth = Math.max(1, Math.round(width * dpr));
  const pixelHeight = Math.max(1, Math.round(height * dpr));
  // Assigning width/height reallocates and clears the canvas: only do it when the size really changed.
  if (canvas.width !== pixelWidth) canvas.width = pixelWidth;
  if (canvas.height !== pixelHeight) canvas.height = pixelHeight;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  ctx.setTransform(pixelWidth / width, 0, 0, pixelHeight / height, 0, 0);
  ctx.clearRect(0, 0, width, height);
  return ctx;
}

/**
 * The waveform is two stacked canvases. The lower one holds everything that only
 * changes with the view, the size or the theme (axis, lanes, sample columns) and is
 * drawn once per such change. The upper one holds the selection and the playhead
 * and is the only thing redrawn while audio plays.
 */
export function Waveform({ peaks, duration, view, selection, player, onSelect, onSelectionPreview, onViewChange }: Props) {
  const frameRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const overlayRef = useRef<HTMLCanvasElement>(null);
  const [width, setWidth] = useState(0);
  const [theme, setTheme] = useState<Theme | null>(null);
  const [ariaTime, setAriaTime] = useState(() => player.getTime());
  const colourScheme = useColourSchemeKey();
  const dpr = useDevicePixelRatio();
  const lane = laneHeight(peaks.channels);
  const height = AXIS_HEIGHT + lane * peaks.channels;

  // Latest values for listeners that are registered once.
  const live = useRef({ view, duration, width, selection, theme, height, dpr, playing: player.playing });
  live.current = { view, duration, width, selection, theme, height, dpr, playing: player.playing };

  useLayoutEffect(() => {
    const frame = frameRef.current;
    if (!frame) return;
    const observer = new ResizeObserver(([entry]) => {
      // Whole CSS pixels, so drawing, the canvas's CSS size and pointer maths all use one width.
      const next = entry ? Math.floor(entry.contentRect.width) : 0;
      // A hidden view reports 0: keep the last drawing so it is there when the view returns.
      if (next > 0) setWidth(next);
    });
    observer.observe(frame);
    return () => observer.disconnect();
  }, []);

  useLayoutEffect(() => {
    if (canvasRef.current) setTheme(readTheme(canvasRef.current));
  }, [colourScheme]);

  // ----------------------------------------------------------- static drawing
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !theme || width <= 0) return;
    const ctx = prepareCanvas(canvas, width, height, dpr);
    if (!ctx) return;

    // Time axis: labels carry as many decimals as the tick spacing needs, so each is exact and distinct.
    ctx.font = theme.font;
    ctx.textBaseline = "middle";
    const ticks = timeTicks(view, Math.max(2, Math.floor(width / TICK_SPACING_PX)));
    ctx.fillStyle = theme.axisText;
    ctx.strokeStyle = theme.grid;
    ctx.lineWidth = 1;
    for (const t of ticks.times) {
      const x = Math.round(timeToX(t, view, width)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(x, AXIS_HEIGHT - 5);
      ctx.lineTo(x, height);
      ctx.stroke();
      const label = formatTime(t, ticks.decimals);
      if (x + 4 + ctx.measureText(label).width <= width - 2) ctx.fillText(label, x + 4, AXIS_HEIGHT / 2);
    }

    // One lane per channel: true min/max of the samples under each pixel column
    for (let c = 0; c < peaks.channels; c++) {
      const data = peaks.peaks[c];
      if (!data) continue;
      const top = AXIS_HEIGHT + c * lane;
      const mid = top + lane / 2;
      const amp = lane / 2 - 6;

      ctx.strokeStyle = theme.zero;
      ctx.beginPath();
      ctx.moveTo(0, Math.round(mid) + 0.5);
      ctx.lineTo(width, Math.round(mid) + 0.5);
      ctx.stroke();
      if (c > 0) {
        ctx.strokeStyle = theme.lane;
        ctx.beginPath();
        ctx.moveTo(0, top + 0.5);
        ctx.lineTo(width, top + 0.5);
        ctx.stroke();
      }

      ctx.fillStyle = theme.fill;
      for (let x = 0; x < width; x++) {
        const t0 = xToTime(x, view, width);
        const t1 = xToTime(x + 1, view, width);
        if (t1 <= 0 || t0 >= duration) continue;
        const [first, last] = bucketRange(t0, t1, peaks.sample_rate_hz, peaks.samples_per_bucket, peaks.bucket_count);
        const ext = rangeExtrema(data.min, data.max, first, last);
        if (!ext) continue;
        const yTop = mid - clamp(ext.max, -1, 1) * amp;
        const yBottom = mid - clamp(ext.min, -1, 1) * amp;
        ctx.fillRect(x, yTop, 1, Math.max(1, yBottom - yTop));
      }

      ctx.fillStyle = theme.axisText;
      ctx.fillText(channelLabel(c, peaks.channels), 6, top + 12);
    }
  }, [peaks, duration, view, width, height, lane, theme, dpr]);

  // ---------------------------------------------- overlay: selection + playhead
  const drawOverlay = useCallback(() => {
    const canvas = overlayRef.current;
    const { view: v, width: w, height: h, selection: sel, theme: colours, dpr: ratio } = live.current;
    if (!canvas || !colours || w <= 0) return;
    const ctx = prepareCanvas(canvas, w, h, ratio);
    if (!ctx) return;

    if (sel) {
      const x0 = clamp(timeToX(sel.start, v, w), 0, w);
      const x1 = clamp(timeToX(sel.end, v, w), 0, w);
      if (x1 > x0) {
        ctx.fillStyle = colours.selection;
        ctx.fillRect(x0, AXIS_HEIGHT, x1 - x0, h - AXIS_HEIGHT);
        ctx.fillStyle = colours.selectionEdge;
        ctx.fillRect(x0, AXIS_HEIGHT, 1, h - AXIS_HEIGHT);
        ctx.fillRect(x1 - 1, AXIS_HEIGHT, 1, h - AXIS_HEIGHT);
      }
    }

    const px = timeToX(player.getTime(), v, w);
    if (px >= 0 && px <= w) {
      const x = Math.round(px);
      // A background-coloured line on each side keeps the playhead visible over a dense waveform.
      ctx.fillStyle = colours.background;
      ctx.fillRect(x - 2, 0, 4, h);
      ctx.fillStyle = colours.cursor;
      ctx.fillRect(x - 1, 0, 2, h);
    }
  }, [player]);

  useEffect(drawOverlay, [drawOverlay, view, selection, width, height, theme, dpr]);

  // Playhead movement: redraw the overlay only and keep the view following. The
  // slider's accessible value is not touched while audio plays (a screen reader would
  // talk over the audio being inspected); it is updated when playback stops and
  // whenever the user moves the playhead.
  useEffect(() => {
    let previous = player.getTime();
    return player.subscribe((time) => {
      const { view: v, duration: d, playing } = live.current;
      if (playing) {
        const next = followPlayhead(v, previous, time, d);
        if (next !== v) onViewChange(next);
      } else {
        setAriaTime(time);
      }
      previous = time;
      drawOverlay();
    });
  }, [player, drawOverlay, onViewChange]);

  useEffect(() => {
    if (!player.playing) setAriaTime(player.getTime());
  }, [player, player.playing]);

  /** A seek the user asked for: always reflected in the slider's value, even during playback. */
  const seek = useCallback(
    (time: number) => {
      player.seek(time);
      setAriaTime(time);
    },
    [player],
  );

  // -------------------------------------------------------------- interaction
  const xAt = useCallback((clientX: number) => {
    const canvas = canvasRef.current;
    if (!canvas) return 0;
    return contentX(clientX, canvas.getBoundingClientRect().left, canvas.clientLeft);
  }, []);
  const timeAt = useCallback(
    (clientX: number) => pointerTime(xAt(clientX), live.current.view, live.current.width, live.current.duration),
    [xAt],
  );

  const pointers = useRef(new Map<number, number>());
  const drag = useRef<{ pointerId: number; startX: number; startTime: number; moved: boolean; slop: number } | null>(null);
  const pinch = useRef<{ ids: [number, number]; startView: View; startXs: [number, number] } | null>(null);

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    pointers.current.set(e.pointerId, xAt(e.clientX));
    if (e.pointerType === "touch" && pointers.current.size === 2) {
      // A second finger turns the gesture into pan/zoom; whatever the first finger had begun is dropped.
      if (drag.current?.moved) onSelectionPreview(undefined);
      drag.current = null;
      const [a, b] = [...pointers.current.entries()] as [[number, number], [number, number]];
      pinch.current = { ids: [a[0], b[0]], startView: live.current.view, startXs: [a[1], b[1]] };
      return;
    }
    if (pointers.current.size > 1) return;
    drag.current = {
      pointerId: e.pointerId,
      startX: e.clientX,
      startTime: timeAt(e.clientX),
      moved: false,
      slop: e.pointerType === "touch" ? TOUCH_DRAG_THRESHOLD_PX : DRAG_THRESHOLD_PX,
    };
  };

  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (pointers.current.has(e.pointerId)) pointers.current.set(e.pointerId, xAt(e.clientX));
    const p = pinch.current;
    if (p) {
      const x0 = pointers.current.get(p.ids[0]);
      const x1 = pointers.current.get(p.ids[1]);
      if (x0 !== undefined && x1 !== undefined) {
        onViewChange(pinchView(p.startView, p.startXs, [x0, x1], live.current.width, live.current.duration));
      }
      return;
    }
    const d = drag.current;
    if (!d || d.pointerId !== e.pointerId) return;
    if (!d.moved && Math.abs(e.clientX - d.startX) < d.slop) return;
    d.moved = true;
    onSelectionPreview(normalizeSelection(d.startTime, timeAt(e.clientX), live.current.duration));
  };

  const onPointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    pointers.current.delete(e.pointerId);
    if (pinch.current) {
      // The gesture ends when either finger lifts; the other finger must not seek or select.
      if (pointers.current.size === 0) pinch.current = null;
      return;
    }
    const d = drag.current;
    if (!d || d.pointerId !== e.pointerId) return;
    drag.current = null;
    if (d.moved) {
      // Only now does the selection take effect (and only now can it confine playback).
      onSelect(normalizeSelection(d.startTime, timeAt(e.clientX), live.current.duration));
      onSelectionPreview(undefined);
    } else {
      seek(timeAt(e.clientX));
    }
  };

  const onPointerCancel = (e: React.PointerEvent<HTMLCanvasElement>) => {
    // The browser took the gesture over (usually to scroll the page): leave the selection as it was.
    pointers.current.delete(e.pointerId);
    if (pointers.current.size === 0) pinch.current = null;
    if (drag.current?.pointerId === e.pointerId) {
      if (drag.current.moved) onSelectionPreview(undefined);
      drag.current = null;
    }
  };

  // Ctrl/⌘ + wheel zooms around the pointer; horizontal wheel pans. A plain vertical
  // wheel is left alone so the page still scrolls. Needs a non-passive listener.
  // Updates are functions of the latest view, so a burst of events adds up.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e: WheelEvent) => {
      const { duration: d, width: w } = live.current;
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        const x = xAt(e.clientX);
        const factor = wheelZoomFactor(e.deltaY, e.deltaMode);
        onViewChange((v) => zoomView(v, factor, pointerTime(x, v, w, d), d));
      } else if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) {
        e.preventDefault();
        const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
        onViewChange((v) => panView(v, wheelPanSeconds(delta, e.deltaMode, w, v), d));
      }
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, [onViewChange, xAt]);

  const onKeyDown = (e: React.KeyboardEvent<HTMLCanvasElement>) => {
    // Leave browser and system shortcuts alone (Ctrl +/- page zoom, Alt + Left to go back, ...).
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const span = view.end - view.start;
    const step = (span / 50) * (e.shiftKey ? 5 : 1);
    const page = span / 5;
    const seekTo = (time: number) => {
      const target = clamp(time, 0, duration);
      seek(target);
      onViewChange((v) => revealTime(v, target, duration));
    };
    const zoom = (factor: number) => onViewChange((v) => zoomView(v, factor, zoomAnchor(v, player.getTime()), duration));
    const now = player.getTime();
    const handlers: Record<string, () => void> = {
      ArrowLeft: () => seekTo(now - step),
      ArrowDown: () => seekTo(now - step),
      ArrowRight: () => seekTo(now + step),
      ArrowUp: () => seekTo(now + step),
      PageDown: () => seekTo(now - page),
      PageUp: () => seekTo(now + page),
      Home: () => seekTo(0),
      End: () => seekTo(duration),
      " ": player.toggle,
      Enter: player.toggle,
      "+": () => zoom(1.5),
      "=": () => zoom(1.5),
      "-": () => zoom(1 / 1.5),
      Escape: () => onSelect(null),
    };
    const handler = handlers[e.key];
    if (handler) {
      e.preventDefault();
      handler();
    }
  };

  // A file shorter than 10 ms needs more decimals for its positions to be told apart.
  const timeDecimals = decimalsForDuration(duration);
  return (
    <div ref={frameRef} className="waveform-frame" style={{ height: height + 2 }}>
      <canvas
        ref={canvasRef}
        className="waveform"
        style={{ width, height }}
        tabIndex={0}
        role="slider"
        aria-label="Waveform and playhead. Arrow keys move the playhead, Page Up and Page Down move it further, Home and End jump to the start and end, Space plays or pauses, plus and minus zoom, Escape clears the selection."
        aria-valuemin={0}
        aria-valuemax={Number(duration.toFixed(timeDecimals))}
        aria-valuenow={Number(clamp(ariaTime, 0, duration).toFixed(timeDecimals))}
        aria-valuetext={`${formatTime(clamp(ariaTime, 0, duration), timeDecimals)} of ${formatTime(duration, timeDecimals)}`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
        onDoubleClick={() => onSelect(null)}
        onKeyDown={onKeyDown}
      />
      <canvas ref={overlayRef} className="waveform-overlay" style={{ width, height }} aria-hidden="true" />
    </div>
  );
}
