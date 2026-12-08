/**
 * What a drop holds. A dropped folder arrives looking like a file the browser then
 * cannot read, so folders are told apart here, before anything is sent, and named
 * to the user instead of failing as an upload.
 */

/** The part of FileSystemEntry that is used. */
export interface DroppedEntry {
  isDirectory: boolean;
  name: string;
}

/** The part of DataTransferItem that is used. */
export interface DroppedItem<F> {
  kind: string;
  getAsFile: () => F | null;
  webkitGetAsEntry?: () => DroppedEntry | null;
}

/** The part of DataTransfer that is used. */
export interface DroppedData<F> {
  items?: ArrayLike<DroppedItem<F>> | null;
  files?: ArrayLike<F> | null;
}

export interface Dropped<F> {
  /** Files to open, in the order they were dropped. */
  files: F[];
  /** Names of dropped folders, which are not opened. */
  folders: string[];
}

export const FOLDER_MESSAGE = "This is a folder. Open the audio files inside it instead.";

/** Sort a drop into files and folders. Must be called while the drop event is being handled. */
export function droppedFiles<F>(data: DroppedData<F> | null | undefined): Dropped<F> {
  const files: F[] = [];
  const folders: string[] = [];
  const items = Array.from(data?.items ?? []).filter((item) => item.kind === "file");
  for (const item of items) {
    // Not every browser can tell: without an entry the item is treated as a file.
    const entry = typeof item.webkitGetAsEntry === "function" ? item.webkitGetAsEntry() : null;
    if (entry?.isDirectory) {
      folders.push(entry.name);
      continue;
    }
    const file = item.getAsFile();
    if (file !== null) files.push(file);
  }
  // No usable item list (an older browser): take the plain file list as it is.
  if (items.length === 0) files.push(...Array.from(data?.files ?? []));
  return { files, folders };
}
