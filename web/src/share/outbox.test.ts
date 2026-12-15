import { SHARE_FAILED } from "../api/deliveries";
import type { ComposerApi } from "../feed/ComposerContext";
import type { Target } from "../picker/target";
import { discardShare, feedSink, OUTBOX_LOCK, sendShare, waitingShares, type Locks, type SendOutcome, type Share, type ShareSink } from "./outbox";

function memoryStore(entries: Share[]) {
  const map = new Map(entries.map((e) => [e.id, e]));
  return {
    map,
    all: async () => [...map.values()],
    put: async (s: Share) => {
      map.set(s.id, s);
    },
    remove: async (id: string) => {
      map.delete(id);
    },
  };
}

/** A lock manager that grants each name to one holder at a time, in order, and records the names. */
function fakeLocks(): Locks & { names: string[] } {
  const tails = new Map<string, Promise<unknown>>();
  const names: string[] = [];
  return {
    names,
    request<T>(name: string, callback: () => Promise<T>): Promise<T> {
      names.push(name);
      const run = (tails.get(name) ?? Promise.resolve()).then(callback);
      tails.set(
        name,
        run.catch(() => {}),
      );
      return run;
    },
  };
}

/** Each call answers the next outcome in `outcomes` (the last one repeats) after a turn of the loop. */
function sink(outcomes: { text?: SendOutcome[]; files?: SendOutcome[] } = {}) {
  const next = (list: SendOutcome[] | undefined, i: number) => list?.[Math.min(i, list.length - 1)] ?? "sent";
  const postText = vi.fn((_text: string) => new Promise<SendOutcome>((r) => setTimeout(() => r(next(outcomes.text, postText.mock.calls.length - 1)))));
  const sendFiles = vi.fn((_files: File[]) => new Promise<SendOutcome>((r) => setTimeout(() => r(next(outcomes.files, sendFiles.mock.calls.length - 1)))));
  const toast = vi.fn();
  return { postText, sendFiles, toast } satisfies ShareSink;
}

const file = (name: string) => new File([name], name);
const entry = (id: string, over: Partial<Share> = {}): Share => ({ id, created_at: `2026-12-15T10:00:0${id}.000Z`, ...over });

afterEach(() => {
  vi.unstubAllGlobals();
});

/** Confirms every waiting share in turn, as the owner pressing "Add to feed" on each card. */
async function confirmAll(store: ReturnType<typeof memoryStore>, s: ShareSink, locks: Locks | undefined = fakeLocks()) {
  for (const share of await waitingShares(store, s.toast, locks)) await sendShare(store, share.id, s, locks);
}

test("share_waits_for_confirmation", async () => {
  const shares = [
    entry("2", { text: "second", files: [file("b.txt")] }),
    entry("1", { title: "first", url: "https://example.com/" }),
  ];
  const store = memoryStore(shares);
  const s = sink();
  const locks = fakeLocks();
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  // Listing what waits sends nothing and changes nothing: oldest first, for the cards.
  expect((await waitingShares(store, s.toast, locks)).map((e) => e.id)).toEqual(["1", "2"]);
  expect(s.postText).not.toHaveBeenCalled();
  expect(s.sendFiles).not.toHaveBeenCalled();
  expect(fetch).not.toHaveBeenCalled();
  expect([...store.map.values()]).toEqual(shares);
  // Only the confirmed one is sent.
  expect(await sendShare(store, "1", s, locks)).toBe("sent");
  expect(s.postText.mock.calls.map((c) => c[0])).toEqual(["first\nhttps://example.com/"]);
  expect(s.sendFiles).not.toHaveBeenCalled();
  expect([...store.map.keys()]).toEqual(["2"]);
  expect(locks.names).toEqual([OUTBOX_LOCK]);
  expect(OUTBOX_LOCK).toBe("drop-outbox");
});

test("text_and_url_posted_once_as_one_item", async () => {
  const store = memoryStore([
    entry("2", { title: "Status", text: "See https://status.example.com/x", url: "https://status.example.com/x" }),
    entry("1", { title: "Docs", text: "Read this", url: "https://docs.example.com/" }),
    entry("3", { url: "https://only.example.com/" }),
  ]);
  const s = sink();
  await confirmAll(store, s);
  // The url once, left out when the text holds it already.
  expect(s.postText.mock.calls.map((c) => c[0])).toEqual([
    "Docs\nRead this\nhttps://docs.example.com/",
    "Status\nSee https://status.example.com/x",
    "https://only.example.com/",
  ]);
  expect(s.sendFiles).not.toHaveBeenCalled();
  expect(store.map.size).toBe(0);
});

