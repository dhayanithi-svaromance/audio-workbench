import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ApiError, getSpectrogramTile, type SpectrogramInfo, type TileQuery } from "../api";
import { prepareCanvas, useContentWidth, useDevicePixelRatio } from "../canvas";
import { formatTime } from "../format";
import {
  buildLut,
  cellAt,
  formatBand,
  formatFrequency,
  formatLevel,
  type FrequencyScale,
  frequencyTicks,
  frequencyToY,
  isDecodeGone,
  isGone,
  magma,
  N_FFT_CHOICES,
  paintTile,
  tileMatches,
  type TileMeta,
  tileRequest,
  yToFrequency,
} from "../spectrogram";
import { clamp, timeToX, type Selection, type View } from "../timeline";
import type { Player } from "../usePlayer";
import { useTimelineGestures, type TimelineLive, type ViewUpdate } from "../useTimelineGestures";

/** What the user chose to compute (needs a job) and how to show it (instant). */
export interface SpectrogramSettings {
  nFft: number;
  /** "max" (loudest channel per cell) or a zero-based channel index as text. */
  channel: string;
  scale: FrequencyScale;
  /** Level drawn in the darkest colour, dBFS. */
  dbMin: number;
  /** Level drawn in the brightest colour, dBFS. */
  dbMax: number;
}

export const DEFAULT_DB_MIN = -120;
export const DEFAULT_DB_MAX = 0;

const HEIGHT = 288;
const HINT = "Point at the spectrogram to read the time, frequency band and level of a cell.";

/** Frequency range shown for a scale: the whole band up to Nyquist (a log axis cannot start at 0 Hz). */
export function displayedBand(scale: FrequencyScale, sampleRate: number): { fmin: number; fmax: number } {
  const nyquist = sampleRate / 2;
  return { fmin: scale === "log" ? Math.min(20, nyquist / 1000) : 0, fmax: nyquist };
}

interface Tile {
  meta: TileMeta;
  data: Uint8Array;
  /** The tile's pixels in the current colours; rebuilt when the level range changes. */
  image: HTMLCanvasElement | null;
  imageLut: Uint8ClampedArray | null;
}

function tileImage(tile: Tile, lut: Uint8ClampedArray): HTMLCanvasElement | null {
  if (tile.image && tile.imageLut === lut) return tile.image;
  const canvas = tile.image ?? document.createElement("canvas");
  canvas.width = tile.meta.columns;
  canvas.height = tile.meta.rows;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const pixels = ctx.createImageData(tile.meta.columns, tile.meta.rows);
  paintTile(tile.data, lut, pixels.data);
  ctx.putImageData(pixels, 0, 0);
  tile.image = canvas;
  tile.imageLut = lut;
  return canvas;
}

/** Diagonal stripes for "no data here yet": deliberately unlike any colour of the level scale. */
function hatch(ctx: CanvasRenderingContext2D): CanvasPattern | string {
  const cell = document.createElement("canvas");
  cell.width = 8;
  cell.height = 8;
  const c = cell.getContext("2d");
  if (!c) return "#2a2d33";
  c.fillStyle = "#23262b";
  c.fillRect(0, 0, 8, 8);
  c.strokeStyle = "#3d424a";
  c.lineWidth = 1;
  c.beginPath();
  c.moveTo(-2, 10);
  c.lineTo(10, -2);
  c.moveTo(-2, 2);
  c.lineTo(2, -2);
  c.moveTo(6, 10);
  c.lineTo(10, 6);
  c.stroke();
  return ctx.createPattern(cell, "repeat") ?? "#2a2d33";
}

