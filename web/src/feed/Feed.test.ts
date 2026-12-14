import type { Item, ItemPage } from "../api/types";
import { type FeedState, mergePage, refreshMerge, removeItem, upsert } from "./Feed";

function item(id: string, over: Partial<Item> = {}): Item {
  return {
    id,
    kind: "text",
    title: "",
    text: `item ${id}`,
    sender: null,
    target_device: null,
    origin: "web",
    total_bytes: 0,
    file_count: 0,
    created_at: "2026-12-14T10:42:00Z",
    expires_at: "2027-01-13T10:42:00Z",
    pinned: false,
    entries: [],
    deliveries: [],
    ...over,
  };
}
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
