import { ACTION_TIMEOUT_MS, api, lostAnswer } from "./client";
import { NoTokenError } from "./connector";
import type { CloudflareStatus, CloudflareValues, ShortcutStatus } from "./types";

const timeOrNull = (t: unknown) => t === null || typeof t === "string";

function isStatus(v: unknown): v is ShortcutStatus {
  if (typeof v !== "object" || v === null) return false;
  const s = v as Record<string, unknown>;
  return typeof s.enabled === "boolean" && timeOrNull(s.token_created_at) && timeOrNull(s.last_used_at);
}

function isCloudflare(v: unknown): v is CloudflareStatus {
  if (typeof v !== "object" || v === null) return false;
  const c = v as Record<string, unknown>;
  return typeof c.client_id_set === "boolean" && timeOrNull(c.updated_at);
}

const unexpected = () => new Error("Unexpected answer from the Drop server.");

function statusOf(body: unknown): ShortcutStatus {
  const shortcut = (body as { shortcut?: unknown } | undefined)?.shortcut;
  if (!isStatus(shortcut)) throw unexpected();
  return shortcut;
}

function cloudflareOf(v: unknown): CloudflareStatus {
  if (!isCloudflare(v)) throw unexpected();
  return v;
}

/** `GET /shortcut`: the Shortcut's token status (never the token). */
export async function getShortcut(): Promise<ShortcutStatus> {
  return statusOf(await api<unknown>("/shortcut"));
}

/** `GET /shortcut`: whether the Cloudflare values are saved, and when (never the values). */
export async function getCloudflareStatus(): Promise<CloudflareStatus> {
  return cloudflareOf((await api<{ cloudflare?: unknown }>("/shortcut"))?.cloudflare);
}

/**
 * `GET /shortcut/cloudflare`: the saved Client ID and Secret, read only for the phone's Copy
 * buttons, which keep them in memory and never show them.
 */
export async function getCloudflareValues(): Promise<CloudflareValues> {
  const body = await api<Record<string, unknown>>("/shortcut/cloudflare");
  const value = (v: unknown) => (typeof v === "string" && v !== "" ? v : null);
  return { client_id: value(body?.client_id), client_secret: value(body?.client_secret) };
}

/** `PUT /shortcut/cloudflare`: saves both values, replacing any saved; 422 for a wrong shape. */
export async function saveCloudflare(clientId: string, clientSecret: string): Promise<CloudflareStatus> {
  return cloudflareOf(
    await api<unknown>("/shortcut/cloudflare", {
      method: "PUT",
      body: { client_id: clientId, client_secret: clientSecret },
      timeoutMs: ACTION_TIMEOUT_MS,
    }),
  );
}

/** `DELETE /shortcut/cloudflare`: forgets both values. */
export async function forgetCloudflare(): Promise<CloudflareStatus> {
  return cloudflareOf(await api<unknown>("/shortcut/cloudflare", { method: "DELETE", timeoutMs: ACTION_TIMEOUT_MS }));
}

/**
 * `POST /shortcut/token`: a new token, which can be copied only now; it replaces any token there
 * was. As `mintConnectorToken`: an answer that never came back is an `AnswerLostError`, one given
 * up a `RequestTimeoutError`, and one without a token a `NoTokenError`.
 */
export async function mintShortcutToken(): Promise<{ token: string; shortcut: ShortcutStatus | null }> {
  let body: unknown;
  try {
    body = await api<unknown>("/shortcut/token", { method: "POST", body: {}, timeoutMs: ACTION_TIMEOUT_MS });
  } catch (e) {
    throw lostAnswer(e);
  }
  const token = (body as { token?: unknown } | undefined)?.token;
  if (typeof token !== "string" || token === "") throw new NoTokenError();
  const shortcut = (body as { shortcut?: unknown }).shortcut;
  return { token, shortcut: isStatus(shortcut) ? shortcut : null };
}

/** `DELETE /shortcut/token`: the token stops working at once. */
export async function turnOffShortcut(): Promise<ShortcutStatus> {
  return statusOf(await api<unknown>("/shortcut/token", { method: "DELETE", timeoutMs: ACTION_TIMEOUT_MS }));
}
