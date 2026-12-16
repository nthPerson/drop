import { ACTION_TIMEOUT_MS, api } from "../api/client";
import type { PushInfo, PushTestResult } from "../api/types";
import { isStandalone } from "../lib/standalone";

/**
 * This device's notifications (Web Push): `unsupported` where the browser has no push at all;
 * `needs-home-screen` on iPhone and iPad in a Safari tab, where push exists only once Drop is on
 * the Home Screen; `denied` once the owner blocked them; else what the server says.
 */
export type PushState = "unsupported" | "needs-home-screen" | "denied" | "off" | "on";

function isIos(): boolean {
  const ua = navigator.userAgent;
  return /iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1);
}

/** What the browser itself rules out, before the server is asked; `null` when push can work. */
function browserState(): PushState | null {
  const hasPush = "PushManager" in globalThis;
  if (!hasPush && isIos() && !isStandalone()) return "needs-home-screen";
  if (!hasPush || !("Notification" in globalThis) || !("serviceWorker" in navigator)) return "unsupported";
  if (Notification.permission === "denied") return "denied";
  return null;
}

export async function state(): Promise<PushState> {
  const fixed = browserState();
  if (fixed) return fixed;
  const { subscribed } = await api<PushInfo>("/push");
  if (!subscribed) return "off";
  // The server's subscription is of no use when this browser lost its own (site data cleared):
  // "off", so the switch subscribes again (the stale one is dropped when its push service says so).
  const registration = await navigator.serviceWorker.getRegistration();
  return (await registration?.pushManager.getSubscription()) ? "on" : "off";
}

/** The server's base64url VAPID key as the bytes `subscribe` takes. */
function keyBytes(b64u: string): Uint8Array<ArrayBuffer> {
  const b64 = b64u.replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(b64 + "=".repeat((4 - (b64.length % 4)) % 4));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

/**
 * Turns notifications on for this device: asks for permission, subscribes with the server's key
 * and hands the subscription to the server. Call it straight from the tap: iOS shows the prompt
 * only inside one, so the request is the first thing done, with nothing awaited before it.
 * Resolves to the state reached (`denied`, or `off` when the prompt was dismissed); a subscription
 * the server refuses is undone here and the refusal thrown.
 */
export async function turnOn(): Promise<PushState> {
  const asked = Notification.requestPermission();
  const permission = await asked;
  if (permission !== "granted") return permission === "denied" ? "denied" : "off";
  const { public_key } = await api<PushInfo>("/push");
  const registration = await navigator.serviceWorker.ready;
  const subscription = await registration.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: keyBytes(public_key),
  });
  const { endpoint, keys } = subscription.toJSON();
  try {
    await api("/push/subscription", { method: "PUT", body: { endpoint, keys }, timeoutMs: ACTION_TIMEOUT_MS });
  } catch (e) {
    await subscription.unsubscribe().catch(() => false);
    throw e;
  }
  return "on";
}

/** Turns them off: the browser's subscription first, then the server forgets its endpoint. */
export async function turnOff(): Promise<void> {
  const registration = await navigator.serviceWorker.ready;
  const subscription = await registration.pushManager.getSubscription();
  if (!subscription) return;
  const { endpoint } = subscription;
  await subscription.unsubscribe();
  await api("/push/unsubscribe", { method: "POST", body: { endpoint }, timeoutMs: ACTION_TIMEOUT_MS });
}

/** This device's notification choices: told about items sent to it, and about its deliveries that fail or expire. */
export interface PushPrefs {
  arrivals: boolean;
  problems: boolean;
}

/** This device's choices as the server holds them. A server older than M6 sends neither: both read as on, as it pushes both. */
export async function prefs(): Promise<PushPrefs> {
  const { arrivals, problems } = await api<PushInfo>("/push");
  return { arrivals: arrivals !== false, problems: problems !== false };
}

/** Saves one choice or both; resolves to both as the server now holds them. */
export function setPrefs(p: Partial<PushPrefs>): Promise<PushPrefs> {
  return api<PushPrefs>("/push/prefs", { method: "PUT", body: p, timeoutMs: ACTION_TIMEOUT_MS });
}

/** "Send a test notification": the server pushes to this device's subscriptions and counts. */
export function sendTest(): Promise<PushTestResult> {
  return api<PushTestResult>("/push/test", { method: "POST", timeoutMs: ACTION_TIMEOUT_MS });
}
