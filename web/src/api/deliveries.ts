import type { Delivery } from "./types";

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
