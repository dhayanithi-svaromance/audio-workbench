/**
 * What the page knows about the local service and the files it holds, without
 * React: the service status, the list of open files and the files being opened.
 * Everything that decides when to ask the service lives here, written against the
 * few API calls and page events it needs, so it can be tested with a stand-in
 * service and a stand-in clock. App.tsx only draws this state.
 */
import type { Health, HeldFile, OpenedFile } from "./api";
import { FOLDER_MESSAGE } from "./droppedFiles";
import { emptyFileList, fileListReducer, type FileListAction, type FileListState } from "./fileList";
import { serviceAnswered, serviceUnreachable, type ServiceState } from "./serviceState";

/** How often the service is asked whether it is still there. */
export const HEALTH_INTERVAL_MS = 5_000;
/** While it is not reachable, ask more often so the page recovers quickly. */
export const HEALTH_RETRY_MS = 3_000;
/** A health check that has not answered after this long counts as unreachable. */
export const HEALTH_TIMEOUT_MS = 8_000;

/** A file being opened, or one that could not be opened. */
export interface PendingFile {
  key: string;
  name: string;
  status: "opening" | "failed";
  message?: string;
}

/**
 * What is known about the files the service holds: not asked yet, answered at
 * least once, or asked without a usable answer (it is then asked again).
 */
export type ListState = "unknown" | "known" | "failed";

export interface SessionState {
  service: ServiceState;
  list: FileListState<OpenedFile>;
  pending: PendingFile[];
  listState: ListState;
}

/** The service calls the session makes. `api.ts` provides them; tests provide stand-ins. */
export interface SessionApi {
  getHealth: (signal?: AbortSignal) => Promise<Health>;
  listFiles: () => Promise<HeldFile[]>;
  getFile: (fileId: string) => Promise<OpenedFile>;
  openFile: (file: File) => Promise<OpenedFile>;
  closeFile: (fileId: string) => Promise<void>;
  onServiceUnreachable: (listener: () => void) => () => void;
  onFileNotHeld: (listener: () => void) => () => void;
  /** Whether an error means the service could not be reached at all. */
  isUnreachable: (error: unknown) => boolean;
  /** Whether an error means the service no longer holds the file. */
  isNotHeld: (error: unknown) => boolean;
}

/** The page the session lives in. */
export interface SessionPage {
  /**
   * Be called when the user comes back to the page (it becomes visible, gains
   * focus, or the network returns). Returns an unsubscribe function.
   */
  onShown: (listener: () => void) => () => void;
}

export interface Session {
  /** The current state; the same object until something changes. */
  getState: () => SessionState;
  subscribe: (listener: () => void) => () => void;
  /** Begin checking the service. Returns a function that stops it. */
  start: () => () => void;
  /** Open files one after another. Dropped folders are listed with the reason, not sent. */
  openFiles: (files: File[], folders?: string[]) => Promise<void>;
  closeFile: (fileId: string) => void;
  activate: (fileId: string) => void;
  dismissPending: (key: string) => void;
  acknowledgeLost: () => void;
}

interface EventSource {
  addEventListener: (type: string, listener: () => void) => void;
  removeEventListener: (type: string, listener: () => void) => void;
}

/** The browser page: "shown" means visible again, focused, or back online, and only while it is visible. */
export function browserPage(doc: EventSource & { visibilityState: string }, win: EventSource): SessionPage {
  return {
    onShown: (listener) => {
      const shown = () => {
        if (doc.visibilityState === "visible") listener();
      };
      doc.addEventListener("visibilitychange", shown);
      win.addEventListener("focus", shown);
      win.addEventListener("online", shown);
      return () => {
        doc.removeEventListener("visibilitychange", shown);
        win.removeEventListener("focus", shown);
        win.removeEventListener("online", shown);
      };
    },
  };
}

