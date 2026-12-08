import { describe, expect, it, vi } from "vitest";
import { AppView, type AppViewProps } from "./App";
import { DropZone } from "./components/DropZone";
import { FileView } from "./components/FileView";
import { FOLDER_MESSAGE } from "./droppedFiles";
import { emptyFileList, fileListReducer } from "./fileList";
import type { SessionState } from "./session";
import { byType, elements, fire, named, textOf } from "./testing/elements";
import { openedFile } from "./testing/fixtures";

const HEALTH = { status: "ok", version: "0.1.0", schema_version: "1.0", tools: { ffmpeg: "7.1" }, max_upload_bytes: 1, processing: "local" };

function listOf(...ids: string[]) {
  return ids.reduce((state, id) => fileListReducer(state, { type: "opened", file: openedFile(id) }), emptyFileList<ReturnType<typeof openedFile>>());
}

function view(state: Partial<SessionState> = {}, tab: AppViewProps["tab"] = "overview") {
  const handlers = {
    onTab: vi.fn(),
    onFiles: vi.fn(),
    onActivate: vi.fn(),
    onClose: vi.fn(),
    onDismissPending: vi.fn(),
    onAcknowledgeLost: vi.fn(),
  };
  const full: SessionState = { service: { status: "ok", health: HEALTH }, list: listOf(), pending: [], listState: "known", ...state };
  const tree = AppView({ state: full, tab, ...handlers });
  return { tree, all: elements(tree), text: textOf(tree), handlers };
}

const status = (all: ReturnType<typeof view>["all"]) => textOf(all.find((e) => e.props.className?.toString().startsWith("service ")));

describe("open files", () => {
  it("lists every file the session holds, each with its own close button", () => {
    const { all, handlers } = view({ list: listOf("a", "b") });
    fire(named(all, "button", "Close b.wav"), "onClick");
    expect(handlers.onClose.mock.calls).toEqual([["b"]]);
    fire(named(all, "button", "b.wav"), "onClick");
    expect(handlers.onActivate.mock.calls).toEqual([["b"]]);
    expect(named(all, "button", "a.wav").props["aria-current"]).toBe("true");
    expect(named(all, "button", "b.wav").props["aria-current"]).toBeUndefined();
  });

  it("keeps the view of every file that has been shown, and shows only the active one", () => {
    const list = fileListReducer(listOf("a", "b", "c"), { type: "activated", fileId: "b" });
    const views = byType(view({ list }).all, FileView);
    // a and b have been shown; c has not, so nothing is requested for it yet.
    expect(views.map((v) => [(v.props.file as { file_id: string }).file_id, v.props.active])).toEqual([
      ["a", false],
      ["b", true],
    ]);
  });

  it("offers the compact picker beside the list, and the large drop zone only when no file is open", () => {
    const open = byType(view({ list: listOf("a") }).all, DropZone);
    expect(open.map((zone) => zone.props.compact)).toEqual([true]);
    const none = view();
    expect(byType(none.all, DropZone).map((zone) => zone.props.compact)).toEqual([undefined]);
    expect(none.text).toContain("None yet.");
    (byType(none.all, DropZone)[0]?.props.onFiles as AppViewProps["onFiles"])([], ["Album folder"]);
    expect(none.handlers.onFiles).toHaveBeenCalledWith([], ["Album folder"]);
  });

  it("does not say 'none' or offer the drop zone before the service has said what it holds", () => {
    const { all, text } = view({ service: { status: "checking" }, listState: "unknown" });
    expect(text).toContain("Checking…");
    expect(text).not.toContain("None yet.");
    expect(byType(all, DropZone)).toEqual([]);
  });

  it("says so, and still lets files be opened, when the list could not be fetched", () => {
    // The reported case: one failed listing left "Checking..." and no drop zone for good.
    const { all, text } = view({ listState: "failed" });
    expect(text).toContain("Could not list the files the service already holds. Trying again; you can still open files.");
    expect(text).not.toContain("Checking…");
    expect(byType(all, DropZone)).toHaveLength(1);
  });

  it("shows files being opened, and failures with the reason and a way to dismiss them", () => {
    const { all, text, handlers } = view({
      pending: [
        { key: "p0", name: "long.wav", status: "opening" },
        { key: "p1", name: "Album folder", status: "failed", message: FOLDER_MESSAGE },
      ],
    });
    expect(text).toContain("long.wavOpening…");
    expect(text).toContain(`Album folderCould not open: ${FOLDER_MESSAGE}`);
    expect(all.filter((e) => e.props.role === "alert").map((e) => textOf(e))).toEqual([`Could not open: ${FOLDER_MESSAGE}`]);
    fire(named(all, "button", "Dismiss Album folder"), "onClick");
    expect(handlers.onDismissPending.mock.calls).toEqual([["p1"]]);
    expect(all.some((e) => e.props["aria-label"] === "Dismiss long.wav")).toBe(false);
  });

  it("names files the service no longer holds until the notice is dismissed", () => {
    const list = { ...listOf("a"), lost: ["b.wav"] };
    const { all, text, handlers } = view({ list });
    expect(text).toContain("No longer held by the service (it was restarted, or the file was closed elsewhere): b.wav. Open it again to continue.");
    fire(named(all, "button", "Dismiss this notice"), "onClick");
    expect(handlers.onAcknowledgeLost).toHaveBeenCalledTimes(1);
    expect(view({ list: listOf("a") }).text).not.toContain("No longer held");
  });
});

describe("service status", () => {
  it("describes the service as it is", () => {
    expect(status(view({ service: { status: "checking" } }).all)).toBe("Connecting to the local service…");
    expect(status(view().all)).toBe("Local processing · FFmpeg 7.1");
    expect(status(view({ service: { status: "down" } }).all)).toBe("Local service not reachable");
  });

  it("explains an unreachable service in an alert, and only then", () => {
    const down = view({ service: { status: "down" }, listState: "unknown" });
    const alerts = down.all.filter((e) => e.props.role === "alert");
    expect(alerts).toHaveLength(1);
    expect(textOf(alerts[0])).toContain("is not reachable, so files cannot be opened, decoded or played right now");
    expect(down.text).toContain("Not known while the service is unreachable.");
    expect(down.text).not.toContain("Failed to fetch");
    expect(view().all.filter((e) => e.props.role === "alert")).toEqual([]);
  });
});

describe("sections", () => {
  it("switch between the built sections", () => {
    const { all, handlers } = view({}, "technical");
    expect(named(all, "button", "Technical").props["aria-current"]).toBe("page");
    expect(named(all, "button", "Overview").props["aria-current"]).toBeUndefined();
    fire(named(all, "button", "Overview"), "onClick");
    expect(handlers.onTab.mock.calls).toEqual([["overview"]]);
  });

  it("mark unbuilt sections with the word 'planned', apart from the phase number that narrow screens drop", () => {
    const { all } = view();
    const planned = all.filter((e) => e.props.className === "section section-planned");
    expect(planned.length).toBeGreaterThan(5);
    for (const section of planned) {
      const marker = elements(section).find((e) => e.props.className === "planned");
      const phase = elements(section).find((e) => e.props.className === "planned-phase");
      expect(textOf(marker)).toMatch(/^planned · phase \d$/);
      // Hiding the phase span (see styles.css) must leave the word itself.
      expect(textOf(marker).replace(textOf(phase), "")).toBe("planned");
      expect(section.type).toBe("span"); // not a button: nothing happens on click
    }
  });
});