interface Props {
  fileId: string;
  info: SpectrogramInfo;
  duration: number;
  view: View;
  /** The selection to draw: the committed one, or the one being dragged. */
  selection: Selection | null;
  player: Player;
  scale: FrequencyScale;
  dbMin: number;
  dbMax: number;
  onSelect: (selection: Selection | null) => void;
  onSelectionPreview: (selection: Selection | null | undefined) => void;
  onViewChange: (update: ViewUpdate) => void;
  /** The service lost the spectrogram. Return true when it is being requested again; false shows the error. */
  onGone?: () => boolean;
  /** A tile was drawn: the spectrogram is readable. */
  onLoaded?: () => void;
  /** The service lost the decoded audio. Return true when it is being decoded again; false shows the error. */
  onDecodeGone?: () => boolean;
  /** The user pressed Try again: automatic re-requests may start again. */
  onRetry?: () => void;
}

/**
 * The spectrogram lane. It shares the view, the selection and the playhead with the
 * waveform, and maps pixels to time with the same functions, so a feature lines up
 * with the samples that produced it.
 *
 * The service sends level codes for a tile of the time axis. A tile is always drawn
 * over the exact time span it covers, so while a newer tile is on its way the old one
 * is shown at lower resolution but never in the wrong place. Parts of the view that no
 * tile covers are hatched, not painted as silence.
 */
