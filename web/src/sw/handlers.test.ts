import type { Share } from "../share/idb";
import { CACHE_NAME, clickTarget, handleFetch, openTarget, shapeNotification, type SwDeps } from "./handlers";

const ORIGIN = "https://drop.example.com";
const SHELL_HTML = `<!doctype html><script type="module" src="/assets/index-new.js"></script><link rel="stylesheet" href="/assets/index-new.css">`;

/** A Cache API stand-in keyed by absolute URL, recording every `put`. */
function fakeCaches() {
  const stores = new Map<string, Map<string, Response>>();
  const puts: string[] = [];
  const keyOf = (r: RequestInfo | URL) => (typeof r === "string" ? new URL(r, ORIGIN).href : r instanceof URL ? r.href : r.url);
  const open = async (name: string) => {
    const store = stores.get(name) ?? new Map<string, Response>();
    stores.set(name, store);
    return {
      match: async (r: RequestInfo | URL) => store.get(keyOf(r))?.clone(),
      put: async (r: RequestInfo | URL, res: Response) => {
        puts.push(keyOf(r));
        store.set(keyOf(r), res);
      },
      keys: async () => [...store.keys()].map((url) => new Request(url)),
      delete: async (r: RequestInfo | URL) => store.delete(keyOf(r)),
    } as unknown as Cache;
  };
  return { caches: { open } as unknown as CacheStorage, stores, puts };
}

function setup(answer: (request: Request) => Promise<Response>) {
  const c = fakeCaches();
  const outbox: Share[] = [];
  const fetch = vi.fn(answer);
  const deps: SwDeps = {
    origin: ORIGIN,
    fetch,
    caches: c.caches,
    outbox: {
      put: vi.fn(async (s: Share) => {
        outbox.push(s);
      }),
    },
    newId: () => "share-1",
    now: () => "2026-12-15T10:00:00.000Z",
  };
  return { ...c, deps, fetch, outbox };
}

/**
 * A navigation, as the browser makes it (a page cannot construct one with mode `navigate`), with
 * the referrer the worker sees: `""` when there is none, as for an Android share.
 */
function navigation(path: string, method = "GET", referrer = ""): Request {
  const r = new Request(ORIGIN + path, { method });
  Object.defineProperty(r, "mode", { value: "navigate" });
  Object.defineProperty(r, "referrer", { value: referrer });
  return r;
}

/** Runs the handler like the worker would, waiting for its `waitUntil` work too. */
async function run(request: Request, deps: SwDeps): Promise<Response | null> {
  const pending: Promise<unknown>[] = [];
  const answer = handleFetch({ request, waitUntil: (p) => void pending.push(p) }, deps);
  const res = answer === null ? null : await answer;
  await Promise.all(pending);
  return res;
}

const html = (body = SHELL_HTML, status = 200) =>
  new Response(body, { status, headers: { "Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": "default-src 'self'" } });

async function seedShell(deps: SwDeps) {
  const cache = await deps.caches.open(CACHE_NAME);
  await cache.put(ORIGIN + "/", html("<p>the cached shell</p>"));
}

test("navigation_passes_opaque_redirect_through", async () => {
  // Access answers an expired session with a redirect to its login page on another origin.
  const redirect = { type: "opaqueredirect", status: 0, ok: false, headers: new Headers() } as Response;
  const { deps, puts } = setup(async () => redirect);
  await seedShell(deps);
  puts.length = 0;
  expect(await run(navigation("/"), deps)).toBe(redirect);
  expect(puts).toEqual([]);
});

test("navigation_passes_401_and_500_through", async () => {
  for (const status of [401, 403, 500, 502]) {
    const answer = html("<p>no</p>", status);
    const { deps, puts } = setup(async () => answer);
    await seedShell(deps);
    puts.length = 0;
    expect(await run(navigation("/"), deps)).toBe(answer);
    expect(puts).toEqual([]);
  }
});

test("navigation_serves_shell_only_when_fetch_throws", async () => {
  const { deps } = setup(async () => Promise.reject(new TypeError("Failed to fetch")));
  // Nothing cached yet: the failure is the browser's to show.
  await expect(run(navigation("/"), deps)).rejects.toThrow("Failed to fetch");
  await seedShell(deps);
  const res = await run(navigation("/"), deps);
  expect(await res?.text()).toBe("<p>the cached shell</p>");
});

test("a 200 page refreshes the shell, which keeps its headers", async () => {
  const { deps, stores } = setup(async () => html());
  const res = await run(navigation("/"), deps);
  expect(await res?.text()).toBe(SHELL_HTML);
  const shell = stores.get(CACHE_NAME)?.get(ORIGIN + "/");
  expect(await shell?.clone().text()).toBe(SHELL_HTML);
  expect(shell?.headers.get("Content-Security-Policy")).toBe("default-src 'self'");
});

