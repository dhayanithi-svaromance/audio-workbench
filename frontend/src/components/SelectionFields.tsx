import { useEffect, useRef, useState } from "react";
import { decimalsForSpan, formatSeconds, formatTime } from "../format";
import { canLoop, MIN_LOOP_SECONDS } from "../playback";
import { editSelectionEdge, type SelectionEdge } from "../selectionEdit";
import type { Selection } from "../timeline";

interface Props {
  /** The selection to show (while a drag is in progress, the one being dragged). */
  selection: Selection | null;
  duration: number;
  loop: boolean;
  onChange: (selection: Selection | null) => void;
}

type Message = { kind: "error" | "note"; text: string } | null;

/**
 * Start/End fields for the selection. What is typed stays in the field as typed
 * until it is committed with Enter or by leaving the field; Escape puts the current
 * value back. A value that cannot be applied is reported next to the fields and the
 * selection is left alone.
 */
export function SelectionFields({ selection, duration, loop, onChange }: Props) {
  const [drafts, setDrafts] = useState<Record<SelectionEdge, string | null>>({ start: null, end: null });
  const [message, setMessage] = useState<Message>(null);
  const decimals = selection ? decimalsForSpan(selection.end - selection.start) : 3;

  // A selection changed elsewhere (dragged, cleared) replaces whatever was half-typed
  // and makes any message about the previous edit out of date.
  const ownChange = useRef(false);
  useEffect(() => {
    setDrafts({ start: null, end: null });
    if (!ownChange.current) setMessage(null);
    ownChange.current = false;
  }, [selection]);

  const shown = (edge: SelectionEdge) => drafts[edge] ?? (selection ? formatSeconds(selection[edge], decimals) : "");

  const revert = (edge: SelectionEdge) => {
    setDrafts((d) => ({ ...d, [edge]: null }));
    setMessage(null);
  };

  const commit = (edge: SelectionEdge) => {
    const draft = drafts[edge];
    if (draft === null) return;
    const result = editSelectionEdge(selection, edge, draft, duration);
    if (result.status === "invalid") {
      setMessage({ kind: "error", text: result.message });
      return;
    }
    setDrafts((d) => ({ ...d, [edge]: null }));
    setMessage(result.status === "ok" && result.note ? { kind: "note", text: result.note } : null);
    if (result.status === "ok") {
      ownChange.current = true;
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
        aria-invalid={drafts[edge] !== null && message?.kind === "error" ? true : undefined}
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
