import { Fragment, useCallback, useEffect, useEffectEvent, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { api, SignedOutError, waitForSignIn } from "../api/client";
import { subscribe } from "../api/events";
import { ApiError, type DeviceInfo, type Item, type ItemPage } from "../api/types";
import { dayKey, dayLabel } from "../lib/format";
import { ItemCard } from "./ItemCard";
import { Notices } from "./Notices";
import { onSeenRecorded } from "./useSeen";

const PAGE_SIZE = 50;
const STICK_THRESHOLD_PX = 80;

export interface FeedState {
  /** Oldest first; ULIDs sort by creation time. */
  items: Item[];
  /** Cursor for the next older page; `null` once the oldest item is loaded. */
  nextBefore: string | null;
  loaded: boolean;
}

const byId = (a: Item, b: Item) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);

export function upsert(state: FeedState, item: Item): FeedState {
  const i = state.items.findIndex((x) => x.id === item.id);
  if (i >= 0) {
    const items = state.items.slice();
    items[i] = item;
    return { ...state, items };
  }
  // An item older than the loaded window arrives with its own page later.
  const oldest = state.items[0];
  if (state.loaded && state.nextBefore !== null && oldest && item.id < oldest.id) return state;
  return { ...state, items: [...state.items, item].sort(byId) };
}

/** Adds an older page (newest first, as the server sends it) and moves the cursor. */
export function mergePage(state: FeedState, page: ItemPage): FeedState {
  const known = new Set(state.items.map((x) => x.id));
  const items = [...state.items, ...page.items.filter((x) => !known.has(x.id))].sort(byId);
  return { items, nextBefore: page.next_before, loaded: true };
}

/**
 * Merges a fresh copy of the newest page. The page is authoritative for its own id range — from
 * its oldest item (or the start of the feed when `next_before` is null) up to its newest — so items
 * in that range it no longer lists are dropped (deleted or expired meanwhile) and listed ones
 * replace stale copies. Older pages already loaded, their cursor, and live items newer than the
 * page are kept. When the whole page is newer than everything loaded and more lies below it (over
 * a page arrived while disconnected), the feed restarts from the page, so no unseen gap is left
 * between the old and new ranges.
 */
export function refreshMerge(state: FeedState, page: ItemPage): FeedState {
  const fresh = page.items;
  const freshIds = new Set(fresh.map((x) => x.id));
  const newest = fresh[0]?.id;
  const oldest = page.next_before === null ? undefined : fresh[fresh.length - 1]?.id;
  const newestLoaded = state.items[state.items.length - 1]?.id;
  if (oldest !== undefined && newestLoaded !== undefined && oldest > newestLoaded) {
    return { items: [...fresh].sort(byId), nextBefore: page.next_before, loaded: true };
  }
  const covered = (id: string) => (oldest === undefined || id >= oldest) && (newest === undefined || id <= newest);
  const kept = state.items.filter((x) => !freshIds.has(x.id) && !covered(x.id));
  const olderLoaded = oldest !== undefined && kept.some((x) => x.id < oldest);
  return {
    items: [...kept, ...fresh].sort(byId),
    nextBefore: state.loaded && olderLoaded ? state.nextBefore : page.next_before,
    loaded: true,
  };
}

export function removeItem(state: FeedState, id: string): FeedState {
  return { ...state, items: state.items.filter((x) => x.id !== id) };
}

/** The cards just below and just above an item (`null` at either end); `undefined` when it is not listed. */
export interface Neighbours {
  after: string | null;
  before: string | null;
}

export function neighboursOf(state: FeedState, id: string): Neighbours | undefined {
  const i = state.items.findIndex((x) => x.id === id);
  if (i < 0) return undefined;
  return { after: state.items[i + 1]?.id ?? null, before: state.items[i - 1]?.id ?? null };
}

/** How many dropped cards' neighbours are remembered, for a `removed` that arrives after the drop. */
const REMEMBERED = 20;

/**
 * Takes a fresh copy of one item into a filtered view: it stays (or joins) while it matches the
 * view's filter and leaves once it does not, as an item unpinned in the Pinned view.
 */
export function applyFetched(state: FeedState, item: Item, matches: (i: Item) => boolean): FeedState {
  return matches(item) ? upsert(state, item) : removeItem(state, item.id);
}

const everything = () => true;
/** The events after which a counted list asks for its newest page again. */
const ITEM_EVENTS = new Set(["item.created", "item.updated", "item.deleted", "item.expired"]);
const EMPTY_FEED = "Nothing here yet. Anything you send from any device shows up here.";

