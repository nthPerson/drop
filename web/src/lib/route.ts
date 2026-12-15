import { useCallback, useEffect, useRef, useState } from "react";

/** The views that list items; an open preview draws over the last one. */
export type ListRoute = { view: "feed" } | { view: "pinned" };
export type Route = ListRoute | { view: "settings" } | { view: "item"; id: string };

/** 26 Crockford base-32 characters, as the server writes them. */
const ULID = /^[0-9A-HJKMNP-TV-Z]{26}$/;

/** `#/`, `#/pinned`, `#/settings` or `#/item/<ULID>`; anything else is the feed. */
export function parseHash(hash: string): Route {
  const path = hash.replace(/^#/, "");
  if (path === "/pinned") return { view: "pinned" };
  if (path === "/settings") return { view: "settings" };
  const item = /^\/item\/([^/]+)$/.exec(path);
  if (item && ULID.test(item[1])) return { view: "item", id: item[1] };
  return { view: "feed" };
}

export function hrefFor(route: Route): string {
  switch (route.view) {
    case "feed":
      return "#/";
    case "pinned":
      return "#/pinned";
    case "settings":
      return "#/settings";
    case "item":
      return `#/item/${route.id}`;
  }
}

const isList = (r: Route): r is ListRoute => r.view === "feed" || r.view === "pinned";

/**
 * Each history entry this page has seen carries its position: 0 for the entry the app was loaded
 * into, one more for every entry after it. `back()` leaves through history only from a later one,
 * so it never takes the reader out of the app.
 */
interface EntryState {
  dropIndex: number;
}

function entryIndex(): number | null {
  const state = history.state as Partial<EntryState> | null;
  return typeof state?.dropIndex === "number" ? state.dropIndex : null;
}

interface Place {
  route: Route;
  base: ListRoute;
}

const placeFor = (route: Route, base: ListRoute): Place => ({ route, base: isList(route) ? route : base });

/**
 * The current view, from the URL hash. Links (`<a href={hrefFor(…)}>`), the browser's Back and
 * Forward and `navigate()` all move it. Sheets and menus never touch the hash.
 */
export function useRoute(): {
  route: Route;
  base: ListRoute;
  navigate: (to: Route, opts?: { replace?: boolean }) => void;
  back: () => void;
} {
  const [place, setPlace] = useState<Place>(() => placeFor(parseHash(location.hash), { view: "feed" }));
  /** The position of the entry shown now, for numbering the next one. */
  const current = useRef(0);

  useEffect(() => {
    // Write the address in its one spelling (`""` becomes `#/`) and number the entry, without adding one.
    const canonical = hrefFor(parseHash(location.hash));
    if (location.hash !== canonical || entryIndex() === null) {
      history.replaceState({ dropIndex: entryIndex() ?? 0 } satisfies EntryState, "", canonical);
    }
    current.current = entryIndex() ?? 0;
    const onHashChange = () => {
      // A link or a typed address made a fresh entry: number it after the one it came from.
      if (entryIndex() === null) history.replaceState({ dropIndex: current.current + 1 } satisfies EntryState, "");
      current.current = entryIndex() ?? 0;
      const route = parseHash(location.hash);
      setPlace((p) => placeFor(route, p.base));
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  const navigate = useCallback((to: Route, opts: { replace?: boolean } = {}) => {
    const index = opts.replace ? current.current : current.current + 1;
    const state: EntryState = { dropIndex: index };
    if (opts.replace) history.replaceState(state, "", hrefFor(to));
    else history.pushState(state, "", hrefFor(to));
    current.current = index;
    setPlace((p) => placeFor(to, p.base));
  }, []);

  const back = useCallback(() => {
    if (current.current > 0) history.back();
    // Nothing of ours behind this entry: a preview closes onto its list; any other view goes to the feed.
    else navigate(place.route.view === "item" ? place.base : { view: "feed" }, { replace: true });
  }, [navigate, place]);

  return { route: place.route, base: place.base, navigate, back };
}
