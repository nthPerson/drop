import type { PendingEntry } from "../lib/folder";
import { API_PREFIX } from "./client";
import { ApiError } from "./types";
import { hashFile, sendEntries, uploadBlob } from "./uploader";

// The real poll waits 3 s between tries; here it asks `GET /me` at once and keeps asking.
vi.mock("./client", async (importOriginal) => {
  const real = await importOriginal<typeof import("./client")>();
  return {
    ...real,
    waitForSignIn: async () => {
      for (;;) {
        try {
          await real.api("/me");
          return;
        } catch {
          await new Promise((r) => setTimeout(r, 1));
        }
      }
    },
  };
});

// Records how many thumbnails are being made at once; none of the test files gets one.
const thumbs = vi.hoisted(() => ({ calls: 0, active: 0, maxActive: 0 }));
vi.mock("../lib/thumbnail", () => ({
  makeThumbnail: async () => {
    thumbs.calls += 1;
    thumbs.active += 1;
    thumbs.maxActive = Math.max(thumbs.maxActive, thumbs.active);
    await new Promise((r) => setTimeout(r, 5));
    thumbs.active -= 1;
    return null;
  },
}));

afterEach(() => {
  vi.useRealTimers();
});

async function sha256Hex(data: BufferSource): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
  return Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join("");
}

// Node's, left real by `fakeTimers()`; the test typecheck has no Node types.
declare function setImmediate(callback: () => void): unknown;

/** Fakes the timers, so back-offs pass at once; hashing and fetches still run for real. */
function fakeTimers() {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
}

/** Advances the fake clock until `p` settles; returns what it settled with. */
async function settle<T>(p: Promise<T>): Promise<{ value?: T; error?: unknown }> {
  let outcome: { value?: T; error?: unknown } | undefined;
  p.then(
    (value) => (outcome = { value }),
    (error: unknown) => (outcome = { error }),
  );
  while (!outcome) {
    await new Promise<void>((r) => setImmediate(r));
    await vi.advanceTimersByTimeAsync(250);
  }
  return outcome;
}

const KiB = 1024;
const MiB = 1024 * KiB;

interface FakeOptions {
  /** `/blobs/check` reports every hash as present. */
  present?: boolean;
  /** The n-th chunk PUT (1-based) answers 401 without storing anything; sign-in is needed. */
  signOutOnPut?: number;
  /** The n-th chunk PUT stores its bytes, then the response is lost (fetch rejects). */
  dropResponseOnPut?: number;
  /** Every PUT stores the first half (rounded up) of its bytes, then the response is lost. */
  halfThenDropEveryPut?: boolean;
  /** Every PUT fails with a network error before storing anything. */
  failEveryPut?: boolean;
  /** PUTs up to this one (1-based) answer 200 without storing anything. */
  stallPutsUpTo?: number;
  /** The n-th PUT finds the server has lost every byte (as after a crash): 409 `offset_gap`. */
  rewindOnPut?: number;
  /** The n-th PUT answers with this error status without storing anything. */
  statusOnPut?: { n: number; status: number };
  /** `POST /uploads` answers with this error status. */
  createStatus?: number;
  /** ...and this error code (default `quota_exceeded`). */
  createCode?: string;
  /** These PUTs (1-based) find the upload gone, as after the 24-hour sweep: 404. */
  goneOnPuts?: number[];
  /** A status `GET` finds the upload gone: 404. */
  goneOnStatus?: boolean;
  /** The first n `/blobs/check` calls report every hash present; later ones only what is stored. */
  presentUpTo?: number;
  /** The first n `POST /items` answer 422 `unknown_blob`. */
  unknownBlobOnItems?: number;
  /** The n-th PUT never answers (a stalled connection) until it is aborted. */
  hangOnPut?: number;
  /** The first finish stores the blob and removes the upload, then its response is lost. */
  dropFinishResponse?: boolean;
}

/**
 * An in-memory implementation of `/me`, `/blobs/check`, `/uploads`, `GET`/`PUT`/`DELETE
 * /uploads/{id}`, `/uploads/{id}/finish` and `POST /items`, with the same offset rules as the server.
 */
