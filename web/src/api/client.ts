import { ApiError, type ApiErrorDetail } from "./types";

export const API_PREFIX = "/api/v1";
export const DEVICE_KEY = "drop.device";
const SIGN_IN_POLL_MS = 3000;

/** The Access session is gone: a 401, a 403 `signed_out`, or a redirect to the login page. */
export class SignedOutError extends Error {
  constructor() {
    super("Signed out");
    this.name = "SignedOutError";
  }
}

/** No answer within `timeoutMs`: the request was abandoned. The server may still have acted on it. */
export class RequestTimeoutError extends Error {
  constructor() {
    super("The Drop server took too long to answer.");
    this.name = "RequestTimeoutError";
  }
}

/**
 * A request that cannot be repeated safely went out and no answer came back (the connection
 * dropped, or never opened: the browser does not say which). The server may have acted on it.
 */
export class AnswerLostError extends Error {
  constructor() {
    super("The connection dropped before the Drop server answered.");
    this.name = "AnswerLostError";
  }
}

/**
 * `e` from a request that cannot be repeated safely (an item with `deliver`): a failure without an
 * answer becomes `AnswerLostError`. A server's answer, a sign-out, a timeout and an abort stay as
 * they are.
 */
export function lostAnswer(e: unknown): unknown {
  if (e instanceof ApiError || e instanceof SignedOutError || e instanceof RequestTimeoutError) return e;
  if (e instanceof DOMException && e.name === "AbortError") return e;
  return new AnswerLostError();
}

/**
 * How long the owner's one-press actions (send to a machine, retry, cancel, dismiss, delete) wait
 * for an answer. Each keeps its control busy until the request settles, so one that never settled
 * would leave it busy for good.
 */
export const ACTION_TIMEOUT_MS = 20_000;

/**
 * Like `RequestInit`, but `body` is either binary (sent as is, with the caller's `Content-Type`)
 * or any other value, which is sent as JSON. `timeoutMs` abandons the request, its answer's body
 * included, after that long with a `RequestTimeoutError`; it replaces any `signal` given.
 */
export type ApiInit = Omit<RequestInit, "body"> & { body?: Blob | BufferSource | object | null; timeoutMs?: number };

/** The server's MutationGuard requires `Content-Type: application/json` on these, body or not. */
const JSON_METHODS = new Set(["POST", "PUT", "PATCH"]);

type SignedOutListener = () => void;
const signedOutListeners = new Set<SignedOutListener>();

export function onSignedOut(cb: SignedOutListener): () => void {
  signedOutListeners.add(cb);
  return () => {
    signedOutListeners.delete(cb);
  };
}

function signedOut(): SignedOutError {
  for (const cb of signedOutListeners) cb();
  return new SignedOutError();
}

function isBinary(body: unknown): body is Blob | BufferSource {
  return body instanceof Blob || body instanceof ArrayBuffer || ArrayBuffer.isView(body);
}

async function readJson(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return undefined;
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

function errorDetail(status: number, body: unknown): ApiErrorDetail {
  const err = (body as { error?: Partial<ApiErrorDetail> } | undefined)?.error;
  if (err && typeof err.code === "string") {
    return { ...err, code: err.code, message: typeof err.message === "string" ? err.message : "" };
  }
  return { code: `http_${status}`, message: `Request failed with status ${status}.` };
}

export async function api<T>(path: string, init: ApiInit = {}): Promise<T> {
  const { timeoutMs, ...rest } = init;
  if (timeoutMs === undefined) return request<T>(path, rest);
  // A timer of our own rather than `AbortSignal.timeout`, so tests drive it with fake timers.
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await request<T>(path, { ...rest, signal: controller.signal });
  } catch (e) {
    if (controller.signal.aborted) throw new RequestTimeoutError();
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

async function request<T>(path: string, init: Omit<ApiInit, "timeoutMs">): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("X-Requested-With", "XMLHttpRequest");
  const device = localStorage.getItem(DEVICE_KEY);
  if (device) headers.set("X-Drop-Device", device);

  let body: BodyInit | undefined;
  if (isBinary(init.body)) {
    body = init.body;
  } else if (init.body != null || JSON_METHODS.has((init.method ?? "GET").toUpperCase())) {
    body = JSON.stringify(init.body ?? {});
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(API_PREFIX + path, { ...init, body, headers, redirect: "manual" });

  if (res.type === "opaqueredirect" || res.status === 401) throw signedOut();
  if (res.ok) return (await readJson(res)) as T;

  const detail = errorDetail(res.status, await readJson(res));
  if (res.status === 403 && detail.code === "signed_out") throw signedOut();
  throw new ApiError(res.status, detail);
}

let signInWait: Promise<void> | null = null;

/** Polls `GET /me` every 3 seconds; resolves on the first success. Concurrent callers share one poll. */
export function waitForSignIn(): Promise<void> {
  if (!signInWait) {
    signInWait = (async () => {
      for (;;) {
        await new Promise((r) => setTimeout(r, SIGN_IN_POLL_MS));
        try {
          await api("/me");
          return;
        } catch {
          // Still signed out, or the network is down: keep polling.
        }
      }
    })().finally(() => {
      signInWait = null;
    });
  }
  return signInWait;
}