test("files_sent_to_feed_whatever_the_to_choice", async () => {
  const machine: Target = { kind: "machine", id: "01JF0000000000000000THNKPD", name: "thinkpad", mode: "folder", root: "inbox" };
  const sendFiles = vi.fn(async (_files: File[], _to: Target): Promise<SendOutcome> => "sent");
  const composer: ComposerApi = { sendDropped: vi.fn(), setTarget: vi.fn(), sendFiles };
  composer.setTarget(machine); // the composer's "To:" names a machine
  const posted: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init: RequestInit) => {
      posted.push(JSON.parse(init.body as string));
      return new Response(JSON.stringify({ id: "01JF0000000000000000000ITM" }), { status: 201 });
    }),
  );
  const files = [file("a.txt"), file("b.txt")];
  const store = memoryStore([entry("1", { text: "hello", files })]);
  expect(await sendShare(store, "1", feedSink(composer, vi.fn()), fakeLocks())).toBe("sent");
  expect(sendFiles).toHaveBeenCalledTimes(1);
  expect(sendFiles.mock.calls[0][0]).toEqual(files);
  expect(sendFiles.mock.calls[0][1]).toEqual({ kind: "feed" });
  expect(posted).toEqual([{ kind: "text", text: "hello" }]); // no `deliver`
  expect(store.map.size).toBe(0);
});

test("entry_kept_on_retry_removed_on_sent_or_refused", async () => {
  const shared = entry("1", { files: [file("a.txt")] });
  const store = memoryStore([shared]);
  expect(await sendShare(store, "1", sink({ files: ["retry"] }), fakeLocks())).toBe("retry");
  expect([...store.map.values()]).toEqual([shared]);

  expect(await sendShare(store, "1", sink({ files: ["refused"] }), fakeLocks())).toBe("refused");
  expect(store.map.size).toBe(0);

  await store.put(shared);
  expect(await sendShare(store, "1", sink({ files: ["sent"] }), fakeLocks())).toBe("sent");
  expect(store.map.size).toBe(0);
});

test("text_is_not_posted_again_when_its_files_retry", async () => {
  const store = memoryStore([entry("1", { text: "note", files: [file("a.txt")] })]);
  const first = sink({ files: ["retry"] });
  expect(await sendShare(store, "1", first, fakeLocks())).toBe("retry");
  expect(first.postText).toHaveBeenCalledTimes(1);
  expect(store.map.get("1")?.text).toBeUndefined();
  expect(store.map.get("1")?.files).toHaveLength(1);

  const second = sink();
  expect(await sendShare(store, "1", second, fakeLocks())).toBe("sent");
  expect(second.postText).not.toHaveBeenCalled();
  expect(second.sendFiles).toHaveBeenCalledTimes(1);
  expect(store.map.size).toBe(0);
});

test("refused text says the share was not taken, and is removed", async () => {
  const store = memoryStore([entry("1", { text: "x".repeat(10) })]);
  const s = sink({ text: ["refused"] });
  expect(await sendShare(store, "1", s, fakeLocks())).toBe("refused");
  expect(s.toast).toHaveBeenCalledWith(SHARE_FAILED);
  expect(store.map.size).toBe(0);
});

test("refused text with files sent says nothing: the share is in the feed", async () => {
  const store = memoryStore([entry("1", { text: "too long", files: [file("a.txt")] })]);
  const s = sink({ text: ["refused"], files: ["sent"] });
  expect(await sendShare(store, "1", s, fakeLocks())).toBe("sent");
  expect(s.toast).not.toHaveBeenCalled();
  expect(store.map.size).toBe(0);
});

test("a shared upload the owner cancels is removed without a word; a refused one is still reported", async () => {
  const store = memoryStore([entry("1", { files: [file("a.txt")] }), entry("2", { files: [file("b.txt")] })]);
  const cancelled = sink({ files: ["cancelled"] });
  expect(await sendShare(store, "1", cancelled, fakeLocks())).toBe("cancelled");
  expect(cancelled.toast).not.toHaveBeenCalled();
  const refused = sink({ files: ["refused"] });
  expect(await sendShare(store, "2", refused, fakeLocks())).toBe("refused");
  expect(refused.toast).toHaveBeenCalledWith(SHARE_FAILED);
  expect(store.map.size).toBe(0);
});

