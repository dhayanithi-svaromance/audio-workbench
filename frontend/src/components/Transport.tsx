import { useLayoutEffect, useRef } from "react";
import { decimalsForDuration, formatTime } from "../format";
import { fullView, panView, zoomAnchor, zoomView, type Selection, type View } from "../timeline";
import type { Player } from "../usePlayer";
import type { ViewUpdate } from "./Waveform";

/**
 * The running clock. Its text is written straight to the DOM from the player's
 * playhead notifications, so nothing re-renders per frame, and it is deliberately
 * not a live region: a screen reader must not be asked to announce it 60 times a
 * second. The waveform slider exposes the position on demand.
 */
function PlayheadClock({ player, duration }: { player: Player; duration: number }) {
  const timeRef = useRef<HTMLSpanElement>(null);
  // A file shorter than 10 ms gets more decimals, so its length does not read as zero.
  const decimals = decimalsForDuration(duration);
  useLayoutEffect(() => {
    const show = (time: number) => {
      if (timeRef.current) timeRef.current.textContent = formatTime(time, decimals);
    };
    show(player.getTime());
    return player.subscribe(show);
  }, [player, decimals]);
  return (
    <span className="clock" role="timer" aria-live="off" aria-label="Playhead position">
      <span ref={timeRef} /> <span className="muted">/ {formatTime(duration, decimals)}</span>
    </span>
  );
}

interface Props {
  player: Player;
  duration: number;
  view: View;
  selection: Selection | null;
  loop: boolean;
  onLoopChange: (loop: boolean) => void;
  onViewChange: (update: ViewUpdate) => void;
}

/** Play/pause, clock, loop switch and the view controls (scroll, zoom, fit). */
export function Transport({ player, duration, view, selection, loop, onLoopChange, onViewChange }: Props) {
  const span = view.end - view.start;
  const zoom = (factor: number) => onViewChange((v) => zoomView(v, factor, zoomAnchor(v, player.getTime()), duration));
  const scroll = (direction: 1 | -1) => onViewChange((v) => panView(v, direction * 0.5 * (v.end - v.start), duration));
  return (
    <div className="transport">
      {/* The label says what the button will do; no aria-pressed, which would read as "Pause, pressed". */}
      <button type="button" className="button button-primary play" onClick={player.toggle} disabled={player.status !== "ready"}>
        {player.playing ? "Pause" : selection ? "Play selection" : "Play"}
      </button>
      <PlayheadClock player={player} duration={duration} />
      <label className="check">
        <input type="checkbox" checked={loop} onChange={(e) => onLoopChange(e.target.checked)} /> Loop selection
      </label>
      <span className="spacer" />
      <div className="button-group" role="group" aria-label="Scroll the view">
        <button
          type="button"
          className="button"
          aria-label="Scroll the view earlier"
          title="Scroll the view earlier"
          disabled={view.start <= 0}
          onClick={() => scroll(-1)}
        >
          ◀
        </button>
        <button
          type="button"
          className="button"
          aria-label="Scroll the view later"
          title="Scroll the view later"
          disabled={view.end >= duration}
          onClick={() => scroll(1)}
        >
          ▶
        </button>
      </div>
      <div className="button-group" role="group" aria-label="Zoom">
        <button type="button" className="button" onClick={() => zoom(2)}>
          Zoom in
        </button>
        <button type="button" className="button" disabled={span >= duration} onClick={() => zoom(0.5)}>
          Zoom out
        </button>
        <button type="button" className="button" onClick={() => onViewChange(fullView(duration))}>
          Fit
        </button>
      </div>
    </div>
  );
}