interface Props {
  /**
   * A filter for every `/items` request (first page, older pages, refresh), such as `pinned=true`.
   * The feed is paginated, so a filtered view asks the server rather than filtering loaded pages.
   */
  query?: string;
  /** Whether a fresh copy of an item belongs in this view; the server's `query` filter, on one item. */
  matches?: (item: Item) => boolean;
  /** What an empty view says. */
  empty?: string;
  /**
   * Given every match's number (a search's result count). When set, each request for the newest
   * page asks for it (`count=true`), and every item event asks for the newest page again, so the
   * count and the list follow what the server matches.
   */
  onTotal?: (total: number) => void;
  /** Called on every live event, so the shell can refresh storage figures. */
  onActivity?: () => void;
  /**
   * The server's copy of an item just sent from this page, shown at once rather than when its
   * `item.created` event arrives; the event's copy then replaces it by id.
   */
  sent?: Item | null;
  /** The live devices, for each card's "Send to…"; `null` until the first answer. */
  devices: DeviceInfo[] | null;
  /** The last request for the devices failed. */
  devicesError?: boolean;
  /** Asks for the devices again. */
  onRetryDevices?: () => void;
  /** This browser's device: its cards are tinted as sent. */
  thisDeviceId: string;
  /** The desktop layout (900 px and wider). */
  wide: boolean;
  /** Opens an item's preview. */
  onOpen: (id: string) => void;
  /**
   * An item just deleted from its preview, given once the preview has closed: its card goes at
   * once, without waiting for `item.deleted` (which then changes nothing), and focus moves to the
   * card that was below it, else the one above, else the view's title. If the event got there
   * first, the card's place is remembered from then.
   */
  removed?: string | null;
  /** The view's `h1`, which takes the focus when the last card goes. */
  titleRef?: RefObject<HTMLElement | null>;
}

/** Where focus goes in a card: its name (or thumbnail), else its first action (a text card has no name). */
function focusTarget(card: Element | null): HTMLElement | null {
  if (!card) return null;
  const name = card.querySelector<HTMLElement>(".name-btn, .thumb-btn");
  return name ?? card.querySelector<HTMLElement>(".action-row button, .action-row a");
}

