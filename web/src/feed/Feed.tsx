import { Fragment, useCallback, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from "react";
import { api, SignedOutError, waitForSignIn } from "../api/client";
import { subscribe } from "../api/events";
import { ApiError, type Item, type ItemPage } from "../api/types";
import { dayKey, dayLabel } from "../lib/format";
import { ItemCard } from "./ItemCard";

const PAGE_SIZE = 50;
const STICK_THRESHOLD_PX = 80;

interface FeedState {
  /** Oldest first; ULIDs sort by creation time. */
  items: Item[];
  /** Cursor for the next older page; `null` once the oldest item is loaded. */
  nextBefore: string | null;
  loaded: boolean;
}

const byId = (a: Item, b: Item) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);

function upsert(state: FeedState, item: Item): FeedState {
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

/** Adds a page (newest first, as the server sends it) and moves the cursor. */
function mergePage(state: FeedState, page: ItemPage): FeedState {
  const known = new Set(state.items.map((x) => x.id));
  const items = [...state.items, ...page.items.filter((x) => !known.has(x.id))].sort(byId);
  return { items, nextBefore: page.next_before, loaded: true };
}

function removeItem(state: FeedState, id: string): FeedState {
  return { ...state, items: state.items.filter((x) => x.id !== id) };
}

interface Props {
  /** Called on every live event, so the shell can refresh storage figures. */
  onActivity?: () => void;
}

export function Feed({ onActivity }: Props) {
  const [state, setState] = useState<FeedState>({ items: [], nextBefore: null, loaded: false });
  const [loadError, setLoadError] = useState<string | null>(null);
  const [olderStatus, setOlderStatus] = useState<"idle" | "loading" | "error">("idle");

  const scrollRef = useRef<HTMLElement>(null);
  const innerRef = useRef<HTMLDivElement>(null);
  const sentinelRef = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true);
  const prependAnchor = useRef<{ height: number; top: number } | null>(null);
  const notifyActivity = useEffectEvent(() => onActivity?.());

  const loadFirstPage = useCallback(async () => {
    setLoadError(null);
    for (;;) {
      try {
        const page = await api<ItemPage>(`/items?limit=${PAGE_SIZE}`);
        setState((s) => mergePage(s, page));
        return;
      } catch (e) {
        if (e instanceof SignedOutError) {
          await waitForSignIn();
          continue;
        }
        setLoadError(e instanceof ApiError ? e.message : "Can't reach the Drop server.");
        return;
      }
    }
  }, []);

  const loadOlder = useCallback(async (before: string) => {
    setOlderStatus("loading");
    try {
      const page = await api<ItemPage>(`/items?before=${encodeURIComponent(before)}&limit=${PAGE_SIZE}`);
      const el = scrollRef.current;
      if (el) prependAnchor.current = { height: el.scrollHeight, top: el.scrollTop };
      setState((s) => mergePage(s, page));
      setOlderStatus("idle");
    } catch {
      setOlderStatus("error");
    }
  }, []);

  const refetch = useCallback(async (id: string) => {
    try {
      const item = await api<Item>(`/items/${id}`);
      setState((s) => upsert(s, item));
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) setState((s) => removeItem(s, id));
    }
  }, []);

  useEffect(() => {
    void loadFirstPage();
  }, [loadFirstPage]);

  useEffect(
    () =>
      subscribe((e) => {
        notifyActivity();
        if (!e.item_id) return;
        if (e.type === "item.deleted" || e.type === "item.expired") {
          setState((s) => removeItem(s, e.item_id as string));
        } else {
          void refetch(e.item_id);
        }
      }),
    [refetch],
  );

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

  const onChanged = useCallback((item: Item) => setState((s) => upsert(s, item)), []);
  const onRemoved = useCallback((id: string) => setState((s) => removeItem(s, id)), []);

  const now = new Date();
  let lastDay: number | null = null;

  return (
    <main className="feed" ref={scrollRef} onScroll={onScroll}>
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
            <p role="alert">{loadError}</p>
            <button type="button" className="primary-btn" onClick={() => void loadFirstPage()}>
              Try again
            </button>
          </div>
        )}
        {!loadError && !loaded && <p className="feed-empty muted">Loading…</p>}
        {loaded && state.items.length === 0 && (
          <p className="feed-empty muted">Nothing here yet. Anything you send from any device shows up here.</p>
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
              <ItemCard item={item} onChanged={onChanged} onRemoved={onRemoved} />
            </Fragment>
          );
        })}
      </div>
    </main>
  );
}
