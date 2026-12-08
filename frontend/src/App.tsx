import { useCallback, useEffect, useRef, useState } from "react";
import { closeFile, getHealth, openFile, type Health, type OpenedFile } from "./api";
import { DropZone } from "./components/DropZone";
import { FileView, type Tab } from "./components/FileView";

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

interface Pending {
  key: string;
  name: string;
  status: "opening" | "failed";
  message?: string;
}

type ServiceState = { status: "checking" } | { status: "ok"; health: Health } | { status: "down" };

export default function App() {
  const [service, setService] = useState<ServiceState>({ status: "checking" });
  const [files, setFiles] = useState<OpenedFile[]>([]);
  const [pending, setPending] = useState<Pending[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("overview");
  const counter = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    getHealth(controller.signal)
      .then((health) => setService({ status: "ok", health }))
      .catch(() => {
        if (!controller.signal.aborted) setService({ status: "down" });
      });
    return () => controller.abort();
  }, []);

  // Files are opened one after another; a failure is recorded and the rest continue.
  const handleFiles = useCallback(async (incoming: File[]) => {
    const jobs = incoming.map((file) => ({ file, key: `p${counter.current++}` }));
    setPending((p) => [...p, ...jobs.map((j) => ({ key: j.key, name: j.file.name, status: "opening" as const }))]);
    for (const { file, key } of jobs) {
      try {
        const opened = await openFile(file);
        setFiles((f) => [...f, opened]);
        setActiveId((current) => current ?? opened.file_id);
        setPending((p) => p.filter((x) => x.key !== key));
      } catch (err) {
        const message = err instanceof Error ? err.message : "Could not open the file.";
        setPending((p) => p.map((x) => (x.key === key ? { ...x, status: "failed", message } : x)));
      }
    }
  }, []);

  const handleClose = (fileId: string) => {
    void closeFile(fileId);
    const rest = files.filter((x) => x.file_id !== fileId);
    setFiles(rest);
    if (activeId === fileId) setActiveId(rest[0]?.file_id ?? null);
  };

  const active = files.find((f) => f.file_id === activeId) ?? null;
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
          The Audio Workbench service is not running on this computer. Start it with{" "}
          <code>audio-workbench serve</code> and reload this page.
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
                  <span className="section section-planned" aria-disabled="true" title={`Planned for phase ${s.phase}`}>
                    {s.label} <span className="planned">planned · phase {s.phase}</span>
                  </span>
                )}
              </li>
            ))}
          </ul>

          <h2 className="sidebar-title">Open files</h2>
          {files.length === 0 && pending.length === 0 && <p className="muted small">None yet.</p>}
          <ul className="files">
            {files.map((f) => (
              <li key={f.file_id} className={f.file_id === activeId ? "file file-active" : "file"}>
                <button
                  type="button"
                  className="file-name"
                  aria-current={f.file_id === activeId ? "true" : undefined}
                  onClick={() => setActiveId(f.file_id)}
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
                    onClick={() => setPending((list) => list.filter((x) => x.key !== p.key))}
                  >
                    ×
                  </button>
                )}
              </li>
            ))}
          </ul>
          {files.length > 0 && <DropZone compact onFiles={handleFiles} />}
        </nav>

        <main className="main">
          {active ? (
            <FileView key={active.file_id} file={active} tab={tab} />
          ) : (
            <DropZone onFiles={handleFiles} />
          )}
        </main>
      </div>
    </div>
  );
}
