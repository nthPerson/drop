import { createSHA256 } from "hash-wasm";
import type { PendingEntry } from "../lib/folder";
import { makeThumbnail } from "../lib/thumbnail";
import { api, SignedOutError, waitForSignIn } from "./client";
import { ApiError, type Item } from "./types";

const HASH_SLICE_BYTES = 4 * 1024 * 1024;
const MAX_RETRIES = 5;
const RETRY_BASE_MS = 1000;
const PARALLEL_FILES = 2;
const MIN_CHUNK_BYTES = 256 * 1024;

export interface UploadOptions {
  chunkBytes: number;
  signal?: AbortSignal;
  /** Bytes of this blob the server holds so far. */
  onProgress?: (sent: number) => void;
}

export interface SendOptions extends UploadOptions {
  /** Folders without files, as relative paths; sent with a `dir` item. */
  emptyDirs?: string[];
}

interface ManifestEntry {
  path: string;
  sha256: string;
  size: number;
  mime?: string;
  mtime: string;
  thumb_sha256?: string;
}

/** Rejects with the signal's reason as soon as it aborts, whatever `p` is still doing. */
function abortable<T>(p: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return p;
  signal.throwIfAborted();
  return new Promise<T>((ok, fail) => {
    const onAbort = () => fail(signal.reason);
    signal.addEventListener("abort", onAbort, { once: true });
    p.then(ok, fail).finally(() => signal.removeEventListener("abort", onAbort));
  });
}

const sleep = (ms: number, signal?: AbortSignal) => abortable(new Promise<void>((r) => setTimeout(r, ms)), signal);
const backoffMs = (failures: number) => RETRY_BASE_MS * 2 ** (failures - 1);

/** A dropped connection or a server-side hiccup (a 5xx other than "no room left"). */
function isTransient(e: unknown): boolean {
  if (e instanceof ApiError) return e.status >= 500 && e.status !== 507;
  return !(e instanceof SignedOutError);
}

/**
 * Runs `request`, waiting for sign-in and repeating it after a sign-out. With `retryNetwork` it also
 * repeats it after a transient failure, up to 5 times with back-off — only for requests that are
 * safe to repeat.
 */
async function call<T>(request: () => Promise<T>, signal: AbortSignal | undefined, retryNetwork = true): Promise<T> {
  for (let failures = 0; ; ) {
    try {
      return await request();
    } catch (e) {
      signal?.throwIfAborted();
      if (e instanceof SignedOutError) {
        await abortable(waitForSignIn(), signal);
      } else if (retryNetwork && isTransient(e) && ++failures <= MAX_RETRIES) {
        await sleep(backoffMs(failures), signal);
      } else {
        throw e;
      }
    }
  }
}

/** Incremental SHA-256 (hex) over 4 MiB slices, so a large file is never held in memory at once. */
export async function hashFile(
  file: Blob,
  onProgress?: (hashed: number) => void,
  signal?: AbortSignal,
): Promise<string> {
  const hasher = await createSHA256();
  hasher.init();
  for (let offset = 0; offset < file.size; offset += HASH_SLICE_BYTES) {
    signal?.throwIfAborted();
    const end = Math.min(offset + HASH_SLICE_BYTES, file.size);
    hasher.update(new Uint8Array(await file.slice(offset, end).arrayBuffer()));
    onProgress?.(end);
  }
  return hasher.digest("hex");
}

async function isPresent(sha256: string, signal?: AbortSignal): Promise<boolean> {
  const r = await call(
    () => api<{ present: string[] }>("/blobs/check", { method: "POST", body: { sha256: [sha256] }, signal }),
    signal,
  );
  return r.present.includes(sha256);
}

/** A PUT answered 200 whose `received` did not move past its offset: the link is stalling. */
class NoProgressError extends Error {
  constructor() {
    super("The upload is not making progress.");
    this.name = "NoProgressError";
  }
}

/**
 * Sends `file` from `start` in chunks. After a sign-out (once signed in again) or a failed PUT
 * (after a back-off) it asks the server how much arrived and continues from there; a 409
 * `offset_gap` says the same in its body. A failed PUT halves the chunk (a slow link gets cut by
 * proxies mid-chunk) and each successful one doubles it back up to `chunkBytes`. The retry budget
 * counts failures in a row without progress: whenever the server's count moved past the failed
 * attempt's offset, it starts again.
 */
async function putChunks(file: Blob, id: string, start: number, opts: UploadOptions): Promise<void> {
  const { chunkBytes, signal, onProgress } = opts;
  const minChunk = Math.min(MIN_CHUNK_BYTES, chunkBytes);
  let chunk = chunkBytes;
  let offset = start;
  let failures = 0;
  while (offset < file.size) {
    const attempt = offset;
    try {
      const r = await api<{ received: number }>(`/uploads/${id}?offset=${offset}`, {
        method: "PUT",
        body: file.slice(offset, offset + chunk),
        headers: { "Content-Type": "application/octet-stream" },
        signal,
      });
      if (r.received <= attempt) throw new NoProgressError();
      offset = r.received;
      failures = 0;
      chunk = Math.min(chunk * 2, chunkBytes);
      onProgress?.(offset);
      continue;
    } catch (e) {
      signal?.throwIfAborted();
      if (e instanceof ApiError && e.code === "offset_gap" && typeof e.detail.received === "number") {
        offset = e.detail.received;
        continue;
      }
      if (e instanceof SignedOutError) {
        await abortable(waitForSignIn(), signal);
      } else if (isTransient(e) && ++failures <= MAX_RETRIES) {
        chunk = Math.max(Math.floor(chunk / 2), minChunk);
        await sleep(backoffMs(failures), signal);
      } else {
        throw e;
      }
    }
    const status = await call(() => api<{ received: number }>(`/uploads/${id}`, { signal }), signal);
    offset = status.received;
    if (offset > attempt) failures = 0;
    onProgress?.(offset);
  }
}

