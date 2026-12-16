import { AnswerLostError, RequestTimeoutError, SignedOutError } from "./client";
import { NoTokenError } from "./connector";
import { ApiError, type Delivery, type DeliveryResult } from "./types";

/** `other`: a status this page does not know (a newer server's), said as the CLI says it. */
export type ReceiptState = "progress" | "queued" | "delivered" | "notified" | "failed" | "cancelled" | "expired" | "other";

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
      if (d.mode === "notify") {
        // A phone's push is best-effort and never confirmed: its receipt cannot say it was shown.
        if (d.target.kind === "phone") return { state: "notified", text: phoneNotifiedText(machine) };
        return { state: "notified", text: `Shown on ${machine} with a notification` };
      }
      const placed = d.result?.placed ?? [];
      if (placed.length === 1) return { state: "delivered", text: `Delivered to ${machine}:${d.root}/${placed[0]}` };
      if (placed.length > 1) return { state: "delivered", text: `Delivered to ${where} (${placed.length} items)` };
      return { state: "delivered", text: `Delivered to ${where}` };
    }
    case "failed": {
      const message = d.error?.message;
      return { state: "failed", text: typeof message === "string" && message ? `Failed on ${where} — ${message}` : `Failed on ${where}` };
    }
    case "cancelled":
      return { state: "cancelled", text: `Cancelled — not sent to ${where}` };
    case "expired":
      return { state: "expired", text: `Expired before ${machine} came online` };
    default:
      // Never a crash: the words `drop status` uses for a status it does not know.
      return { state: "other", text: `${where}: ${String(d.status)}` };
  }
}

