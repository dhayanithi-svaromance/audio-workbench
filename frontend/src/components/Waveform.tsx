import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { WaveformPeaks } from "../api";
import { formatTime } from "../format";
import {
  bucketRange,
  clamp,
  normalizeSelection,
  panView,
  rangeExtrema,
  tickStep,
  timeToX,
  xToTime,
  zoomView,
  type Selection,
  type View,
} from "../timeline";

interface Props {
  peaks: WaveformPeaks;
  duration: number;
  view: View;
  selection: Selection | null;
  currentTime: number;
  onSeek: (time: number) => void;
  onSelect: (selection: Selection | null) => void;
  onViewChange: (view: View) => void;
  onTogglePlay: () => void;
}

const AXIS_HEIGHT = 24;
const DRAG_THRESHOLD_PX = 3;

function laneHeight(channels: number): number {
  if (channels <= 2) return 112;
  return channels <= 4 ? 80 : 56;
}

function channelLabel(index: number, channels: number): string {
  if (channels === 1) return "Mono";
  if (channels === 2) return index === 0 ? "L" : "R";
  return `Ch ${index + 1}`;
}

export function Waveform({
  peaks,
  duration,
  view,
  selection,
  currentTime,
  onSeek,
  onSelect,
  onViewChange,
  onTogglePlay,
}: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [width, setWidth] = useState(0);
  const drag = useRef<{ startX: number; startTime: number; moved: boolean } | null>(null);
  const lane = laneHeight(peaks.channels);
  const height = AXIS_HEIGHT + lane * peaks.channels;

  useLayoutEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setWidth(Math.floor(entry.contentRect.width));
    });
    observer.observe(canvas);
    return () => observer.disconnect();
  }, []);

  // ------------------------------------------------------------------ drawing
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || width <= 0) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const css = getComputedStyle(canvas);
    const color = (name: string) => css.getPropertyValue(name).trim();
    ctx.clearRect(0, 0, width, height);

    // Time axis
    ctx.font = `11px ${css.fontFamily}`;
    ctx.textBaseline = "middle";
    const span = view.end - view.start;
    const step = tickStep(span, Math.max(2, Math.floor(width / 96)));
    const decimals = step >= 1 ? 0 : Math.min(3, Math.ceil(-Math.log10(step)));
    ctx.fillStyle = color("--wave-axis-text");
    ctx.strokeStyle = color("--wave-grid");
    ctx.lineWidth = 1;
    for (let t = Math.ceil(view.start / step) * step; t <= view.end + 1e-9; t += step) {
      const x = Math.round(timeToX(t, view, width)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(x, AXIS_HEIGHT - 5);
      ctx.lineTo(x, height);
      ctx.stroke();
      if (x < width - 40) ctx.fillText(formatTime(t, decimals), x + 4, AXIS_HEIGHT / 2);
    }

    // One lane per channel: true min/max of the samples under each pixel column
    for (let c = 0; c < peaks.channels; c++) {
      const data = peaks.peaks[c];
      if (!data) continue;
      const top = AXIS_HEIGHT + c * lane;
      const mid = top + lane / 2;
      const amp = lane / 2 - 6;

      ctx.strokeStyle = color("--wave-zero");
      ctx.beginPath();
      ctx.moveTo(0, Math.round(mid) + 0.5);
      ctx.lineTo(width, Math.round(mid) + 0.5);
      ctx.stroke();
      if (c > 0) {
        ctx.strokeStyle = color("--wave-lane");
        ctx.beginPath();
        ctx.moveTo(0, top + 0.5);
        ctx.lineTo(width, top + 0.5);
        ctx.stroke();
      }

      ctx.fillStyle = color("--wave-fill");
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

      ctx.fillStyle = color("--wave-axis-text");
      ctx.fillText(channelLabel(c, peaks.channels), 6, top + 12);
    }

    // Selection
    if (selection) {
      const x0 = clamp(timeToX(selection.start, view, width), 0, width);
      const x1 = clamp(timeToX(selection.end, view, width), 0, width);
      if (x1 > x0) {
        ctx.fillStyle = color("--wave-selection");
        ctx.fillRect(x0, AXIS_HEIGHT, x1 - x0, height - AXIS_HEIGHT);
        ctx.fillStyle = color("--wave-selection-edge");
        ctx.fillRect(x0, AXIS_HEIGHT, 1, height - AXIS_HEIGHT);
        ctx.fillRect(x1 - 1, AXIS_HEIGHT, 1, height - AXIS_HEIGHT);
      }
    }

    // Playhead
    const px = timeToX(currentTime, view, width);
    if (px >= 0 && px <= width) {
      ctx.fillStyle = color("--wave-cursor");
      ctx.fillRect(Math.round(px) - 1, 0, 2, height);
    }
  }, [peaks, duration, view, selection, currentTime, width, height, lane]);

  // -------------------------------------------------------------- interaction
  const timeAt = useCallback(
    (clientX: number) => {
      const rect = canvasRef.current?.getBoundingClientRect();
      if (!rect) return 0;
      return clamp(xToTime(clientX - rect.left, view, rect.width), 0, duration);
    },
    [view, duration],
  );

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { startX: e.clientX, startTime: timeAt(e.clientX), moved: false };
  };
  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const d = drag.current;
    if (!d) return;
    if (!d.moved && Math.abs(e.clientX - d.startX) < DRAG_THRESHOLD_PX) return;
    d.moved = true;
    onSelect(normalizeSelection(d.startTime, timeAt(e.clientX), duration));
  };
  const onPointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const d = drag.current;
    drag.current = null;
    if (d && !d.moved) onSeek(timeAt(e.clientX));
  };

  // Ctrl/⌘ + wheel zooms around the pointer; horizontal wheel pans. A plain vertical
  // wheel is left alone so the page still scrolls. Needs a non-passive listener.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e: WheelEvent) => {
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        onViewChange(zoomView(view, e.deltaY < 0 ? 1.25 : 0.8, timeAt(e.clientX), duration));
      } else if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) {
        e.preventDefault();
        const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
        onViewChange(panView(view, (delta / Math.max(1, canvas.clientWidth)) * (view.end - view.start), duration));
      }
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, [view, duration, onViewChange, timeAt]);

  const onKeyDown = (e: React.KeyboardEvent<HTMLCanvasElement>) => {
    const step = ((view.end - view.start) / 50) * (e.shiftKey ? 5 : 1);
    const handlers: Record<string, () => void> = {
      ArrowLeft: () => onSeek(clamp(currentTime - step, 0, duration)),
      ArrowRight: () => onSeek(clamp(currentTime + step, 0, duration)),
      Home: () => onSeek(0),
      End: () => onSeek(duration),
      " ": onTogglePlay,
      Enter: onTogglePlay,
      "+": () => onViewChange(zoomView(view, 1.5, currentTime, duration)),
      "=": () => onViewChange(zoomView(view, 1.5, currentTime, duration)),
      "-": () => onViewChange(zoomView(view, 1 / 1.5, currentTime, duration)),
      Escape: () => onSelect(null),
    };
    const handler = handlers[e.key];
    if (handler) {
      e.preventDefault();
      handler();
    }
  };

  return (
    <canvas
      ref={canvasRef}
      className="waveform"
      style={{ height }}
      tabIndex={0}
      role="slider"
      aria-label="Waveform and playhead. Arrow keys move the playhead, Space plays or pauses, plus and minus zoom, Escape clears the selection."
      aria-valuemin={0}
      aria-valuemax={Number(duration.toFixed(3))}
      aria-valuenow={Number(currentTime.toFixed(3))}
      aria-valuetext={`${formatTime(currentTime)} of ${formatTime(duration)}`}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={() => (drag.current = null)}
      onDoubleClick={() => onSelect(null)}
      onKeyDown={onKeyDown}
    />
  );
}
