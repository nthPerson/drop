import { RequestTimeoutError, SignedOutError } from "./client";
import { ApiError, type Delivery } from "./types";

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
  if (e instanceof RequestTimeoutError) {
    return "The Drop server took too long to answer. If nothing changes here, try again.";
  }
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
