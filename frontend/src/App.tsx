import { useEffect, useState, useSyncExternalStore } from "react";
import {
  ApiError,
  closeFile,
  getFile,
  getHealth,
  listFiles,
  onFileNotHeld,
  onServiceUnreachable,
  openFile,
  ServiceUnreachableError,
} from "./api";
import { DropZone } from "./components/DropZone";
import { FileView, type Tab } from "./components/FileView";
import { droppedFiles } from "./droppedFiles";
import { browserPage, createSession, type SessionApi, type SessionState } from "./session";

/** The product's sections (spec §5). Only implemented sections are enabled. */
const SECTIONS: { id: Tab | null; label: string; phase?: number }[] = [
  { id: "overview", label: "Overview" },
  { id: "technical", label: "Technical" },
  { id: null, label: "Music", phase: 3 },
  { id: null, label: "Pitch & Notes", phase: 3 },
  { id: null, label: "Spectrum", phase: 1 },
  { id: null, label: "Audio Health", phase: 2 },
  { id: null, label: "Indian Music", phase: 4 },
  { id: null, label: "Transcription", phase: 5 },
  { id: null, label: "Conversion", phase: 1 },
  { id: null, label: "Annotations", phase: 4 },
  { id: null, label: "Batch", phase: 1 },
];

/** The session's calls, made through the real client. */
const serviceApi: SessionApi = {
  getHealth,
  listFiles: () => listFiles(),
  getFile: (fileId) => getFile(fileId),
  openFile: (file) => openFile(file),
  closeFile,
  onServiceUnreachable,
  onFileNotHeld,
  isUnreachable: (error) => error instanceof ServiceUnreachableError,
  isNotHeld: (error) => error instanceof ApiError && error.status === 404,
};

export interface AppViewProps {
  state: SessionState;
  tab: Tab;
  onTab: (tab: Tab) => void;
  onFiles: (files: File[], folders?: string[]) => void;
  onActivate: (fileId: string) => void;
  onClose: (fileId: string) => void;
  onDismissPending: (key: string) => void;
  onAcknowledgeLost: () => void;
}