test("api_requests_are_not_taken", () => {
  const { deps, fetch } = setup(async () => html());
  expect(handleFetch({ request: new Request(ORIGIN + "/api/v1/items") }, deps)).toBeNull();
  expect(handleFetch({ request: navigation("/api/v1/items") }, deps)).toBeNull();
  expect(handleFetch({ request: new Request(ORIGIN + "/api/v1/items", { method: "POST", body: "{}" }) }, deps)).toBeNull();
  expect(handleFetch({ request: new Request(ORIGIN + "/assets/x.js", { method: "POST", body: "{}" }) }, deps)).toBeNull();
  expect(handleFetch({ request: navigation("/", "POST") }, deps)).toBeNull();
  expect(handleFetch({ request: new Request("https://team.cloudflareaccess.com/cdn-cgi/access/login") }, deps)).toBeNull();
  expect(handleFetch({ request: new Request("https://drop.example.com.evil.example/assets/x.js") }, deps)).toBeNull();
  expect(handleFetch({ request: new Request(ORIGIN + "/healthz") }, deps)).toBeNull();
  expect(fetch).not.toHaveBeenCalled();
});

test("nothing_under_api_or_downloads_is_ever_cached", async () => {
  const { deps, puts } = setup(async () => new Response("bytes", { status: 200, headers: { "Content-Type": "image/png" } }));
  for (const path of [
    "/api/v1/items/01JF0000000000000000000ITM/content",
    "/api/v1/items/01JF0000000000000000000ITM/content?download=1",
    "/api/v1/items/01JF0000000000000000000ITM/zip",
    "/api/v1/me",
    "/api",
  ]) {
    expect(handleFetch({ request: new Request(ORIGIN + path) }, deps)).toBeNull();
    expect(handleFetch({ request: navigation(path) }, deps)).toBeNull();
  }
  // What is cached is only the shell and the app's own files.
  await run(new Request(ORIGIN + "/assets/index-new.js"), deps);
  await run(new Request(ORIGIN + "/icons/icon-192.png"), deps);
  await run(new Request(ORIGIN + "/manifest.webmanifest"), deps);
  await run(new Request(ORIGIN + "/sw.js"), deps);
  await run(new Request(ORIGIN + "/favicon.ico"), deps);
  expect(puts).toEqual([ORIGIN + "/assets/index-new.js", ORIGIN + "/icons/icon-192.png", ORIGIN + "/manifest.webmanifest"]);
});

test("app files are cache first, and only a 200 is stored", async () => {
  let status = 404;
  const { deps, fetch, puts } = setup(async () => new Response("js", { status }));
  expect((await run(new Request(ORIGIN + "/assets/a.js"), deps))?.status).toBe(404);
  expect(puts).toEqual([]);
  status = 200;
  await run(new Request(ORIGIN + "/assets/a.js"), deps);
  await run(new Request(ORIGIN + "/assets/a.js"), deps);
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(puts).toEqual([ORIGIN + "/assets/a.js"]);
});

test("share_post_goes_to_outbox_and_redirects_303", async () => {
  const { deps, outbox, fetch } = setup(async () => html());
  const form = new FormData();
  form.append("title", "A page");
  form.append("text", "Look at this");
  form.append("url", "https://example.com/x");
  const a = new File(["aaa"], "a.txt", { type: "text/plain" });
  const b = new File(["bb"], "b.png", { type: "image/png" });
  form.append("files", a);
  form.append("files", b);
  form.append("files", new File([], "")); // an empty file field
  const request = navigation("/share-target", "POST");
  Object.defineProperty(request, "formData", { value: async () => form });
  const res = await run(request, deps);
  expect(res?.status).toBe(303);
  expect(res?.headers.get("Location")).toBe(ORIGIN + "/#/");
  expect(fetch).not.toHaveBeenCalled();
  expect(outbox).toHaveLength(1);
  const [share] = outbox;
  expect(share).toMatchObject({ id: "share-1", created_at: "2026-12-15T10:00:00.000Z", title: "A page", text: "Look at this", url: "https://example.com/x" });
  expect(share.files?.map((f) => f.name)).toEqual(["a.txt", "b.png"]);
  expect(share.failed).toBeUndefined();
});

test("share_formdata_failure_records_failed_entry", async () => {
  const { deps, outbox } = setup(async () => html());
  const request = navigation("/share-target", "POST");
  Object.defineProperty(request, "formData", { value: async () => Promise.reject(new TypeError("bad form")) });
  const res = await run(request, deps);
  expect(res?.status).toBe(303);
  expect(res?.headers.get("Location")).toBe(ORIGIN + "/#/");
  expect(outbox).toEqual([{ id: "share-1", created_at: "2026-12-15T10:00:00.000Z", failed: true }]);
});

