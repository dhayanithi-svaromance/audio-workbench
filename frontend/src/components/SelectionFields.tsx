import { useEffect, useRef, useState } from "react";
import { decimalsForSpan, formatSeconds, formatTime } from "../format";
import { canLoop, MIN_LOOP_SECONDS } from "../playback";
import {
  commitSelectionDrafts,
  NOT_EDITING,
  revertDraft,
  typeDraft,
  type DraftMessage,
  type SelectionDrafts,
  type SelectionEdge,
  type SelectionEditing,
} from "../selectionEdit";
import type { Selection } from "../timeline";

interface Props {
  /** The selection to show (while a drag is in progress, the one being dragged). */
  selection: Selection | null;
  duration: number;
  loop: boolean;
  onChange: (selection: Selection | null) => void;
}

export interface SelectionFieldsViewProps {
  selection: Selection | null;
  duration: number;
  loop: boolean;
  /** What is typed in each field and not applied yet. */
  drafts: SelectionDrafts;
  message: DraftMessage | null;
  /** A keystroke in a field. */
  onType: (edge: SelectionEdge, text: string) => void;
  /** Enter was pressed in a field, or the field was left. */
  onCommit: (edge: SelectionEdge) => void;
  /** Escape was pressed in a field. */
  onRevert: (edge: SelectionEdge) => void;
  onClear: () => void;
}

/** The fields as drawn. Holds no state: typing only reports the text, and only Enter or leaving a field commits. */
export function SelectionFieldsView({
  selection,
  duration,
  loop,
  drafts,
  message,
  onType,
  onCommit,
  onRevert,
  onClear,
}: SelectionFieldsViewProps) {
  const decimals = selection ? decimalsForSpan(selection.end - selection.start) : 3;
  const shown = (edge: SelectionEdge) => drafts[edge] ?? (selection ? formatSeconds(selection[edge], decimals) : "");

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
        onChange={(e) => onType(edge, e.target.value)}
        onBlur={() => onCommit(edge)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            onCommit(edge);
          } else if (e.key === "Escape") {
            e.preventDefault();
            onRevert(edge);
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
      <button type="button" className="button" disabled={!selection} onClick={onClear}>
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

/**
 * Start/End fields for the selection. What is typed stays in the field as typed
 * until it is committed with Enter or by leaving the field; Escape puts the current
 * value back. A value that cannot be applied is reported next to the fields, stays
 * in its field, and is tried again when the other field is committed (see
 * commitSelectionDrafts), so typing Start and then End gives the region typed.
 */
export function SelectionFields({ selection, duration, loop, onChange }: Props) {
  const [editing, setEditing] = useState<SelectionEditing>(NOT_EDITING);

  // A selection changed elsewhere (dragged, cleared) replaces whatever was half-typed
  // and makes any message about the previous edit out of date. A change these fields
  // made themselves keeps what is still typed (a refused value and its error).
  const committed = useRef<Selection | null>(null);
  useEffect(() => {
    const own = committed.current;
    committed.current = null;
    if (own && selection && own.start === selection.start && own.end === selection.end) return;
    setEditing(NOT_EDITING);
  }, [selection]);

  const commit = (edge: SelectionEdge) => {
    if (editing.drafts[edge] === null) return;
    const result = commitSelectionDrafts(selection, editing.drafts, edge, duration);
    setEditing({ drafts: result.drafts, message: result.message });
    if (result.selection !== selection) {
      committed.current = result.selection;
      onChange(result.selection);
    }
  };

  return (
    <SelectionFieldsView
      selection={selection}
      duration={duration}
      loop={loop}
      drafts={editing.drafts}
      message={editing.message}
      onType={(edge, text) => setEditing((current) => typeDraft(current, edge, text))}
      onCommit={commit}
      onRevert={(edge) => setEditing((current) => revertDraft(current, edge))}
      onClear={() => {
        setEditing(NOT_EDITING);
        onChange(null);
      }}
    />
  );
}
