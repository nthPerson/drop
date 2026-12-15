import { AnswerLostError, RequestTimeoutError, SignedOutError } from "./client";
import { NoTokenError } from "./connector";
import {
  CONNECTOR_LOAD_FAILED,
  CONNECTOR_OFF_TEXT,
  CONNECTOR_REPLACE_TEXT,
  connectorErrorText,
  connectorSteps,
  deleteErrorText,
  deliveryErrorText,
  destinationText,
  droppedText,
  moreText,
  noticeText,
  receiptText,
  renamesText,
  renameText,
} from "./deliveries";
import { ApiError, type Delivery, type DeliveryResult, type Device } from "./types";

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

const conflict = (code: string, message = "The server's sentence.") => new ApiError(409, { code, message });

test.each([
  ["retry", conflict("not_retryable"), "Couldn't retry: only a failed delivery can be retried, while its item is in the feed and its machine is enrolled."],
  ["cancel", conflict("not_cancellable"), "Couldn't cancel: the delivery has already finished."],
  ["dismiss", conflict("not_final"), "Couldn't dismiss: the delivery has not finished yet."],
  ["retry", new ApiError(404, { code: "not_found", message: "Not found." }), "Couldn't retry: this delivery is no longer there."],
  ["dismiss", new ApiError(404, { code: "not_found", message: "Not found." }), "Couldn't dismiss: this delivery is no longer there."],
  ["send", new ApiError(404, { code: "not_found", message: "Not found." }), "Couldn't send: this item is no longer in the feed."],
  ["cancel", new SignedOutError(), "Couldn't cancel: you're signed out. Sign in again, then try once more."],
  ["retry", new TypeError("Failed to fetch"), "Couldn't retry: can't reach the Drop server."],
  ["dismiss", new ApiError(500, { code: "internal", message: "Something broke." }), "Couldn't dismiss: the server had a problem. Try again."],
  ["cancel", conflict("something_new", "A new sentence."), "Couldn't cancel: A new sentence."],
  ["retry", new RequestTimeoutError(), "The Drop server took too long to answer. If nothing changes here, try again."],
  ["send", new RequestTimeoutError(), "The Drop server took too long to answer. If nothing changes here, try again."],
] as const)("a failed %s is reported in a sentence: %s", (action, error, text) => {
  expect(deliveryErrorText(error, action)).toBe(text);
});

test("an expired delivery's notice names the item and the machine", () => {
  expect(noticeText(d({ status: "expired", item_label: "report.pdf" }))).toBe(
    "Not delivered: “report.pdf” expired before thinkpad came online.",
  );
});

test.each([
  [new RequestTimeoutError(), "Couldn't delete: the Drop server took too long to answer. If the item is still here, try again."],
  [new ApiError(404, { code: "not_found", message: "Not found." }), "Couldn't delete: Not found."],
  [new TypeError("Failed to fetch"), "Couldn't delete."],
  [new SignedOutError(), null], // the app-wide banner says it
] as const)("a failed delete: %s", (error, text) => {
  expect(deleteErrorText(error)).toBe(text);
});

test("renames: a count, each pair, and the rest", () => {
  expect(renamesText(1)).toBe("1 name changed on arrival");
  expect(renamesText(3)).toBe("3 names changed on arrival");
  expect(renameText({ from: "build-output/CON.txt", to: "build-output/_CON.txt" })).toBe(
    "build-output/CON.txt → build-output/_CON.txt",
  );
  expect(moreText(150)).toBe("and 150 more");
});

test("a card dropped on a machine is said as its receipt says it: never \"Sent\" before the machine has it", () => {
  expect(droppedText(d(), true)).toBe("Sending to thinkpad:inbox…");
  expect(droppedText(d(), null)).toBe("Sending to thinkpad:inbox…");
  expect(droppedText(d(), false)).toBe("Queued for thinkpad:inbox — thinkpad is offline");
  expect(droppedText(d({ status: "delivered", result: res(["a.txt"]) }), true)).toBe("Delivered to thinkpad:inbox/a.txt");
  for (const status of ["pending", "claimed", "delivered", "failed", "cancelled", "expired"] as const) {
    for (const online of [true, false, null]) {
      const delivery = d({ status });
      expect(droppedText(delivery, online)).toBe(receiptText(delivery, online).text);
    }
  }
});

// Final fix wave, C2: a status or code this page does not know is a plain sentence, never a crash.
test("an unknown status reads as the CLI words it, with no state of its own", () => {
  const unknown = d({ status: "rejected" as unknown as Delivery["status"] });
  expect(receiptText(unknown, true)).toEqual({ state: "other", text: "thinkpad:inbox: rejected" });
});

