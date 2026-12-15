import { useSyncExternalStore } from "react";

/** The desktop layout's breakpoint; `styles.css` uses the same width. */
const WIDE = "(min-width: 900px)";

// Without `matchMedia` (jsdom) the desktop layout is assumed.
const hasMatchMedia = () => typeof window.matchMedia === "function";

function subscribe(onChange: () => void): () => void {
  if (!hasMatchMedia()) return () => {};
  const query = window.matchMedia(WIDE);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

const isWide = () => !hasMatchMedia() || window.matchMedia(WIDE).matches;

/** Whether the window is 900 px or wider; follows resizes and rotation. */
export function useWide(): boolean {
  return useSyncExternalStore(subscribe, isWide);
}
