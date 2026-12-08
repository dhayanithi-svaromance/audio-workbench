import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiError, getWaveform, type WaveformPeaks } from "../api";
import { prepareCanvas, useColourSchemeKey, useContentWidth, useDevicePixelRatio } from "../canvas";
import { decimalsForDuration, formatDuration, formatTime } from "../format";
import {
  bucketRange,
  clamp,
  followPlayhead,
  rangeExtrema,
  revealTime,
  timeTicks,
  timeToX,
  xToTime,
  zoomAnchor,
  zoomView,
  type Selection,
  type View,
} from "../timeline";
import type { Player } from "../usePlayer";
import { isDecodeGone } from "../spectrogram";
import { useTimelineGestures, type TimelineLive, type ViewUpdate } from "../useTimelineGestures";
import { chooseWaveform, detailRequest, servesView, type DetailRequest } from "../waveformDetail";
import { waveformKeyAction } from "../waveformKeys";

export type { ViewUpdate };

interface Props {
  fileId: string;
  /** Min/max buckets over the whole file. Finer data for the visible range is fetched as needed. */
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
  /** Told the resolution of the data being drawn, in samples per bucket (1 = individual samples). */
  onResolutionChange?: (samplesPerBucket: number) => void;
  /** The service no longer holds the decoded audio (a zoomed view could not be read). */
  onDecodeGone?: () => void;
}

const AXIS_HEIGHT = 24;
const TICK_SPACING_PX = 96;
/** From this many pixels per sample the samples are joined by a line; from the second, each gets a dot. */
const LINE_PX_PER_SAMPLE = 2;
const DOT_PX_PER_SAMPLE = 8;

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
  /** Marks samples beyond full scale, which the lane cannot show at their true height. */
  over: string;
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
    over: color("--error"),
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

/**
 * Exact min/max data for the visible range when the overview is too coarse for the zoom.
 * One request at a time; while it is in flight only the latest wish is kept. If a request
 * fails the overview stays on screen: coarser, but still the true minimum and maximum.
 */
function useWaveformDetail(
  fileId: string, overview: WaveformPeaks, view: View, width: number, onDecodeGone?: () => void,
): WaveformPeaks | null {
  const [detail, setDetail] = useState<WaveformPeaks | null>(null);
  const onDecodeGoneRef = useRef(onDecodeGone);
  onDecodeGoneRef.current = onDecodeGone;
  const detailRef = useRef(detail);
  detailRef.current = detail;
  const loader = useRef<{ busy: boolean; next: DetailRequest | null; controller: AbortController | null }>({
    busy: false,
    next: null,
    controller: null,
  });
  const load = useRef<(request: DetailRequest) => void>(() => undefined);
  load.current = (request: DetailRequest) => {
    const state = loader.current;
    if (state.busy) {
      state.next = request;
      return;
    }
    const controller = new AbortController();
    state.busy = true;
    state.controller = controller;
    getWaveform(fileId, request, controller.signal)
      .then((envelope) => {
        if (!controller.signal.aborted) setDetail(envelope.analysis.results);
      })
      .catch((err: unknown) => {
        // Otherwise the overview stays on screen; a lost decode is reported so it can be redone.
        if (!controller.signal.aborted && err instanceof ApiError && isDecodeGone(err)) onDecodeGoneRef.current?.();
      })
      .finally(() => {
        if (state.controller !== controller) return; // superseded by a reset
        state.busy = false;
        state.controller = null;
        const next = state.next;
        state.next = null;
        if (next) load.current(next);
      });
  };

  useLayoutEffect(() => {
    const state = loader.current;
    return () => {
      state.controller?.abort();
      state.controller = null;
      state.busy = false;
      state.next = null;
      setDetail(null);
    };
  }, [fileId, overview]);

  useEffect(() => {
    if (width <= 0) return;
    const request = detailRequest(overview, view, width);
    if (!request) return;
    const current = detailRef.current;
    if (current && servesView(current, view, width)) return;
    const frame = requestAnimationFrame(() => load.current(request));
    return () => cancelAnimationFrame(frame);
  }, [fileId, overview, view, width]);

  return detail;
}

/**
 * The waveform is two stacked canvases. The lower one holds everything that only
 * changes with the view, the size or the theme (axis, lanes, sample columns) and is
 * drawn once per such change. The upper one holds the selection and the playhead
 * and is the only thing redrawn while audio plays.
 */
