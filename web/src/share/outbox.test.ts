import { SHARE_FAILED } from "../api/deliveries";
import type { ComposerApi } from "../feed/ComposerContext";
import type { Target } from "../picker/target";
import { drainOutbox, feedSink, OUTBOX_LOCK, type Locks, type SendOutcome, type Share, type ShareSink } from "./outbox";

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

test("text_and_url_posted_once_as_one_item", async () => {
  const store = memoryStore([
    entry("2", { title: "Status", text: "See https://status.example.com/x", url: "https://status.example.com/x" }),
    entry("1", { title: "Docs", text: "Read this", url: "https://docs.example.com/" }),
    entry("3", { url: "https://only.example.com/" }),
  ]);
  const s = sink();
  const locks = fakeLocks();
  await drainOutbox(store, s, locks);
  // Oldest first; the url once, left out when the text holds it already.
  expect(s.postText.mock.calls.map((c) => c[0])).toEqual([
    "Docs\nRead this\nhttps://docs.example.com/",
    "Status\nSee https://status.example.com/x",
    "https://only.example.com/",
  ]);
  expect(s.sendFiles).not.toHaveBeenCalled();
  expect(store.map.size).toBe(0);
  expect(locks.names).toEqual([OUTBOX_LOCK]);
  expect(OUTBOX_LOCK).toBe("drop-outbox");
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
  await drainOutbox(store, feedSink(composer, vi.fn()), fakeLocks());
  expect(sendFiles).toHaveBeenCalledTimes(1);
  expect(sendFiles.mock.calls[0][0]).toEqual(files);
  expect(sendFiles.mock.calls[0][1]).toEqual({ kind: "feed" });
  expect(posted).toEqual([{ kind: "text", text: "hello" }]); // no `deliver`
  expect(store.map.size).toBe(0);
});

test("entry_kept_on_retry_removed_on_sent_or_refused", async () => {
  const shared = entry("1", { files: [file("a.txt")] });
  const store = memoryStore([shared]);
  await drainOutbox(store, sink({ files: ["retry"] }), fakeLocks());
  expect([...store.map.values()]).toEqual([shared]);

  await drainOutbox(store, sink({ files: ["refused"] }), fakeLocks());
  expect(store.map.size).toBe(0);

  await store.put(shared);
  await drainOutbox(store, sink({ files: ["sent"] }), fakeLocks());
  expect(store.map.size).toBe(0);
});

test("text_is_not_posted_again_when_its_files_retry", async () => {
  const store = memoryStore([entry("1", { text: "note", files: [file("a.txt")] })]);
  const first = sink({ files: ["retry"] });
  await drainOutbox(store, first, fakeLocks());
  expect(first.postText).toHaveBeenCalledTimes(1);
  expect(store.map.get("1")?.text).toBeUndefined();
  expect(store.map.get("1")?.files).toHaveLength(1);

  const second = sink();
  await drainOutbox(store, second, fakeLocks());
  expect(second.postText).not.toHaveBeenCalled();
  expect(second.sendFiles).toHaveBeenCalledTimes(1);
  expect(store.map.size).toBe(0);
});

test("a retry stops the drain, so the order is kept for the next one", async () => {
  const store = memoryStore([entry("1", { text: "first" }), entry("2", { text: "second" })]);
  const s = sink({ text: ["retry"] });
  await drainOutbox(store, s, fakeLocks());
  expect(s.postText.mock.calls.map((c) => c[0])).toEqual(["first"]);
  expect(store.map.size).toBe(2);
});

test("refused text says the share was not taken, and is removed", async () => {
  const store = memoryStore([entry("1", { text: "x".repeat(10) })]);
  const s = sink({ text: ["refused"] });
  await drainOutbox(store, s, fakeLocks());
  expect(s.toast).toHaveBeenCalledWith(SHARE_FAILED);
  expect(store.map.size).toBe(0);
});

test("two_drains_at_once_send_once", async () => {
  const store = memoryStore([entry("1", { text: "once" }), entry("2", { files: [file("a.txt")] })]);
  const s = sink();
  const locks = fakeLocks();
  await Promise.all([drainOutbox(store, s, locks), drainOutbox(store, s, locks)]);
  expect(s.postText).toHaveBeenCalledTimes(1);
  expect(s.sendFiles).toHaveBeenCalledTimes(1);
  expect(store.map.size).toBe(0);
});

test("two drains at once send once without a lock manager too", async () => {
  const store = memoryStore([entry("1", { text: "once" })]);
  const s = sink();
  await Promise.all([drainOutbox(store, s, undefined), drainOutbox(store, s, undefined)]);
  expect(s.postText).toHaveBeenCalledTimes(1);
});

test("failed_entry_toasts_and_is_removed", async () => {
  const store = memoryStore([entry("1", { failed: true })]);
  const s = sink();
  await drainOutbox(store, s, fakeLocks());
  expect(s.toast).toHaveBeenCalledWith(SHARE_FAILED);
  expect(SHARE_FAILED).toBe("Drop could not take that share. Open Drop and send it with +.");
  expect(s.postText).not.toHaveBeenCalled();
  expect(s.sendFiles).not.toHaveBeenCalled();
  expect(store.map.size).toBe(0);
});

test("an empty share is removed without sending anything", async () => {
  const store = memoryStore([entry("1", { text: "  ", files: [] })]);
  const s = sink();
  await drainOutbox(store, s, fakeLocks());
  expect(s.postText).not.toHaveBeenCalled();
  expect(s.sendFiles).not.toHaveBeenCalled();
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
