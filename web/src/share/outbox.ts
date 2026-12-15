import { ACTION_TIMEOUT_MS, api } from "../api/client";
import { SHARE_FAILED } from "../api/deliveries";
import { ApiError, type Item } from "../api/types";
import type { ComposerApi } from "../feed/ComposerContext";
import { openIdbOutbox, type OutboxStore, type Share } from "./idb";

export { openIdbOutbox, type OutboxStore, type Share } from "./idb";

/**
 * How a send ended, for the outbox: `sent`; `refused` (the server's 4xx other than 401, 428 or 429,
 * or the page's own refusal: the entry can never be sent); `cancelled` (the owner pressed Cancel on
 * its upload: removed like a refusal, but nothing is said); or `retry` (signed out, offline, the
 * server's 5xx or rate limit), which keeps the entry for the next drain.
 */
export type SendOutcome = "sent" | "refused" | "cancelled" | "retry";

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

const defaultLocks = (): Locks | undefined =>
  typeof navigator !== "undefined" ? (navigator.locks as Locks | undefined) : undefined;

/** Runs `work` holding `OUTBOX_LOCK`; without a lock manager (older browsers), one at a time in this page. */
function held<T>(locks: Locks | undefined, work: () => Promise<T>): Promise<T> {
  return locks ? locks.request(OUTBOX_LOCK, work) : oneAtATime(work);
}

let queue: Promise<unknown> = Promise.resolve();
function oneAtATime<T>(work: () => Promise<T>): Promise<T> {
  const next = queue.then(work, work);
  queue = next.catch(() => {});
  return next;
}

/**
 * The shares waiting for the owner's tap, oldest first, for the confirmation cards. Sends nothing.
 * A share the worker could not take is reported once (`SHARE_FAILED`) and removed, and an empty one
 * removed; both under the lock, so two windows listing at once do not report it twice.
 */
export async function waitingShares(
  store: OutboxStore,
  toast: (message: string) => void,
  locks: Locks | undefined = defaultLocks(),
): Promise<Share[]> {
  const all = (await store.all()).sort(byAge);
  const dead = (e: Share) => e.failed === true || (shareText(e) === null && (e.files ?? []).length === 0);
  if (all.some(dead)) {
    await held(locks, async () => {
      for (const entry of await store.all()) {
        if (!dead(entry)) continue;
        if (entry.failed) toast(SHARE_FAILED);
        await store.remove(entry.id);
      }
    });
  }
  return all.filter((e) => !dead(e));
}

/**
 * Sends one waiting share to the feed after the owner's "Add to feed", holding `OUTBOX_LOCK`
 * throughout. The entry is read again inside the lock: `gone` when another window sent or discarded
 * it first. Text goes first; once posted it is taken off the entry, so a later retry of the files
 * never posts it twice. `retry` keeps the entry; `sent` and `refused` remove it.
 */
export function sendShare(
  store: OutboxStore,
  id: string,
  sink: ShareSink,
  locks: Locks | undefined = defaultLocks(),
): Promise<SendOutcome | "gone"> {
  return held(locks, async () => {
    const entry = (await store.all()).find((e) => e.id === id);
    if (!entry || entry.failed) return "gone";
    const files = entry.files ?? [];
    const text = shareText(entry);
    let sent = false;
    let refused = false;
    if (text !== null) {
      const outcome = await sink.postText(text);
      if (outcome === "retry") return "retry";
      sent = outcome === "sent";
      refused = outcome === "refused";
      if (files.length > 0) {
        // Discard does not wait for the lock: a share discarded meanwhile must not come back.
        if (!(await store.all()).some((e) => e.id === id)) return "gone";
        await store.put({ id: entry.id, created_at: entry.created_at, files });
      }
    }
    if (files.length > 0) {
      const outcome = await sink.sendFiles(files);
      if (outcome === "retry") return "retry";
      sent ||= outcome === "sent";
      refused ||= outcome === "refused";
    }
    await store.remove(entry.id);
    // Said only when nothing of the share reached the feed, and not because the owner cancelled it.
    if (sent) return "sent";
    if (!refused) return "cancelled";
    sink.toast(SHARE_FAILED);
    return "refused";
  });
}

/** "Discard": the entry and the files it holds leave the outbox, unsent. */
export function discardShare(store: OutboxStore, id: string): Promise<void> {
  return store.remove(id);
}

/**
 * The page's sink for "Add to feed": everything goes to the feed, whatever the composer's "To:"
 * says (the share started in another app). Files go through the composer, so their pending cards show.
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