export function Feed({
  query = "",
  matches = everything,
  empty = EMPTY_FEED,
  onTotal,
  onActivity,
  sent,
  devices,
  devicesError,
  onRetryDevices,
  thisDeviceId,
  wide,
  onOpen,
  removed = null,
  titleRef,
}: Props) {
  const [state, setState] = useState<FeedState>({ items: [], nextBefore: null, loaded: false });
  // Goes up on every `delivery.expired` and on every stream (re)open: the notices are fetched again.
  const [noticesKey, setNoticesKey] = useState(0);
  const showNotices = query === "";
  // A query the server refuses (422 `bad_q`) is said as it says it, with nothing to retry.
  const [loadError, setLoadError] = useState<{ message: string; retry: boolean } | null>(null);
  const [olderStatus, setOlderStatus] = useState<"idle" | "loading" | "error">("idle");

  const scrollRef = useRef<HTMLElement>(null);
  const innerRef = useRef<HTMLDivElement>(null);
  const sentinelRef = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true);
  const prependAnchor = useRef<{ height: number; top: number } | null>(null);
  const notifyActivity = useEffectEvent(() => onActivity?.());
  const counting = onTotal !== undefined;
  // A list is mounted afresh for each search text; an answer that arrives after it is gone (an
  // earlier text answering late) would report its count as the current one's.
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const reportTotal = useEffectEvent((page: ItemPage) => {
    if (mounted.current && page.total !== undefined) onTotal?.(page.total);
  });
  // The latest filter, read when a fresh copy of an item arrives (not a dependency of the stream).
  const matchesRef = useRef(matches);
  useLayoutEffect(() => {
    matchesRef.current = matches;
  }, [matches]);
  /** `/items?<query>&`: the start of every page request. */
  const list = `/items?${query ? `${query}&` : ""}`;
  /** The newest page, with the count when the shell wants it. */
  const newest = `${list}${counting ? "count=true&" : ""}limit=${PAGE_SIZE}`;

  const loadFirstPage = useCallback(async () => {
    setLoadError(null);
    for (;;) {
      try {
        const page = await api<ItemPage>(newest);
        setState((s) => refreshMerge(s, page));
        reportTotal(page);
        return;
      } catch (e) {
        if (e instanceof SignedOutError) {
          await waitForSignIn();
          continue;
        }
        setLoadError(
          e instanceof ApiError
            ? { message: e.message, retry: !(e.status === 422 && e.code === "bad_q") }
            : { message: "Can't reach the Drop server.", retry: true },
        );
        return;
      }
    }
  }, [newest]);

  const loadOlder = useCallback(async (before: string) => {
    setOlderStatus("loading");
    try {
      const page = await api<ItemPage>(`${list}before=${encodeURIComponent(before)}&limit=${PAGE_SIZE}`);
      const el = scrollRef.current;
      if (el) prependAnchor.current = { height: el.scrollHeight, top: el.scrollTop };
      setState((s) => mergePage(s, page));
      setOlderStatus("idle");
    } catch {
      setOlderStatus("error");
    }
  }, [list]);

  // On every stream (re)open: catch up on whatever happened while no resume point existed.
  const refreshNewest = useCallback(async () => {
    try {
      const page = await api<ItemPage>(newest);
      setState((s) => refreshMerge(s, page));
      reportTotal(page);
      setLoadError(null);
    } catch {
      // Signed out: the banner shows, and the stream reopens after sign-in. Offline: same on reconnect.
    }
  }, [newest]);

  // A counted list (a search) asks for its newest page again on each item event, so the count and
  // the page follow the server. A burst of events makes one request in flight and one more after it.
  const refreshing = useRef({ busy: false, again: false });
  const refreshCounted = useCallback(async () => {
    const r = refreshing.current;
    if (r.busy) {
      r.again = true;
      return;
    }
    r.busy = true;
    try {
      do {
        r.again = false;
        await refreshNewest();
      } while (r.again);
    } finally {
      r.busy = false;
    }
  }, [refreshNewest]);

  // Where each recently dropped card stood. The server's `item.deleted` can reach the page before
  // the DELETE's own answer, so the card a preview deleted may be gone when `removed` arrives.
  const dropped = useRef(new Map<string, Neighbours>());
  /** Takes a deleted or expired item's card away, remembering its neighbours. */
  const drop = useCallback((id: string) => {
    setState((s) => {
      // Idempotent, so a second run of this updater (StrictMode) records the same thing.
      const around = neighboursOf(s, id);
      if (around) {
        dropped.current.set(id, around);
        if (dropped.current.size > REMEMBERED) dropped.current.delete(dropped.current.keys().next().value as string);
      }
      return removeItem(s, id);
    });
  }, []);

  const refetch = useCallback(async (id: string) => {
    try {
      const item = await api<Item>(`/items/${id}`);
      const belongs = matchesRef.current;
      setState((s) => applyFetched(s, item, belongs));
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) drop(id);
    }
  }, [drop]);

  useEffect(() => {
    void loadFirstPage();
  }, [loadFirstPage]);

  // Only what is sent while this list is shown: the copy it is mounted with is older than its first
  // page, and was answered for whichever device this browser was then (the list is mounted afresh
  // when that changes).
  const sentAtMount = useRef(sent);
  useEffect(() => {
    if (!sent || sent === sentAtMount.current) return;
    stickToBottom.current = true; // follow what was just sent down to the bottom
    setState((s) => upsert(s, sent));
  }, [sent]);

  // A seen recorded from this page (a card, the preview): this device's copy follows at once, as the
  // `item.seen` event would make it, so the card and the count agree while the stream is down.
  useEffect(
    () =>
      onSeenRecorded(({ itemId, device }) => {
        if (device !== thisDeviceId) return;
        setState((s) => {
          const known = s.items.find((x) => x.id === itemId);
          return known && known.for_this_device && !known.seen ? upsert(s, { ...known, seen: true }) : s;
        });
      }),
    [thisDeviceId],
  );

  useEffect(
    () =>
      subscribe(
        (e) => {
          notifyActivity();
          if (e.type === "delivery.expired") setNoticesKey((n) => n + 1);
          if (!e.item_id) return;
          if (e.type === "item.deleted" || e.type === "item.expired") {
            drop(e.item_id);
          } else {
            void refetch(e.item_id);
          }
          if (counting && ITEM_EVENTS.has(e.type)) void refreshCounted();
        },
        {
          onOpen: () => {
            void refreshNewest();
            setNoticesKey((n) => n + 1);
          },
        },
      ),
    [drop, refetch, refreshNewest, counting, refreshCounted],
  );

  // A card deleted from its preview: dropped now unless an event did it first, and the focus goes to
  // the card that was below it, else the one above, else the title. Once per id.
  const handledRemoved = useRef<string | null>(null);
  useEffect(() => {
    if (removed === null || removed === handledRemoved.current) return;
    handledRemoved.current = removed;
    const around = neighboursOf(state, removed) ?? dropped.current.get(removed);
    if (!around) return; // never in this list: the focus is not ours to move
    if (neighboursOf(state, removed)) drop(removed);
    const el = scrollRef.current;
    // A hidden list (the feed under Pinned) drops the card but leaves the focus alone.
    if (!el || el.closest("[hidden]")) return;
    const card = (id: string | null) => (id === null ? null : el.querySelector(`[data-item-id="${id}"]`));
    (focusTarget(card(around.after)) ?? focusTarget(card(around.before)) ?? titleRef?.current)?.focus();
  }, [removed, state, drop, titleRef]);

  // The notices are gone with the focus on them: it goes to the view's title. Not to the first card,
  // which is the oldest one loaded: focusing it would scroll the reader away from the newest cards
  // and stop the feed following new ones.
  const focusTitle = () => titleRef?.current?.focus();

  // Keep the view pinned to the newest item, or steady while an older page is prepended.
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const anchor = prependAnchor.current;
    if (anchor) {
      el.scrollTop = anchor.top + (el.scrollHeight - anchor.height);
      prependAnchor.current = null;
    } else if (stickToBottom.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [state.items]);

  // Thumbnails load after layout; follow them down while the reader is at the bottom.
  useEffect(() => {
    const el = scrollRef.current;
    const inner = innerRef.current;
    if (!el || !inner || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => {
      if (stickToBottom.current) el.scrollTop = el.scrollHeight;
    });
    ro.observe(inner);
    return () => ro.disconnect();
  }, []);

  // Load the next older page when the top of the feed comes into view.
  const { nextBefore, loaded } = state;
  useEffect(() => {
    const el = scrollRef.current;
    const sentinel = sentinelRef.current;
    if (!loaded || !nextBefore || olderStatus !== "idle" || !el || !sentinel) return;
    if (typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((x) => x.isIntersecting)) void loadOlder(nextBefore);
      },
      { root: el, rootMargin: "200px 0px 0px 0px" },
    );
    io.observe(sentinel);
    return () => io.disconnect();
  }, [loaded, nextBefore, olderStatus, loadOlder]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (el) stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < STICK_THRESHOLD_PX;
  };

  const onChanged = useCallback((item: Item) => {
    const belongs = matchesRef.current;
    setState((s) => applyFetched(s, item, belongs));
  }, []);
  const onRemoved = useCallback((id: string) => setState((s) => removeItem(s, id)), []);

  const now = new Date();
  let lastDay: number | null = null;

  return (
    <main className="feed" ref={scrollRef} onScroll={onScroll}>
      {showNotices && <Notices refreshKey={noticesKey} onEmptied={focusTitle} />}
      <div className="feed-inner" ref={innerRef}>
        {loaded && nextBefore && (
          <div className="feed-more" ref={sentinelRef}>
            {olderStatus === "error" ? (
              <button type="button" className="text-btn" onClick={() => void loadOlder(nextBefore)}>
                Couldn't load older items — retry
              </button>
            ) : (
              <span className="muted">Loading older items…</span>
            )}
          </div>
        )}
        {loadError && (
          <div className="feed-empty">
            <p role="alert">{loadError.message}</p>
            {loadError.retry && (
              <button type="button" className="primary-btn" onClick={() => void loadFirstPage()}>
                Try again
              </button>
            )}
          </div>
        )}
        {!loadError && !loaded && <p className="feed-empty muted">Loading…</p>}
        {loaded && state.items.length === 0 && (
          <p className="feed-empty muted">{empty}</p>
        )}
        {state.items.map((item) => {
          const day = dayKey(item.created_at);
          const separator = day !== lastDay;
          lastDay = day;
          return (
            <Fragment key={item.id}>
              {separator && (
                <div className="day-sep" role="separator">
                  <span>{dayLabel(item.created_at, now)}</span>
                </div>
              )}
              <ItemCard
                item={item}
                devices={devices}
                devicesError={devicesError}
                onRetryDevices={onRetryDevices}
                thisDeviceId={thisDeviceId}
                wide={wide}
                onChanged={onChanged}
                onRemoved={onRemoved}
                onOpen={onOpen}
              />
            </Fragment>
          );
        })}
      </div>
    </main>
  );
}
