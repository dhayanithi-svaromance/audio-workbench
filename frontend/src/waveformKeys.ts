/**
 * What a key press on the waveform means. Pure, so the keyboard rules, including
 * which presses are left to the browser, can be tested without one.
 */
import { clamp, type View } from "./timeline";

/** The part of a keyboard event that is used. */
export interface KeyPress {
  key: string;
  ctrlKey?: boolean;
  metaKey?: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
}

export type WaveformKeyAction =
  /** Move the playhead to `time` (already limited to the file). */
  | { kind: "seek"; time: number }
  | { kind: "toggle" }
  /** Zoom by `factor` (>1 zooms in). */
  | { kind: "zoom"; factor: number }
  | { kind: "clearSelection" };

const ZOOM_STEP = 1.5;

/**
 * The action for a key press, or null when the press is not for the waveform.
 *
 * Any press with Ctrl, ⌘ or Alt held is left alone, so browser and system
 * shortcuts keep working (Ctrl +/- page zoom, Alt + Left to go back, ...).
 * Arrow keys step by a fiftieth of the visible span (five times that with Shift),
 * Page Up/Down by a fifth; Up and Right move later, as on any slider.
 */
export function waveformKeyAction(press: KeyPress, view: View, duration: number, playhead: number): WaveformKeyAction | null {
  if (press.ctrlKey || press.metaKey || press.altKey) return null;
  const span = view.end - view.start;
  const step = (span / 50) * (press.shiftKey ? 5 : 1);
  const page = span / 5;
  const seek = (time: number): WaveformKeyAction => ({ kind: "seek", time: clamp(time, 0, Math.max(0, duration)) });
  switch (press.key) {
    case "ArrowLeft":
    case "ArrowDown":
      return seek(playhead - step);
    case "ArrowRight":
    case "ArrowUp":
      return seek(playhead + step);
    case "PageDown":
      return seek(playhead - page);
    case "PageUp":
      return seek(playhead + page);
    case "Home":
      return seek(0);
    case "End":
      return seek(duration);
    case " ":
    case "Enter":
      return { kind: "toggle" };
    case "+":
    case "=":
      return { kind: "zoom", factor: ZOOM_STEP };
    case "-":
      return { kind: "zoom", factor: 1 / ZOOM_STEP };
    case "Escape":
      return { kind: "clearSelection" };
    default:
      return null;
  }
}