test("a failure with an unknown code, or without a message, is still a sentence", () => {
  const made = d({ status: "failed", error: { code: "made_up_code", message: "Something new happened." } });
  expect(receiptText(made, true).text).toBe("Failed on thinkpad:inbox — Something new happened.");
  const bare = d({ status: "failed", error: { code: "made_up_code" } as unknown as Delivery["error"] });
  expect(receiptText(bare, true).text).toBe("Failed on thinkpad:inbox");
  const refused = new ApiError(409, { code: "made_up_code", message: "" });
  expect(deliveryErrorText(refused, "retry")).toBe("Couldn't retry. Try again.");
});

test("the connector's sentences", () => {
  expect(CONNECTOR_REPLACE_TEXT).toBe(
    "The old token stops working at once and Claude's queued deliveries are cancelled. You will need to remove and re-add the connector in Claude.",
  );
  expect(CONNECTOR_OFF_TEXT).toBe("Claude loses access at once and its queued deliveries are cancelled.");
  for (const text of [CONNECTOR_REPLACE_TEXT, CONNECTOR_OFF_TEXT]) expect(text).toContain("queued deliveries are cancelled");

  const url = "https://drop-mcp.example.com/mcp";
  expect(connectorSteps(url)).toEqual([
    "In Claude, open Settings → Connectors → Add custom connector.",
    `URL: ${url}`,
    "Under Advanced, choose API key and send it as Authorization: Bearer, then paste this token.",
  ]);
  expect(connectorSteps(url)[0]).toContain("Settings → Connectors → Add custom connector");
  expect(connectorSteps(null)[1]).toBe("URL: the connector's own address, ending in /mcp (docs/SETUP.md, Part I)");

  for (const action of ["create", "replace", "turn off"] as const) {
    expect(connectorErrorText(new RequestTimeoutError(), action)).toContain("took too long");
    expect(connectorErrorText(new AnswerLostError(), action)).toContain("may have");
    expect(connectorErrorText(new SignedOutError(), action)).toBeNull();
    expect(connectorErrorText(new ApiError(500, { code: "internal", message: "Internal error." }), action)).toContain(
      "the server had a problem",
    );
    expect(connectorErrorText(new ApiError(502, { code: "http_502", message: "" }), action)).toContain(
      "the server had a problem",
    );
    expect(connectorErrorText(new TypeError("Failed to fetch"), action)).toContain("can't reach the Drop server");
  }
  expect(connectorErrorText(new RequestTimeoutError(), "create")).toBe(
    "Couldn't create the token: the Drop server took too long to answer. It may have made one all the same: if the connector shows as on, use Replace token to get a token you can see.",
  );
  expect(connectorErrorText(new AnswerLostError(), "create")).toBe(
    "The connection dropped before the Drop server answered, so it may have made a new token. If the connector shows as on, use Replace token to get one you can see.",
  );
  expect(connectorErrorText(new RequestTimeoutError(), "turn off")).toBe(
    "Couldn't turn off the connector: the Drop server took too long to answer. It may have turned it off all the same: if it still shows as on, try again.",
  );
  expect(connectorErrorText(new ApiError(409, { code: "conflict", message: "The server's sentence." }), "replace")).toBe(
    "Couldn't replace the token: The server's sentence.",
  );
  expect(CONNECTOR_LOAD_FAILED).toBe("Couldn't load the Claude connector.");
});

test("fix round 1: Replace's no-answer sentences say the old token may have stopped; an answer without a token says so", () => {
  expect(connectorErrorText(new RequestTimeoutError(), "replace")).toBe(
    "Couldn't replace the token: the Drop server took too long to answer. The old token may have stopped working already: replace it again to get one you can see.",
  );
  expect(connectorErrorText(new AnswerLostError(), "replace")).toBe(
    "Couldn't replace the token: the connection dropped before the Drop server answered, so the old token may have stopped working already. Replace it again to get one you can see.",
  );
  expect(connectorErrorText(new NoTokenError(), "create")).toBe(
    "Couldn't create the token: the Drop server answered without one, but it may have made one all the same. If the connector shows as on, use Replace token to get a token you can see.",
  );
  expect(connectorErrorText(new NoTokenError(), "replace")).toBe(
    "Couldn't replace the token: the Drop server answered without the new one, and the old token may have stopped working already. Replace it again to get one you can see.",
  );
  for (const action of ["create", "replace", "turn off"] as const) {
    expect(connectorErrorText(new NoTokenError(), action)).not.toMatch(/connection dropped/);
  }
});

test("a notify delivery to a phone says it was sent as a notification, never that it was shown (A1)", () => {
  const phone = d({
    mode: "notify",
    root: null,
    status: "delivered",
    target: { id: "01JF0000000000000000PHXNE7", name: "Pixel", kind: "phone" },
  });
  expect(receiptText(phone, null)).toEqual({ state: "notified", text: "Sent to Pixel as a notification." });
  // A machine keeps the sentence its agent earns by showing it.
  expect(receiptText({ ...phone, target: { ...phone.target, name: "mf-pc", kind: "machine" } }, true).text).toBe(
    "Shown on mf-pc with a notification",
  );
});
