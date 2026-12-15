import { useCallback, useEffect, useLayoutEffect, useRef, type RefObject } from "react";
import { ACTION_TIMEOUT_MS, api, DEVICE_KEY } from "../api/client";
import type { Item } from "../api/types";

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

/** The nearest ancestor that scrolls (the feed): "half the viewport" is half of what it shows. */
function scrollArea(el: Element): HTMLElement | null {
  for (let node = el.parentElement; node; node = node.parentElement) {
    if (/(auto|scroll)/.test(getComputedStyle(node).overflowY)) return node;
  }
  return null;
}

/**
 * The same rule as `onScreen`, measured from the boxes: for a scroll that crosses no threshold of
 * the observer's, which are fractions of the card (a card many times taller than the feed moves
 * a long way between two).
 */
function measuredOnScreen(el: Element, area: HTMLElement | null): boolean {
  const card = el.getBoundingClientRect();
  const view = area ? area.getBoundingClientRect() : { top: 0, bottom: window.innerHeight, height: window.innerHeight };
  const visible = Math.min(card.bottom, view.bottom) - Math.max(card.top, view.top);
  if (visible <= 0 || card.height <= 0) return false;
  return visible / card.height >= 0.5 || (view.height > 0 && visible >= view.height / 2);
}

/** A seen the server recorded: the item, and the device the request named. */
export interface SeenRecorded {
  itemId: string;
  device: string | null;
}
const recordedListeners = new Set<(news: SeenRecorded) => void>();

/**
 * Hears of every seen the server recorded from this page, whichever card or preview sent it, so
 * the feed's copy of the item and the unread count follow at once, without waiting for the
 * `item.seen` event. Returns the unsubscribe.
 */
export function onSeenRecorded(listener: (news: SeenRecorded) => void): () => void {
  recordedListeners.add(listener);
  return () => {
    recordedListeners.delete(listener);
  };
}

/**
 * `PUT /items/{id}/seen`. True when the server recorded it for this device (`seen_at` set); false
 * when it answered `seen_at: null` (the item is not for the device the request named), which no
 * retry changes. Throws when the request failed.
 */
export async function putSeen(itemId: string): Promise<boolean> {
  const device = localStorage.getItem(DEVICE_KEY);
  const answer = await api<{ seen_at?: unknown } | undefined>(`/items/${encodeURIComponent(itemId)}/seen`, {
    method: "PUT",
    body: {},
    timeoutMs: ACTION_TIMEOUT_MS,
  });
  const recorded = typeof answer?.seen_at === "string";
  if (recorded) for (const listener of recordedListeners) listener({ itemId, device });
  return recorded;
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
  /** After the server has recorded it (not after an answer with `seen_at: null`). */
  onSeen: () => void;
}

/**
 * The seen rule (UI §5.2, decision 11). While `active`, the card counts as on screen when at least
 * half of it is visible or it covers at least half of the area its feed scrolls in (the window if
 * none), and it is in no hidden or inert layer; while it is, and the window has the focus and the
 * tab is visible, a `SEEN_AFTER_MS` clock
 * runs. Anything dropping (scrolling away, a blur, the tab going to the background, a dialog over
 * it, another view) stops the clock, and it starts from zero next time. When it runs out,
 * `PUT /items/{id}/seen` is sent once, then `onSeen()`.
 *
 * Returns `markSeen()`, for a card used before then (any of its buttons or links): it sends the same
 * PUT at once, without waiting for the answer, and never fails the action that called it. One PUT
 * per item at a time: a second call, or the clock, while one is in flight or after it succeeded
 * sends nothing. A failed PUT leaves the item unread and is tried again at the next qualifying
 * moment (the clock running out again after a change, or the next use), never in a loop. An
 * answer with `seen_at: null` leaves it unread too, and this card sends nothing more for it until it
 * turns inactive and active again.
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
    putSeen(itemId).then(
      (recorded) => {
        // Not recorded: the server would answer the same again, so no retry.
        if (recorded && mounted.current) onSeenRef.current();
      },
      () => {
        // Still unread: the next qualifying moment tries again.
        if (sentFor.current === itemId) sentFor.current = null;
      },
    );
  }, [itemId]);

  // A card that stops being for this device (its delivery cancelled) may be delivered to it again
  // later: an earlier unrecorded answer then no longer stands in the way.
  useEffect(() => {
    if (!active) sentFor.current = null;
  }, [active]);

  useEffect(() => {
    const el = ref.current;
    if (!active || !el || typeof IntersectionObserver === "undefined") return;
    const area = scrollArea(el);
    let intersecting = false;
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
        if (last) {
          intersecting = last.isIntersecting;
          visible = onScreen(last);
        }
        update();
      },
      { root: area, threshold: THRESHOLDS },
    );
    io.observe(el);
    // While any of it is in view, every scroll measures it again (see `measuredOnScreen`).
    const scroller: HTMLElement | Window = area ?? window;
    const remeasure = () => {
      if (!intersecting) return;
      visible = measuredOnScreen(el, area);
      update();
    };
    scroller.addEventListener("scroll", remeasure, { passive: true });
    window.addEventListener("resize", remeasure);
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
      scroller.removeEventListener("scroll", remeasure);
      window.removeEventListener("resize", remeasure);
      window.removeEventListener("focus", update);
      window.removeEventListener("blur", update);
      document.removeEventListener("visibilitychange", update);
    };
  }, [ref, active, send]);

  return useCallback(() => {
    if (active) send();
  }, [active, send]);
}

/**
 * Opening an item's preview is acting on it (rider c), however it was opened (a card, a typed or
 * linked address): once `item` is loaded and for this device and unread, `PUT /items/{id}/seen` is
 * sent once for this open. Sent in a layout effect, so before any of the preview's buttons can be
 * used. Only while the page is visible: a preview loaded in a background tab marks it when the tab
 * comes to the front. A failure is not retried in this open and never shows.
 */
export function useSeenOnOpen(item: Item | null): void {
  const tried = useRef<string | null>(null);
  const due = item !== null && item.for_this_device && !item.seen ? item.id : null;
  useLayoutEffect(() => {
    if (due === null || tried.current === due) return;
    const mark = () => {
      if (document.visibilityState !== "visible" || tried.current === due) return;
      tried.current = due;
      putSeen(due).catch(() => {
        // Still unread: the card or the next open tries again.
      });
    };
    mark();
    if (tried.current === due) return;
    document.addEventListener("visibilitychange", mark);
    return () => document.removeEventListener("visibilitychange", mark);
  }, [due]);
}
