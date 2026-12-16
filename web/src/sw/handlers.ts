// The service worker's rules, without the worker: `fetch`, `caches`, the outbox and `clients` come
// in as arguments, so the rules are tested as plain functions (`handlers.test.ts`). `sw.ts` wires
// them to the worker's events.
//
// The whole site sits behind a sign-in proxy that answers an expired session with a redirect to a
// login page on another origin. So the worker hands every network answer back as it came (an
// opaque redirect, a 401, a 403, a 5xx) and serves the cached shell only when `fetch` itself threw:
// a shell served in place of that redirect would keep the owner from signing in. It never takes a
// request to another origin or anything under `/api/` (downloads included), and caches only the
// shell (from `/` or `/index.html`), `/assets/*`, `/icons/*` and the manifest. The manifest and
// icons have stable names, so they come from the network first and an update reaches the phone.

import type { OutboxStore, Share } from "../share/idb";

export const CACHE_NAME = "drop-shell-v1";
export const SHARE_TARGET = "/share-target";
const MANIFEST = "/manifest.webmanifest";

export interface SwDeps {
  /** The worker's own origin, `https://drop.example.com`. */
  origin: string;
  fetch(request: Request): Promise<Response>;
  caches: Pick<CacheStorage, "open">;
  outbox: Pick<OutboxStore, "put">;
  newId?(): string;
  /** UTC ISO-8601. */
  now?(): string;
}

/** The part of a `FetchEvent` the rules read. */
export interface FetchLike {
  request: Request;
  waitUntil?(work: Promise<unknown>): void;
}

const isAsset = (path: string) => path.startsWith("/assets/");
const isIcon = (path: string) => path.startsWith("/icons/");
const isShellPath = (path: string) => path === "/" || path === "/index.html";
const isApi = (path: string) => path === "/api" || path.startsWith("/api/");

/**
 * A same-origin response worth keeping: a 200 of the site's own (a page cannot construct a `basic`
 * response, so a test's plain `default` one counts too). Never an opaque or redirected one.
 */
const storable = (res: Response) => res.status === 200 && !res.redirected && (res.type === "basic" || res.type === "default");

/**
 * Whether `res` is what `path` should hold. The server answers a missing file with `index.html`
 * (200, `text/html`), which must never be kept as an icon, the manifest or a script.
 */
function fits(path: string, res: Response): boolean {
  const type = (res.headers.get("Content-Type") ?? "").toLowerCase();
  if (isIcon(path)) return type.startsWith("image/");
  if (path === MANIFEST) return /^application\/(manifest\+)?json\b/.test(type);
  return !type.startsWith("text/html");
}

/**
 * What the worker answers for `event.request`, or `null` to leave the request to the browser (no
 * `respondWith`). Decided at once, as `respondWith` must be called before the event handler returns.
 */
export function handleFetch(event: FetchLike, deps: SwDeps): Promise<Response> | null {
  const { request } = event;
  const url = new URL(request.url);
  if (url.origin !== deps.origin || isApi(url.pathname)) return null;
  if (request.method === "POST" && url.pathname === SHARE_TARGET) return takeShare(request, deps);
  if (request.method !== "GET") return null;
  if (request.mode === "navigate") return navigate(event, deps);
  if (isAsset(url.pathname)) return cacheFirst(request, url.pathname, deps);
  if (isIcon(url.pathname) || url.pathname === MANIFEST) return networkFirst(request, url.pathname, deps);
  return null;
}

async function navigate(event: FetchLike, deps: SwDeps): Promise<Response> {
  let res: Response;
  try {
    res = await deps.fetch(event.request);
  } catch (e) {
    // Offline (or the server unreachable): the last shell, if there is one.
    const shell = await (await deps.caches.open(CACHE_NAME)).match(shellUrl(deps));
    if (shell) return shell;
    throw e;
  }
  // Only the app's own page becomes the shell: not another page on this origin (the sign-in
  // proxy serves some under `/cdn-cgi/`), and not an answer that was redirected.
  const path = new URL(event.request.url).pathname;
  if (isShellPath(path) && storable(res) && (res.headers.get("Content-Type") ?? "").startsWith("text/html")) {
    const refresh = refreshShell(res.clone(), res.clone(), deps).catch(() => {});
    if (event.waitUntil) event.waitUntil(refresh);
  }
  return res;
}

const shellUrl = (deps: SwDeps) => `${deps.origin}/`;

/** Keeps `page` (headers and all: its content security policy) as the shell, and drops the cached
 * `/assets/*` files it no longer names. */
