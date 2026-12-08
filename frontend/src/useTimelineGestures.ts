import { useCallback, useEffect, useRef, type PointerEvent as ReactPointerEvent, type RefObject } from "react";
import {
  contentX,
  normalizeSelection,
  panView,
  pinchView,
  pointerTime,
  wheelPanSeconds,
  wheelZoomFactor,
  zoomView,
  type Selection,
  type View,
} from "./timeline";

/** A new view, or a function from the latest view to the next one (never a stale copy). */
export type ViewUpdate = View | ((view: View) => View);

/** What a time-based lane is showing right now. Read when an event arrives, never captured. */
export interface TimelineLive {
  view: View;
  duration: number;
  /** Width the lane was drawn at, in CSS pixels. */
  width: number;
}

export interface TimelineGestureOptions {
  onSeek: (time: number) => void;
  /** A finished selection (or null to clear it). */
  onSelect: (selection: Selection | null) => void;
  /** The selection while a drag is in progress; `undefined` ends the preview without changing anything. */
  onSelectionPreview: (selection: Selection | null | undefined) => void;
  onViewChange: (update: ViewUpdate) => void;
}

const DRAG_THRESHOLD_PX = 3;
/** A finger wobbles more than a mouse, and the first few pixels may be the start of a page scroll. */
const TOUCH_DRAG_THRESHOLD_PX = 10;

type CanvasPointerEvent = ReactPointerEvent<HTMLCanvasElement>;

/**
 * Pointer, touch and wheel handling shared by every time-based lane, so that a click,
 * a drag, a pinch and a wheel turn mean exactly the same thing on the waveform and on
 * the spectrogram:
 *   click = move the playhead; drag = select a time range; two fingers = pan and zoom;
 *   Ctrl/⌘ + wheel = zoom around the pointer; horizontal or Shift + wheel = pan.
 */
export function useTimelineGestures(
  canvasRef: RefObject<HTMLCanvasElement | null>,
  live: RefObject<TimelineLive>,
  options: TimelineGestureOptions,
) {
  const latest = useRef(options);
  latest.current = options;

  const xAt = useCallback(
    (clientX: number) => {
      const canvas = canvasRef.current;
      if (!canvas) return 0;
      return contentX(clientX, canvas.getBoundingClientRect().left, canvas.clientLeft);
    },
    [canvasRef],
  );
  const timeAt = useCallback(
    (clientX: number) => pointerTime(xAt(clientX), live.current.view, live.current.width, live.current.duration),
    [xAt, live],
  );

  const pointers = useRef(new Map<number, number>());
  const drag = useRef<{ pointerId: number; startX: number; startTime: number; moved: boolean; slop: number } | null>(null);
  const pinch = useRef<{ ids: [number, number]; startView: View; startXs: [number, number] } | null>(null);

  const onPointerDown = useCallback(
    (e: CanvasPointerEvent) => {
      if (e.button !== 0) return;
      e.currentTarget.setPointerCapture(e.pointerId);
      pointers.current.set(e.pointerId, xAt(e.clientX));
      if (e.pointerType === "touch" && pointers.current.size === 2) {
        // A second finger turns the gesture into pan/zoom; whatever the first finger had begun is dropped.
        if (drag.current?.moved) latest.current.onSelectionPreview(undefined);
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
    },
    [xAt, timeAt, live],
  );

  const onPointerMove = useCallback(
    (e: CanvasPointerEvent) => {
      if (pointers.current.has(e.pointerId)) pointers.current.set(e.pointerId, xAt(e.clientX));
      const p = pinch.current;
      if (p) {
        const x0 = pointers.current.get(p.ids[0]);
        const x1 = pointers.current.get(p.ids[1]);
        if (x0 !== undefined && x1 !== undefined) {
          latest.current.onViewChange(pinchView(p.startView, p.startXs, [x0, x1], live.current.width, live.current.duration));
        }
        return;
      }
      const d = drag.current;
      if (!d || d.pointerId !== e.pointerId) return;
      if (!d.moved && Math.abs(e.clientX - d.startX) < d.slop) return;
      d.moved = true;
      latest.current.onSelectionPreview(normalizeSelection(d.startTime, timeAt(e.clientX), live.current.duration));
    },
    [xAt, timeAt, live],
  );

  const onPointerUp = useCallback(
    (e: CanvasPointerEvent) => {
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
        latest.current.onSelect(normalizeSelection(d.startTime, timeAt(e.clientX), live.current.duration));
        latest.current.onSelectionPreview(undefined);
      } else {
        latest.current.onSeek(timeAt(e.clientX));
      }
    },
    [timeAt, live],
  );

  const onPointerCancel = useCallback((e: CanvasPointerEvent) => {
    // The browser took the gesture over (usually to scroll the page): leave the selection as it was.
    pointers.current.delete(e.pointerId);
    if (pointers.current.size === 0) pinch.current = null;
    if (drag.current?.pointerId === e.pointerId) {
      if (drag.current.moved) latest.current.onSelectionPreview(undefined);
      drag.current = null;
    }
  }, []);

  // A plain vertical wheel is left alone so the page still scrolls. Needs a non-passive
  // listener. Updates are functions of the latest view, so a burst of events adds up.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e: WheelEvent) => {
      const { duration: d, width: w } = live.current;
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        const x = xAt(e.clientX);
        const factor = wheelZoomFactor(e.deltaY, e.deltaMode);
        latest.current.onViewChange((v) => zoomView(v, factor, pointerTime(x, v, w, d), d));
      } else if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) {
        e.preventDefault();
        const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
        latest.current.onViewChange((v) => panView(v, wheelPanSeconds(delta, e.deltaMode, w, v), d));
      }
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, [canvasRef, live, xAt]);

  return { xAt, timeAt, handlers: { onPointerDown, onPointerMove, onPointerUp, onPointerCancel } };
}