function fakeServer(opts: FakeOptions = {}) {
  let stored = new Uint8Array(0);
  let size = 0;
  let putCount = 0;
  let finishCount = 0;
  let checkCount = 0;
  let itemPosts = 0;
  let uploadExists = false;
  let signedOut = false;
  const blobs = new Set<string>();
  let paused: () => void = () => {};
  const pausedPromise = new Promise<void>((r) => {
    paused = r;
  });

  const s = {
    puts: [] as { offset: number; length: number; at: number }[],
    received: 0,
    finished: false,
    duplicateBytesWritten: 0,
    creates: 0,
    deletes: 0,
    items: [] as unknown[],
    /** The hashes asked about in each `/blobs/check`. */
    checks: [] as string[][],
    itemPosts: 0,
    signIn() {
      signedOut = false;
    },
    untilPaused: () => pausedPromise,
  };

  const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
  const error = (status: number, code: string, extra: object = {}) =>
    json(status, { error: { code, message: `${code}.`, ...extra } });

  const store = (offset: number, bytes: Uint8Array) => {
    const end = offset + bytes.length;
    s.duplicateBytesWritten += Math.max(0, Math.min(end, s.received) - offset);
    if (end > s.received) {
      const next = new Uint8Array(end);
      next.set(stored.subarray(0, s.received));
      next.set(bytes.subarray(s.received - offset), s.received);
      stored = next;
      s.received = end;
    }
  };

  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const u = new URL(url, "http://drop.test");
      const path = u.pathname.slice(API_PREFIX.length);
      const method = init.method ?? "GET";
      if (path === "/me") {
        if (signedOut) {
          paused();
          return new Response(null, { status: 401 });
        }
        return json(200, { email: "a@b.c", device: null, server: {} });
      }
      if (signedOut) return new Response(null, { status: 401 });

      if (path === "/blobs/check" && method === "POST") {
        const { sha256 } = JSON.parse(init.body as string) as { sha256: string[] };
        s.checks.push(sha256);
        const all = opts.present || ++checkCount <= (opts.presentUpTo ?? 0);
        return json(200, { present: sha256.filter((h) => all || blobs.has(h)) });
      }
      if (path === "/uploads" && method === "POST") {
        s.creates += 1;
        if (opts.createStatus) return error(opts.createStatus, opts.createCode ?? "quota_exceeded");
        size = (JSON.parse(init.body as string) as { size: number }).size;
        uploadExists = true;
        stored = new Uint8Array(0); // a new upload starts empty
        s.received = 0;
        return json(201, { id: "U1", chunk_bytes: 8, received: 0 });
      }
      if (path === "/items" && method === "POST") {
        s.itemPosts += 1;
        if (++itemPosts <= (opts.unknownBlobOnItems ?? 0)) return error(422, "unknown_blob");
        s.items.push(JSON.parse(init.body as string));
        return json(201, { id: "I1" });
      }
      if (path !== "/uploads/U1" && path !== "/uploads/U1/finish") return error(404, "not_found");
      if (!uploadExists) return error(404, "not_found");

      if (path === "/uploads/U1" && method === "GET") {
        if (opts.goneOnStatus) {
          uploadExists = false;
          return error(404, "not_found");
        }
        return json(200, { id: "U1", size, received: s.received });
      }
      if (path === "/uploads/U1" && method === "DELETE") {
        s.deletes += 1;
        uploadExists = false;
        return new Response(null, { status: 204 });
      }
      if (path === "/uploads/U1" && method === "PUT") {
        putCount += 1;
        const offset = Number(u.searchParams.get("offset"));
        const bytes = new Uint8Array(await (init.body as Blob).arrayBuffer());
        s.puts.push({ offset, length: bytes.length, at: Date.now() });
        if (putCount === opts.hangOnPut) {
          return new Promise<Response>((_, fail) =>
            init.signal?.addEventListener("abort", () => fail(init.signal?.reason)),
          );
        }
        if (opts.goneOnPuts?.includes(putCount)) {
          uploadExists = false;
          return error(404, "not_found");
        }
        if (putCount === opts.signOutOnPut) {
          signedOut = true;
          return new Response(null, { status: 401 });
        }
        if (opts.failEveryPut) throw new TypeError("Failed to fetch");
        if (putCount === opts.statusOnPut?.n) return error(opts.statusOnPut.status, "unavailable");
        if (putCount <= (opts.stallPutsUpTo ?? 0)) return json(200, { received: s.received });
        if (putCount === opts.rewindOnPut) {
          stored = new Uint8Array(0);
          s.received = 0;
        }
        if (offset > s.received) return error(409, "offset_gap", { received: s.received });
        if (opts.halfThenDropEveryPut) {
          store(offset, bytes.subarray(0, Math.ceil(bytes.length / 2)));
          throw new TypeError("Failed to fetch");
        }
        store(offset, bytes);
        if (putCount === opts.dropResponseOnPut) throw new TypeError("Failed to fetch");
        return json(200, { received: s.received });
      }
      if (path === "/uploads/U1/finish" && method === "POST") {
        finishCount += 1;
        const { sha256 } = JSON.parse(init.body as string) as { sha256: string };
        if (s.received !== size) return error(409, "incomplete");
        if (sha256 !== (await sha256Hex(stored))) return error(422, "hash_mismatch");
        s.finished = true;
        uploadExists = false;
        blobs.add(sha256);
        if (opts.dropFinishResponse && finishCount === 1) throw new TypeError("Failed to fetch");
        return json(200, { sha256, size });
      }
      return error(404, "not_found");
    }),
  );
  return s;
}