/** The receipt of a notify delivery to a phone or tablet (amendment A1). */
export function phoneNotifiedText(phone: string): string {
  return `Sent to ${phone} as a notification.`;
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
  to?: { machine: string; root: string | null; phone?: boolean },
): string {
  const failed = `Couldn't ${action}`;
  // The server may have acted on it after all: the receipt or the notice will say so.
  if (e instanceof RequestTimeoutError) return `${TOO_LONG} If nothing changes here, try again.`;
  if (e instanceof AnswerLostError && action === "send") {
    return "The connection dropped before the Drop server answered, so it may have been sent. If it is not in the feed, try again.";
  }
  if (e instanceof SignedOutError) return `${failed}: you're signed out. Sign in again, then try once more.`;
  if (!(e instanceof ApiError)) return `${failed}: can't reach the Drop server.`;
  // A server failure, or an answer without Drop's error body (a proxy's page): nothing to quote.
  if (e.status >= 500 || e.code.startsWith("http_")) return `${failed}: the server had a problem. Try again.`;
  const machine = to?.machine ?? "that machine";
  switch (e.code) {
    case "bad_target":
      return `${failed}: ${machine} is no longer one of your ${to?.phone ? "devices" : "machines"}.`;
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

/**
 * The notice above the feed for an expired delivery the owner has not dismissed, in three parts:
 * the item's label sits between `before` and `after`, so the page can isolate it (`<bdi>`): a
 * label is the owner's text and can hold bidi controls.
 */
export function noticeParts(d: Delivery): { before: string; label: string; after: string } {
  return { before: "Not delivered: “", label: d.item_label, after: `” expired before ${d.target.name} came online.` };
}

/** The notice as one string. */
export function noticeText(d: Delivery): string {
  const p = noticeParts(d);
  return p.before + p.label + p.after;
}

/** How many names the agent changed on arrival (a delivered folder's `result.renames`). */
export function renamesText(count: number): string {
  return count === 1 ? "1 name changed on arrival" : `${count} names changed on arrival`;
}

/** Between the name as sent and the name it was given (the page isolates each name with `<bdi>`). */
export const RENAME_ARROW = " → ";

/** One change: the name as sent, then the name it was given. */
export function renameText(r: DeliveryResult["renames"][number]): string {
  return r.from + RENAME_ARROW + r.to;
}

/** What a shortened list leaves out. */
export function moreText(count: number): string {
  return `and ${count} more`;
}

/** The device list could not be fetched: the machine list, the "To:" picker, Settings, a machine page. */
export const DEVICES_LOAD_FAILED = "Couldn't load your devices.";

/** The machine list when there is none. */
export const NO_MACHINES = "No machines yet.";

/** A machine page's recent deliveries could not be fetched. */
export const DELIVERIES_LOAD_FAILED = "Couldn't load the deliveries.";

/** A machine page when nothing was ever sent to it. */
export function noDeliveriesText(machine: string): string {
  return `Nothing has been sent to ${machine} yet.`;
}

/** What "Remove this machine" asks before it acts. */
export function removeQuestion(machine: string): string {
  return `Remove ${machine}? Its token stops working and its queued deliveries are cancelled. Enrolling it again under the same name brings it back.`;
}

/** Why removing a machine failed, as a sentence; `null` when signed out (the app-wide banner says so). */
export function removeErrorText(e: unknown, machine: string): string | null {
  if (e instanceof SignedOutError) return null;
  if (e instanceof RequestTimeoutError) {
    return `Couldn't remove ${machine}: the Drop server took too long to answer. If ${machine} is still listed, try again.`;
  }
  if (e instanceof ApiError) return `Couldn't remove ${machine}: ${e.message}`;
  return `Couldn't remove ${machine}.`;
}

/** A pending card whose upload failed. */
export const NOT_SENT = "Not sent";

/** The preview of an item that went to the feed only. */
export const FEED_ONLY = "In the feed for every device. Not sent to a folder.";

/** Settings → This browser is on: what the choice is for. */
export const BROWSER_ON_HINT = "Pick the machine this browser runs on, so items sent to that machine are marked for you here.";

/** The label on a card delivered to the device this browser is on (UI §5.2). */
export const FOR_THIS_DEVICE = "for this device";

/** What the dot on such a card says, until it is seen. */
export const UNREAD = "Unread";

/** The Feed row's count of unread items for this device, as assistive technology reads it. */
export function unreadCountText(count: number): string {
  return `${count} unread for this device`;
}

/** Settings → Claude connector: what "Replace token" asks before it acts (C5). */
export const CONNECTOR_REPLACE_TEXT =
  "The old token stops working at once and Claude's queued deliveries are cancelled. You will need to remove and re-add the connector in Claude.";

/** Settings → Claude connector: what "Turn off" asks before it acts (C5). */
export const CONNECTOR_OFF_TEXT = "Claude loses access at once and its queued deliveries are cancelled.";

/** The connector's status could not be fetched. */
export const CONNECTOR_LOAD_FAILED = "Couldn't load the Claude connector.";

/**
 * How to add the connector in Claude, shown with a token just made. `url` is the connector's
 * address (`mcpUrl`); `null` when this page cannot know it (a local run), and then the step points
 * to the hosting guide instead.
 */
export function connectorSteps(url: string | null): string[] {
  return [
    "In Claude, open Settings → Connectors → Add custom connector.",
    url === null ? "URL: the connector's own address, ending in /mcp (docs/SETUP.md, Part I)" : `URL: ${url}`,
    "Under Advanced, choose API key and send it as Authorization: Bearer, then paste this token.",
  ];
}

/** The owner's requests about the connector's token. */
export type ConnectorAction = "create" | "replace" | "turn off";

const CONNECTOR_FAILED: Record<ConnectorAction, string> = {
  create: "Couldn't create the token",
  replace: "Couldn't replace the token",
  "turn off": "Couldn't turn off the connector",
};

/**
 * Why a request about the connector's token failed, as a sentence; `null` when signed out (the
 * app-wide banner says so). Without an answer the server may have acted, so the sentence says
 * what to do next; the section reloads the status meanwhile. A token made but never shown cannot
 * be shown again, so it is replaced. A Replace is asked for while the connector is on, so its
 * sentences say the old token may have stopped working already instead.
 */
export function connectorErrorText(e: unknown, action: ConnectorAction): string | null {
  if (e instanceof SignedOutError) return null;
  const failed = CONNECTOR_FAILED[action];
  const createAgain = "If the connector shows as on, use Replace token to get a token you can see.";
  const replaceAgain = "Replace it again to get one you can see.";
  if (e instanceof RequestTimeoutError) {
    const tooLong = `${failed}: the Drop server took too long to answer.`;
    if (action === "create") return `${tooLong} It may have made one all the same: if the connector shows as on, use Replace token to get a token you can see.`;
    if (action === "replace") return `${tooLong} The old token may have stopped working already: replace it again to get one you can see.`;
    return `${tooLong} It may have turned it off all the same: if it still shows as on, try again.`;
  }
  if (e instanceof AnswerLostError) {
    if (action === "create") {
      return "The connection dropped before the Drop server answered, so it may have made a new token. If the connector shows as on, use Replace token to get one you can see.";
    }
    if (action === "replace") {
      return `${failed}: the connection dropped before the Drop server answered, so the old token may have stopped working already. ${replaceAgain}`;
    }
    return `${failed}: the connection dropped before the Drop server answered, so it may have turned it off all the same. If it still shows as on, try again.`;
  }
  if (e instanceof NoTokenError) {
    if (action === "replace") {
      return `${failed}: the Drop server answered without the new one, and the old token may have stopped working already. ${replaceAgain}`;
    }
    return `${failed}: the Drop server answered without one, but it may have made one all the same. ${createAgain}`;
  }
  if (!(e instanceof ApiError)) return `${failed}: can't reach the Drop server.`;
  // A server failure, or an answer without Drop's error body (a proxy's page): nothing to quote.
  if (e.status >= 500 || e.code.startsWith("http_")) return `${failed}: the server had a problem. Try again.`;
  return e.message ? `${failed}: ${e.message}` : `${failed}. Try again.`;
}

/** Settings → Share from other apps, on Android: the whole section (the system share sheet lists Drop). */
export const ANDROID_SHARE = "Android needs none of this: share to Drop from any app.";

/** Settings → Share from other apps: what the section is for. */
export const SHORTCUT_INTRO =
  "The iPhone Shortcut sends what you share on the iPhone to the feed. It needs the Cloudflare service token's Client ID and Client Secret, and a Drop token.";

/** Where the Shortcut's Drop token is made, and what is done with it. */
export const SHORTCUT_TOKEN_HINT = "Create it on the iPhone, then paste it into the Shortcut.";

/** Said beside "Copy Drop token" while it can be copied. */
export const SHORTCUT_TOKEN_ONCE = "This token can be copied only now. Drop keeps only a fingerprint of it.";

/** What "Replace token" asks before it acts. */
export const SHORTCUT_REPLACE_TEXT = "The old token stops working at once. You will need to paste the new one into the Shortcut.";

/** What "Turn off" asks before it acts. */
export const SHORTCUT_OFF_TEXT = "The Shortcut stops working at once. Shares already in the feed stay.";

/** What "Forget" asks before the Cloudflare values go. */
export const CLOUDFLARE_FORGET_TEXT = "The Shortcut stops working until the values are saved again.";

/** Save pressed with a field empty: nothing is sent. */
export const CLOUDFLARE_BOTH_NEEDED = "Paste both the Client ID and the Client Secret.";

/** The Shortcut's status could not be fetched. */
export const SHORTCUT_LOAD_FAILED = "Couldn't load the iPhone Shortcut's settings.";

/** The saved values could not be read for the phone's Copy buttons. */
export const CLOUDFLARE_VALUES_FAILED = "Couldn't load the saved values to copy them.";

/** The browser refused to copy the Drop token. It is never shown, so Copy is the only way. */
export const SHORTCUT_COPY_FAILED =
  "Copying did not work in this browser. Try Copy Drop token again, or open Drop in Safari on the iPhone and use Replace token there.";

/** The browser refused to copy a Cloudflare value. */
export const CLOUDFLARE_COPY_FAILED =
  "Copying did not work in this browser. Copy the value from the Cloudflare dashboard instead.";

/** The owner's requests about the iPhone Shortcut. */
export type ShortcutAction = ConnectorAction | "save" | "forget";

const SHORTCUT_FAILED: Record<ShortcutAction, string> = {
  create: "Couldn't create the token",
  replace: "Couldn't replace the token",
  "turn off": "Couldn't turn off the Shortcut",
  save: "Couldn't save the values",
  forget: "Couldn't forget the values",
};

/**
 * Why a request about the Shortcut failed, as a sentence; `null` when signed out (the app-wide
 * banner says so). The same rules as `connectorErrorText`: without an answer the server may have
 * acted, and a token made but never copied can only be replaced. A Client ID or Secret of the
 * wrong shape is said in the server's own sentence, under the field.
 */
export function shortcutErrorText(e: unknown, action: ShortcutAction): string | null {
  if (e instanceof SignedOutError) return null;
  const failed = SHORTCUT_FAILED[action];
  const createAgain = "If the Shortcut's token shows as on, use Replace token to get one you can copy.";
  const replaceAgain = "Replace it again to get one you can copy.";
  const again = action === "save" || action === "forget" || action === "turn off";
  if (e instanceof RequestTimeoutError || e instanceof AnswerLostError) {
    const why = e instanceof RequestTimeoutError ? "the Drop server took too long to answer" : "the connection dropped before the Drop server answered";
    if (action === "create") return `${failed}: ${why}. It may have made one all the same. ${createAgain}`;
    if (action === "replace") return `${failed}: ${why}, so the old token may have stopped working already. ${replaceAgain}`;
    if (again) return `${failed}: ${why}. Check what the section shows now, and try again if it is not what you asked for.`;
  }
  if (e instanceof NoTokenError) {
    if (action === "replace") {
      return `${failed}: the Drop server answered without the new one, and the old token may have stopped working already. ${replaceAgain}`;
    }
    return `${failed}: the Drop server answered without one, but it may have made one all the same. ${createAgain}`;
  }
  if (!(e instanceof ApiError)) return `${failed}: can't reach the Drop server.`;
  if (e.code === "bad_client_id" || e.code === "bad_client_secret") return e.message;
  if (e.status >= 500 || e.code.startsWith("http_")) return `${failed}: the server had a problem. Try again.`;
  return e.message ? `${failed}: ${e.message}` : `${failed}. Try again.`;
}

/**
 * Settings → Phones, tablets and browsers: what "Remove" asks before it acts. A browser or phone has
 * no token and nothing on its way to it (a phone's notice is delivered at once); it is simply asked
 * for a name again the next time it opens Drop, and removing it freed its name.
 */
export function removeDeviceQuestion(name: string, thisDevice: boolean): string {
  const after = thisDevice
    ? "This browser then asks for a name, as on its first visit; it can take the same name again."
    : "Opening Drop there again asks for a name, as on its first visit; it can take the same name again.";
  return `Remove ${name}? It gets no more notifications. ${after}`;
}

/** A share from another app that the worker could not read or keep (Android's share target). */
export const SHARE_FAILED = "Drop could not take that share. Open Drop and send it with +.";

/** Settings → This device, when the browser offers no install button of its own. */
export const INSTALL_HINT = "On iPhone: Share → Add to Home Screen. On Android: Chrome's menu → Install app.";

/** The card for a share from another app, waiting for the owner's tap (nothing is sent before it). */
export const SHARE_HEADING = "Shared to Drop";
export const SHARE_ADD = "Add to feed";
export const SHARE_DISCARD = "Discard";
export const SHARE_ADDING = "Adding to the feed…";
export const SHARE_NOT_SENT = "Not added yet. Try again in a moment.";

/** The signed-out banner in the installed app, which leaves the page to sign in. */
export const SIGNED_OUT_STANDALONE = "You're signed out. Waiting shares stay; an upload that was running stops and must be sent again.";

/** In the "To:" picker, under a phone or tablet without a push subscription (amendment A2). */
export const PHONE_PUSH_OFF = "Notifications are off on this device";

/** Settings → This device → Notifications: what each state of the switch means, in one line. */
export const PUSH_STATE_TEXT = {
  unsupported: "This browser cannot show notifications from Drop. Items sent to this device wait in the feed.",
  "needs-home-screen": "On iPhone and iPad, notifications work once Drop is on the Home Screen: Share → Add to Home Screen, then open Drop from there.",
  denied: "Notifications are blocked for Drop. Allow them in this browser's site settings, then come back here.",
  off: "Off. Items sent to this device wait in the feed.",
  on: "On. This device is told about what is ticked below.",
} as const;

/** Settings → This device → Notifications, under the switch, on a machine whose agent shows its own. */
export const AGENT_NOTIFIES_LINE =
  "This machine's Drop agent shows a Windows notification for everything sent here, so this browser does not. Turned on, it tells you only when a delivery you asked for fails or expires.";

/** Settings → This device → Notifications, while on: what this device is told about (M6). */
export const PUSH_PREFS_LEGEND = "Notify this device about";
export const ARRIVALS_LABEL = "Items sent to this device";
export const PROBLEMS_LABEL = "Deliveries it asked for that fail or expire";

/** The owner's requests about this device's notifications. */
export type PushAction = "load" | "turn on" | "turn off" | "test" | "save";

const PUSH_FAILED: Record<PushAction, string> = {
  load: "Couldn't check notifications",
  "turn on": "Couldn't turn on notifications",
  "turn off": "Couldn't turn off notifications",
  test: "Couldn't send a test notification",
  save: "Couldn't save the notification choice",
};

/** Why a request about notifications failed, as a sentence; `null` when signed out (the banner says so). */
export function pushErrorText(e: unknown, action: PushAction): string | null {
  if (e instanceof SignedOutError) return null;
  const failed = PUSH_FAILED[action];
  if (e instanceof RequestTimeoutError) return `${failed}: the Drop server took too long to answer. Try again.`;
  if (e instanceof ApiError) {
    if (e.status >= 500 || e.code.startsWith("http_")) return `${failed}: the server had a problem. Try again.`;
    return e.message ? `${failed}: ${e.message}` : `${failed}. Try again.`;
  }
  // The browser's own refusal (its push service unreachable, a blocked subscription).
  if (e instanceof DOMException) return `${failed}: this browser refused. Try again later.`;
  return `${failed}: can't reach the Drop server.`;
}

/** What became of "Send a test notification", one count per outcome that happened. */
export function pushTestText(r: { sent: number; failed: number; removed: number }): string {
  const parts = [
    r.sent ? `${r.sent} sent` : "",
    r.failed ? `${r.failed} failed` : "",
    r.removed ? `${r.removed} no longer known to the push service and removed` : "",
  ].filter(Boolean);
  return parts.length ? `Test notification: ${parts.join(", ")}.` : "Test notification: this device has no subscription.";
}

/** Save on the phone (the share sheet) could not fetch the file to hand over. */
export function saveFailedText(name: string): string {
  return `Couldn't save ${name}: can't fetch it from the Drop server. Try again.`;
}
