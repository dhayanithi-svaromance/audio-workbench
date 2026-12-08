import { useCallback, useEffect, useReducer, useRef, useState } from "react";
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
  type OpenedFile,
} from "./api";
import { DropZone } from "./components/DropZone";
import { FileView, type Tab } from "./components/FileView";
import { droppedFiles, FOLDER_MESSAGE } from "./droppedFiles";
import { emptyFileList, fileListReducer, type FileListAction, type FileListState } from "./fileList";
import { serviceAnswered, serviceUnreachable, type ServiceState } from "./serviceState";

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

/** How often the service is asked whether it is still there. */
const HEALTH_INTERVAL_MS = 5_000;
/** While it is not reachable, ask more often so the page recovers quickly. */
const HEALTH_RETRY_MS = 3_000;
/** A health check that has not answered after this long counts as unreachable. */
const HEALTH_TIMEOUT_MS = 8_000;

interface Pending {
  key: string;
  name: string;
  status: "opening" | "failed";
  message?: string;
}

/**
 * What is known about the files the service holds: not asked yet, answered at
 * least once, or asked without a usable answer (it is then asked again).
 */
type ListState = "unknown" | "known" | "failed";

const reducer = (state: FileListState<OpenedFile>, action: FileListAction<OpenedFile>) => fileListReducer(state, action);