test("uploads in chunks and finishes", async () => {
  const s = fakeServer();
  const r = await uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 });
  expect(s.puts.map(p => p.offset)).toEqual([0, 8, 16]);
  expect(r.size).toBe(20);
});
test("skips bytes the server already has", async () => {
  const s = fakeServer({ present: true });
  await uploadBlob(new Blob(["hello"]), { chunkBytes: 8 });
  expect(s.puts).toHaveLength(0);
});
test("pauses on sign-out and resumes from the server offset", async () => {
  const s = fakeServer({ signOutOnPut: 2 });           // second PUT answers 401
  const p = uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 });
  await s.untilPaused();
  expect(s.received).toBe(8);
  s.signIn();                                           // GET /me succeeds again
  await p;
  expect(s.puts.map(p => p.offset)).toEqual([0, 8, 8, 16]);
  expect(s.finished).toBe(true);
});
test("retries a chunk after a network error using the server's offset", async () => {
  const s = fakeServer({ dropResponseOnPut: 1 });       // bytes stored, response lost
  await uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 });
  expect(s.received).toBe(20);
  expect(s.duplicateBytesWritten).toBe(0);
});

test("the hash matches SHA-256 across 4 MiB slice boundaries", async () => {
  const bytes = new Uint8Array(9 * 1024 * 1024 + 3);
  for (let i = 0; i < bytes.length; i += 4096) bytes[i] = i & 0xff;
  const seen: number[] = [];
  expect(await hashFile(new Blob([bytes]), (n) => seen.push(n))).toBe(await sha256Hex(bytes));
  expect(seen.at(-1)).toBe(bytes.length);
});

test("finishes with the hash of the uploaded bytes, reports progress and releases nothing", async () => {
  const s = fakeServer();
  const data = new TextEncoder().encode("twenty bytes of text");
  const sent: number[] = [];
  const r = await uploadBlob(new Blob([data]), { chunkBytes: 8, onProgress: (n) => sent.push(n) });
  expect(s.finished).toBe(true);
  expect(r.sha256).toBe(await sha256Hex(data));
  expect(sent.at(-1)).toBe(20);
  expect(s.deletes).toBe(0);
});

