import { API_PREFIX } from "./client";
import type { FeedEvent } from "./types";

/** Event types the server emits in M0; frames are named, so each needs its own listener. */
const EVENT_TYPES = ["item.created", "item.updated", "item.deleted", "item.expired"];
const RETRY_MIN_MS = 2000;
const RETRY_MAX_MS = 30000;

/**
 * Follows `GET /api/v1/events`. The browser retries a dropped stream on its own; when it gives up
 * (a 401 or a redirect to the login page closes the source), we open a new one with `?since=` set
 * to the last sequence seen, backing off up to 30 seconds. Returns an unsubscribe function.
 */
export function subscribe(onEvent: (e: FeedEvent) => void): () => void {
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
    };
    es.onerror = () => {
      if (stopped || es.readyState !== EventSource.CLOSED) return;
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