test("refused text with its files cancelled still says the share was not taken", async () => {
  const store = memoryStore([entry("1", { text: "too long", files: [file("a.txt")] })]);
  const s = sink({ text: ["refused"], files: ["cancelled"] });
  expect(await sendShare(store, "1", s, fakeLocks())).toBe("refused");
  expect(s.toast).toHaveBeenCalledWith(SHARE_FAILED);
  expect(store.map.size).toBe(0);
});

test("a share discarded in another window while its text is sent does not come back, nor are its files sent", async () => {
  const store = memoryStore([entry("1", { text: "note", files: [file("a.txt")] })]);
  const s = sink();
  s.postText.mockImplementationOnce(async () => {
    await discardShare(store, "1"); // window B's Discard, which does not wait for the lock
    return "sent";
  });
  expect(await sendShare(store, "1", s, fakeLocks())).toBe("gone");
  expect(s.sendFiles).not.toHaveBeenCalled();
  expect(store.map.size).toBe(0);
});

test("confirm_sends_once_across_two_windows", async () => {
  // Two windows show the same card and both are confirmed: the lock lets one send, the other finds it gone.
  const store = memoryStore([entry("1", { text: "once", files: [file("a.txt")] })]);
  const s = sink();
  const locks = fakeLocks();
  const results = await Promise.all([sendShare(store, "1", s, locks), sendShare(store, "1", s, locks)]);
  expect(results.sort()).toEqual(["gone", "sent"]);
  expect(s.postText).toHaveBeenCalledTimes(1);
  expect(s.sendFiles).toHaveBeenCalledTimes(1);
  expect(store.map.size).toBe(0);
});

test("confirming twice at once sends once without a lock manager too", async () => {
  const store = memoryStore([entry("1", { text: "once" })]);
  const s = sink();
  await Promise.all([sendShare(store, "1", s, undefined), sendShare(store, "1", s, undefined)]);
  expect(s.postText).toHaveBeenCalledTimes(1);
});

test("discard_removes_entry_and_files", async () => {
  const store = memoryStore([entry("1", { text: "keep out", files: [file("a.txt"), file("b.txt")] }), entry("2", { text: "other" })]);
  const s = sink();
  await discardShare(store, "1");
  expect(store.map.has("1")).toBe(false);
  expect([...store.map.keys()]).toEqual(["2"]);
  expect(s.postText).not.toHaveBeenCalled();
  expect(s.sendFiles).not.toHaveBeenCalled();
});

test("failed_entry_toasts_and_is_removed", async () => {
  const store = memoryStore([entry("1", { failed: true }), entry("2", { text: "waits" })]);
  const s = sink();
  expect((await waitingShares(store, s.toast, fakeLocks())).map((e) => e.id)).toEqual(["2"]);
  expect(s.toast).toHaveBeenCalledTimes(1);
  expect(s.toast).toHaveBeenCalledWith(SHARE_FAILED);
  expect(SHARE_FAILED).toBe("Drop could not take that share. Open Drop and send it with +.");
  expect(s.postText).not.toHaveBeenCalled();
  expect([...store.map.keys()]).toEqual(["2"]);
  // Another window listing at the same time does not report it again.
  await waitingShares(store, s.toast, fakeLocks());
  expect(s.toast).toHaveBeenCalledTimes(1);
});

test("an empty share is not offered, and is removed", async () => {
  const store = memoryStore([entry("1", { text: "  ", files: [] })]);
  const s = sink();
  expect(await waitingShares(store, s.toast, fakeLocks())).toEqual([]);
  expect(s.toast).not.toHaveBeenCalled();
  expect(store.map.size).toBe(0);
});

test("the feed sink's text outcome: refused on a 4xx, retry when signed out, rate-limited or offline", async () => {
  const composer: ComposerApi = { sendDropped: vi.fn(), setTarget: vi.fn(), sendFiles: vi.fn() };
  const answer = (status: number) => vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status })));
  const post = (s: ShareSink) => s.postText("hi");
  const s = feedSink(composer, vi.fn());
  answer(201);
  expect(await post(s)).toBe("sent");
  answer(400);
  expect(await post(s)).toBe("refused");
  answer(413);
  expect(await post(s)).toBe("refused");
  for (const status of [401, 428, 429, 500, 503]) {
    answer(status);
    expect(await post(s)).toBe("retry");
  }
  vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))));
  expect(await post(s)).toBe("retry");
});