test("an aborted upload stops at once, is not retried, and releases its reservation", async () => {
  const s = fakeServer({ dropResponseOnPut: 1 });
  const controller = new AbortController();
  const p = uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8, signal: controller.signal });
  const outcome = p.catch((e: unknown) => e);
  // The first PUT's response is lost; cancel during the back-off before its retry.
  await vi.waitFor(() => expect(s.puts).toHaveLength(1));
  controller.abort();
  expect(await outcome).toMatchObject({ name: "AbortError" });
  expect(s.puts).toHaveLength(1);
  expect(s.finished).toBe(false);
  await vi.waitFor(() => expect(s.deletes).toBe(1));
});

test("a slow link that keeps making progress finishes, however often each PUT is cut", async () => {
  fakeTimers();
  const s = fakeServer({ halfThenDropEveryPut: true });
  const { error } = await settle(uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 }));
  expect(error).toBeUndefined();
  expect(s.puts.length).toBeGreaterThan(6); // more cuts than the retry budget
  expect(s.finished).toBe(true);
  expect(s.duplicateBytesWritten).toBe(0);
});

test("a failed PUT halves the chunk, down to 256 KiB, and success doubles it back", async () => {
  fakeTimers();
  const halving = fakeServer({ halfThenDropEveryPut: true });
  await settle(uploadBlob(new Blob([new Uint8Array(1536 * KiB)]), { chunkBytes: MiB }));
  expect(halving.puts.slice(0, 4).map((p) => p.length)).toEqual([MiB, 512 * KiB, 256 * KiB, 256 * KiB]);
  expect(halving.finished).toBe(true);

  const restoring = fakeServer({ dropResponseOnPut: 1 });
  await settle(uploadBlob(new Blob([new Uint8Array(3 * MiB)]), { chunkBytes: MiB }));
  expect(restoring.puts.map((p) => p.length)).toEqual([MiB, 512 * KiB, MiB, 512 * KiB]);
  expect(restoring.finished).toBe(true);
});

test("the retry budget runs out after five failures in a row and releases the reservation", async () => {
  fakeTimers();
  const s = fakeServer({ failEveryPut: true });
  const { error } = await settle(uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 }));
  expect(error).toBeInstanceOf(TypeError);
  expect(s.puts).toHaveLength(6); // the first try and five retries
  const gaps = s.puts.slice(1).map((p, i) => p.at - s.puts[i].at);
  expect(gaps).toEqual([1000, 2000, 4000, 8000, 16000]);
  await vi.waitFor(() => expect(s.deletes).toBe(1));
});

test("a PUT that answers 200 without progress counts as a failure, with back-off", async () => {
  fakeTimers();
  const stalled = fakeServer({ stallPutsUpTo: 2 });
  const { error } = await settle(uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 }));
  expect(error).toBeUndefined();
  expect(stalled.puts[1].at - stalled.puts[0].at).toBe(1000);
  expect(stalled.puts[2].at - stalled.puts[1].at).toBe(2000);
  expect(stalled.finished).toBe(true);

  const stuck = fakeServer({ stallPutsUpTo: Infinity });
  const outcome = await settle(uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 }));
  expect(outcome.error).toBeInstanceOf(Error);
  expect(stuck.puts).toHaveLength(6);
});

test("a 409 offset_gap continues from the server's received count", async () => {
  const s = fakeServer({ rewindOnPut: 2 }); // the server lost what it had before the second PUT
  await uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 });
  expect(s.puts.map((p) => p.offset)).toEqual([0, 8, 0, 8, 16]);
  expect(s.finished).toBe(true);
});

test("a 5xx is retried", async () => {
  fakeTimers();
  const s = fakeServer({ statusOnPut: { n: 2, status: 503 } });
  const { error } = await settle(uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 }));
  expect(error).toBeUndefined();
  expect(s.puts.map((p) => p.offset)).toEqual([0, 8, 8, 16]);
  expect(s.finished).toBe(true);
});

test("a 507 is not retried, and nothing is released when no upload was created", async () => {
  const s = fakeServer({ createStatus: 507 });
  const error = await uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 }).catch((e: unknown) => e);
  expect(error).toBeInstanceOf(ApiError);
  expect((error as ApiError).status).toBe(507);
  expect(s.creates).toBe(1);
  expect(s.deletes).toBe(0);
});

