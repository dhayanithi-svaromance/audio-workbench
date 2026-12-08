import { describe, expect, it } from "vitest";
import { emptyFileList, fileListReducer, type FileListAction, type FileListState, type ListedFile } from "./fileList";

const file = (id: string): ListedFile => ({ file_id: id, display_name: `${id}.wav` });
const run = (actions: FileListAction<ListedFile>[], from: FileListState<ListedFile> = emptyFileList()) =>
  actions.reduce(fileListReducer, from);

describe("open files", () => {
  it("shows the first opened file and keeps it active when more are opened", () => {
    const s = run([
      { type: "opened", file: file("a") },
      { type: "opened", file: file("b") },
    ]);
    expect(s.files.map((f) => f.file_id)).toEqual(["a", "b"]);
    expect(s.activeId).toBe("a");
    expect(s.visited).toEqual(["a"]);
  });

  it("a close that arrives just after an open does not lose the new file (stale-closure race)", () => {
    // a is open; e finishes opening; the user's click on "Close a" is handled next.
    const s = run([
      { type: "opened", file: file("a") },
      { type: "opened", file: file("e") },
      { type: "closed", fileId: "a" },
    ]);
    expect(s.files.map((f) => f.file_id)).toEqual(["e"]);
    expect(s.activeId).toBe("e");
    expect(s.visited).toEqual(["e"]);
  });

  it("closing the active file shows another; closing the last shows none", () => {
    let s = run([
      { type: "opened", file: file("a") },
      { type: "opened", file: file("b") },
      { type: "activated", fileId: "b" },
      { type: "closed", fileId: "b" },
    ]);
    expect(s.activeId).toBe("a");
    s = run([{ type: "closed", fileId: "a" }], s);
    expect(s).toEqual(emptyFileList());
  });

  it("closing an inactive file keeps the active one", () => {
    const s = run([
      { type: "opened", file: file("a") },
      { type: "opened", file: file("b") },
      { type: "closed", fileId: "b" },
    ]);
    expect(s.activeId).toBe("a");
  });

  it("remembers which files have been shown, so their views can stay mounted", () => {
    const s = run([
      { type: "opened", file: file("a") },
      { type: "opened", file: file("b") },
      { type: "opened", file: file("c") },
      { type: "activated", fileId: "c" },
      { type: "activated", fileId: "a" },
    ]);
    expect(s.visited).toEqual(["a", "c"]);
    expect(s.activeId).toBe("a");
  });

  it("ignores duplicates and unknown ids", () => {
    const base = run([{ type: "opened", file: file("a") }]);
    expect(run([{ type: "opened", file: file("a") }], base)).toBe(base);
    expect(run([{ type: "closed", fileId: "zzz" }], base)).toBe(base);
    expect(run([{ type: "activated", fileId: "zzz" }], base)).toBe(base);
  });
});

describe("syncing with the service", () => {
  it("adopts files the service already holds (page reload) and shows the first", () => {
    const s = run([{ type: "synced", known: [], held: ["a", "b"], adopted: [file("a"), file("b")] }]);
    expect(s.files.map((f) => f.file_id)).toEqual(["a", "b"]);
    expect(s.activeId).toBe("a");
    expect(s.lost).toEqual([]);
  });

  it("drops files the service no longer holds and names them (service restarted)", () => {
    const base = run([
      { type: "opened", file: file("a") },
      { type: "opened", file: file("b") },
    ]);
    const s = run([{ type: "synced", known: ["a", "b"], held: [], adopted: [] }], base);
    expect(s.files).toEqual([]);
    expect(s.activeId).toBeNull();
    expect(s.lost).toEqual(["a.wav", "b.wav"]);
    expect(run([{ type: "lostAcknowledged" }], s).lost).toEqual([]);
  });

  it("keeps a file opened while the sync was running", () => {
    // The sync started knowing only "a"; "n" was opened before its (older) answer arrived.
    const base = run([
      { type: "opened", file: file("a") },
      { type: "opened", file: file("n") },
    ]);
    const s = run([{ type: "synced", known: ["a"], held: ["a"], adopted: [] }], base);
    expect(s).toBe(base);
  });

  it("does not add a file twice when a sync and an open report the same file", () => {
    const base = run([{ type: "opened", file: file("a") }]);
    const s = run([{ type: "synced", known: [], held: ["a"], adopted: [file("a")] }], base);
    expect(s).toBe(base);
  });
});
