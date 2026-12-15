import { act, render, screen } from "@testing-library/react";
import { createElement } from "react";
import type { FeedEvent, Item, ItemPage } from "../api/types";
import { makeItem } from "../test/factories";
import { applyFetched, Feed, type FeedState, mergePage, neighboursOf, refreshMerge, removeItem, upsert } from "./Feed";

/** The event stream, driven by hand: `open()` is a (re)connect, `emit()` an event. */
const stream = vi.hoisted(() => ({
  onEvent: null as ((e: FeedEvent) => void) | null,
  onOpen: null as (() => void) | null,
}));
vi.mock("../api/events", () => ({
  subscribe: (onEvent: (e: FeedEvent) => void, opts: { onOpen?: () => void } = {}) => {
    stream.onEvent = onEvent;
    stream.onOpen = opts.onOpen ?? null;
    return () => {};
  },
}));

const item = (id: string, over: Partial<Item> = {}): Item => makeItem({ id, text: `item ${id}`, ...over });
/** A server page: newest first. */
const page = (ids: string[], next_before: string | null): ItemPage => ({ items: ids.map((id) => item(id)), next_before });
const state = (ids: string[], nextBefore: string | null, loaded = true): FeedState => ({
  items: ids.map((id) => item(id)),
  nextBefore,
  loaded,
});
const ids = (s: FeedState) => s.items.map((x) => x.id);
const empty: FeedState = { items: [], nextBefore: null, loaded: false };

test("the first page keeps every item, oldest first", () => {
  const s = mergePage(empty, page(["05", "04", "03"], "03"));
  expect(ids(s)).toEqual(["03", "04", "05"]);
  expect(s.nextBefore).toBe("03");
  expect(s.loaded).toBe(true);
});

test("an older page is merged below without duplicates and moves the cursor", () => {
  const s = mergePage(state(["03", "04", "05"], "03"), page(["03", "02", "01"], null));
  expect(ids(s)).toEqual(["01", "02", "03", "04", "05"]);
  expect(s.nextBefore).toBeNull();
});

test("refresh on an empty feed behaves like the first load", () => {
  const s = refreshMerge(empty, page(["05", "04", "03"], "03"));
  expect(ids(s)).toEqual(["03", "04", "05"]);
  expect(s.nextBefore).toBe("03");
  expect(s.loaded).toBe(true);
});

test("refresh keeps the cursor once older pages are loaded", () => {
  const s = refreshMerge(state(["01", "02", "03", "04", "05", "06"], "01"), page(["07", "06", "05", "04"], "04"));
  expect(ids(s)).toEqual(["01", "02", "03", "04", "05", "06", "07"]);
  expect(s.nextBefore).toBe("01");
});

test("refresh takes the page's cursor when nothing older is loaded", () => {
  const s = refreshMerge(state(["04", "05"], "04"), page(["06", "05", "04"], "04"));
  expect(ids(s)).toEqual(["04", "05", "06"]);
  expect(s.nextBefore).toBe("04");
});

test("refresh drops items in the page's range that the server no longer lists", () => {
  const s = refreshMerge(state(["01", "02", "03", "04", "05", "06"], "01"), page(["06", "04", "03"], "03"));
  expect(ids(s)).toEqual(["01", "02", "03", "04", "06"]);
  expect(s.nextBefore).toBe("01");
});

test("refresh of a page that reaches the start of the feed drops everything it lacks", () => {
  const s = refreshMerge(state(["01", "02", "03"], null), page(["03", "01"], null));
  expect(ids(s)).toEqual(["01", "03"]);
  expect(s.nextBefore).toBeNull();
});

test("refresh keeps live items newer than the page", () => {
  const s = refreshMerge(state(["04", "05", "08"], "04"), page(["07", "05", "04"], "04"));
  expect(ids(s)).toEqual(["04", "05", "07", "08"]);
});

test("refresh resets the feed when more than a page arrived while away, leaving no gap", () => {
  // 03..06 are unseen and older than the fresh page; appending would hide them between the ranges.
  const s = refreshMerge(state(["01", "02"], null), page(["09", "08", "07"], "07"));
  expect(ids(s)).toEqual(["07", "08", "09"]);
  expect(s.nextBefore).toBe("07");
  expect(s.loaded).toBe(true);
});

test("refresh still merges a page that reaches the start of the feed", () => {
  const s = refreshMerge(state(["01", "02"], null), page(["09", "08"], null));
  expect(ids(s)).toEqual(["08", "09"]);
  expect(s.nextBefore).toBeNull();
});

test("the item.created echo of a just-sent item does not duplicate it", () => {
  let s = upsert(state(["01"], null), item("02"));
  s = upsert(s, item("02", { pinned: true }));
  expect(ids(s)).toEqual(["01", "02"]);
});

