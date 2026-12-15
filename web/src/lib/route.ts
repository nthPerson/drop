import { useCallback, useEffect, useRef, useState } from "react";

/** The views that list items; an open preview draws over the last one. */
export type ListRoute = { view: "feed" } | { view: "pinned" };
export type Route = ListRoute | { view: "settings" } | { view: "item"; id: string } | { view: "machine"; name: string };

/** Who made the last change of view: the app (`navigate`, `back`) or the address (a link, the browser's Back). */
export type RouteOrigin = "app" | "address";

/** 26 Crockford base-32 characters, as the server writes them. */
const ULID = /^[0-9A-HJKMNP-TV-Z]{26}$/;
/** A machine name as the server enrols it (lowercase); one typed in capitals is read in its spelling. */
const MACHINE_NAME = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i;

/** `#/`, `#/pinned`, `#/settings`, `#/item/<ULID>` or `#/machine/<name>`; anything else is the feed. */
export function parseHash(hash: string): Route {
  const path = hash.replace(/^#/, "");
  if (path === "/pinned") return { view: "pinned" };
  if (path === "/settings") return { view: "settings" };
  const item = /^\/item\/([^/]+)$/.exec(path);
  if (item && ULID.test(item[1])) return { view: "item", id: item[1] };
  const machine = /^\/machine\/([^/]+)$/.exec(path);
  if (machine && MACHINE_NAME.test(machine[1])) return { view: "machine", name: machine[1].toLowerCase() };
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
    case "machine":
      return `#/machine/${route.name}`;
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
  origin: RouteOrigin;
}

const placeFor = (route: Route, base: ListRoute, origin: RouteOrigin): Place => ({
  route,
  base: isList(route) ? route : base,
  origin,
});

/**
 * The current view, from the URL hash. Links (`<a href={hrefFor(…)}>`), the browser's Back and
 * Forward and `navigate()` all move it. Sheets and menus never touch the hash.
 */
export function useRoute(): {
  route: Route;
  base: ListRoute;
  /** Where the last change came from; the page as loaded counts as the address's. */
  origin: RouteOrigin;
  navigate: (to: Route, opts?: { replace?: boolean }) => void;
  back: () => void;
} {
  const [place, setPlace] = useState<Place>(() => placeFor(parseHash(location.hash), { view: "feed" }, "address"));
  /** The position of the entry shown now, for numbering the next one. */
  const current = useRef(0);
  /**
   * The address `back()` left from, until the browser arrives at the entry before it. Traversal is
   * asynchronous: without this, a second `back()` meanwhile (a double tap, Escape as a delete
   * finishes) would step back once more, possibly out of the app. Anything that shows the back is
   * over clears it, or a `history.back()` that did nothing would leave every later `back()` inert.
   */
  const leavingFrom = useRef<string | null>(null);

  useEffect(() => {
    // Write the address in its one spelling (`""` becomes `#/`) and number the entry, without adding one.
    const canonical = hrefFor(parseHash(location.hash));
    if (location.hash !== canonical || entryIndex() === null) {
      history.replaceState({ dropIndex: entryIndex() ?? 0 } satisfies EntryState, "", canonical);
    }
    current.current = entryIndex() ?? 0;
    const onHashChange = () => {
      const route = parseHash(location.hash);
      // A link or a typed address made a fresh entry: number it after the one it came from, and
      // write an unknown address in its one spelling (`#/`), in place.
      const fresh = entryIndex() === null;
      // The entry `back()` went back to is the one before. Anything else (a fresh entry after a
      // `history.back()` that did nothing) is the address's, and ends the pending back.
      const origin: RouteOrigin =
        leavingFrom.current !== null && !fresh && entryIndex() === current.current - 1 ? "app" : "address";
      leavingFrom.current = null;
      const index = fresh ? current.current + 1 : (entryIndex() ?? 0);
      if (fresh || location.hash !== hrefFor(route)) {
        history.replaceState({ dropIndex: index } satisfies EntryState, "", hrefFor(route));
      }
      current.current = index;
      setPlace((p) => placeFor(route, p.base, origin));
    };
    const onPopState = () => {
      // Back to an entry with the same address: no hashchange follows, so it has arrived now.
      if (leavingFrom.current === location.hash) {
        leavingFrom.current = null;
        current.current = entryIndex() ?? 0;
      }
    };
    // A page restored from the back-forward cache is not on its way back anywhere.
    const onPageShow = () => {
      leavingFrom.current = null;
    };
    window.addEventListener("hashchange", onHashChange);
    window.addEventListener("popstate", onPopState);
    window.addEventListener("pageshow", onPageShow);
    return () => {
      window.removeEventListener("hashchange", onHashChange);
      window.removeEventListener("popstate", onPopState);
      window.removeEventListener("pageshow", onPageShow);
    };
  }, []);

  const navigate = useCallback((to: Route, opts: { replace?: boolean } = {}) => {
    const index = opts.replace ? current.current : current.current + 1;
    const state: EntryState = { dropIndex: index };
    if (opts.replace) history.replaceState(state, "", hrefFor(to));
    else history.pushState(state, "", hrefFor(to));
    current.current = index;
    leavingFrom.current = null; // a new entry: any back in progress is over
    setPlace((p) => placeFor(to, p.base, "app"));
  }, []);

  const back = useCallback(() => {
    if (leavingFrom.current !== null) return; // already on the way back
    if (current.current > 0) {
      leavingFrom.current = location.hash;
      history.back();
    }
    // Nothing of ours behind this entry: a preview closes onto its list; any other view (Settings, a
    // machine's page, a list) goes to the feed.
    else navigate(place.route.view === "item" ? place.base : { view: "feed" }, { replace: true });
  }, [navigate, place]);

  return { route: place.route, base: place.base, origin: place.origin, navigate, back };
}
