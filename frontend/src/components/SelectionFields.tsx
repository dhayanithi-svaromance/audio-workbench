import { useEffect, useRef, useState } from "react";
import { decimalsForSpan, formatSeconds, formatTime } from "../format";
import { canLoop, MIN_LOOP_SECONDS } from "../playback";
import { commitSelectionDrafts, NO_DRAFTS, type DraftMessage, type SelectionDrafts, type SelectionEdge } from "../selectionEdit";
import type { Selection } from "../timeline";

interface Props {
  /** The selection to show (while a drag is in progress, the one being dragged). */
  selection: Selection | null;
  duration: number;
  loop: boolean;
  onChange: (selection: Selection | null) => void;
}

/**
 * Start/End fields for the selection. What is typed stays in the field as typed
 * until it is committed with Enter or by leaving the field; Escape puts the current
 * value back. A value that cannot be applied is reported next to the fields, stays
 * in its field, and is tried again when the other field is committed (see
 * commitSelectionDrafts), so typing Start and then End gives the region typed.
 */
export function SelectionFields({ selection, duration, loop, onChange }: Props) {
  const [drafts, setDrafts] = useState<SelectionDrafts>(NO_DRAFTS);
  const [message, setMessage] = useState<DraftMessage | null>(null);
  const decimals = selection ? decimalsForSpan(selection.end - selection.start) : 3;

  // A selection changed elsewhere (dragged, cleared) replaces whatever was half-typed
  // and makes any message about the previous edit out of date. A change these fields
  // made themselves keeps what is still typed (a refused value and its error).
  const committed = useRef<Selection | null>(null);
  useEffect(() => {
    const own = committed.current;
    committed.current = null;
    if (own && selection && own.start === selection.start && own.end === selection.end) return;
    setDrafts(NO_DRAFTS);
    setMessage(null);
  }, [selection]);

  const shown = (edge: SelectionEdge) => drafts[edge] ?? (selection ? formatSeconds(selection[edge], decimals) : "");

  const revert = (edge: SelectionEdge) => {
    setDrafts((d) => ({ ...d, [edge]: null }));
    setMessage((m) => (m && m.edge !== edge ? m : null));
  };

  const commit = (edge: SelectionEdge) => {
    if (drafts[edge] === null) return;
    const result = commitSelectionDrafts(selection, drafts, edge, duration);
    setDrafts(result.drafts);
    setMessage(result.message);
    if (result.selection !== selection) {
      committed.current = result.selection;
      onChange(result.selection);
    }
  };

  const field = (edge: SelectionEdge, label: string) => (
    <label>
      {label}
      <input
        type="number"
        inputMode="decimal"
        min={0}
        max={duration}
        step={10 ** -decimals}
        value={shown(edge)}
        placeholder="—"
        aria-invalid={message?.kind === "error" && message.edge === edge ? true : undefined}
        onChange={(e) => setDrafts((d) => ({ ...d, [edge]: e.target.value }))}
        onBlur={() => commit(edge)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            commit(edge);
          } else if (e.key === "Escape") {
            e.preventDefault();
            revert(edge);
          }
        }}
      />
    </label>
  );

  const length = selection ? selection.end - selection.start : 0;
  return (
    <div className="selection-row">
      <span className="field-label">Selection</span>
      {field("start", "Start (s)")}
      {field("end", "End (s)")}
      <span className="muted">
        {selection ? `Length ${formatTime(length, decimals)}` : "Drag on the waveform to select a region."}
      </span>
      <button
        type="button"
        className="button"
        disabled={!selection}
        onClick={() => {
          setMessage(null);
          onChange(null);
        }}
      >
        Clear
      </button>
      {message && (
        <span
          className={message.kind === "error" ? "selection-message selection-error" : "selection-message muted"}
          role={message.kind === "error" ? "alert" : "status"}
        >
          {message.text}
        </span>
      )}
      {selection && loop && !canLoop(selection) && (
        <span className="selection-message muted" role="status">
          This selection is shorter than {MIN_LOOP_SECONDS * 1000} ms, so it is played once instead of looped.
        </span>
      )}
    </div>
  );
}