test("a share the outbox cannot store is recorded as failed, and still redirects", async () => {
  const { deps } = setup(async () => html());
  const put = vi.fn(async (s: Share) => {
    if (!s.failed) throw new DOMException("Quota exceeded", "QuotaExceededError");
  });
  deps.outbox = { put };
  const form = new FormData();
  form.append("text", "hi");
  const request = navigation("/share-target", "POST");
  Object.defineProperty(request, "formData", { value: async () => form });
  expect((await run(request, deps))?.status).toBe(303);
  expect(put.mock.calls.map((c) => c[0].failed)).toEqual([undefined, true]);
});

/** A share POST with `referrer` and a form holding one text and one file. */
function sharePost(referrer: string): Request {
  const form = new FormData();
  form.append("text", "planted");
  form.append("files", new File(["x"], "x.exe"));
  const request = navigation("/share-target", "POST", referrer);
  Object.defineProperty(request, "formData", { value: async () => form });
  return request;
}

test("share_post_with_cross_origin_referrer_is_dropped", async () => {
  for (const referrer of ["https://evil.example/page", "https://drop.example.com.evil.example/", "http://drop.example.com/", "about:client"]) {
    const { deps, outbox, fetch } = setup(async () => html());
    const res = await run(sharePost(referrer), deps);
    expect(res?.status).toBe(303);
    expect(res?.headers.get("Location")).toBe(ORIGIN + "/#/");
    expect(outbox).toEqual([]);
    expect(deps.outbox.put).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  }
});

test("share_post_without_referrer_is_taken", async () => {
  for (const referrer of ["", `${ORIGIN}/#/settings`]) {
    const { deps, outbox } = setup(async () => html());
    expect((await run(sharePost(referrer), deps))?.status).toBe(303);
    expect(outbox).toHaveLength(1);
    expect(outbox[0]).toMatchObject({ text: "planted" });
  }
});

test("stale_assets_pruned_after_new_shell", async () => {
  const { deps, stores } = setup(async () => html());
  const cache = await deps.caches.open(CACHE_NAME);
  for (const path of ["/assets/index-old.js", "/assets/index-new.js", "/assets/index-new.css", "/icons/icon-192.png"]) {
    await cache.put(ORIGIN + path, new Response("x"));
  }
  await run(navigation("/"), deps);
  expect([...(stores.get(CACHE_NAME)?.keys() ?? [])].sort()).toEqual(
    [ORIGIN + "/", ORIGIN + "/assets/index-new.css", ORIGIN + "/assets/index-new.js", ORIGIN + "/icons/icon-192.png"].sort(),
  );
});

test("shape_and_click_target", () => {
  const navigate = `${ORIGIN}/#/item/01JF0000000000000000000ITM`;
  const push = { web_push: 8030, notification: { title: "lark-server", body: "notes.txt", navigate, tag: "01JF0000000000000000000ITM", renotify: true } };
  expect(shapeNotification(push)).toEqual({
    title: "lark-server",
    options: { body: "notes.txt", tag: "01JF0000000000000000000ITM", data: { navigate } },
  });
  expect(shapeNotification({ ...push, web_push: 8031 })).toBeNull();
  expect(shapeNotification({ notification: push.notification })).toBeNull();
  expect(shapeNotification(null)).toBeNull();
  expect(shapeNotification("text")).toBeNull();
  expect(shapeNotification({ web_push: 8030, notification: { body: "no title" } })).toBeNull();

  expect(clickTarget({ navigate }, ORIGIN)).toBe(navigate);
  expect(clickTarget({ navigate: "https://evil.example/#/item/x" }, ORIGIN)).toBe(ORIGIN + "/");
  expect(clickTarget({ navigate: "javascript:alert(1)" }, ORIGIN)).toBe(ORIGIN + "/");
  expect(clickTarget({ navigate: "//evil.example/" }, ORIGIN)).toBe(ORIGIN + "/");
  expect(clickTarget({}, ORIGIN)).toBe(ORIGIN + "/");
  expect(clickTarget(null, ORIGIN)).toBe(ORIGIN + "/");
});

test("a notification click focuses an open window and navigates it, or opens one", async () => {
  const win = { url: ORIGIN + "/", focus: vi.fn(async () => {}), navigate: vi.fn(async () => {}) };
  const clients = { matchAll: vi.fn(async () => [win]), openWindow: vi.fn(async () => null) };
  await openTarget(clients, ORIGIN + "/#/item/x");
  expect(win.focus).toHaveBeenCalled();
  expect(win.navigate).toHaveBeenCalledWith(ORIGIN + "/#/item/x");
  expect(clients.openWindow).not.toHaveBeenCalled();

  clients.matchAll.mockResolvedValueOnce([]);
  await openTarget(clients, ORIGIN + "/#/item/y");
  expect(clients.openWindow).toHaveBeenCalledWith(ORIGIN + "/#/item/y");
});
