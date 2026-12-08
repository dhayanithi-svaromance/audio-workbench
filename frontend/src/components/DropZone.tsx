import { useRef, useState } from "react";
import { droppedFiles } from "../droppedFiles";

interface Props {
  /** Files to open, and the names of any folders that were dropped with them (folders are not opened). */
  onFiles: (files: File[], folders?: string[]) => void;
  compact?: boolean;
}

/** Drag-and-drop target plus an ordinary file picker button (keyboard accessible). */
export function DropZone({ onFiles, compact = false }: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);

  const take = (list: FileList | null) => {
    if (list && list.length > 0) onFiles(Array.from(list));
  };

  return (
    <div
      className={`dropzone${over ? " dropzone-over" : ""}${compact ? " dropzone-compact" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        const { files, folders } = droppedFiles<File>(e.dataTransfer);
        if (files.length > 0 || folders.length > 0) onFiles(files, folders);
      }}
    >
      {!compact && (
        <>
          <h2>Drop audio files here</h2>
          <p className="muted">
            WAV, AIFF, FLAC, MP3, AAC/M4A, OGG, Opus and anything else your FFmpeg can read. The format is detected
            from the file's content, not its extension.
          </p>
        </>
      )}
      <button type="button" className="button button-primary" onClick={() => inputRef.current?.click()}>
        {compact ? "Open files…" : "Choose files…"}
      </button>
      <input
        ref={inputRef}
        type="file"
        multiple
        hidden
        onChange={(e) => {
          take(e.target.files);
          e.target.value = "";
        }}
      />
      {!compact && (
        <p className="muted small">
          Files are copied to a temporary workspace of the service running on this computer and are never sent to
          the internet. Your originals are only read, never modified.
        </p>
      )}
    </div>
  );
}
