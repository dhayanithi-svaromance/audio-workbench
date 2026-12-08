/** Watching the operating system's light/dark setting, so canvases can repaint in the new palette. */

/** The part of MediaQueryList that is used. */
export interface MediaQueryLike {
  addEventListener: (type: "change", listener: () => void) => void;
  removeEventListener: (type: "change", listener: () => void) => void;
}

export const DARK_SCHEME_QUERY = "(prefers-color-scheme: dark)";

/**
 * Call `onChange` whenever the colour scheme flips. CSS follows the scheme by
 * itself; a canvas does not, and must be redrawn with freshly read colours.
 * Returns a function that stops watching.
 */
export function watchColourScheme(matchMedia: (query: string) => MediaQueryLike, onChange: () => void): () => void {
  const query = matchMedia(DARK_SCHEME_QUERY);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}
