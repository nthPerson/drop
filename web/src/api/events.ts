import { api, API_PREFIX } from "./client";
import type { FeedEvent } from "./types";

/**
 * Every event type the server emits (contract C6). Frames are named, and a named frame without a
 * listener never reaches `onmessage`, so a type missing here is silently dropped. `delivery.requeued`
 * is a change to that delivery like the others; its `attempt` may have gone up.
 */
const EVENT_TYPES = [
  "item.created",
  "item.updated",
  "item.deleted",
  "item.expired",
  "item.seen",
  "delivery.created",
  "delivery.claimed",
  "delivery.delivered",
  "delivery.failed",
  "delivery.cancelled",
  "delivery.expired",
  "delivery.requeued",
  "device.online",
  "device.offline",
  "device.updated",
];
const RETRY_MIN_MS = 2000;
const RETRY_MAX_MS = 30000;

export interface SubscribeOptions {
  /**
   * Called on every (re)connect, the browser's own included. Until an event has been seen there is
   * no resume point and the server starts at "now", so callers refetch what they show here.
   */
  onOpen?: () => void;
}

/**
 * Follows `GET /api/v1/events`. The browser retries a dropped stream on its own; when it gives up
 * (a 401 or a redirect to the login page closes the source), we probe `/me` so an expired session
 * raises the signed-out banner, and open a new source with `?since=` set to the last sequence seen,
 * backing off up to 30 seconds. Returns an unsubscribe function.
 */
export function subscribe(onEvent: (e: FeedEvent) => void, opts: SubscribeOptions = {}): () => void {
  let lastSeq: number | null = null;
  let source: EventSource | null = null;
  let retryTimer: ReturnType<typeof setTimeout> | undefined;
  let retryMs = RETRY_MIN_MS;
  let stopped = false;

  const handle = (msg: MessageEvent<string>) => {
    let data: FeedEvent;
    try {
      data = JSON.parse(msg.data) as FeedEvent;
    } catch {
      return;
    }
    if (lastSeq !== null && data.seq <= lastSeq) return;
    lastSeq = data.seq;
    onEvent(data);
  };

  const connect = () => {
    const url = lastSeq === null ? `${API_PREFIX}/events` : `${API_PREFIX}/events?since=${lastSeq}`;
    const es = new EventSource(url);
    source = es;
    for (const type of EVENT_TYPES) es.addEventListener(type, handle);
    es.onmessage = handle;
    es.onopen = () => {
      retryMs = RETRY_MIN_MS;
      opts.onOpen?.();
    };
    es.onerror = () => {
      if (stopped || es.readyState !== EventSource.CLOSED) return;
      // A SignedOutError here notifies the onSignedOut listeners; anything else is retried below.
      void api("/me").catch(() => {});
      retryTimer = setTimeout(connect, retryMs);
      retryMs = Math.min(retryMs * 2, RETRY_MAX_MS);
    };
  };

  connect();
  return () => {
    stopped = true;
    clearTimeout(retryTimer);
    source?.close();
  };
}
