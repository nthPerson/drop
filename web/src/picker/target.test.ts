import { SignedOutError } from "../api/client";
import { ApiError } from "../api/types";
import { makeDevice } from "../test/factories";
import {
  deliverBody,
  deliverErrorText,
  loadTarget,
  revalidate,
  rootsOf,
  saveTarget,
  TARGET_KEY,
  targetGoneText,
  targetLabel,
  targetLine,
  type Target,
} from "./target";

const THINKPAD = makeDevice({ id: "01JF0000000000000000THNKPD", name: "thinkpad" });
const MUSIC_BOX = makeDevice({
  id: "01JF0000000000000000MSCB0X",
  name: "lark-dev",
  agent: {
    version: "0.3.0",
    platform: "linux",
    runs_as: "systemd",
    home: "/home/o",
    roots: [
      { alias: "inbox", path: "/home/o/Drop", configured: "~/Drop" },
      { alias: "music", path: "/home/o/Music", configured: "~/Music" },
    ],
  },
});
const thinkpadInbox: Target = { kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "folder", root: "inbox" };
const music: Target = { kind: "machine", id: MUSIC_BOX.id, name: "lark-dev", mode: "folder", root: "music" };

afterEach(() => localStorage.clear());

test("labels and lines", () => {
  expect(targetLabel({ kind: "feed" })).toBe("To: Feed");
  expect(targetLabel({ kind: "machine", id: "A", name: "thinkpad", mode: "folder", root: "inbox" })).toBe("To: thinkpad › inbox");
  expect(targetLabel({ kind: "machine", id: "B", name: "mf-pc", mode: "notify" })).toBe("To: mf-pc");
  expect(targetLine({ kind: "feed" })).toBe("Every device sees it. Nothing is written to disk.");
  expect(targetLine(thinkpadInbox)).toBe("Written into that folder. Never overwrites a file.");
  expect(targetLine({ kind: "machine", id: "B", name: "mf-pc", mode: "notify" })).toBe(
    "Shows on that device with a notification. Nothing is written to disk.",
  );
});

test("the destination body is C2's, and the feed has none", () => {
  expect(deliverBody({ kind: "feed" })).toBeNull();
  expect(JSON.stringify(deliverBody(thinkpadInbox))).toBe(`{"to":"${THINKPAD.id}","mode":"folder","root":"inbox","sub":""}`);
  expect(JSON.stringify(deliverBody({ kind: "machine", id: "B", name: "mf-pc", mode: "notify" }))).toBe(
    '{"to":"B","mode":"notify","root":null,"sub":""}',
  );
});

test("a machine's folders are the ones its agent reported, else inbox and downloads", () => {
  expect(rootsOf(THINKPAD)).toEqual(["inbox", "downloads"]);
  expect(rootsOf(MUSIC_BOX)).toEqual(["inbox", "music"]);
});

test("the choice is kept under drop.to and read back with the machine's current name", () => {
  expect(TARGET_KEY).toBe("drop.to");
  expect(loadTarget([THINKPAD])).toEqual({ kind: "feed" }); // nothing stored yet
  saveTarget(thinkpadInbox);
  expect(loadTarget([THINKPAD, MUSIC_BOX])).toEqual(thinkpadInbox);
  // The machine is found by id; the name shown is the list's (a re-enrolment can respell it).
  expect(loadTarget([{ ...THINKPAD, name: "ThinkPad" }])).toEqual({ ...thinkpadInbox, name: "ThinkPad" });
  saveTarget({ kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "notify" });
  expect(loadTarget([THINKPAD])).toEqual({ kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "notify" });
  saveTarget({ kind: "feed" });
  expect(loadTarget([THINKPAD])).toEqual({ kind: "feed" });
});

test("a stored target whose root is gone falls back to the feed", () => {
  saveTarget(music);
  expect(loadTarget([MUSIC_BOX])).toEqual(music);
  expect(loadTarget([{ ...MUSIC_BOX, agent: null }])).toEqual({ kind: "feed" }); // inbox and downloads only
});

test("a stored target whose machine is gone, or is no machine, falls back to the feed", () => {
  saveTarget(thinkpadInbox);
  expect(loadTarget([MUSIC_BOX])).toEqual({ kind: "feed" });
  expect(loadTarget([{ ...THINKPAD, kind: "phone", online: null }])).toEqual({ kind: "feed" });
});

test.each([
  "not json", "null", "[]", '{"kind":"machine"}', '{"kind":"machine","id":"01JF0000000000000000THNKPD","mode":"folder"}',
  '{"kind":"machine","id":"01JF0000000000000000THNKPD","mode":"shout"}', '{"kind":"elsewhere"}',
])("a damaged stored value %s reads as the feed", (raw) => {
  localStorage.setItem("drop.to", raw);
  expect(loadTarget([THINKPAD])).toEqual({ kind: "feed" });
});

const refused = (code: string, message = "The server's sentence.") => new ApiError(422, { code, message });