test("a finish whose response was lost is recovered by finding the blob stored", async () => {
  fakeTimers();
  const s = fakeServer({ dropFinishResponse: true });
  const data = new Uint8Array(20).fill(7);
  const { value, error } = await settle(uploadBlob(new Blob([data]), { chunkBytes: 8 }));
  expect(error).toBeUndefined();
  expect(value).toEqual({ sha256: await sha256Hex(data), size: 20 });
  expect(s.deletes).toBe(0);
});

const entry = (path: string, bytes: BlobPart): PendingEntry => ({ path, file: new File([bytes], path) });

test("sendEntries makes thumbnails one at a time and reports a running total", async () => {
  fakeServer({ present: true });
  thumbs.calls = 0;
  thumbs.maxActive = 0;
  const progress: number[] = [];
  await sendEntries([entry("a.txt", "aaa"), entry("b.txt", "bbbbb"), entry("c.txt", "c")], "files", {
    chunkBytes: 8,
    onProgress: (n) => progress.push(n),
  });
  expect(thumbs.calls).toBe(3);
  expect(thumbs.maxActive).toBe(1);
  expect(progress.at(-1)).toBe(9);
  expect(progress).toEqual([...progress].sort((a, b) => a - b));
});

test("a failed file stops its sibling's upload and releases the sibling's reservation", async () => {
  let siblingPutStarted: () => void = () => {};
  const siblingPut = new Promise<void>((r) => {
    siblingPutStarted = r;
  });
  let siblingAborted = false;
  const deletes: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = new URL(url, "http://drop.test").pathname.slice(API_PREFIX.length);
      const method = init.method ?? "GET";
      const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
      if (path === "/blobs/check") return json(200, { present: [] });
      if (path === "/uploads" && method === "POST") {
        if ((JSON.parse(init.body as string) as { size: number }).size === 3) {
          await siblingPut; // fail only once the sibling is mid-upload
          return json(507, { error: { code: "quota_exceeded", message: "No room." } });
        }
        return json(201, { id: "UB", chunk_bytes: 8, received: 0 });
      }
      if (path === "/uploads/UB" && method === "PUT") {
        siblingPutStarted();
        return new Promise<Response>((_, fail) =>
          init.signal?.addEventListener("abort", () => {
            siblingAborted = true;
            fail(init.signal?.reason);
          }),
        );
      }
      if (path === "/uploads/UB" && method === "DELETE") {
        deletes.push("UB");
        return new Response(null, { status: 204 });
      }
      return json(404, { error: { code: "not_found", message: "" } });
    }),
  );
  const error = await sendEntries([entry("a.txt", "bad"), entry("b.bin", new Uint8Array(10))], "files", {
    chunkBytes: 8,
  }).catch((e: unknown) => e);
  expect((error as ApiError).status).toBe(507);
  await vi.waitFor(() => expect(deletes).toEqual(["UB"]));
  expect(siblingAborted).toBe(true);
});

// ---- final review: lost blobs and lost uploads (F2, F3) ------------------------------------

test("a 404 on a chunk PUT restarts that file once from a new upload", async () => {
  const s = fakeServer({ goneOnPuts: [2] });
  const data = new Uint8Array(20).fill(3);
  const r = await uploadBlob(new Blob([data]), { chunkBytes: 8 });
  expect(r.sha256).toBe(await sha256Hex(data));
  expect(s.creates).toBe(2);
  expect(s.puts.map((p) => p.offset)).toEqual([0, 8, 0, 8, 16]);
  expect(s.finished).toBe(true);
});

test("a second 404 for the same file fails it", async () => {
  const s = fakeServer({ goneOnPuts: [2, 4] });
  const error = await uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 }).catch((e: unknown) => e);
  expect(error).toBeInstanceOf(ApiError);
  expect((error as ApiError).status).toBe(404);
  expect(s.creates).toBe(2);
});