export function Spectrogram({ fileId, info, duration, view, selection, player, scale, dbMin, dbMax, onSelect, onSelectionPreview, onViewChange, onGone, onLoaded, onDecodeGone, onRetry }: Props) {
  const frameRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const overlayRef = useRef<HTMLCanvasElement>(null);
  const readoutRef = useRef<HTMLParagraphElement>(null);
  const width = useContentWidth(frameRef);
  const dpr = useDevicePixelRatio();
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const onGoneRef = useRef(onGone);
  onGoneRef.current = onGone;
  const onLoadedRef = useRef(onLoaded);
  onLoadedRef.current = onLoaded;
  const onDecodeGoneRef = useRef(onDecodeGone);
  onDecodeGoneRef.current = onDecodeGone;

  const { fmin, fmax } = displayedBand(scale, info.sample_rate_hz);
  const rows = clamp(Math.round(HEIGHT * dpr), 1, info.max_tile_rows);
  const lut = useMemo(() => buildLut(dbMin, dbMax), [dbMin, dbMax]);
  const want = useMemo(
    () => ({ n_fft: info.n_fft, channel: info.channel, scale, fmin_hz: fmin, fmax_hz: fmax, rows }),
    [info.n_fft, info.channel, scale, fmin, fmax, rows],
  );

  const tileRef = useRef<Tile | null>(null);
  const refreshReadout = useRef<() => void>(() => undefined);
  const live = useRef({ view, duration, width, selection, dpr, lut, want });
  live.current = { view, duration, width, selection, dpr, lut, want };

  // ------------------------------------------------------------------ drawing
  const draw = useCallback(() => {
    const canvas = canvasRef.current;
    const { view: v, width: w, dpr: ratio, lut: colours, want: settings } = live.current;
    if (!canvas || w <= 0) return;
    const ctx = prepareCanvas(canvas, w, HEIGHT, ratio);
    if (!ctx) return;
    ctx.fillStyle = hatch(ctx);
    ctx.fillRect(0, 0, w, HEIGHT);

    const tile = tileRef.current;
    if (tile && tileMatches(tile.meta, settings)) {
      const image = tileImage(tile, colours);
      const { meta } = tile;
      const sr = meta.sample_rate_hz;
      // Only the columns inside the view are drawn, each over exactly the time it stands for.
      const c0 = clamp(Math.floor((v.start * sr - meta.first_sample) / meta.samples_per_column), 0, meta.columns);
      const c1 = clamp(Math.ceil((v.end * sr - meta.first_sample) / meta.samples_per_column), c0, meta.columns);
      if (image && c1 > c0) {
        const x0 = timeToX((meta.first_sample + c0 * meta.samples_per_column) / sr, v, w);
        const x1 = timeToX((meta.first_sample + c1 * meta.samples_per_column) / sr, v, w);
        ctx.imageSmoothingEnabled = false;
        ctx.drawImage(image, c0, 0, c1 - c0, meta.rows, x0, 0, x1 - x0, HEIGHT);
      }
    }
    refreshReadout.current();

  }, []);

  const drawOverlay = useCallback(() => {
    const canvas = overlayRef.current;
    const { view: v, width: w, selection: sel, dpr: ratio, want: settings } = live.current;
    if (!canvas || w <= 0) return;
    const ctx = prepareCanvas(canvas, w, HEIGHT, ratio);
    if (!ctx) return;
    if (sel) {
      const x0 = clamp(timeToX(sel.start, v, w), 0, w);
      const x1 = clamp(timeToX(sel.end, v, w), 0, w);
      if (x1 > x0) {
        ctx.fillStyle = "rgba(255, 255, 255, 0.16)";
        ctx.fillRect(x0, 0, x1 - x0, HEIGHT);
        ctx.fillStyle = "rgba(255, 255, 255, 0.9)";
        ctx.fillRect(x0, 0, 1, HEIGHT);
        ctx.fillRect(x1 - 1, 0, 1, HEIGHT);
      }
    }
    const px = timeToX(player.getTime(), v, w);
    if (px >= 0 && px <= w) {
      const x = Math.round(px);
      ctx.fillStyle = "rgba(0, 0, 0, 0.8)";
      ctx.fillRect(x - 2, 0, 4, HEIGHT);
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(x - 1, 0, 2, HEIGHT);
    }

    // Frequency axis: drawn last and on plates, so the labels stay readable over any level
    // and are never hidden by the playhead or the selection.
    ctx.font = `11px ${getComputedStyle(canvas).fontFamily}`;
    ctx.textBaseline = "middle";
    for (const f of frequencyTicks(HEIGHT, settings.scale, settings.fmin_hz, settings.fmax_hz)) {
      const y = frequencyToY(f, HEIGHT, settings.scale, settings.fmin_hz, settings.fmax_hz);
      const label = formatFrequency(f);
      ctx.fillStyle = "rgba(255, 255, 255, 0.55)";
      ctx.fillRect(0, Math.round(y), 5, 1);
      ctx.fillStyle = "rgba(0, 0, 0, 0.6)";
      ctx.fillRect(7, y - 7, ctx.measureText(label).width + 6, 14);
      ctx.fillStyle = "#ffffff";
      ctx.fillText(label, 10, y + 0.5);
    }
  }, [player]);

  useEffect(draw, [draw, view, width, dpr, lut, want]);
  useEffect(drawOverlay, [drawOverlay, view, selection, width, dpr, want]);
  useEffect(() => player.subscribe(drawOverlay), [player, drawOverlay]);

  // ------------------------------------------------------------- tile loading
  // One request at a time. While it is in flight only the most recent wish is kept, so
  // a burst of zoom steps costs two requests, not one per step.
  const loader = useRef<{ busy: boolean; next: TileQuery | null; loaded: string; controller: AbortController | null }>({
    busy: false,
    next: null,
    loaded: "",
    controller: null,
  });
  const load = useRef<(query: TileQuery) => void>(() => undefined);
  load.current = (query: TileQuery) => {
    const state = loader.current;
    if (state.busy) {
      state.next = query;
      return;
    }
    const key = JSON.stringify(query);
    if (key === state.loaded) return;
    const controller = new AbortController();
    state.busy = true;
    state.controller = controller;
    getSpectrogramTile(fileId, query, controller.signal)
      .then((tile) => {
        if (controller.signal.aborted) return;
        tileRef.current = { meta: tile.meta, data: tile.data, image: tileRef.current?.image ?? null, imageLut: null };
        state.loaded = key;
        setError(null);
        draw();
        onLoadedRef.current?.();
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        if (err instanceof ApiError && isGone(err) && onGoneRef.current?.()) return;
        if (err instanceof ApiError && isDecodeGone(err) && onDecodeGoneRef.current?.()) return;
        setError(err instanceof Error ? err.message : "The spectrogram could not be loaded.");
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

  // A different file or a different analysis: nothing loaded so far applies any more.
  useLayoutEffect(() => {
    const state = loader.current;
    return () => {
      state.controller?.abort();
      state.controller = null;
      state.busy = false;
      state.next = null;
      state.loaded = "";
      tileRef.current = null;
    };
  }, [fileId, info.n_fft, info.channel, info.decoded_frames, reload]);

  useEffect(() => {
    if (width <= 0) return;
    const range = tileRequest(view.start, view.end, info.sample_rate_hz, info.decoded_frames, width * dpr, info.max_tile_columns);
    if (!range) return;
    const query: TileQuery = { ...range, rows, scale, fmin_hz: fmin, fmax_hz: fmax, n_fft: info.n_fft, channel: info.channel };
    // One request per animation frame at most; a newer view replaces a wish that has not been sent.
    const frame = requestAnimationFrame(() => load.current(query));
    return () => cancelAnimationFrame(frame);
  }, [fileId, info, view, width, dpr, rows, scale, fmin, fmax, reload]);

  // -------------------------------------------------------------- interaction
  const gestureLive = live as React.RefObject<TimelineLive>;
  const { xAt, handlers } = useTimelineGestures(canvasRef, gestureLive, {
    onSeek: player.seek,
    onSelect,
    onSelectionPreview,
    onViewChange,
  });

  // The readout describes the cell under the pointer. It is refreshed whenever the picture
  // under a resting pointer changes (zoom, pan, a new tile), not only when the pointer moves.
  const pointer = useRef<{ clientX: number; clientY: number } | null>(null);
  const showReadout = () => {
    const node = readoutRef.current;
    const canvas = canvasRef.current;
    const tile = tileRef.current;
    if (!node || !canvas) return;
    if (!pointer.current) {
      node.textContent = HINT;
      return;
    }
    const { clientX, clientY } = pointer.current;
    const { view: v, width: w, want: settings } = live.current;
    if (!tile || !tileMatches(tile.meta, settings) || w <= 0) {
      node.textContent = HINT;
      return;
    }
    const rect = canvas.getBoundingClientRect();
    const y = clientY - rect.top - canvas.clientTop;
    const time = v.start + (xAt(clientX) / w) * (v.end - v.start);
    const freq = yToFrequency(clamp(y, 0, HEIGHT - 1e-6), HEIGHT, settings.scale, settings.fmin_hz, settings.fmax_hz);
    const cell = cellAt(tile.meta, tile.data, time, freq);
    if (!cell) {
      node.textContent = "No spectrogram data under the pointer yet.";
      return;
    }
    const frames = cell.frames === 1 ? "1 frame" : `${cell.frames.toLocaleString("en-US")} frames`;
    const bins = cell.bins === 1 ? "1 bin" : `${cell.bins.toLocaleString("en-US")} bins`;
    node.textContent =
      `${formatTime(cell.startSeconds, 4)} – ${formatTime(cell.endSeconds, 4)} · ` +
      `${formatBand(cell.binsLowHz, cell.binsHighHz)} · ${formatLevel(cell.code)} ` +
      `(highest of ${frames} × ${bins})`;
  };

  refreshReadout.current = showReadout;

  return (
    <div className="spectrogram">
      <div ref={frameRef} className="waveform-frame spectrogram-frame" style={{ height: HEIGHT + 2 }}>
        <canvas
          ref={canvasRef}
          className="spectrogram-canvas"
          style={{ width, height: HEIGHT }}
          role="img"
          aria-label={
            `Spectrogram, ${formatFrequency(fmin)} to ${formatFrequency(fmax)} on a ${scale === "log" ? "logarithmic" : "linear"} ` +
            `frequency axis, levels from ${signedDb(dbMin)} to ${signedDb(dbMax)} dBFS. It follows the waveform's view, selection and playhead; ` +
            "use the waveform for keyboard control."
          }
          {...handlers}
          onPointerMove={(e) => {
            handlers.onPointerMove(e);
            if (e.pointerType !== "touch") {
              pointer.current = { clientX: e.clientX, clientY: e.clientY };
              showReadout();
            }
          }}
          onPointerLeave={() => {
            pointer.current = null;
            showReadout();
          }}
          onDoubleClick={() => onSelect(null)}
        />
        <canvas ref={overlayRef} className="waveform-overlay spectrogram-overlay" style={{ width, height: HEIGHT }} aria-hidden="true" />
      </div>
      <p ref={readoutRef} className="muted small spectrogram-readout">
        {HINT}
      </p>
      {error && (
        <p className="issue issue-warning" role="alert">
          <span className="issue-label">Warning</span>
          <span>{error}</span>
          <button
            type="button"
            className="button-quiet"
            onClick={() => {
              onRetry?.();
              setReload((n) => n + 1);
            }}
          >
            Try again
          </button>
        </p>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------- controls

function channelName(index: number, channels: number): string {
  if (channels === 2) return index === 0 ? "Left (channel 1)" : "Right (channel 2)";
  return `Channel ${index + 1}`;
}

function legendGradient(): string {
  const stops: string[] = [];
  for (let i = 0; i <= 10; i++) {
    const [r, g, b] = magma(i / 10);
    stops.push(`rgb(${r}, ${g}, ${b}) ${i * 10}%`);
  }
  return `linear-gradient(to right, ${stops.join(", ")})`;
}

interface ControlsProps {
  sampleRate: number;
  channels: number;
  settings: SpectrogramSettings;
  onChange: (settings: SpectrogramSettings) => void;
}

/** Analysis and display settings. Window size and channel start a new computation; the rest is instant. */
/** A whole-decibel level with a real minus sign, as the readout writes it. */
function signedDb(db: number): string {
  return `${db > 0 ? "+" : db < 0 ? "−" : ""}${Math.abs(db)}`;
}

export function SpectrogramControls({ sampleRate, channels, settings, onChange }: ControlsProps) {
  const set = (patch: Partial<SpectrogramSettings>) => onChange({ ...settings, ...patch });
  return (
    <div className="spectrogram-controls">
      <label>
        <span>Window</span>
        <select value={settings.nFft} onChange={(e) => set({ nFft: Number(e.target.value) })}>
          {N_FFT_CHOICES.map((n) => (
            <option key={n} value={n}>
              {n.toLocaleString("en-US")} samples · {((n / sampleRate) * 1000).toFixed(1)} ms · {formatFrequency(sampleRate / n)} per bin
            </option>
          ))}
        </select>
      </label>
      {channels > 1 && (
        <label>
          <span>Channel</span>
          <select value={settings.channel} onChange={(e) => set({ channel: e.target.value })}>
            <option value="max">Loudest of all {channels} channels</option>
            {Array.from({ length: channels }, (_, i) => (
              <option key={i} value={String(i)}>
                {channelName(i, channels)}
              </option>
            ))}
          </select>
        </label>
      )}
      <label>
        <span>Frequency axis</span>
        <select value={settings.scale} onChange={(e) => set({ scale: e.target.value as FrequencyScale })}>
          <option value="log">Logarithmic</option>
          <option value="linear">Linear</option>
        </select>
      </label>
      <label>
        <span>Darkest at {signedDb(settings.dbMin)} dBFS</span>
        <input
          type="range"
          min={-150}
          max={-30}
          step={5}
          value={settings.dbMin}
          onChange={(e) => {
            const dbMin = Number(e.target.value);
            set({ dbMin, dbMax: Math.max(settings.dbMax, dbMin + 10) });
          }}
        />
      </label>
      <label>
        <span>Brightest at {signedDb(settings.dbMax)} dBFS</span>
        <input
          type="range"
          min={-90}
          max={5}
          step={5}
          value={settings.dbMax}
          onChange={(e) => {
            const dbMax = Number(e.target.value);
            set({ dbMax, dbMin: Math.min(settings.dbMin, dbMax - 10) });
          }}
        />
      </label>
      <div className="spectrogram-legend" aria-hidden="true">
        <span>{signedDb(settings.dbMin)}</span>
        <span className="spectrogram-legend-bar" style={{ background: legendGradient() }} />
        <span>{signedDb(settings.dbMax)} dBFS</span>
      </div>
    </div>
  );
}
