import { createSHA256 } from "hash-wasm";
import type { PendingEntry } from "../lib/folder";
import { makeThumbnail } from "../lib/thumbnail";
import { api, lostAnswer, SignedOutError, waitForSignIn } from "./client";
import { ApiError, type Item } from "./types";

const HASH_SLICE_BYTES = 4 * 1024 * 1024;
const MAX_RETRIES = 5;
const RETRY_BASE_MS = 1000;
const PARALLEL_FILES = 2;
const MIN_CHUNK_BYTES = 256 * 1024;
/** Hashes per `/blobs/check` request; the server accepts up to 10,000. */
const CHECK_BATCH = 1000;
/** A chunk PUT that has not answered by then is given up and retried, like a dropped connection. */
const CHUNK_TIMEOUT_MS = 60_000;

export interface UploadOptions {
  chunkBytes: number;
  signal?: AbortSignal;
  /** Bytes of this blob the server holds so far. */
  onProgress?: (sent: number) => void;
  /** Upload without asking `/blobs/check` first: the server may have lost what it reported. */
  skipCheck?: boolean;
}

export interface SendOptions extends UploadOptions {
  /** Folders without files, as relative paths; sent with a `dir` item. */
  emptyDirs?: string[];
  /**
   * A destination (contract C2) the item is also delivered to, written with it in one transaction;
   * `null` or left out, the item goes to the feed only and the body has no `deliver` key.
   */
  deliver?: object | null;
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

/** The hashes the server holds (a row and its file); asking also restarts their grace against GC. */
async function presentOf(hashes: string[], signal?: AbortSignal): Promise<Set<string>> {
  const unique = [...new Set(hashes)];
  const present = new Set<string>();
  for (let i = 0; i < unique.length; i += CHECK_BATCH) {
    const sha256 = unique.slice(i, i + CHECK_BATCH);
    const r = await call(() => api<{ present: string[] }>("/blobs/check", { method: "POST", body: { sha256 }, signal }), signal);
    for (const h of r.present) present.add(h);
  }
  return present;
}

const isPresent = async (sha256: string, signal?: AbortSignal) => (await presentOf([sha256], signal)).has(sha256);

/** A PUT answered 200 whose `received` did not move past its offset: the link is stalling. */
class NoProgressError extends Error {
  constructor() {
    super("The upload is not making progress.");
    this.name = "NoProgressError";
  }
}

class ChunkTimeoutError extends Error {
  constructor() {
    super("A chunk took too long to send.");
    this.name = "ChunkTimeoutError";
  }
}

/**
 * One chunk PUT under its own signal: it aborts when the send's `signal` does, and on its own after
 * `CHUNK_TIMEOUT_MS`, rejecting with a `ChunkTimeoutError` that counts as a transient failure.
 */
async function putChunk(id: string, offset: number, body: Blob, signal?: AbortSignal) {
  signal?.throwIfAborted();
  const attempt = new AbortController();
  const onAbort = () => attempt.abort(signal?.reason);
  signal?.addEventListener("abort", onAbort, { once: true });
  const timer = setTimeout(() => attempt.abort(new ChunkTimeoutError()), CHUNK_TIMEOUT_MS);
  try {
    return await api<{ received: number }>(`/uploads/${id}?offset=${offset}`, {
      method: "PUT",
      body,
      headers: { "Content-Type": "application/octet-stream" },
      signal: attempt.signal,
    });
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", onAbort);
  }
}

/**
 * Sends `file` from `start` in chunks; each PUT that has not answered in 60 s fails like a dropped
 * connection. After a sign-out (once signed in again) or a failed PUT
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
      const r = await putChunk(id, offset, file.slice(offset, offset + chunk), signal);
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

/** The server no longer has the upload (its sweep removes one 24 hours after it was created). */
const isGone = (e: unknown) => e instanceof ApiError && e.status === 404;

/**
 * Creates an upload and sends `file` into it. If the upload is gone part-way (a 404 on a chunk,
 * on its status or on finish), the file starts once more from a new upload; a second loss fails.
 */
async function transfer(file: Blob, sha256: string, opts: UploadOptions, restarted = false): Promise<void> {
  const { signal } = opts;
  const upload = await call(
    () => api<{ id: string; received: number }>("/uploads", { method: "POST", body: { size: file.size }, signal }),
    signal,
  );
  try {
    await putChunks(file, upload.id, upload.received, opts);
    await finish(upload.id, sha256, signal);
  } catch (e) {
    release(upload.id);
    if (restarted || !isGone(e) || signal?.aborted) throw e;
    return transfer(file, sha256, opts, true);
  }
}

/**
 * Stores `file` as a blob unless the server has it already: hash, `/blobs/check` (unless
 * `skipCheck`), then a resumable chunked upload. Pauses while signed out and survives dropped
 * connections; an abort rejects with an `AbortError` and is never retried. An upload that was
 * created but does not finish, for any reason, is released.
 */
export async function uploadBlob(file: Blob, opts: UploadOptions): Promise<{ sha256: string; size: number }> {
  const { signal, onProgress, skipCheck = false } = opts;
  const size = file.size;
  const sha256 = await hashFile(file, undefined, signal);
  if (skipCheck || !(await isPresent(sha256, signal))) await transfer(file, sha256, opts);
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

/** A thumbnail is a nicety: if it fails to upload, the item is sent without it. */
async function uploadThumbnail(thumb: Blob, opts: UploadOptions): Promise<string | undefined> {
  try {
    return (await uploadBlob(thumb, { chunkBytes: opts.chunkBytes, signal: opts.signal, skipCheck: opts.skipCheck })).sha256;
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

interface Uploaded {
  manifest: ManifestEntry[];
  /** Each entry's thumbnail (made once, kept in case it has to be sent again). */
  thumbs: (Blob | null)[];
}

/**
 * Uploads every file (two at a time) and its thumbnail. `onProgress` reports the bytes of all
 * files stored so far. The first failure aborts the other uploads. `thumbs` are those made by an
 * earlier pass, which are not made again.
 */
async function uploadAll(entries: PendingEntry[], opts: SendOptions, thumbs?: (Blob | null)[]): Promise<Uploaded> {
  const { chunkBytes, signal, onProgress, skipCheck } = opts;
  const uploads = new AbortController();
  const follow = () => uploads.abort(signal?.reason);
  signal?.addEventListener("abort", follow, { once: true });
  if (signal?.aborted) follow();

  const sent = entries.map(() => 0);
  let total = 0;
  const done: Uploaded = { manifest: [], thumbs: [] };
  try {
    await inParallel(entries.length, PARALLEL_FILES, async (i) => {
      const { path, file } = entries[i];
      const blob = await uploadBlob(file, {
        chunkBytes,
        signal: uploads.signal,
        skipCheck,
        onProgress: (n) => {
          total += n - sent[i];
          sent[i] = n;
          onProgress?.(total);
        },
      });
      const thumb = thumbs ? thumbs[i] : await makeThumbnailInTurn(file, uploads.signal);
      uploads.signal.throwIfAborted();
      done.thumbs[i] = thumb;
      const thumbSha = thumb ? await uploadThumbnail(thumb, { chunkBytes, signal: uploads.signal, skipCheck }) : undefined;
      done.manifest[i] = {
        path,
        sha256: blob.sha256,
        size: blob.size,
        ...(file.type ? { mime: file.type } : {}),
        mtime: isoSeconds(file.lastModified),
        ...(thumbSha ? { thumb_sha256: thumbSha } : {}),
      };
    });
  } catch (e) {
    uploads.abort(); // stop the sibling upload; its reservation is released as it unwinds
    throw e;
  } finally {
    signal?.removeEventListener("abort", follow);
  }
  return done;
}

/**
 * Right before the item is posted: one `/blobs/check` for every hash of the manifest, which also
 * restarts their grace against the server's GC (a send may have paused for hours), and a fresh
 * upload of any blob the server reports missing. A thumbnail that fails to go up is left out.
 */
async function refreshBlobs(entries: PendingEntry[], done: Uploaded, opts: SendOptions): Promise<void> {
  const { chunkBytes, signal } = opts;
  const hashes = done.manifest.flatMap((m) => (m.thumb_sha256 ? [m.sha256, m.thumb_sha256] : [m.sha256]));
  const present = await presentOf(hashes, signal);
  for (const [i, m] of done.manifest.entries()) {
    if (!present.has(m.sha256)) await uploadBlob(entries[i].file, { chunkBytes, signal, skipCheck: true });
    const thumb = done.thumbs[i];
    if (m.thumb_sha256 && thumb && !present.has(m.thumb_sha256)) {
      if (!(await uploadThumbnail(thumb, { chunkBytes, signal, skipCheck: true }))) delete m.thumb_sha256;
    }
  }
}

/**
 * Uploads every file and its thumbnail, makes sure the server still holds them all, then creates
 * the item. If the server still answers `unknown_blob` (content it reported as stored is gone),
 * every file is sent again without asking first, and the item is posted once more; a second
 * `unknown_blob` fails the send. The item request is repeated after a sign-out but not after a
 * dropped connection, which could otherwise create the item twice. A refused `deliver` (a machine
 * removed meanwhile) creates nothing: the server writes the item and its delivery together or not
 * at all.
 */
export async function sendEntries(
  entries: PendingEntry[],
  kind: "file" | "files" | "dir",
  opts: SendOptions,
): Promise<Item> {
  const { signal, emptyDirs = [], deliver = null } = opts;
  let done = await uploadAll(entries, opts);
  await refreshBlobs(entries, done, opts);
  const post = () => {
    const body = {
      kind,
      entries: done.manifest,
      ...(emptyDirs.length > 0 ? { empty_dirs: emptyDirs } : {}),
      ...(deliver !== null ? { deliver } : {}),
    };
    // With `deliver`, a lost answer may have created the item and its delivery: say so, not "Couldn't send".
    return call(() => api<Item>("/items", { method: "POST", body, signal }), signal, false).catch((e: unknown) => {
      signal?.throwIfAborted();
      throw deliver !== null ? lostAnswer(e) : e;
    });
  };
  try {
    return await post();
  } catch (e) {
    if (!(e instanceof ApiError && e.code === "unknown_blob")) throw e;
  }
  done = await uploadAll(entries, { ...opts, skipCheck: true }, done.thumbs);
  return post();
}