async function finish(id: string, sha256: string, signal?: AbortSignal): Promise<void> {
  try {
    await call(() => api(`/uploads/${id}/finish`, { method: "POST", body: { sha256 }, signal }), signal);
  } catch (e) {
    // A repeated finish whose first attempt went through finds the upload gone and the blob stored.
    if (!(e instanceof ApiError && e.status === 404 && (await isPresent(sha256, signal)))) throw e;
  }
}

/**
 * Gives back the quota the server reserved for an upload that will not finish. Best effort: one
 * attempt, deliberately not under the (possibly aborted) signal, and failures are ignored — the
 * server's sweep removes what is left.
 */
function release(id: string): void {
  api(`/uploads/${id}`, { method: "DELETE" }).catch(() => {});
}

/**
 * Stores `file` as a blob unless the server has it already: hash, `/blobs/check`, then a resumable
 * chunked upload. Pauses while signed out and survives dropped connections; an abort rejects with
 * an `AbortError` and is never retried. An upload that was created but does not finish, for any
 * reason, is released.
 */
export async function uploadBlob(file: Blob, opts: UploadOptions): Promise<{ sha256: string; size: number }> {
  const { signal, onProgress } = opts;
  const size = file.size;
  const sha256 = await hashFile(file, undefined, signal);
  if (!(await isPresent(sha256, signal))) {
    const upload = await call(
      () => api<{ id: string; received: number }>("/uploads", { method: "POST", body: { size }, signal }),
      signal,
    );
    try {
      await putChunks(file, upload.id, upload.received, opts);
      await finish(upload.id, sha256, signal);
    } catch (e) {
      release(upload.id);
      throw e;
    }
  }
  onProgress?.(size);
  return { sha256, size };
}

let thumbnailTurn: Promise<unknown> = Promise.resolve();

/** Decoding an image takes a lot of memory, so thumbnails are made one at a time across uploads. */
function makeThumbnailInTurn(file: File, signal?: AbortSignal): Promise<Blob | null> {
  const made = thumbnailTurn.then(() => (signal?.aborted ? null : makeThumbnail(file)));
  thumbnailTurn = made.catch(() => {});
  return made;
}

/** A thumbnail is a nicety: without one (or if it fails to upload) the item is sent anyway. */
async function uploadThumbnail(file: File, opts: UploadOptions): Promise<string | undefined> {
  const thumb = await makeThumbnailInTurn(file, opts.signal);
  opts.signal?.throwIfAborted();
  if (!thumb) return undefined;
  try {
    return (await uploadBlob(thumb, { chunkBytes: opts.chunkBytes, signal: opts.signal })).sha256;
  } catch {
    opts.signal?.throwIfAborted();
    return undefined;
  }
}

/** `2026-12-14T19:03:22Z`: UTC, whole seconds. */
const isoSeconds = (ms: number) => new Date(ms).toISOString().replace(/\.\d+Z$/, "Z");

/** Runs `task(0..count-1)`, `limit` at a time. */
async function inParallel(count: number, limit: number, task: (i: number) => Promise<void>): Promise<void> {
  let next = 0;
  const worker = async () => {
    while (next < count) await task(next++);
  };
  await Promise.all(Array.from({ length: Math.min(limit, count) }, worker));
}

/**
 * Uploads every file (two at a time) and its thumbnail, then creates the item. `onProgress`
 * reports the bytes of all files stored so far. The first failure aborts the other uploads. The
 * item request is repeated after a sign-out but not after a dropped connection, which could
 * otherwise create the item twice.
 */
export async function sendEntries(
  entries: PendingEntry[],
  kind: "file" | "files" | "dir",
  opts: SendOptions,
): Promise<Item> {
  const { chunkBytes, signal, onProgress, emptyDirs = [] } = opts;
  const uploads = new AbortController();
  const follow = () => uploads.abort(signal?.reason);
  signal?.addEventListener("abort", follow, { once: true });
  if (signal?.aborted) follow();

  const sent = entries.map(() => 0);
  let total = 0;
  const manifest: ManifestEntry[] = [];
  try {
    await inParallel(entries.length, PARALLEL_FILES, async (i) => {
      const { path, file } = entries[i];
      const blob = await uploadBlob(file, {
        chunkBytes,
        signal: uploads.signal,
        onProgress: (n) => {
          total += n - sent[i];
          sent[i] = n;
          onProgress?.(total);
        },
      });
      const thumb = await uploadThumbnail(file, { chunkBytes, signal: uploads.signal });
      manifest[i] = {
        path,
        sha256: blob.sha256,
        size: blob.size,
        ...(file.type ? { mime: file.type } : {}),
        mtime: isoSeconds(file.lastModified),
        ...(thumb ? { thumb_sha256: thumb } : {}),
      };
    });
  } catch (e) {
    uploads.abort(); // stop the sibling upload; its reservation is released as it unwinds
    throw e;
  } finally {
    signal?.removeEventListener("abort", follow);
  }
  const body = { kind, entries: manifest, ...(emptyDirs.length > 0 ? { empty_dirs: emptyDirs } : {}) };
  return call(() => api<Item>("/items", { method: "POST", body, signal }), signal, false);
}