async function refreshShell(page: Response, copy: Response, deps: SwDeps): Promise<void> {
  const cache = await deps.caches.open(CACHE_NAME);
  const html = await copy.text();
  await cache.put(shellUrl(deps), page);
  const named = new Set(Array.from(html.matchAll(/\/assets\/[^"'\s<>?#)]+/g), (m) => m[0]));
  for (const key of await cache.keys()) {
    const path = new URL(key.url).pathname;
    if (path.startsWith("/assets/") && !named.has(path)) await cache.delete(key);
  }
}

/** Hashed `/assets/*` files never change under one name: the cache first. */
async function cacheFirst(request: Request, path: string, deps: SwDeps): Promise<Response> {
  const cache = await deps.caches.open(CACHE_NAME);
  const hit = await cache.match(request);
  if (hit) return hit;
  const res = await deps.fetch(request);
  if (storable(res) && fits(path, res)) await cache.put(request, res.clone());
  return res;
}

/** The manifest and icons: the network's answer as it comes, the cached copy only when `fetch` threw. */
async function networkFirst(request: Request, path: string, deps: SwDeps): Promise<Response> {
  const cache = await deps.caches.open(CACHE_NAME);
  let res: Response;
  try {
    res = await deps.fetch(request);
  } catch (e) {
    const hit = await cache.match(request);
    if (hit) return hit;
    throw e;
  }
  if (storable(res) && fits(path, res)) await cache.put(request, res.clone());
  return res;
}

/** On `activate`: every cache but this version's goes, so a renamed cache leaves nothing behind. */
export async function cleanCaches(caches: Pick<CacheStorage, "keys" | "delete">): Promise<void> {
  for (const name of await caches.keys()) if (name !== CACHE_NAME) await caches.delete(name);
}

/**
 * The Android share target: the form goes into the outbox and the app opens, where the owner adds
 * it to the feed or discards it (nothing is sent before that tap). A form that cannot be read or
 * stored leaves a `failed` entry for the page to report. The redirect comes whatever happened.
 *
 * Any page can submit a form here. A share from another app has no referrer, and a hostile page can
 * blank its own, so the owner's tap is the real gate; a form that names another page as its
 * referrer is dropped unread all the same.
 */
async function takeShare(request: Request, deps: SwDeps): Promise<Response> {
  const home = Response.redirect(`${deps.origin}/#/`, 303);
  if (fromAnotherSite(request.referrer, deps.origin)) return home;
  const id = deps.newId?.() ?? crypto.randomUUID();
  const created_at = deps.now?.() ?? new Date().toISOString();
  try {
    const form = await request.formData();
    const field = (name: string) => {
      const value = form.get(name);
      return typeof value === "string" && value !== "" ? value : undefined;
    };
    // An empty file field submits a nameless, empty file.
    const files = form.getAll("files").filter((f): f is File => typeof f !== "string" && (f.name !== "" || f.size > 0));
    const share: Share = { id, created_at, title: field("title"), text: field("text"), url: field("url"), files };
    for (const key of ["title", "text", "url"] as const) if (share[key] === undefined) delete share[key];
    await deps.outbox.put(share);
  } catch {
    try {
      await deps.outbox.put({ id, created_at, failed: true });
    } catch {
      // Nowhere left to say it; the app still opens.
    }
  }
  return home;
}

/**
 * The referrer is a web page of another origin. Anything else is taken: none, this origin, and
 * what is not a web address (Chrome may name the sharing app, `android-app://…`).
 */
function fromAnotherSite(referrer: string, origin: string): boolean {
  let url: URL;
  try {
    url = new URL(referrer);
  } catch {
    return false;
  }
  return (url.protocol === "http:" || url.protocol === "https:") && url.origin !== origin;
}

export interface Shaped {
  title: string;
  options: { body?: string; tag?: string; data: { navigate: string } };
  /** This device's unread count, for the app icon's badge (`notification.app_badge`). */
  badge?: number;
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null;
const optional = (v: unknown) => (typeof v === "string" ? v : undefined);

/** A declarative push message (`web_push: 8030`) as `showNotification` takes it; anything else, null. */
export function shapeNotification(data: unknown): Shaped | null {
  if (!isRecord(data) || data.web_push !== 8030 || !isRecord(data.notification)) return null;
  const { title, body, tag, navigate } = data.notification;
  if (typeof title !== "string" || typeof navigate !== "string") return null;
  const options: Shaped["options"] = { body: optional(body), tag: optional(tag), data: { navigate } };
  if (options.body === undefined) delete options.body;
  if (options.tag === undefined) delete options.tag;
  const shaped: Shaped = { title, options };
  // A count the server wrote: ASCII digits only, at most 6; anything else is no badge.
  const badge = data.notification.app_badge;
  if (typeof badge === "string" && /^[0-9]{1,6}$/.test(badge)) shaped.badge = Number(badge);
  return shaped;
}

/** Where a click on a notification goes: its `navigate` when that is on this origin, else the app. */
export function clickTarget(data: unknown, origin: string): string {
  const navigate = isRecord(data) ? data.navigate : undefined;
  if (typeof navigate === "string") {
    try {
      const url = new URL(navigate, origin);
      if (url.origin === origin) return url.href;
    } catch {
      // Not a URL: the app's root.
    }
  }
  return `${origin}/`;
}

export interface WindowLike {
  focus(): Promise<unknown>;
  navigate(url: string): Promise<unknown>;
}

export interface ClientsLike {
  matchAll(options: { type: "window"; includeUncontrolled: boolean }): Promise<readonly WindowLike[]>;
  openWindow(url: string): Promise<unknown>;
}

/** Focuses an open window of the app and takes it to `url`, or opens one there. */
export async function openTarget(clients: ClientsLike, url: string): Promise<void> {
  // A window this worker controls: only such a window can be navigated.
  const [win] = await clients.matchAll({ type: "window", includeUncontrolled: false });
  if (win) {
    try {
      await win.focus();
      await win.navigate(url);
      return;
    } catch {
      // A window this worker does not control cannot be navigated: open one instead.
    }
  }
  await clients.openWindow(url);
}
