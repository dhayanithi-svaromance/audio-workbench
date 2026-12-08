import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { NO_DRAFTS, NOT_EDITING, revertDraft, typeDraft, type DraftMessage, type SelectionDrafts } from "../selectionEdit";
import { byType, elements, fire, named, textOf } from "../testing/elements";
import { SelectionFields, SelectionFieldsView, type SelectionFieldsViewProps } from "./SelectionFields";

function view(overrides: Partial<SelectionFieldsViewProps> = {}) {
  const handlers = { onType: vi.fn(), onCommit: vi.fn(), onRevert: vi.fn(), onClear: vi.fn() };
  const props: SelectionFieldsViewProps = {
    selection: { start: 2, end: 8 },
    duration: 20,
    loop: false,
    drafts: NO_DRAFTS,
    message: null,
    ...handlers,
    ...overrides,
  };
  const tree = SelectionFieldsView(props);
  const all = elements(tree);
  const [start, end] = byType(all, "input");
  if (!start || !end) throw new Error("expected two fields");
  return { tree, all, start, end, handlers };
}

const key = (name: string) => ({ key: name, preventDefault: vi.fn() });

describe("the Start and End fields", () => {
  it("only report what is typed: a keystroke never commits anything", () => {
    // The reported case: every keystroke rewrote the selection (typing "15" passed through "1").
    const { end, handlers } = view();
    fire(end, "onChange", { target: { value: "1" } });
    fire(end, "onChange", { target: { value: "15" } });
    expect(handlers.onType.mock.calls).toEqual([
      ["end", "1"],
      ["end", "15"],
    ]);
    expect(handlers.onCommit).not.toHaveBeenCalled();
    expect(handlers.onRevert).not.toHaveBeenCalled();
    expect(handlers.onClear).not.toHaveBeenCalled();
  });

  it("commit on Enter and on leaving the field, each for its own edge", () => {
    const { start, end, handlers } = view();
    const enter = key("Enter");
    fire(end, "onKeyDown", enter);
    expect(handlers.onCommit.mock.calls).toEqual([["end"]]);
    expect(enter.preventDefault).toHaveBeenCalled();
    fire(start, "onBlur");
    expect(handlers.onCommit.mock.calls).toEqual([["end"], ["start"]]);
  });

  it("put the current value back on Escape and leave other keys alone", () => {
    const { start, handlers } = view();
    fire(start, "onKeyDown", key("Escape"));
    expect(handlers.onRevert.mock.calls).toEqual([["start"]]);
    for (const name of ["1", "ArrowUp", "Tab", "Backspace", "."]) {
      const press = key(name);
      fire(start, "onKeyDown", press);
      expect(press.preventDefault).not.toHaveBeenCalled();
    }
    expect(handlers.onCommit).not.toHaveBeenCalled();
    expect(handlers.onRevert).toHaveBeenCalledTimes(1);
  });

  it("show what is typed while it is typed, and the selection otherwise", () => {
    const { start, end } = view({ drafts: { start: "9", end: null } });
    expect(start.props.value).toBe("9");
    expect(end.props.value).toBe("8.000");
    const empty = view({ selection: null });
    expect(empty.start.props.value).toBe("");
    expect(textOf(empty.tree)).toContain("Drag on the waveform to select a region.");
    expect(named(empty.all, "button", "Clear").props.disabled).toBe(true);
  });

  it("mark only the refused field as invalid and say why", () => {
    const message: DraftMessage = { kind: "error", edge: "start", text: "Start must be before End (8.000 s)." };
    const drafts: SelectionDrafts = { start: "9", end: "7" };
    const { start, end, all } = view({ drafts, message });
    expect(start.props["aria-invalid"]).toBe(true);
    expect(end.props["aria-invalid"]).toBeUndefined();
    const alert = all.find((element) => element.props.role === "alert");
    expect(textOf(alert)).toBe("Start must be before End (8.000 s).");
    // A note (a value limited to the file) is a status, not an error.
    const noted = view({ message: { kind: "note", edge: "end", text: "End was limited to the length of the file (20.000 s)." } });
    expect(noted.end.props["aria-invalid"]).toBeUndefined();
    expect(noted.all.some((element) => element.props.role === "alert")).toBe(false);
  });

  it("give a sub-millisecond selection enough decimals to show its edges and a non-zero length", () => {
    const { start, end, tree } = view({ selection: { start: 7.498123, end: 7.498583 } });
    expect(start.props.value).toBe("7.498123");
    expect(end.props.value).toBe("7.498583");
    expect(textOf(tree)).toContain("Length 0:00.000460");
  });

  it("say when a selection is too short to loop, and not for one of exactly 50 ms", () => {
    const note = "shorter than 50 ms, so it is played once instead of looped";
    expect(textOf(view({ selection: { start: 0.1, end: 0.14 }, loop: true }).tree)).toContain(note);
    expect(textOf(view({ selection: { start: 0.1, end: 0.14 }, loop: false }).tree)).not.toContain(note);
    // The reported case: 0.1 to 0.15 is 50 ms, although 0.15 - 0.1 < 0.05 in floating point.
    expect(textOf(view({ selection: { start: 0.1, end: 0.15 }, loop: true }).tree)).not.toContain(note);
  });

  it("clear the selection from the Clear button", () => {
    const { all, handlers } = view();
    fire(named(all, "button", "Clear"), "onClick");
    expect(handlers.onClear).toHaveBeenCalledTimes(1);
  });

  it("render with their state holder", () => {
    const html = renderToStaticMarkup(
      createElement(SelectionFields, { selection: { start: 2, end: 8 }, duration: 20, loop: false, onChange: () => undefined }),
    );
    expect(html).toContain('value="2.000"');
    expect(html).toContain('value="8.000"');
    expect(html).toContain("Length 0:06.000");
  });
});

describe("what is typed and not yet applied", () => {
  it("keeps each keystroke in its own field", () => {
    const typed = typeDraft(typeDraft(NOT_EDITING, "end", "1"), "end", "15");
    expect(typed.drafts).toEqual({ start: null, end: "15" });
    expect(typeDraft(typed, "start", "3").drafts).toEqual({ start: "3", end: "15" });
    expect(NOT_EDITING.drafts).toEqual(NO_DRAFTS);
  });

  it("drops a field's text and its own message on Escape, keeping a message about the other field", () => {
    const message: DraftMessage = { kind: "error", edge: "start", text: "Start must be before End (8.000 s)." };
    const editing = { drafts: { start: "9", end: "7" }, message };
    expect(revertDraft(editing, "end")).toEqual({ drafts: { start: "9", end: null }, message });
    expect(revertDraft(editing, "start")).toEqual({ drafts: { start: null, end: "7" }, message: null });
  });
});
