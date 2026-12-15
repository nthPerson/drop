import { onSignedOut } from "./client";
import { subscribe } from "./events";
import type { FeedEvent } from "./types";

class FakeEventSource {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  static instances: FakeEventSource[] = [];

  readonly url: string;
  readyState = FakeEventSource.CONNECTING;
  onopen: (() => void) | null = null;
  onmessage: ((e: MessageEvent<string>) => void) | null = null;
  onerror: (() => void) | null = null;
  private listeners = new Map<string, ((e: MessageEvent<string>) => void)[]>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }
  addEventListener(type: string, cb: (e: MessageEvent<string>) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), cb]);
  }
  close() {
    this.readyState = FakeEventSource.CLOSED;
  }
  // Test controls.
  open() {
    this.readyState = FakeEventSource.OPEN;
    this.onopen?.();
  }
  emit(type: string, seq: number) {
    const data = JSON.stringify({ seq, type, item_id: `I${seq}`, at: "2026-12-14T12:00:00Z" });
    for (const cb of this.listeners.get(type) ?? []) cb(new MessageEvent(type, { data }));
  }
  /** The browser retries on its own: an error with the source still connecting. */
  drop() {
    this.readyState = FakeEventSource.CONNECTING;
    this.onerror?.();
  }
  /** The browser gave up (a 401 or a redirect): the source is closed. */
  fail() {
    this.readyState = FakeEventSource.CLOSED;
    this.onerror?.();
  }
}

const latest = () => FakeEventSource.instances[FakeEventSource.instances.length - 1];
let fetchMock: ReturnType<typeof vi.fn<(url: string, init: RequestInit) => Promise<Response>>>;

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal("EventSource", FakeEventSource);
  fetchMock = vi.fn(async (_url: string, _init: RequestInit) => new Response("{}", { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

test("named events are delivered once per sequence", () => {
  const seen: FeedEvent[] = [];
  const stop = subscribe((e) => seen.push(e));
  expect(latest().url).toBe("/api/v1/events");
  latest().open();
  latest().emit("item.created", 5);
  latest().emit("item.updated", 5);
  latest().emit("item.deleted", 6);
  latest().emit("item.expired", 7);
  expect(seen.map((e) => [e.seq, e.type])).toEqual([
    [5, "item.created"],
    [6, "item.deleted"],
    [7, "item.expired"],
  ]);
  stop();
});

test("every event type the server emits is followed, deliveries' and devices' included", () => {
  const types = [
    "item.created", "item.updated", "item.deleted", "item.expired", "item.seen",
    "delivery.created", "delivery.claimed", "delivery.delivered", "delivery.failed",
    "delivery.cancelled", "delivery.expired", "delivery.requeued",
    "device.online", "device.offline", "device.updated",
  ];
  const seen: string[] = [];
  const stop = subscribe((e) => seen.push(e.type));
  latest().open();
  types.forEach((type, i) => latest().emit(type, i + 1));
  expect(seen).toEqual(types);
  stop();
});

test("onOpen fires on every open, including the browser's own reconnects", () => {
  const onOpen = vi.fn();
  const stop = subscribe(() => {}, { onOpen });
  latest().open();
  latest().drop();
  latest().open();
  expect(onOpen).toHaveBeenCalledTimes(2);
  expect(FakeEventSource.instances).toHaveLength(1);
  stop();
});

test("a closed stream reopens with since= the last sequence and probes /me", async () => {
  const onOpen = vi.fn();
  const stop = subscribe(() => {}, { onOpen });
  latest().open();
  latest().emit("item.created", 41);
  latest().fail();
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/me");
  await vi.advanceTimersByTimeAsync(2000);
  expect(FakeEventSource.instances).toHaveLength(2);
  expect(latest().url).toBe("/api/v1/events?since=41");
  latest().open();
  expect(onOpen).toHaveBeenCalledTimes(2);
  stop();
});

test("a closed stream while signed out raises the signed-out signal", async () => {
  fetchMock.mockImplementation(async () => new Response("{}", { status: 401 }));
  const signedOut = vi.fn();
  const off = onSignedOut(signedOut);
  const stop = subscribe(() => {});
  latest().fail();
  await vi.waitFor(() => expect(signedOut).toHaveBeenCalled());
  off();
  stop();
});

test("unsubscribing closes the stream and cancels a pending reconnect", async () => {
  const stop = subscribe(() => {});
  const first = latest();
  first.fail();
  stop();
  await vi.advanceTimersByTimeAsync(60_000);
  expect(FakeEventSource.instances).toHaveLength(1);
  expect(first.readyState).toBe(FakeEventSource.CLOSED);
});