export function createSession(api: SessionApi, page: SessionPage): Session {
  let state: SessionState = {
    service: { status: "checking" },
    list: emptyFileList<OpenedFile>(),
    pending: [],
    listState: "unknown",
  };
  const listeners = new Set<() => void>();
  let counter = 0;

  const update = (change: Partial<SessionState>) => {
    const next = { ...state, ...change };
    if (
      next.service === state.service &&
      next.list === state.list &&
      next.pending === state.pending &&
      next.listState === state.listState
    ) {
      return; // nothing changed: nobody is told, so a routine check redraws nothing
    }
    state = next;
    listeners.forEach((listener) => listener());
  };
  const dispatch = (action: FileListAction<OpenedFile>) => update({ list: fileListReducer(state.list, action) });
  const setPending = (change: (pending: PendingFile[]) => PendingFile[]) => update({ pending: change(state.pending) });

  // ------------------------------------------------- files held by the service
  // The service keeps every opened copy until it is closed, and any page may close
  // one. The list is therefore compared with what the service holds whenever the two
  // may have drifted apart: at page load or reload, after the service was unreachable,
  // when the user comes back to the page, and when the service answers 404 for a file.
  // Copies from before a reload can then be seen and closed, and files the service no
  // longer has are not shown as open.

  // True whenever the list should be compared at the next answered health check.
  let syncWanted = true;
  let syncing = false;
  let syncAgain = false;
  // Files this page is closing: the service may still list them for a moment.
  const closing = new Set<string>();

  const syncOnce = async () => {
    const known = state.list.files.map((f) => f.file_id);
    try {
      const held = await api.listFiles();
      const unknown = held.filter((h) => !known.includes(h.file_id) && !closing.has(h.file_id));
      const adopted: OpenedFile[] = [];
      let complete = true;
      for (const h of unknown) {
        try {
          adopted.push(await api.getFile(h.file_id));
        } catch (err) {
          if (api.isUnreachable(err)) throw err;
          // Closed in the meantime is fine; anything else leaves a held file unlisted.
          if (!api.isNotHeld(err)) complete = false;
        }
      }
      // One change for the list and its state, so the page is never drawn half-updated.
      update({
        list: fileListReducer(state.list, { type: "synced", known, held: held.map((h) => h.file_id), adopted }),
        listState: "known",
      });
      if (!complete) syncWanted = true;
    } catch (err) {
      // Asked again at the next answered health check. An unreachable service is
      // reported by the health check; any other failure is said next to the list.
      syncWanted = true;
      if (!api.isUnreachable(err) && state.listState !== "known") update({ listState: "failed" });
    }
  };

  /** Compare the list with the service. Calls made while one comparison runs are folded into one more. */
  const syncFiles = async () => {
    if (syncing) {
      syncAgain = true;
      return;
    }
    syncing = true;
    try {
      // Bounded, so a service that keeps answering 404 for a file it lists cannot keep the page asking.
      for (let pass = 0; pass < 3; pass++) {
        syncAgain = false;
        await syncOnce();
        if (!syncAgain) break;
      }
    } finally {
      syncing = false;
    }
  };

  // ------------------------------------------------------------ service status
  // The badge must describe the service as it is now, not as it was at page load:
  // it is checked on a timer, when the user comes back to the page, and at once
  // whenever any request fails to reach the service.
  const checkHealth = async (): Promise<boolean> => {
    // A service that accepts the connection but never answers is not "running" either.
    const controller = new AbortController();
    const giveUp = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
    try {
      const health = await api.getHealth(controller.signal);
      // An unchanged answer keeps the same state object, so a routine check redraws nothing.
      update({ service: serviceAnswered(state.service, health) });
      if (syncWanted) {
        syncWanted = false;
        void syncFiles();
      }
      return true;
    } catch {
      update({ service: serviceUnreachable(state.service) });
      // It may come back restarted, with an empty workspace.
      syncWanted = true;
      return false;
    } finally {
      clearTimeout(giveUp);
    }
  };

  const start = () => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    const run = async () => {
      clearTimeout(timer);
      const ok = await checkHealth();
      clearTimeout(timer);
      if (!stopped) timer = setTimeout(run, ok ? HEALTH_INTERVAL_MS : HEALTH_RETRY_MS);
    };
    const stopShown = page.onShown(() => {
      // Another tab or window may have closed files while this page was not looked at.
      syncWanted = true;
      void run();
    });
    const stopUnreachable = api.onServiceUnreachable(() => {
      update({ service: serviceUnreachable(state.service) });
      syncWanted = true;
      clearTimeout(timer);
      if (!stopped) timer = setTimeout(run, HEALTH_RETRY_MS);
    });
    const stopNotHeld = api.onFileNotHeld(() => void syncFiles());
    void run();
    return () => {
      stopped = true;
      clearTimeout(timer);
      stopShown();
      stopUnreachable();
      stopNotHeld();
    };
  };

  // ------------------------------------------------------- opening and closing
  // Files are opened one after another; a failure is recorded and the rest continue.
  const openFiles = async (incoming: File[], folders: string[] = []) => {
    const jobs = incoming.map((file) => ({ file, key: `p${counter++}` }));
    const refused = folders.map((name) => ({ key: `p${counter++}`, name, status: "failed" as const, message: FOLDER_MESSAGE }));
    setPending((p) => [...p, ...jobs.map((j) => ({ key: j.key, name: j.file.name, status: "opening" as const })), ...refused]);
    for (const { file, key } of jobs) {
      try {
        const opened = await api.openFile(file);
        update({
          list: fileListReducer(state.list, { type: "opened", file: opened }),
          pending: state.pending.filter((x) => x.key !== key),
        });
      } catch (err) {
        const message = err instanceof Error ? err.message : "Could not open the file.";
        setPending((p) => p.map((x) => (x.key === key ? { ...x, status: "failed", message } : x)));
      }
    }
  };

  const closeFile = (fileId: string) => {
    dispatch({ type: "closed", fileId });
    // Until the service has answered, a comparison must not list the file again.
    closing.add(fileId);
    api.closeFile(fileId).then(
      () => void closing.delete(fileId),
      (err: unknown) => {
        closing.delete(fileId);
        // Unreachable: the health check takes over, and the list is compared again on
        // reconnect. Any other failure means the service may still hold the copy, so
        // compare now and show it again rather than pretend it was deleted.
        if (!api.isUnreachable(err)) void syncFiles();
      },
    );
  };

  return {
    getState: () => state,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    start,
    openFiles,
    closeFile,
    activate: (fileId) => dispatch({ type: "activated", fileId }),
    dismissPending: (key) => setPending((p) => (p.some((x) => x.key === key) ? p.filter((x) => x.key !== key) : p)),
    acknowledgeLost: () => dispatch({ type: "lostAcknowledged" }),
  };
}
