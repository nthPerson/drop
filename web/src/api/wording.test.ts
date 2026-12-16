import { ApiError } from "./types";
import { ARRIVALS_LABEL, PROBLEMS_LABEL, PUSH_PREFS_LEGEND, PUSH_STATE_TEXT, pushErrorText } from "./deliveries";

// Every sentence about deliveries, machines and devices (receipts, notices, renames, the failure of
// an action, the drop hint, "for this device", the unread count, what removing a machine does) is
// written once, in `api/deliveries.ts`; what a "To:" choice means is written in
// `picker/target.ts`. Every other source file only places them: the list is the directory itself,
// so a new component is scanned without being named here.
const SOURCES = import.meta.glob<string>(["../**/*.{ts,tsx}", "!../**/*.test.{ts,tsx}", "!../test/**"], {
  query: "?raw",
  import: "default",
  eager: true,
});

/** The files that may hold these sentences, with why. */
const ALLOWED: Record<string, string> = {
  "./deliveries.ts": "the wording module for deliveries, machines and devices",
  "../picker/target.ts": "the wording module for the 'To:' choice",
};

/**
 * One pattern a file may match, with why: a transport error's own message, which the wording
 * module's sentences quote rather than repeat.
 */
const EXEMPT: Record<string, { words: RegExp; why: string }> = {
  "./client.ts": { words: /took too long/i, why: "the message of RequestTimeoutError itself" },
  "./uploader.ts": { words: /took too long/i, why: "the message of a chunk's own timeout" },
};

// Case is ignored: a sentence starting a line and the same words inside one are both caught.
const WORDING = [
  /Not delivered/i, /not sent/i, /came online/i, /took too long/i,
  /Couldn't (send|retry|cancel|dismiss|delete|remove|read)/i, /Could not/i,
  /Couldn't load (your |the )?(machines|devices|deliveries)/i, /No machines yet/i,
  /names? changed/i, /Queued for/i, /Sending to/i, /Delivered to/i, /Failed on/i, /Cancelled —/i, /Expired before/i,
  /\band \{/, / more</, /→/,
  /Drop on a machine/i, /Drop to send/i, /no inbox folder/i, /Every device sees it/i, /Written into that folder/i,
  /Shows on that device/i, /"To: /, /`To: /, /no longer available/i, /Sent to/i,
  /for this device"/i, />for this device</i, /`for this device/i, /["'`>]Unread\b/, /unread for/i,
  /queued deliveries/i, /has been sent to/i, /Nothing has been sent/i, /may have been sent/i,
  // Settings → Claude connector: why a request about its token failed, and its status not loading.
  /Couldn't (create|replace|turn off)/i, /Couldn't load the Claude connector/i, /may have made/i,
  /may have stopped/i, /may have turned/i, /answered without/i,
  // M4: a phone's receipt, its picker line, the notifications switch and Save on the phone.
  /as a notification/i, /Notifications are/i, /Test notification:/i, /Couldn't (save|check|turn on)/i,
  // M5: what is left for a browser on a machine whose agent shows its own notifications.
  /shows a Windows notification/i, /so this browser does not/i,
  // M6: the notification choices under the switch.
  /Notify this device about/i, /Items sent to this device/i, /asked for that fail/i, /what is ticked/i,
  /notification choice/i,
];

/** The source without its comments: a comment may name a sentence it does not write. */
function code(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'`\\])\/\/.*$/gm, "$1");
}

const scanned = Object.entries(SOURCES).filter(([path]) => !(path in ALLOWED));

test("the scan covers the components the delivery views are made of", () => {
  const paths = scanned.map(([path]) => path);
  for (const file of [
    "../feed/PendingCard.tsx", "../settings/Settings.tsx", "../settings/AddMachine.tsx", "../shell/RouteLink.tsx",
    "../feed/Composer.tsx", "../machines/MachinePage.tsx", "../picker/ToPicker.tsx", "../preview/Preview.tsx",
    "../settings/Connector.tsx",
  ]) {
    expect(paths).toContain(file);
  }
  for (const allowed of Object.keys(ALLOWED)) expect(SOURCES).toHaveProperty([allowed]);
});

test.each(scanned)("%s writes no delivery sentence of its own", (path, source) => {
  expect(source.length).toBeGreaterThan(0); // the file was read, not blanked
  const exempt = EXEMPT[path]?.words.source;
  for (const words of WORDING) if (words.source !== exempt) expect(code(source)).not.toMatch(words);
});

test("each exemption is still needed: the file still matches its pattern", () => {
  for (const [path, { words }] of Object.entries(EXEMPT)) expect(code(SOURCES[path])).toMatch(words);
});

test("the notification choices (M6) are written here, once", () => {
  expect(PUSH_STATE_TEXT.on).toBe("On. This device is told about what is ticked below.");
  expect(PUSH_PREFS_LEGEND).toBe("Notify this device about");
  expect(ARRIVALS_LABEL).toBe("Items sent to this device");
  expect(PROBLEMS_LABEL).toBe("Deliveries it asked for that fail or expire");
  expect(pushErrorText(new ApiError(500, { code: "internal", message: "" }), "save")).toBe(
    "Couldn't save the notification choice: the server had a problem. Try again.",
  );
});