test.each([
  [refused("bad_target"), "Couldn't send: thinkpad is no longer one of your machines."],
  [refused("unknown_root"), "Couldn't send: thinkpad no longer has a folder called inbox."],
  [new ApiError(404, { code: "not_found", message: "Not found." }), "Couldn't send: this item is no longer in the feed."],
  [refused("cannot_deliver"), "Couldn't send: an item sent from here cannot be delivered to a machine."],
  [refused("bad_destination", "A destination is a machine and a mode."), "Couldn't send: A destination is a machine and a mode."],
  [refused("something_new", ""), "Couldn't send. Try again."],
  [new ApiError(502, { code: "http_502", message: "Request failed with status 502." }), "Couldn't send: the server had a problem. Try again."],
  [new ApiError(500, { code: "internal", message: "Something broke." }), "Couldn't send: the server had a problem. Try again."],
  [new ApiError(413, { code: "http_413", message: "Request failed with status 413." }), "Couldn't send: the server had a problem. Try again."],
  [new SignedOutError(), "Couldn't send: you're signed out. Sign in again, then try once more."],
  [new TypeError("Failed to fetch"), "Couldn't send: can't reach the Drop server."],
])("a failed send is reported in a sentence: %s", (error, text) => {
  expect(deliverErrorText(error, thinkpadInbox)).toBe(text);
});

test("a vanished machine taken for a notification is named too", () => {
  const notify: Target = { kind: "machine", id: "B", name: "mf-pc", mode: "notify" };
  expect(deliverErrorText(refused("bad_target"), notify)).toBe("Couldn't send: mf-pc is no longer one of your machines.");
});

test("a machine whose agent reported no folders accepts none", () => {
  expect(rootsOf({ ...MUSIC_BOX, agent: { ...MUSIC_BOX.agent!, roots: [] } })).toEqual([]);
});

test("a kept id that is not a ULID is never used, even if a device answers to it", () => {
  const odd = { ...THINKPAD, id: "../../devices" };
  localStorage.setItem(TARGET_KEY, JSON.stringify({ kind: "machine", id: odd.id, name: "thinkpad", mode: "folder", root: "inbox" }));
  expect(loadTarget([odd])).toEqual({ kind: "feed" });
});

describe("revalidate: a choice held in memory, checked against a new device list", () => {
  test("the feed stays the feed, whatever the list", () => {
    expect(revalidate({ kind: "feed" }, [])).toEqual({ kind: "feed" });
  });

  test("a machine still listed with that folder is kept, under the name the list gives now", () => {
    expect(revalidate(thinkpadInbox, [{ ...THINKPAD, name: "thinkpad-2" }])).toEqual({ ...thinkpadInbox, name: "thinkpad-2" });
    const notify: Target = { kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "notify" };
    expect(revalidate(notify, [THINKPAD])).toEqual(notify);
  });

  test("a machine no longer listed, or no longer a machine, or without that folder: gone (null)", () => {
    expect(revalidate(thinkpadInbox, [MUSIC_BOX])).toBeNull();
    expect(revalidate(thinkpadInbox, [{ ...THINKPAD, kind: "phone" }])).toBeNull();
    expect(revalidate(music, [{ ...MUSIC_BOX, agent: { ...MUSIC_BOX.agent!, roots: MUSIC_BOX.agent!.roots.slice(0, 1) } }])).toBeNull();
  });
});

test("a choice that is gone is said in a sentence that names it and says where a send goes now", () => {
  expect(targetGoneText(music)).toBe("lark-dev › music is no longer available. Sending to the feed.");
  expect(targetGoneText({ kind: "machine", id: "B", name: "mf-pc", mode: "notify" })).toBe(
    "mf-pc is no longer available. Sending to the feed.",
  );
});

// ---- M4: phones and tablets as notify targets ----------------------------------------------------

const PIXEL = makeDevice({ id: "01JF0000000000000000PHXNE7", name: "Pixel", kind: "phone", online: null });

test("phone_target_round_trips_storage", () => {
  const phone: Target = { kind: "phone", id: PIXEL.id, name: "old name" };
  saveTarget(phone);
  expect(JSON.parse(localStorage.getItem(TARGET_KEY)!)).toEqual(phone);
  // Read back under the name the list gives now.
  expect(loadTarget([THINKPAD, PIXEL])).toEqual({ kind: "phone", id: PIXEL.id, name: "Pixel" });
  expect(targetLabel(loadTarget([PIXEL]))).toBe("To: Pixel");
  expect(targetLine(loadTarget([PIXEL]))).toBe("Shows on that device with a notification. Nothing is written to disk.");
  // A stored phone whose id is not a ULID is never used.
  localStorage.setItem(TARGET_KEY, JSON.stringify({ kind: "phone", id: "PIXEL", name: "Pixel" }));
  expect(loadTarget([{ ...PIXEL, id: "PIXEL" }])).toEqual({ kind: "feed" });
});

test("phone_gone_falls_back_to_feed", () => {
  const phone: Target = { kind: "phone", id: PIXEL.id, name: "Pixel" };
  saveTarget(phone);
  expect(loadTarget([THINKPAD])).toEqual({ kind: "feed" });
  // Listed, but no longer a phone; or a machine target that names a phone.
  expect(revalidate(phone, [{ ...PIXEL, kind: "browser" }])).toBeNull();
  expect(revalidate({ kind: "machine", id: PIXEL.id, name: "Pixel", mode: "notify" }, [PIXEL])).toBeNull();
  expect(revalidate(phone, [PIXEL])).toEqual(phone);
  expect(targetGoneText(phone)).toBe("Pixel is no longer available. Sending to the feed.");
});

test("deliverBody_phone_is_notify", () => {
  expect(deliverBody({ kind: "phone", id: PIXEL.id, name: "Pixel" })).toEqual({ to: PIXEL.id, mode: "notify", root: null, sub: "" });
  expect(deliverErrorText(new ApiError(422, { code: "bad_target", message: "" }), { kind: "phone", id: PIXEL.id, name: "Pixel" })).toContain(
    "Pixel",
  );
});
