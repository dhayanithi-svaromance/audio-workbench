import { describe, expect, it } from "vitest";
import { droppedFiles, type DroppedItem } from "./droppedFiles";

type Named = { name: string };
const file = (name: string): Named => ({ name });
const fileItem = (name: string): DroppedItem<Named> => ({
  kind: "file",
  getAsFile: () => file(name),
  webkitGetAsEntry: () => ({ isDirectory: false, name }),
});
const folderItem = (name: string): DroppedItem<Named> => ({
  kind: "file",
  // A dropped folder still yields a File object; reading it is what fails.
  getAsFile: () => file(name),
  webkitGetAsEntry: () => ({ isDirectory: true, name }),
});

describe("what a drop holds", () => {
  it("keeps files in order and names folders instead of trying to open them", () => {
    const dropped = droppedFiles({
      items: [fileItem("a.wav"), folderItem("Album folder"), fileItem("b.flac")],
      files: [file("a.wav"), file("Album folder"), file("b.flac")],
    });
    expect(dropped.files).toEqual([file("a.wav"), file("b.flac")]);
    expect(dropped.folders).toEqual(["Album folder"]);
  });

  it("ignores dragged text and links", () => {
    const text: DroppedItem<Named> = { kind: "string", getAsFile: () => null };
    expect(droppedFiles({ items: [text, fileItem("a.wav")], files: [file("a.wav")] })).toEqual({
      files: [file("a.wav")],
      folders: [],
    });
  });

  it("treats an item as a file when the browser cannot say what it is", () => {
    const plain: DroppedItem<Named> = { kind: "file", getAsFile: () => file("a.wav") };
    const noEntry: DroppedItem<Named> = { kind: "file", getAsFile: () => file("b.wav"), webkitGetAsEntry: () => null };
    expect(droppedFiles({ items: [plain, noEntry] }).files).toEqual([file("a.wav"), file("b.wav")]);
  });

  it("falls back to the plain file list when there is no item list", () => {
    expect(droppedFiles({ files: [file("a.wav"), file("b.wav")] })).toEqual({ files: [file("a.wav"), file("b.wav")], folders: [] });
    expect(droppedFiles({ items: [], files: [file("a.wav")] }).files).toEqual([file("a.wav")]);
  });

  it("holds nothing when nothing usable was dropped", () => {
    expect(droppedFiles(null)).toEqual({ files: [], folders: [] });
    expect(droppedFiles({})).toEqual({ files: [], folders: [] });
    const unreadable: DroppedItem<Named> = { kind: "file", getAsFile: () => null };
    expect(droppedFiles({ items: [unreadable], files: [] })).toEqual({ files: [], folders: [] });
  });
});
