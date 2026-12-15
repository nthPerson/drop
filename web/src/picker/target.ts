import { deliveryErrorText } from "../api/deliveries";
import type { DeviceInfo } from "../api/types";
import { isUlid } from "../lib/ids";

/**
 * Where something is sent (UI §5.3): the feed, a machine's notification, one of its folders, or a
 * phone or tablet (a notification, its only choice).
 */
export type Target =
  | { kind: "feed" }
  | { kind: "machine"; id: string; name: string; mode: "notify" }
  | { kind: "machine"; id: string; name: string; mode: "folder"; root: string }
  | { kind: "phone"; id: string; name: string };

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

/** "To: Feed", "To: thinkpad › inbox", "To: mf-pc" or "To: iPhone" (a notification). */
export function targetLabel(t: Target): string {
  if (t.kind === "feed") return "To: Feed";
  return t.kind === "machine" && t.mode === "folder" ? `To: ${t.name} › ${t.root}` : `To: ${t.name}`;
}

/** What the choice means, in one line (the composer shows it on desktop). */
export function targetLine(t: Target): string {
  if (t.kind === "feed") return "Every device sees it. Nothing is written to disk.";
  return t.kind === "machine" && t.mode === "folder"
    ? "Written into that folder. Never overwrites a file."
    : "Shows on that device with a notification. Nothing is written to disk.";
}

/** The destination for `POST /items/{id}/deliveries` or `deliver` on `POST /items`; `null` for the feed. */
export function deliverBody(t: Target): Destination | null {
  if (t.kind === "feed") return null;
  return t.kind === "machine" && t.mode === "folder"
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
 * `t` checked against a new device list: the feed stays the feed; a machine is kept while it is
 * listed, is a machine and (for a folder) still has that folder, under the name the list gives now;
 * a phone while it is listed as a phone. `null` when it is gone.
 */
export function revalidate(t: Target, devices: readonly DeviceInfo[]): Target | null {
  if (t.kind === "feed") return t;
  if (t.kind === "phone") {
    const phone = devices.find((d) => d.id === t.id && d.kind === "phone");
    return phone ? { ...t, name: phone.name } : null;
  }
  const machine = devices.find((d) => d.id === t.id && d.kind === "machine");
  if (!machine) return null;
  if (t.mode === "notify") return { ...t, name: machine.name };
  return rootsOf(machine).includes(t.root) ? { ...t, name: machine.name } : null;
}

/** The kept choice as stored, when it has the shape of one; nothing is checked against the devices. */
function readStored(): Target | null {
  let stored: unknown;
  try {
    stored = JSON.parse(localStorage.getItem(TARGET_KEY) ?? "null");
  } catch {
    return null;
  }
  if (typeof stored !== "object" || stored === null) return null;
  const { kind, id, name, mode, root } = stored as Record<string, unknown>;
  // Storage is not the server: a kept id is used only when it is a ULID (and, below, a live device's).
  if ((kind !== "machine" && kind !== "phone") || !isUlid(id)) return null;
  const shown = typeof name === "string" ? name : "";
  if (kind === "phone") return { kind, id, name: shown };
  if (mode === "notify") return { kind: "machine", id, name: shown, mode };
  if (mode === "folder" && typeof root === "string") return { kind: "machine", id, name: shown, mode, root };
  return null;
}

/**
 * The kept choice, checked against the live `devices`: the feed when nothing is kept, the value is
 * damaged (an id that is not a ULID included), or its machine or folder is gone. The name shown is
 * the list's. The composer reads it once; after that its choice lives in the page (`revalidate`).
 */
export function loadTarget(devices: readonly DeviceInfo[]): Target {
  const stored = readStored();
  return (stored && revalidate(stored, devices)) ?? FEED;
}

/**
 * While files are dragged over the window: where a drop sends them, "Drop to send. To: thinkpad ›
 * inbox". The strip above the composer on the feed, the window overlay elsewhere (UI §5.3).
 */
export function dropText(t: Target): string {
  return `Drop to send. ${targetLabel(t)}`;
}

/** On the pending card of a send: where it goes, for a machine; `null` for the feed. */
export function pendingToText(t: Target): string | null {
  return t.kind === "feed" ? null : targetLabel(t);
}

/** The "To:" picker when there is no machine to choose. */
export const NO_MACHINES_TO_PICK = "No machines yet. Add one in Settings.";

/** A drop whose files and folders the browser would not hand over: nothing is sent. */
export const DROP_UNREADABLE = "Couldn't read what was dropped.";

/** The composer's choice went away (its machine or folder is gone): said once, politely. */
export function targetGoneText(t: Target): string {
  const what = t.kind === "feed" ? "The feed" : t.kind === "machine" && t.mode === "folder" ? `${t.name} › ${t.root}` : t.name;
  return `${what} is no longer available. Sending to the feed.`;
}

/** Why sending to `t` failed, as a sentence (`deliveryErrorText` for a send). */
export function deliverErrorText(e: unknown, t: Target): string {
  if (t.kind === "feed") return deliveryErrorText(e, "send");
  if (t.kind === "phone") return deliveryErrorText(e, "send", { machine: t.name, root: null, phone: true });
  return deliveryErrorText(e, "send", { machine: t.name, root: t.mode === "folder" ? t.root : null });
}