export default function App() {
  const [service, setService] = useState<ServiceState>({ status: "checking" });
  const [list, dispatch] = useReducer(reducer, undefined, emptyFileList<OpenedFile>);
  const [pending, setPending] = useState<Pending[]>([]);
  const [tab, setTab] = useState<Tab>("overview");
  // Until the service has said what it holds, "no files" is not known.
  const [listState, setListState] = useState<ListState>("unknown");
  const counter = useRef(0);
  const listRef = useRef(list);
  listRef.current = list;
  // True whenever the list should be compared with the service at the next answered
  // health check: at start, after the service was unreachable, when the page is looked
  // at again (another tab may have closed files), and after a comparison that failed.
  const syncWanted = useRef(true);
  const syncing = useRef(false);
  const syncAgain = useRef(false);
  // Files this page is closing: the service may still list them for a moment.
  const closing = useRef(new Set<string>());

  // ------------------------------------------------------------ service status
  // The badge must describe the service as it is now, not as it was at page load:
  // it is checked on a timer, when the page becomes visible again, and at once
  // whenever any request fails to reach the service.
  const syncFilesRef = useRef<() => Promise<void>>(async () => undefined);
  const checkHealth = useCallback(async (): Promise<boolean> => {
    // A service that accepts the connection but never answers is not "running" either.
    const controller = new AbortController();
    const giveUp = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
    try {
      const health = await getHealth(controller.signal);
      // An unchanged answer keeps the same state object, so a routine check re-renders nothing.
      setService((current) => serviceAnswered(current, health));
      if (syncWanted.current) {
        syncWanted.current = false;
        void syncFilesRef.current();
      }
      return true;
    } catch {
      setService(serviceUnreachable);
      // It may come back restarted, with an empty workspace.
      syncWanted.current = true;
      return false;
    } finally {
      clearTimeout(giveUp);
    }
  }, []);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    const run = async () => {
      clearTimeout(timer);
      const ok = await checkHealth();
      clearTimeout(timer);
      if (!stopped) timer = setTimeout(run, ok ? HEALTH_INTERVAL_MS : HEALTH_RETRY_MS);
    };
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      // Another tab or window may have closed files while this page was not looked at.
      syncWanted.current = true;
      void run();
    };
    const unsubscribe = onServiceUnreachable(() => {
      setService(serviceUnreachable);
      syncWanted.current = true;
      clearTimeout(timer);
      if (!stopped) timer = setTimeout(run, HEALTH_RETRY_MS);
    });
    void run();
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    window.addEventListener("online", onVisible);
    return () => {
      stopped = true;
      clearTimeout(timer);
      unsubscribe();
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
      window.removeEventListener("online", onVisible);
    };
  }, [checkHealth]);

  // ------------------------------------------------- files held by the service
  // The service keeps every opened copy until it is closed, and any page may close
  // one. The list is therefore compared with what the service holds whenever the two
  // may have drifted apart: at page load or reload, after the service was unreachable,
  // when the page is looked at again, and when the service answers 404 for a file.
  // Copies from before a reload can then be seen and closed, and files the service no
  // longer has are not shown as open.
  const syncOnce = useCallback(async () => {
    const known = listRef.current.files.map((f) => f.file_id);
    try {
      const held = await listFiles();
      const unknown = held.filter((h) => !known.includes(h.file_id) && !closing.current.has(h.file_id));
      const adopted: OpenedFile[] = [];
      let complete = true;
      for (const h of unknown) {
        try {
          adopted.push(await getFile(h.file_id));
        } catch (err) {
          if (err instanceof ServiceUnreachableError) throw err;
          // Closed in the meantime (404) is fine; anything else leaves a held file unlisted.
          if (!(err instanceof ApiError && err.status === 404)) complete = false;
        }
      }
      dispatch({ type: "synced", known, held: held.map((h) => h.file_id), adopted });
      setListState("known");
      if (!complete) syncWanted.current = true;
    } catch (err) {
      // Asked again at the next answered health check. An unreachable service is
      // reported by the health check; any other failure is said next to the list.
      syncWanted.current = true;
      if (!(err instanceof ServiceUnreachableError)) setListState((state) => (state === "known" ? state : "failed"));
    }
  }, []);

  /** Compare the list with the service. Calls made while one comparison runs are folded into one more. */
  const syncFiles = useCallback(async () => {
    if (syncing.current) {
      syncAgain.current = true;
      return;
    }
    syncing.current = true;
    try {
      // Bounded, so a service that keeps answering 404 for a file it lists cannot keep the page asking.
      for (let pass = 0; pass < 3; pass++) {
        syncAgain.current = false;
        await syncOnce();
        if (!syncAgain.current) break;
      }
    } finally {
      syncing.current = false;
    }
  }, [syncOnce]);

  syncFilesRef.current = syncFiles;
  useEffect(() => onFileNotHeld(() => void syncFiles()), [syncFiles]);

  // Files are opened one after another; a failure is recorded and the rest continue.
  // A dropped folder is not sent at all: it is listed with the reason.
  const handleFiles = useCallback(async (incoming: File[], folders: string[] = []) => {
    const jobs = incoming.map((file) => ({ file, key: `p${counter.current++}` }));
    const refused = folders.map((name) => ({ key: `p${counter.current++}`, name, status: "failed" as const, message: FOLDER_MESSAGE }));
    setPending((p) => [...p, ...jobs.map((j) => ({ key: j.key, name: j.file.name, status: "opening" as const })), ...refused]);
    for (const { file, key } of jobs) {
      try {
        const opened = await openFile(file);
        dispatch({ type: "opened", file: opened });
        setPending((p) => p.filter((x) => x.key !== key));
      } catch (err) {
        const message = err instanceof Error ? err.message : "Could not open the file.";
        setPending((p) => p.map((x) => (x.key === key ? { ...x, status: "failed", message } : x)));
      }
    }
  }, []);

  const handleClose = useCallback(
    (fileId: string) => {
      dispatch({ type: "closed", fileId });
      // Until the service has answered, a comparison must not list the file again.
      closing.current.add(fileId);
      closeFile(fileId).then(
        () => closing.current.delete(fileId),
        (err: unknown) => {
          closing.current.delete(fileId);
          // Unreachable: the health check takes over, and the list is compared again on
          // reconnect. Any other failure means the service may still hold the copy, so
          // compare now and show it again rather than pretend it was deleted.
          if (!(err instanceof ServiceUnreachableError)) void syncFiles();
        },
      );
    },
    [syncFiles],
  );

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
      if (files.length > 0 || folders.length > 0) void handleFiles(files, folders);
    };
    window.addEventListener("dragover", onDragOver);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("drop", onDrop);
    };
  }, [handleFiles]);

  const { files, activeId, visited, lost } = list;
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
                    onClick={() => setTab(s.id as Tab)}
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
                  onClick={() => dispatch({ type: "activated", fileId: f.file_id })}
                  title={f.display_name}
                >
                  {f.display_name}
                </button>
                <button
                  type="button"
                  className="file-close"
                  aria-label={`Close ${f.display_name}`}
                  onClick={() => handleClose(f.file_id)}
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
                    onClick={() => setPending((items) => items.filter((x) => x.key !== p.key))}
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
                onClick={() => dispatch({ type: "lostAcknowledged" })}
              >
                ×
              </button>
            </div>
          )}
          {files.length > 0 && <DropZone compact onFiles={handleFiles} />}
        </nav>

        <main className="main">
          {/* Views of files that have been shown stay mounted (hidden), so switching keeps their state. */}
          {files
            .filter((f) => visited.includes(f.file_id))
            .map((f) => (
              <FileView key={f.file_id} file={f} tab={tab} active={f.file_id === activeId} />
            ))}
          {files.length === 0 && (listState !== "unknown" || service.status === "down") && <DropZone onFiles={handleFiles} />}
        </main>
      </div>
    </div>
  );
}
