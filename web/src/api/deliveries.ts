import { RequestTimeoutError, SignedOutError } from "./client";
import { ApiError, type Delivery, type DeliveryResult } from "./types";

export type ReceiptState = "progress" | "queued" | "delivered" | "notified" | "failed" | "cancelled" | "expired";

/** `thinkpad:downloads/receipts`, `thinkpad:inbox`, or `thinkpad` for a notification. */
export function destinationText(d: Delivery): string {
  if (d.mode === "notify" || d.root === null) return d.target.name;
  return d.sub ? `${d.target.name}:${d.root}/${d.sub}` : `${d.target.name}:${d.root}`;
}

/**
 * One sentence per delivery state, word for word as the CLI's `drop status` (contract C9).
 * `targetOnline` comes from `/devices`; `null` (unknown) counts as online. Only `placed[0]` and the
 * count are read: a result's lists can be long, and in feed pages `renames` is cut short.
 */
export function receiptText(d: Delivery, targetOnline: boolean | null): { state: ReceiptState; text: string } {
  const where = destinationText(d);
  const machine = d.target.name;
  switch (d.status) {
    case "pending":
      if (targetOnline === false) return { state: "queued", text: `Queued for ${where} — ${machine} is offline` };
      return { state: "progress", text: `Sending to ${where}…` };
    case "claimed":
      return { state: "progress", text: `Sending to ${where}…` };
    case "delivered": {
      if (d.mode === "notify") return { state: "notified", text: `Shown on ${machine} with a notification` };
      const placed = d.result?.placed ?? [];
      if (placed.length === 1) return { state: "delivered", text: `Delivered to ${machine}:${d.root}/${placed[0]}` };
      if (placed.length > 1) return { state: "delivered", text: `Delivered to ${where} (${placed.length} items)` };
      return { state: "delivered", text: `Delivered to ${where}` };
    }
    case "failed":
      return { state: "failed", text: d.error ? `Failed on ${where} — ${d.error.message}` : `Failed on ${where}` };
    case "cancelled":
      return { state: "cancelled", text: `Cancelled — not sent to ${where}` };
    case "expired":
      return { state: "expired", text: `Expired before ${machine} came online` };
  }
}

/** A request given up after `ACTION_TIMEOUT_MS`; the server may have acted on it all the same. */
const TOO_LONG = "The Drop server took too long to answer.";

/** The owner's requests about deliveries: sending an item to a machine, and the C4 actions. */
export type DeliveryAction = "send" | "retry" | "cancel" | "dismiss";

/**
 * Why a delivery request failed, as a sentence: never a bare code, never nothing. `to` names the
 * machine (and folder) a send went to, for the codes that are about it.
 */
export function deliveryErrorText(
  e: unknown,
  action: DeliveryAction,
  to?: { machine: string; root: string | null },
): string {
  const failed = `Couldn't ${action}`;
  // The server may have acted on it after all: the receipt or the notice will say so.
  if (e instanceof RequestTimeoutError) return `${TOO_LONG} If nothing changes here, try again.`;
  if (e instanceof SignedOutError) return `${failed}: you're signed out. Sign in again, then try once more.`;
  if (!(e instanceof ApiError)) return `${failed}: can't reach the Drop server.`;
  // A server failure, or an answer without Drop's error body (a proxy's page): nothing to quote.
  if (e.status >= 500 || e.code.startsWith("http_")) return `${failed}: the server had a problem. Try again.`;
  const machine = to?.machine ?? "that machine";
  switch (e.code) {
    case "bad_target":
      return `${failed}: ${machine} is no longer one of your machines.`;
    case "unknown_root":
      return to?.root
        ? `${failed}: ${machine} no longer has a folder called ${to.root}.`
        : `${failed}: ${machine} has no folder by that name.`;
    case "not_found":
      return action === "send"
        ? `${failed}: this item is no longer in the feed.`
        : `${failed}: this delivery is no longer there.`;
    case "cannot_deliver":
      return `${failed}: an item sent from here cannot be delivered to a machine.`;
    case "not_retryable":
      return `${failed}: only a failed delivery can be retried, while its item is in the feed and its machine is enrolled.`;
    case "not_cancellable":
      return `${failed}: the delivery has already finished.`;
    case "not_final":
      return `${failed}: the delivery has not finished yet.`;
  }
  return e.message ? `${failed}: ${e.message}` : `${failed}. Try again.`;
}

/**
 * What a card dropped on a machine became, from the request's own answer (the receipt on the card
 * comes later, with the event): the receipt's own sentence for that state, so "Sending to …" while
 * the machine does not have it yet, never "Sent".
 */
export function droppedText(d: Delivery, targetOnline: boolean | null): string {
  return receiptText(d, targetOnline).text;
}

/** Under the machine list while something is dragged over the desktop page (UI §5.3). */
export const DROP_HINT = "Drop on a machine to send it to its inbox.";

/**
 * A drop on a machine whose agent reports no `inbox` folder: nothing is sent. Names the keyboard
 * ways to choose another of its folders, which work for anything a drag can carry.
 */
export function noInboxText(machine: string): string {
  return `Couldn't send: ${machine} has no inbox folder. Pick one of its folders with "Send to…" or the "To:" button.`;
}

/** Why deleting an item failed, as a sentence; `null` when signed out (the app-wide banner says so). */
export function deleteErrorText(e: unknown): string | null {
  if (e instanceof SignedOutError) return null;
  if (e instanceof RequestTimeoutError) {
    return "Couldn't delete: the Drop server took too long to answer. If the item is still here, try again.";
  }
  if (e instanceof ApiError) return `Couldn't delete: ${e.message}`;
  return "Couldn't delete.";
}

/** The notice above the feed for an expired delivery the owner has not dismissed. */
export function noticeText(d: Delivery): string {
  return `Not delivered: “${d.item_label}” expired before ${d.target.name} came online.`;
}

/** How many names the agent changed on arrival (a delivered folder's `result.renames`). */
export function renamesText(count: number): string {
  return count === 1 ? "1 name changed on arrival" : `${count} names changed on arrival`;
}

/** One change: the name as sent, then the name it was given. */
export function renameText(r: DeliveryResult["renames"][number]): string {
  return `${r.from} → ${r.to}`;
}

/** What a shortened list leaves out. */
export function moreText(count: number): string {
  return `and ${count} more`;
}

/** The label on a card delivered to the device this browser is on (UI §5.2). */
export const FOR_THIS_DEVICE = "for this device";

/** What the dot on such a card says, until it is seen. */
export const UNREAD = "Unread";

/** The Feed row's count of unread items for this device, as assistive technology reads it. */
export function unreadCountText(count: number): string {
  return `${count} unread for this device`;
}
