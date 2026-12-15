import { useCallback, useEffect, useLayoutEffect, useRef, type RefObject } from "react";
import { ACTION_TIMEOUT_MS, api } from "../api/client";

/** How long a card for this device must be on screen, in a focused and visible window, to count as seen. */
export const SEEN_AFTER_MS = 2000;

/**
 * The observer reports every 5 % of the card, so both "half of it is visible" and "it covers half
 * of the viewport" (a card taller than the window) are noticed as it scrolls.
 */
const THRESHOLDS = Array.from({ length: 21 }, (_, i) => i / 20);

/** At least half of the card is visible, or what is visible of it covers at least half of the viewport. */
function onScreen(entry: IntersectionObserverEntry): boolean {
  if (!entry.isIntersecting) return false;
  if (entry.intersectionRatio >= 0.5) return true;
  const viewport = entry.rootBounds?.height ?? window.innerHeight;
  return viewport > 0 && entry.intersectionRect.height >= viewport / 2;
}

/**
 * The card is in a layer the owner cannot see: a view that is hidden (the feed stays mounted under
 * Pinned, Settings or a machine's page), or anything made inert by a dialog, a preview or a sheet
 * over it. An observer can report a hidden or covered card as intersecting; this decides.
 */
function covered(el: Element): boolean {
  return el.closest("[hidden], [inert]") !== null;
}

interface Options {
  itemId: string;
  /** The item is for this device and not seen yet. Nothing is observed or sent otherwise. */
  active: boolean;
  /** After the server has recorded it. */
  onSeen: () => void;
}

/**
 * The seen rule (UI §5.2, decision 11). While `active`, the card counts as on screen when at least
 * half of it is visible or it covers at least half of the viewport, and it is in no hidden or inert
 * layer; while it is, and the window has the focus and the tab is visible, a `SEEN_AFTER_MS` clock
 * runs. Anything dropping (scrolling away, a blur, the tab going to the background, a dialog over
 * it, another view) stops the clock, and it starts from zero next time. When it runs out,
 * `PUT /items/{id}/seen` is sent once, then `onSeen()`.
 *
 * Returns `markSeen()`, for a card used before then (any of its buttons or links): it sends the same
 * PUT at once, without waiting for the answer, and never fails the action that called it. One PUT
 * per item at a time: a second call, or the clock, while one is in flight or after it succeeded
 * sends nothing. A failed PUT leaves the item unread and is tried again at the next qualifying
 * moment (the clock running out again after a change, or the next use), never in a loop.
 *
 * Without `IntersectionObserver` (an old browser) a card is never seen by the clock; using it still
 * marks it.
 */
export function useSeen(ref: RefObject<HTMLElement | null>, { itemId, active, onSeen }: Options): () => void {
  /** The item whose PUT is in flight or done. */
  const sentFor = useRef<string | null>(null);
  const mounted = useRef(true);
  const onSeenRef = useRef(onSeen);
  useLayoutEffect(() => {
    onSeenRef.current = onSeen;
  }, [onSeen]);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const send = useCallback(() => {
    if (sentFor.current === itemId) return;
    sentFor.current = itemId;
    api<unknown>(`/items/${encodeURIComponent(itemId)}/seen`, { method: "PUT", body: {}, timeoutMs: ACTION_TIMEOUT_MS }).then(
      () => {
        if (mounted.current) onSeenRef.current();
      },
      () => {
        // Still unread: the next qualifying moment tries again.
        if (sentFor.current === itemId) sentFor.current = null;
      },
    );
  }, [itemId]);

  useEffect(() => {
    const el = ref.current;
    if (!active || !el || typeof IntersectionObserver === "undefined") return;
    let visible = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const qualifies = () =>
      visible && !covered(el) && document.visibilityState === "visible" && document.hasFocus();
    const update = () => {
      if (!qualifies()) {
        clearTimeout(timer);
        timer = undefined;
      } else if (timer === undefined) {
        // Left set after it fires, so a failed PUT waits for the next change rather than looping.
        timer = setTimeout(() => {
          if (qualifies()) send();
        }, SEEN_AFTER_MS);
      }
    };

    const io = new IntersectionObserver(
      (entries) => {
        const last = entries[entries.length - 1];
        if (last) visible = onScreen(last);
        update();
      },
      { threshold: THRESHOLDS },
    );
    io.observe(el);
    // A dialog, preview or sheet opening (inert) or the view changing (hidden) moves no pixel of the
    // card the observer would notice.
    const layers = new MutationObserver(update);
    layers.observe(document.documentElement, { subtree: true, attributes: true, attributeFilter: ["hidden", "inert"] });
    window.addEventListener("focus", update);
    window.addEventListener("blur", update);
    document.addEventListener("visibilitychange", update);
    return () => {
      clearTimeout(timer);
      io.disconnect();
      layers.disconnect();
      window.removeEventListener("focus", update);
      window.removeEventListener("blur", update);
      document.removeEventListener("visibilitychange", update);
    };
  }, [ref, active, send]);

  return useCallback(() => {
    if (active) send();
  }, [active, send]);
}
