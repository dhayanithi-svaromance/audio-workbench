/**
 * The list of open files as a pure reducer. Every change is applied to the latest
 * state, so an "opened" that lands while a "closed" is being handled cannot be
 * lost (the bug with updates computed from a stale render).
 */

export interface ListedFile {
  file_id: string;
  display_name: string;
}

export interface FileListState<T extends ListedFile> {
  files: T[];
  /** The file being shown; null only when no file is open. */
  activeId: string | null;
  /**
   * Files that have been shown at least once. Their views stay mounted (hidden) so
   * that selection, zoom, loop and playhead survive switching to another file.
   */
  visited: string[];
  /** Names of files dropped by the last sync because the service no longer holds them. */
  lost: string[];
}

export type FileListAction<T extends ListedFile> =
  | { type: "opened"; file: T }
  | { type: "closed"; fileId: string }
  | { type: "activated"; fileId: string }
  /**
   * Result of comparing with the service. `known` are the ids the UI had when the
   * comparison started, `held` the ids the service reported, `adopted` the files
   * the service holds that the UI did not know about (for example after a reload).
   */
  | { type: "synced"; known: string[]; held: string[]; adopted: T[] }
  | { type: "lostAcknowledged" };

export function emptyFileList<T extends ListedFile>(): FileListState<T> {
  return { files: [], activeId: null, visited: [], lost: [] };
}

function settle<T extends ListedFile>(state: FileListState<T>): FileListState<T> {
  const ids = state.files.map((f) => f.file_id);
  const activeId = state.activeId !== null && ids.includes(state.activeId) ? state.activeId : (ids[0] ?? null);
  const visited = state.visited.filter((id) => ids.includes(id));
  if (activeId !== null && !visited.includes(activeId)) visited.push(activeId);
  return { ...state, activeId, visited };
}

export function fileListReducer<T extends ListedFile>(
  state: FileListState<T>,
  action: FileListAction<T>,
): FileListState<T> {
  switch (action.type) {
    case "opened":
      if (state.files.some((f) => f.file_id === action.file.file_id)) return state;
      return settle({ ...state, files: [...state.files, action.file] });
    case "closed":
      if (!state.files.some((f) => f.file_id === action.fileId)) return state;
      return settle({ ...state, files: state.files.filter((f) => f.file_id !== action.fileId) });
    case "activated":
      if (!state.files.some((f) => f.file_id === action.fileId)) return state;
      return settle({ ...state, activeId: action.fileId });
    case "synced": {
      // Only files the UI already had when the sync began can be judged missing;
      // one opened while the sync was running is newer than the service's answer.
      const gone = state.files.filter((f) => action.known.includes(f.file_id) && !action.held.includes(f.file_id));
      const kept = state.files.filter((f) => !gone.includes(f));
      const added = action.adopted.filter((a) => !kept.some((f) => f.file_id === a.file_id));
      if (gone.length === 0 && added.length === 0) return state;
      const lost = gone.length > 0 ? gone.map((f) => f.display_name) : state.lost;
      return settle({ ...state, files: [...kept, ...added], lost });
    }
    case "lostAcknowledged":
      return state.lost.length === 0 ? state : { ...state, lost: [] };
  }
}
