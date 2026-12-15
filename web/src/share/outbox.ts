import { ACTION_TIMEOUT_MS, api } from "../api/client";
import { SHARE_FAILED } from "../api/deliveries";
import { ApiError, type Item } from "../api/types";
import type { ComposerApi } from "../feed/ComposerContext";
import { openIdbOutbox, type OutboxStore, type Share } from "./idb";

export { openIdbOutbox, type OutboxStore, type Share } from "./idb";

/**
 * How a send ended, for the outbox: `sent`; `refused` (the server's 4xx other than 401, 428 or 429,
 * or the page's own refusal: the entry can never be sent); or `retry` (signed out, offline, the
 * server's 5xx or rate limit), which keeps the entry for the next drain.
 */
export type SendOutcome = "sent" | "refused" | "retry";

/** Where the outbox's shares go; `feedSink` is the page's. */
export interface ShareSink {
  postText(text: string): Promise<SendOutcome>;
  sendFiles(files: File[]): Promise<SendOutcome>;
  toast(message: string): void;
}

/** The part of `navigator.locks` the drain uses. */
export interface Locks {
  request<T>(name: string, callback: () => Promise<T>): Promise<T>;
}

/** Held for a whole drain, so that two windows (or two drains in one) never send an entry twice. */
export const OUTBOX_LOCK = "drop-outbox";

/** The outcome of a failed request: see `SendOutcome`. */
export function sendOutcome(e: unknown): SendOutcome {
  if (e instanceof ApiError && e.status >= 400 && e.status < 500 && ![401, 428, 429].includes(e.status)) {
    return "refused";
  }
  return "retry";
}

/**
 * A share's title, text and url as one text: each once, in that order, and the url left out when
 * the text already holds it (Android often puts the link in both). `null` when there is none.
 */
export function shareText({ title, text, url }: Share): string | null {
  const parts: string[] = [];
  for (const part of [title, text, url]) {
    const value = part?.trim();
    if (value && !parts.some((p) => p.includes(value))) parts.push(value);
  }
  return parts.length > 0 ? parts.join("\n") : null;
}

const byAge = (a: Share, b: Share) =>
  a.created_at < b.created_at ? -1 : a.created_at > b.created_at ? 1 : a.id < b.id ? -1 : a.id > b.id ? 1 : 0;

/**
 * Sends what is waiting, oldest first, holding `OUTBOX_LOCK` throughout. A share the worker could
 * not take is reported and removed. Text goes first; once it is posted it is taken off the entry, so
 * a later retry of the entry's files never posts it twice. An entry is removed when everything in it
 * was sent or refused; a `retry` keeps it and ends this drain, so the next one keeps the order.
 * Without a lock manager (older browsers) drains in this page still run one at a time.
 */
export async function drainOutbox(
  store: OutboxStore,
  sink: ShareSink,
  locks: Locks | undefined = typeof navigator !== "undefined" ? (navigator.locks as Locks | undefined) : undefined,
): Promise<void> {
  const run = () => drain(store, sink);
  if (locks) await locks.request(OUTBOX_LOCK, run);
  else await oneAtATime(run);
}

let queue: Promise<unknown> = Promise.resolve();
function oneAtATime(run: () => Promise<void>): Promise<void> {
  const next = queue.then(run, run);
  queue = next.catch(() => {});
  return next;
}

async function drain(store: OutboxStore, sink: ShareSink): Promise<void> {
  for (const entry of (await store.all()).sort(byAge)) {
    if (entry.failed) {
      sink.toast(SHARE_FAILED);
      await store.remove(entry.id);
      continue;
    }
    const files = entry.files ?? [];
    const text = shareText(entry);
    if (text !== null) {
      const outcome = await sink.postText(text);
      if (outcome === "retry") return;
      if (outcome === "refused") sink.toast(SHARE_FAILED);
      if (files.length > 0) await store.put({ id: entry.id, created_at: entry.created_at, files });
    }
    if (files.length > 0 && (await sink.sendFiles(files)) === "retry") return;
    await store.remove(entry.id);
  }
}

/**
 * The page's sink: everything goes to the feed, whatever the composer's "To:" says (the share
 * started in another app). Files go through the composer, so their pending cards show.
 */
export function feedSink(composer: Pick<ComposerApi, "sendFiles">, toast: (message: string) => void): ShareSink {
  return {
    async postText(text) {
      try {
        await api<Item>("/items", { method: "POST", body: { kind: "text", text }, timeoutMs: ACTION_TIMEOUT_MS });
        return "sent";
      } catch (e) {
        return sendOutcome(e);
      }
    },
    sendFiles: (files) => composer.sendFiles(files, { kind: "feed" }),
    toast,
  };
}

let pageStore: Promise<OutboxStore> | null = null;

/** This page's connection to the outbox, opened once; a failed open is tried again next time. */
export function pageOutbox(): Promise<OutboxStore> {
  pageStore ??= openIdbOutbox().catch((e: unknown) => {
    pageStore = null;
    throw e;
  });
  return pageStore;
}