test("refresh replaces stale copies with the server's", () => {
  const s = refreshMerge(state(["04", "05"], null), { items: [item("05", { pinned: true }), item("04")], next_before: null });
  expect(s.items.find((x) => x.id === "05")?.pinned).toBe(true);
});

test("upsert replaces, inserts in order, and skips items below the loaded window", () => {
  let s = state(["03", "05"], "03");
  s = upsert(s, item("05", { pinned: true }));
  expect(s.items[1].pinned).toBe(true);
  s = upsert(s, item("04"));
  expect(ids(s)).toEqual(["03", "04", "05"]);
  s = upsert(s, item("01"));
  expect(ids(s)).toEqual(["03", "04", "05"]);
});

test("removeItem removes by id", () => {
  expect(ids(removeItem(state(["01", "02"], null), "01"))).toEqual(["02"]);
});

test("a re-fetched item that no longer matches leaves the view", () => {
  const s = { items: [item("A", { pinned: true })], nextBefore: null, loaded: true };
  expect(applyFetched(s, item("A", { pinned: false }), (i) => i.pinned).items).toEqual([]);
  expect(applyFetched({ ...s, items: [] }, item("B", { pinned: true }), (i) => i.pinned).items.map((i) => i.id)).toEqual(["B"]);
});

test("a re-fetched item that still matches replaces its copy", () => {
  const s = { items: [item("A", { pinned: true, text: "old" })], nextBefore: null, loaded: true };
  expect(applyFetched(s, item("A", { pinned: true, text: "new" }), (i) => i.pinned).items[0].text).toBe("new");
});

describe("a feed with a query", () => {
  const A = "01JF0000000000000000000AAA";
  const B = "01JF0000000000000000000BBB";
  const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
  let urls: string[];
  let pinnedA = true;

  beforeEach(() => {
    urls = [];
    pinnedA = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        urls.push(url);
        if (url === `/api/v1/items/${A}`) return json(item(A, { pinned: pinnedA }));
        if (url.includes("before=")) return json({ items: [item(A, { pinned: true })], next_before: null });
        return json({ items: [item(B, { pinned: true })], next_before: B });
      }),
    );
    // The older-page sentinel counts as on screen at once.
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(private cb: IntersectionObserverCallback) {}
        observe() {
          this.cb([{ isIntersecting: true } as IntersectionObserverEntry], this as unknown as IntersectionObserver);
        }
        disconnect() {}
      },
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  const renderPinned = () =>
    render(
      createElement(Feed, {
        query: "pinned=true",
        matches: (i: Item) => i.pinned,
        empty: "Nothing is pinned.",
        devices: null,
        thisDeviceId: "01JF0000000000000000000ME0",
        wide: true,
        onOpen: () => {},
      }),
    );

  test("the query goes on every page request", async () => {
    renderPinned();
    expect(await screen.findByText(`item ${A}`)).toBeVisible();
    expect(screen.getByText(`item ${B}`)).toBeVisible();
    await act(async () => stream.onOpen?.());
    expect(urls).toEqual([
      "/api/v1/items?pinned=true&limit=50",
      `/api/v1/items?pinned=true&before=${B}&limit=50`,
      "/api/v1/items?pinned=true&limit=50",
    ]);
  });

  test("an item unpinned elsewhere leaves; the empty state shows once none is left", async () => {
    renderPinned();
    expect(await screen.findByText(`item ${A}`)).toBeVisible();
    pinnedA = false;
    await act(async () => stream.onEvent?.({ seq: 1, type: "item.updated", item_id: A, at: "2026-12-14T10:43:00Z" }));
    expect(screen.queryByText(`item ${A}`)).toBeNull();
    expect(screen.getByText(`item ${B}`)).toBeVisible();
    await act(async () => stream.onEvent?.({ seq: 2, type: "item.deleted", item_id: B, at: "2026-12-14T10:44:00Z" }));
    expect(screen.getByText("Nothing is pinned.")).toBeVisible();
  });
});

