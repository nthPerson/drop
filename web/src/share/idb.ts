// The share outbox's storage, shared by the service worker (which fills it) and the page (which
// empties it). Kept apart from `outbox.ts` so the worker's bundle, and its typecheck against the
// worker's library, take in nothing that belongs to the page.

/**
 * One share from another app, as the worker took it from the share target's form. `failed` marks a
 * share the worker could not read or store: only the page can say so, with a toast.
 */
export interface Share {
  id: string;
  /** UTC ISO-8601; entries are sent oldest first. */
  created_at: string;
  title?: string;
  text?: string;
  url?: string;
  files?: File[];
  failed?: boolean;
}

export interface OutboxStore {
  all(): Promise<Share[]>;
  put(s: Share): Promise<void>;
  remove(id: string): Promise<void>;
}

export const OUTBOX_DB = "drop";
export const OUTBOX_STORE = "outbox";

function settled(tx: IDBTransaction): Promise<void> {
  return new Promise((ok, fail) => {
    tx.oncomplete = () => ok();
    tx.onerror = () => fail(tx.error);
    tx.onabort = () => fail(tx.error ?? new DOMException("The transaction was aborted.", "AbortError"));
  });
}

function storeOf(db: IDBDatabase): OutboxStore {
  return {
    all: () =>
      new Promise((ok, fail) => {
        const req = db.transaction(OUTBOX_STORE, "readonly").objectStore(OUTBOX_STORE).getAll();
        req.onsuccess = () => ok(req.result as Share[]);
        req.onerror = () => fail(req.error);
      }),
    put: (s) => {
      const tx = db.transaction(OUTBOX_STORE, "readwrite");
      tx.objectStore(OUTBOX_STORE).put(s);
      return settled(tx);
    },
    remove: (id) => {
      const tx = db.transaction(OUTBOX_STORE, "readwrite");
      tx.objectStore(OUTBOX_STORE).delete(id);
      return settled(tx);
    },
  };
}

/** The outbox in IndexedDB: database `drop`, store `outbox`, keyed by `id`. */
export function openIdbOutbox(factory: IDBFactory | undefined = globalThis.indexedDB): Promise<OutboxStore> {
  return new Promise((ok, fail) => {
    if (!factory) {
      fail(new Error("IndexedDB is not available."));
      return;
    }
    const req = factory.open(OUTBOX_DB, 1);
    req.onupgradeneeded = () => {
      if (!req.result.objectStoreNames.contains(OUTBOX_STORE)) {
        req.result.createObjectStore(OUTBOX_STORE, { keyPath: "id" });
      }
    };
    req.onsuccess = () => {
      const db = req.result;
      // A later version (another tab's newer app) must not wait on this connection.
      db.onversionchange = () => db.close();
      ok(storeOf(db));
    };
    req.onerror = () => fail(req.error);
  });
}