test("a 404 on the status GET restarts the file from a new upload", async () => {
  fakeTimers();
  const s = fakeServer({ dropResponseOnPut: 1, goneOnStatus: true });
  const { error } = await settle(uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 }));
  expect(error).toBeUndefined();
  expect(s.creates).toBe(2);
  expect(s.finished).toBe(true);
});

test("POST /uploads refused with too_many_uploads is not retried", async () => {
  const s = fakeServer({ createStatus: 429, createCode: "too_many_uploads" });
  const error = await uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 }).catch((e: unknown) => e);
  expect(error).toMatchObject({ status: 429, code: "too_many_uploads" });
  expect(s.creates).toBe(1);
});

test("before posting, every hash is checked once and a blob lost meanwhile is sent again", async () => {
  // Both files were stored when first checked, and lost (swept) before the final check.
  const s = fakeServer({ presentUpTo: 2 });
  const item = await sendEntries([entry("a.txt", "aaa"), entry("b.txt", "bbbbb")], "files", { chunkBytes: 8 });
  expect(item).toEqual({ id: "I1" });
  const [a, b] = [await sha256Hex(new TextEncoder().encode("aaa")), await sha256Hex(new TextEncoder().encode("bbbbb"))];
  expect(s.checks.at(-1)?.slice().sort()).toEqual([a, b].sort());
  expect(s.checks).toHaveLength(3); // the re-uploads skip the check
  expect(s.creates).toBe(2);
  expect(s.finished).toBe(true);
  expect(s.itemPosts).toBe(1);
});

test("unknown_blob from POST /items sends every file again once, then posts again", async () => {
  const s = fakeServer({ unknownBlobOnItems: 1 });
  const item = await sendEntries([entry("a.txt", "aaa")], "file", { chunkBytes: 8 });
  expect(item).toEqual({ id: "I1" });
  expect(s.itemPosts).toBe(2);
  expect(s.creates).toBe(2); // uploaded again although the server reports it present
  expect(s.checks).toHaveLength(2);
});

test("sendEntries puts `deliver` in the item body, and leaves the key out without one", async () => {
  const deliver = { to: "01JF0000000000000000THINKP", mode: "folder", root: "inbox", sub: "" };
  const s = fakeServer({ present: true });
  await sendEntries([entry("a.txt", "aaa")], "file", { chunkBytes: 8, deliver });
  await sendEntries([entry("b.txt", "bbb")], "file", { chunkBytes: 8 });
  expect(s.items[0]).toMatchObject({ kind: "file", deliver });
  expect(s.items[1]).not.toHaveProperty("deliver");
});

test("a second unknown_blob fails the send", async () => {
  const s = fakeServer({ unknownBlobOnItems: 2 });
  const error = await sendEntries([entry("a.txt", "aaa")], "file", { chunkBytes: 8 }).catch((e: unknown) => e);
  expect(error).toMatchObject({ status: 422, code: "unknown_blob" });
  expect(s.itemPosts).toBe(2);
});

// ---- final review: a stalled chunk (F10) ---------------------------------------------------

test("a chunk PUT that does not answer in 60 s is retried like a dropped connection", async () => {
  fakeTimers();
  const s = fakeServer({ hangOnPut: 2 });
  const { error } = await settle(uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8 }));
  expect(error).toBeUndefined();
  expect(s.finished).toBe(true);
  // the stalled PUT is given up after 60 s, then a 1 s back-off, then the same offset again
  expect(s.puts[2].at - s.puts[1].at).toBe(61_000);
  expect(s.puts.map((p) => [p.offset, p.length])).toEqual([[0, 8], [8, 8], [8, 8], [16, 4]]);
});

test("the send's own abort still stops a chunk at once", async () => {
  const s = fakeServer({ hangOnPut: 1 });
  const controller = new AbortController();
  const outcome = uploadBlob(new Blob([new Uint8Array(20)]), { chunkBytes: 8, signal: controller.signal }).catch(
    (e: unknown) => e,
  );
  await vi.waitFor(() => expect(s.puts).toHaveLength(1));
  controller.abort();
  expect(await outcome).toMatchObject({ name: "AbortError" });
  expect(s.puts).toHaveLength(1);
});