/** The page, drawn from the session state. It holds no state of its own. */
export function AppView({ state, tab, onTab, onFiles, onActivate, onClose, onDismissPending, onAcknowledgeLost }: AppViewProps) {
  const { service, pending, listState } = state;
  const { files, activeId, visited, lost } = state.list;
  const tools = service.status === "ok" ? service.health.tools : null;

  return (
    <div className="app">
      <header className="topbar">
        <h1>Audio Workbench</h1>
        <p className="tagline">Measure first. Explain second. Recommend third. Process only with your approval.</p>
        <span className={`service service-${service.status}`} role="status">
          {service.status === "checking" && "Connecting to the local service…"}
          {service.status === "ok" && `Local processing · FFmpeg ${tools?.ffmpeg ?? "?"}`}
          {service.status === "down" && "Local service not reachable"}
        </span>
      </header>

      {service.status === "down" && (
        <p className="banner" role="alert">
          The Audio Workbench service on this computer is not reachable, so files cannot be opened, decoded or played
          right now. Start it with <code>audio-workbench serve</code>; this page reconnects by itself. A restarted
          service starts with an empty workspace, so files have to be opened again.
        </p>
      )}

      <div className="layout">
        <nav className="sidebar" aria-label="Sections and open files">
          <h2 className="sidebar-title">Sections</h2>
          <ul className="sections">
            {SECTIONS.map((s) => (
              <li key={s.label}>
                {s.id ? (
                  <button
                    type="button"
                    className={`section${tab === s.id ? " section-active" : ""}`}
                    aria-current={tab === s.id ? "page" : undefined}
                    onClick={() => onTab(s.id as Tab)}
                  >
                    {s.label}
                  </button>
                ) : (
                  // Not built yet: said in words (visible at every width), never by colour alone.
                  <span className="section section-planned">
                    {s.label}{" "}
                    <span className="planned">
                      planned<span className="planned-phase"> · phase {s.phase}</span>
                    </span>
                  </span>
                )}
              </li>
            ))}
          </ul>

          <h2 className="sidebar-title">Open files</h2>
          {files.length === 0 && pending.length === 0 && (
            <p className="muted small" role="status">
              {listState === "known"
                ? "None yet."
                : service.status === "down"
                  ? "Not known while the service is unreachable."
                  : listState === "failed"
                    ? "Could not list the files the service already holds. Trying again; you can still open files."
                    : "Checking…"}
            </p>
          )}
          <ul className="files">
            {files.map((f) => (
              <li key={f.file_id} className={f.file_id === activeId ? "file file-active" : "file"}>
                <button
                  type="button"
                  className="file-name"
                  aria-current={f.file_id === activeId ? "true" : undefined}
                  onClick={() => onActivate(f.file_id)}
                  title={f.display_name}
                >
                  {f.display_name}
                </button>
                <button
                  type="button"
                  className="file-close"
                  aria-label={`Close ${f.display_name}`}
                  onClick={() => onClose(f.file_id)}
                >
                  ×
                </button>
              </li>
            ))}
            {pending.map((p) => (
              <li key={p.key} className={`file file-${p.status}`}>
                <span className="file-name" title={p.name}>
                  {p.name}
                  <span className="file-status" role={p.status === "failed" ? "alert" : "status"}>
                    {p.status === "opening" ? "Opening…" : `Could not open: ${p.message}`}
                  </span>
                </span>
                {p.status === "failed" && (
                  <button
                    type="button"
                    className="file-close"
                    aria-label={`Dismiss ${p.name}`}
                    onClick={() => onDismissPending(p.key)}
                  >
                    ×
                  </button>
                )}
              </li>
            ))}
          </ul>
          {lost.length > 0 && (
            <div className="file file-failed">
              <span className="file-name">
                <span className="file-status" role="status">
                  No longer held by the service (it was restarted, or the file was closed elsewhere): {lost.join(", ")}.
                  Open {lost.length === 1 ? "it" : "them"} again to continue.
                </span>
              </span>
              <button
                type="button"
                className="file-close"
                aria-label="Dismiss this notice"
                onClick={onAcknowledgeLost}
              >
                ×
              </button>
            </div>
          )}
          {files.length > 0 && <DropZone compact onFiles={onFiles} />}
        </nav>

        <main className="main">
          {/* Views of files that have been shown stay mounted (hidden), so switching keeps their state. */}
          {files
            .filter((f) => visited.includes(f.file_id))
            .map((f) => (
              <FileView key={f.file_id} file={f} tab={tab} active={f.file_id === activeId} />
            ))}
          {files.length === 0 && (listState !== "unknown" || service.status === "down") && <DropZone onFiles={onFiles} />}
        </main>
      </div>
    </div>
  );
}

export default function App() {
  const [session] = useState(() => createSession(serviceApi, browserPage(document, window)));
  const state = useSyncExternalStore(session.subscribe, session.getState);
  const [tab, setTab] = useState<Tab>("overview");

  useEffect(() => session.start(), [session]);

  // A file dropped outside the drop zone must not make the browser navigate to it
  // (which would discard the session): take it as a file to open instead.
  useEffect(() => {
    const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes("Files");
    const onDragOver = (e: DragEvent) => {
      if (hasFiles(e)) e.preventDefault();
    };
    const onDrop = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      const handled = e.defaultPrevented; // a drop zone already took it
      e.preventDefault();
      if (handled) return;
      const { files, folders } = droppedFiles<File>(e.dataTransfer);
      if (files.length > 0 || folders.length > 0) void session.openFiles(files, folders);
    };
    window.addEventListener("dragover", onDragOver);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("drop", onDrop);
    };
  }, [session]);

  return (
    <AppView
      state={state}
      tab={tab}
      onTab={setTab}
      onFiles={session.openFiles}
      onActivate={session.activate}
      onClose={session.closeFile}
      onDismissPending={session.dismissPending}
      onAcknowledgeLost={session.acknowledgeLost}
    />
  );
}
