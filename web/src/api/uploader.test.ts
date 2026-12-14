import { API_PREFIX } from "./client";
import { hashFile, uploadBlob } from "./uploader";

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

async function sha256Hex(data: BufferSource): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
  return Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join("");
}

interface FakeOptions {
  /** `/blobs/check` reports every hash as present. */
  present?: boolean;
  /** The n-th chunk PUT (1-based) answers 401 without storing anything; sign-in is needed. */
  signOutOnPut?: number;
  /** The n-th chunk PUT stores its bytes, then the response is lost (fetch rejects). */
  dropResponseOnPut?: number;
}

/**
 * An in-memory implementation of `/me`, `/blobs/check`, `/uploads`, `GET`/`PUT /uploads/{id}` and
 * `/uploads/{id}/finish`, with the same offset rules as the server.
 */
function fakeServer(opts: FakeOptions = {}) {
  let stored = new Uint8Array(0);
  let size = 0;
  let putCount = 0;
  let signedOut = false;
  let paused: () => void = () => {};
  const pausedPromise = new Promise<void>((r) => {
    paused = r;
  });

  const s = {
    puts: [] as { offset: number; length: number }[],
    received: 0,
    finished: false,
    duplicateBytesWritten: 0,
    signIn() {
      signedOut = false;
    },
    untilPaused: () => pausedPromise,
  };

  const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
  const error = (status: number, code: string, extra: object = {}) =>
    json(status, { error: { code, message: `${code}.`, ...extra } });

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
        return json(200, { present: opts.present ? sha256 : [] });
      }
      if (path === "/uploads" && method === "POST") {
        size = (JSON.parse(init.body as string) as { size: number }).size;
        return json(201, { id: "U1", chunk_bytes: 8, received: 0 });
      }
      if (path === "/uploads/U1" && method === "GET") {
        return json(200, { id: "U1", size, received: s.received });
      }
      if (path === "/uploads/U1" && method === "PUT") {
        putCount += 1;
        const offset = Number(u.searchParams.get("offset"));
        const bytes = new Uint8Array(await (init.body as Blob).arrayBuffer());
        s.puts.push({ offset, length: bytes.length });
        if (putCount === opts.signOutOnPut) {
          signedOut = true;
          return new Response(null, { status: 401 });
        }
        if (offset > s.received) return error(409, "offset_gap", { received: s.received });
        const end = offset + bytes.length;
        s.duplicateBytesWritten += Math.max(0, Math.min(end, s.received) - offset);
        if (end > s.received) {
          const next = new Uint8Array(end);
          next.set(stored.subarray(0, s.received));
          next.set(bytes.subarray(s.received - offset), s.received);
          stored = next;
          s.received = end;
        }
        if (putCount === opts.dropResponseOnPut) throw new TypeError("Failed to fetch");
        return json(200, { received: s.received });
      }
      if (path === "/uploads/U1/finish" && method === "POST") {
        const { sha256 } = JSON.parse(init.body as string) as { sha256: string };
        if (s.received !== size) return error(409, "incomplete");
        if (sha256 !== (await sha256Hex(stored))) return error(422, "hash_mismatch");
        s.finished = true;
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

test("finishes with the hash of the uploaded bytes and reports progress", async () => {
  const s = fakeServer();
  const data = new TextEncoder().encode("twenty bytes of text");
  const sent: number[] = [];
  const r = await uploadBlob(new Blob([data]), { chunkBytes: 8, onProgress: (n) => sent.push(n) });
  expect(s.finished).toBe(true);
  expect(r.sha256).toBe(await sha256Hex(data));
  expect(sent.at(-1)).toBe(20);
});

test("an aborted upload stops at once and is not retried", async () => {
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
});
