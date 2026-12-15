import { destinationText, receiptText } from "./deliveries";
import type { Delivery, DeliveryResult, Device } from "./types";

const thinkpad: Device = { id: "01JF0000000000000000THINKP", name: "thinkpad", kind: "machine" };
const mfpc: Device = { id: "01JF00000000000000000MFPC0", name: "mf-pc", kind: "machine" };

function d(over: Partial<Delivery> = {}): Delivery {
  return {
    id: "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F",
    item_id: "01JF8Z3Q4X5Y6Z7A8B9C0ITEM",
    item_label: "build-output",
    target: thinkpad,
    mode: "folder",
    root: "inbox",
    sub: "",
    status: "pending",
    attempt: 1,
    requested_via: "web",
    requested_by: null,
    created_at: "2026-12-14T10:40:00Z",
    updated_at: "2026-12-14T10:40:07Z",
    result: null,
    error: null,
    dismissed: false,
    ...over,
  };
}
const res = (placed: string[]): DeliveryResult => ({ path: "/home/o/Drop", placed, renames: [] });

test.each([
  [d({ status: "pending" }), true, "progress", "Sending to thinkpad:inbox…"],
  [d({ status: "pending", root: "downloads" }), false, "queued", "Queued for thinkpad:downloads — thinkpad is offline"],
  [d({ status: "delivered", sub: "", result: res(["build-output"]) }), true, "delivered", "Delivered to thinkpad:inbox/build-output"],
  [d({ status: "delivered", sub: "receipts", result: res(["receipts/a", "receipts/b", "receipts/c"]) }), true, "delivered", "Delivered to thinkpad:inbox/receipts (3 items)"],
  [d({ status: "delivered", mode: "notify", root: null, target: mfpc }), true, "notified", "Shown on mf-pc with a notification"],
  [d({ status: "failed", error: { code: "denied", message: "Drop never writes there: a protected folder, or a file tools load on their own." } }), true, "failed",
   "Failed on thinkpad:inbox — Drop never writes there: a protected folder, or a file tools load on their own."],
  [d({ status: "cancelled" }), true, "cancelled", "Cancelled — not sent to thinkpad:inbox"],
  [d({ status: "expired" }), false, "expired", "Expired before thinkpad came online"],
])("%#", (del, online, state, text) => expect(receiptText(del, online)).toEqual({ state, text }));

test("pending with presence unknown, and claimed even when offline, are in progress", () => {
  expect(receiptText(d({ status: "pending" }), null)).toEqual({ state: "progress", text: "Sending to thinkpad:inbox…" });
  expect(receiptText(d({ status: "claimed" }), false)).toEqual({ state: "progress", text: "Sending to thinkpad:inbox…" });
});

test("a delivered folder names placed[0] under the root, whatever the renames hold", () => {
  const result = { path: "/x", placed: ["receipts/build-output"], renames: [{ from: "a/CON.txt", to: "a/_CON.txt" }] };
  expect(receiptText(d({ status: "delivered", sub: "receipts", result }), true).text).toBe(
    "Delivered to thinkpad:inbox/receipts/build-output",
  );
});

test("a delivered result's long list is counted, never listed", () => {
  const placed = Array.from({ length: 10_000 }, (_, i) => `receipts/f${i}`);
  expect(receiptText(d({ status: "delivered", sub: "receipts", result: res(placed) }), true).text).toBe(
    "Delivered to thinkpad:inbox/receipts (10000 items)",
  );
});

test("destinations", () => {
  expect(destinationText(d({ root: "downloads", sub: "receipts" }))).toBe("thinkpad:downloads/receipts");
  expect(destinationText(d({ root: "inbox", sub: "" }))).toBe("thinkpad:inbox");
  expect(destinationText(d({ mode: "notify", root: null }))).toBe("thinkpad");
});