export function Waveform({
  fileId,
  peaks,
  duration,
  view,
  selection,
  player,
  onSelect,
  onSelectionPreview,
  onViewChange,
  onResolutionChange,
  onDecodeGone,
}: Props) {
  const frameRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const overlayRef = useRef<HTMLCanvasElement>(null);
  const width = useContentWidth(frameRef);
  const [theme, setTheme] = useState<Theme | null>(null);
  const [ariaTime, setAriaTime] = useState(() => player.getTime());
  const colourScheme = useColourSchemeKey();
  const dpr = useDevicePixelRatio();
  const lane = laneHeight(peaks.channels);
  const height = AXIS_HEIGHT + lane * peaks.channels;

  // Latest values for listeners that are registered once.
  const live = useRef({ view, duration, width, selection, theme, height, dpr, playing: player.playing });
  live.current = { view, duration, width, selection, theme, height, dpr, playing: player.playing };

  // The data drawn: the overview, or finer buckets for the visible range once they have arrived.
  const detail = useWaveformDetail(fileId, peaks, view, width, onDecodeGone);
  const source = chooseWaveform(peaks, detail, view, Math.max(1, width));
  useEffect(() => {
    onResolutionChange?.(source.samples_per_bucket);
  }, [onResolutionChange, source.samples_per_bucket]);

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

    // One lane per channel. Zoomed out, each pixel column shows the true minimum and maximum
    // of the samples under it. Zoomed in far enough, the samples themselves are drawn.
    const sr = source.sample_rate_hz;
    const pxPerSample = width / Math.max(1e-12, (view.end - view.start) * sr);
    const asSamples = source.samples_per_bucket === 1 && pxPerSample >= LINE_PX_PER_SAMPLE;
    for (let c = 0; c < source.channels; c++) {
      const data = source.peaks[c];
      if (!data) continue;
      const top = AXIS_HEIGHT + c * lane;
      const mid = top + lane / 2;
      const amp = lane / 2 - 6;

      ctx.strokeStyle = theme.zero;
      ctx.lineWidth = 1;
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

      if (asSamples) {
        // Sample n sits at time n / rate. The straight lines only join neighbouring samples;
        // they are not the reconstructed signal between them.
        const n0 = Math.max(source.first_frame, Math.floor(view.start * sr) - 1);
        const n1 = Math.min(source.first_frame + source.bucket_count, Math.ceil(view.end * sr) + 2);
        ctx.strokeStyle = theme.fill;
        ctx.lineWidth = 1.25;
        ctx.beginPath();
        for (let n = n0; n < n1; n++) {
          const value = data.max[n - source.first_frame] as number;
          const x = timeToX(n / sr, view, width);
          const y = mid - clamp(value, -1, 1) * amp;
          if (n === n0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
        for (let n = n0; n < n1; n++) {
          const value = data.max[n - source.first_frame] as number;
          const over = value > 1 || value < -1;
          if (!over && pxPerSample < DOT_PX_PER_SAMPLE) continue;
          const x = timeToX(n / sr, view, width);
          const y = mid - clamp(value, -1, 1) * amp;
          ctx.fillStyle = over ? theme.over : theme.fill;
          ctx.fillRect(x - 1.5, y - 1.5, 3, 3);
        }
      } else {
        ctx.fillStyle = theme.fill;
        const overs: number[] = [];
        for (let x = 0; x < width; x++) {
          const t0 = xToTime(x, view, width);
          const t1 = xToTime(x + 1, view, width);
          if (t1 <= 0 || t0 >= duration) continue;
          const [first, last] = bucketRange(t0, t1, sr, source.samples_per_bucket, source.bucket_count, source.first_frame);
          const ext = rangeExtrema(data.min, data.max, first, last);
          if (!ext) continue;
          const yTop = mid - clamp(ext.max, -1, 1) * amp;
          const yBottom = mid - clamp(ext.min, -1, 1) * amp;
          ctx.fillRect(x, yTop, 1, Math.max(1, yBottom - yTop));
          if (ext.max > 1) overs.push(x, mid - amp - 3);
          if (ext.min < -1) overs.push(x, mid + amp);
        }
        // Samples beyond full scale are drawn at the lane edge and flagged there, never scaled to fit.
        ctx.fillStyle = theme.over;
        for (let i = 0; i < overs.length; i += 2) ctx.fillRect(overs[i] as number, overs[i + 1] as number, 1, 3);
      }

      ctx.fillStyle = theme.axisText;
      ctx.fillText(channelLabel(c, source.channels), 6, top + 12);
    }
  }, [source, duration, view, width, height, lane, theme, dpr]);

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
  const { handlers } = useTimelineGestures(canvasRef, live as React.RefObject<TimelineLive>, {
    onSeek: player.seek,
    onSelect,
    onSelectionPreview,
    onViewChange,
  });

  const onKeyDown = (e: React.KeyboardEvent<HTMLCanvasElement>) => {
    // Which keys do what, and which are left to the browser, is decided in waveformKeys.ts.
    const action = waveformKeyAction(e, view, duration, player.getTime());
    if (!action) return;
    e.preventDefault();
    if (action.kind === "seek") {
      seek(action.time);
      onViewChange((v) => revealTime(v, action.time, duration));
    } else if (action.kind === "toggle") {
      player.toggle();
    } else if (action.kind === "zoom") {
      onViewChange((v) => zoomView(v, action.factor, zoomAnchor(v, player.getTime()), duration));
    } else {
      onSelect(null);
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
        aria-valuetext={`${formatDuration(clamp(ariaTime, 0, duration), duration)} of ${formatDuration(duration)}`}
        {...handlers}
        onDoubleClick={() => onSelect(null)}
        onKeyDown={onKeyDown}
      />
      <canvas ref={overlayRef} className="waveform-overlay" style={{ width, height }} aria-hidden="true" />
    </div>
  );
}
