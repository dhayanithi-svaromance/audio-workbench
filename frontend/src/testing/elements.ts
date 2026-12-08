/**
 * Test helper: look inside the element tree a hook-free component returns, without
 * a browser. Event handlers can be called directly from the props of the elements
 * found, which checks what a button or field is wired to.
 */
import { Fragment, isValidElement, type ReactElement, type ReactNode } from "react";

type AnyProps = Record<string, unknown> & { children?: ReactNode };
type FunctionComponent = (props: never) => ReactNode;

/**
 * Every element in the tree, parents before children. Function components are
 * listed but not looked into, unless they are named in `expand` (they must not use
 * hooks, since nothing is rendering them).
 */
export function elements(node: ReactNode, expand: readonly FunctionComponent[] = []): ReactElement<AnyProps>[] {
  if (Array.isArray(node)) return node.flatMap((child: ReactNode) => elements(child, expand));
  if (!isValidElement<AnyProps>(node)) return [];
  if (node.type === Fragment) return elements(node.props.children, expand);
  if (typeof node.type === "function") {
    const component = node.type as unknown as FunctionComponent;
    if (!expand.includes(component)) return [node];
    return [node, ...elements((component as (props: AnyProps) => ReactNode)(node.props), expand)];
  }
  return [node, ...elements(node.props.children, expand)];
}

/** The text an element tree would show, in order. */
export function textOf(node: ReactNode, expand: readonly FunctionComponent[] = []): string {
  if (Array.isArray(node)) return node.map((child: ReactNode) => textOf(child, expand)).join("");
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (!isValidElement<AnyProps>(node)) return "";
  if (typeof node.type === "function" && node.type !== Fragment) {
    const component = node.type as unknown as FunctionComponent;
    if (!expand.includes(component)) return "";
    return textOf((component as (props: AnyProps) => ReactNode)(node.props), expand);
  }
  return textOf(node.props.children, expand);
}

/** Elements of one host type ("button", "input", ...) or of one component. */
export function byType(tree: ReactElement<AnyProps>[], type: string | FunctionComponent): ReactElement<AnyProps>[] {
  return tree.filter((element) => element.type === type);
}

/** The one element with this accessible name (aria-label) or visible text. Throws when there is not exactly one. */
export function named(tree: ReactElement<AnyProps>[], type: string, name: string): ReactElement<AnyProps> {
  const found = byType(tree, type).filter((element) => element.props["aria-label"] === name || textOf(element).trim() === name);
  if (found.length !== 1) throw new Error(`expected one <${type}> named "${name}", found ${found.length}`);
  return found[0] as ReactElement<AnyProps>;
}

/** Call an event handler prop of an element, as the browser would. */
export function fire(element: ReactElement<AnyProps>, handler: string, event: unknown = {}): void {
  const fn = element.props[handler];
  if (typeof fn !== "function") throw new Error(`element has no ${handler} handler`);
  (fn as (event: unknown) => void)(event);
}
