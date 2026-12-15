import { SignedOutError } from "../api/client";
import { ApiError, type DeviceInfo } from "../api/types";

/** Where something is sent (UI §5.3): the feed, a machine's notification, or one of its folders. */
export type Target =
  | { kind: "feed" }
  | { kind: "machine"; id: string; name: string; mode: "notify" }
  | { kind: "machine"; id: string; name: string; mode: "folder"; root: string };

/** The C2 destination body. */
export interface Destination {
  to: string;
  mode: "folder" | "notify";
  root: string | null;
  sub: string;
}

/** Where the composer's choice is kept; it sticks until changed. */
export const TARGET_KEY = "drop.to";

/** The folders a machine that has not reported its own accepts (the server's `DEFAULT_ROOTS`). */
const DEFAULT_ROOTS = ["inbox", "downloads"];

const FEED: Target = { kind: "feed" };

/** "To: Feed", "To: thinkpad › inbox", "To: mf-pc" (a notification). */
export function targetLabel(t: Target): string {
  if (t.kind === "feed") return "To: Feed";
  return t.mode === "folder" ? `To: ${t.name} › ${t.root}` : `To: ${t.name}`;
}

/** What the choice means, in one line (the composer shows it on desktop). */
export function targetLine(t: Target): string {
  if (t.kind === "feed") return "Every device sees it. Nothing is written to disk.";
  return t.mode === "folder"
    ? "Written into that folder. Never overwrites a file."
    : "Shows on that device with a notification. Nothing is written to disk.";
}

/** The destination for `POST /items/{id}/deliveries` or `deliver` on `POST /items`; `null` for the feed. */
export function deliverBody(t: Target): Destination | null {
  if (t.kind === "feed") return null;
  return t.mode === "folder"
    ? { to: t.id, mode: "folder", root: t.root, sub: "" }
    : { to: t.id, mode: "notify", root: null, sub: "" };
}

/** The folder aliases a machine accepts, in the order its agent reported them. */
export function rootsOf(device: DeviceInfo): string[] {
  return device.agent ? device.agent.roots.map((r) => r.alias) : [...DEFAULT_ROOTS];
}

export function saveTarget(t: Target): void {
  try {
    localStorage.setItem(TARGET_KEY, JSON.stringify(t));
  } catch {
    // Storage full or refused: the choice lasts until the page is closed.
  }
}

/**
 * The kept choice, checked against the live `devices`: the feed when nothing is kept, the value is
 * damaged, or its machine or folder is gone. The name shown is the list's.
 */
export function loadTarget(devices: readonly DeviceInfo[]): Target {
  let stored: unknown;
  try {
    stored = JSON.parse(localStorage.getItem(TARGET_KEY) ?? "null");
  } catch {
    return FEED;
  }
  if (typeof stored !== "object" || stored === null) return FEED;
  const { kind, id, mode, root } = stored as Record<string, unknown>;
  if (kind !== "machine" || typeof id !== "string") return FEED;
  const machine = devices.find((d) => d.id === id && d.kind === "machine");
  if (!machine) return FEED;
  if (mode === "notify") return { kind: "machine", id, name: machine.name, mode };
  if (mode === "folder" && typeof root === "string" && rootsOf(machine).includes(root)) {
    return { kind: "machine", id, name: machine.name, mode, root };
  }
  return FEED;
}

/** Why sending to `t` failed, as a sentence: never a bare code, never nothing. */
export function deliverErrorText(e: unknown, t: Target): string {
  const machine = t.kind === "machine" ? t.name : "that machine";
  if (e instanceof SignedOutError) return "Couldn't send: you're signed out. Sign in again, then try once more.";
  if (!(e instanceof ApiError)) return "Couldn't send: can't reach the Drop server.";
  // A server failure, or an answer without Drop's error body (a proxy's page): nothing to quote.
  if (e.status >= 500 || e.code.startsWith("http_")) return "Couldn't send: the server had a problem. Try again.";
  switch (e.code) {
    case "bad_target":
      return `Couldn't send: ${machine} is no longer one of your machines.`;
    case "unknown_root":
      return t.kind === "machine" && t.mode === "folder"
        ? `Couldn't send: ${machine} no longer has a folder called ${t.root}.`
        : `Couldn't send: ${machine} has no folder by that name.`;
    case "not_found":
      return "Couldn't send: this item is no longer in the feed.";
    case "cannot_deliver":
      return "Couldn't send: an item sent from here cannot be delivered to a machine.";
  }
  return e.message ? `Couldn't send: ${e.message}` : "Couldn't send. Try again.";
}