describe("the unfiltered feed's notices", () => {
  const NOTICES = "/api/v1/deliveries?status=expired&dismissed=false";
  let expired: unknown[];
  let urls: string[];

  beforeEach(() => {
    urls = [];
    expired = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        urls.push(url);
        if (url === NOTICES) return new Response(JSON.stringify({ deliveries: expired, next_before: null }), { status: 200 });
        return new Response(JSON.stringify({ items: [], next_before: null }), { status: 200 });
      }),
    );
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  test("are fetched on load and again after a delivery.expired event, and sit above the list", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    render(createElement(Feed, { devices: null, thisDeviceId: "01JF0000000000000000000ME0", wide: true, onOpen: () => {} }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(urls.filter((u) => u === NOTICES)).toHaveLength(1);
    expired = [{
      id: "01JF8Z3Q4X5Y6Z7A8B9C0DEL01", item_id: null, item_label: "report.pdf",
      target: { id: "01JF0000000000000000THINKP", name: "thinkpad", kind: "machine" },
      mode: "folder", root: "inbox", sub: "", status: "expired", attempt: 1, requested_via: "web", requested_by: null,
      created_at: "2026-12-14T10:40:00Z", updated_at: "2027-01-13T10:40:00Z", result: null,
      error: { code: "expired", message: "Expired." }, dismissed: false,
    }];
    await act(async () => stream.onEvent?.({ seq: 1, type: "delivery.expired", item_id: null, at: "2027-01-13T10:40:00Z" }));
    await act(() => vi.advanceTimersByTimeAsync(500));
    expect(urls.filter((u) => u === NOTICES)).toHaveLength(2);
    const notice = screen.getByText(
      (_, el) =>
        (el?.classList.contains("notice-text") ?? false) &&
        el?.textContent === "Not delivered: “report.pdf” expired before thinkpad came online.",
    );
    const list = document.querySelector(".feed-inner") as HTMLElement;
    expect(notice.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

test("neighboursOf names the cards below and above, null at the ends, undefined when not listed", () => {
  const s = state(["A", "B", "C"], null);
  expect(neighboursOf(s, "B")).toEqual({ after: "C", before: "A" });
  expect(neighboursOf(s, "A")).toEqual({ after: "B", before: null });
  expect(neighboursOf(s, "C")).toEqual({ after: null, before: "B" });
  expect(neighboursOf(s, "Z")).toBeUndefined();
});

test("dismissing the feed's last notice moves the focus to the view's h1, not to the oldest card", async () => {
  const notice = {
    id: "01JF8Z3Q4X5Y6Z7A8B9C0DEL01", item_id: null, item_label: "report.pdf",
    target: { id: "01JF0000000000000000THINKP", name: "thinkpad", kind: "machine" },
    mode: "folder", root: "inbox", sub: "", status: "expired", attempt: 1, requested_via: "web", requested_by: null,
    created_at: "2026-12-14T10:40:00Z", updated_at: "2027-01-13T10:40:00Z", result: null,
    error: { code: "expired", message: "Expired." }, dismissed: false,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.startsWith("/api/v1/deliveries?")) return new Response(JSON.stringify({ deliveries: [notice], next_before: null }));
      if (init?.method === "PUT") return new Response(JSON.stringify({ ...notice, dismissed: true }));
      return new Response(JSON.stringify(page(["B", "A"], null)));
    }),
  );
  const h1 = document.createElement("h1");
  h1.tabIndex = -1;
  document.body.append(h1);
  const titleRef = { current: h1 };
  render(createElement(Feed, { devices: null, thisDeviceId: "01JF0000000000000000000ME0", wide: true, onOpen: () => {}, titleRef }));
  const dismiss = await screen.findByRole("button", { name: "Dismiss" });
  await screen.findByText("item A");
  dismiss.focus();
  await act(async () => dismiss.click());
  // The first card is the oldest loaded one: focusing it would scroll away from the newest.
  expect(h1).toHaveFocus();
  h1.remove();
  vi.unstubAllGlobals();
});

describe("a feed loaded afresh (the device this browser is on changed)", () => {
  const A = "01JF0000000000000000000AAA";
  const B = "01JF0000000000000000000BBB";
  afterEach(() => vi.unstubAllGlobals());

  test("takes the item sent before it was mounted from its first page, never the earlier copy", async () => {
    // The copy the composer got back while this browser was another device: marked for that one.
    const before = item(A, { for_this_device: true });
    let answer: ((r: Response) => void) | null = null;
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => (answer = resolve))));
    const props = { devices: null, thisDeviceId: "01JF0000000000000000000ME0", wide: true, onOpen: () => {} };
    const { rerender } = render(createElement(Feed, { ...props, sent: before }));
    await act(async () => {});
    expect(screen.queryByText(`item ${A}`)).toBeNull();
    expect(document.querySelector(".card-for-me")).toBeNull();
    await act(async () => answer?.(new Response(JSON.stringify(page([A], null)), { status: 200 })));
    expect(screen.getByText(`item ${A}`)).toBeVisible();
    expect(document.querySelector(".card-for-me")).toBeNull();

    // Something sent from now on shows at once, as before.
    rerender(createElement(Feed, { ...props, sent: item(B) }));
    expect(screen.getByText(`item ${B}`)).toBeVisible();
  });
});
