import type { Entry, Item } from "../api/types";
import { makeItem } from "../test/factories";
import {
  EMPTY_FILTERS,
  type Filters,
  filterQuery,
  isFiltering,
  matchesFilters,
  resultCountText,
  searchWords,
  TYPE_CHIPS,
} from "./filters";

const f = (over: Partial<Filters>): Filters => ({ ...EMPTY_FILTERS, ...over });
const entry = (path: string, mime: string | null = null): Entry => ({
  idx: 0,
  path,
  type: "file",
  size: 1,
  mime,
  has_thumb: false,
});
const SENDER = { id: "01JF0000000000000000000ME0", name: "mf-pc", kind: "browser" as const };

test("query_order_and_encoding", () => {
  expect(filterQuery(EMPTY_FILTERS)).toBe("");
  expect(filterQuery(f({ text: "  a&b #c 100% 🦓  ", type: "images", sender: "01JF00000000000000000LARK0" }))).toBe(
    `q=${encodeURIComponent("a&b #c 100% 🦓")}&kind=image&from=01JF00000000000000000LARK0`,
  );
  expect(filterQuery(f({ text: "a&b" }))).toBe("q=a%26b");
  expect(filterQuery(f({ text: "#" }))).toBe("q=%23");
  expect(filterQuery(f({ text: "%" }))).toBe("q=%25");
  expect(filterQuery(f({ text: "🦓" }))).toBe("q=%F0%9F%A6%93");
  expect(filterQuery(f({ type: "folders" }))).toBe("kind=dir");
  expect(filterQuery(f({ sender: "x&y" }))).toBe("from=x%26y");
  // Whitespace alone is no search.
  expect(filterQuery(f({ text: "   " }))).toBe("");
});

test("the text is cut to 200 characters, counted as the server counts them, never splitting a pair", () => {
  const long = "🦓".repeat(250);
  const q = decodeURIComponent(filterQuery(f({ text: long })).slice(2));
  expect(Array.from(q)).toHaveLength(200);
  expect(q).toBe("🦓".repeat(200));
});

test("a lone surrogate (pasted) neither throws nor reaches the server", () => {
  expect(() => filterQuery(f({ text: "a\uD83Eb" }))).not.toThrow();
  expect(filterQuery(f({ text: "a\uD83Eb" }))).toBe(`q=${encodeURIComponent("a�b")}`);
});

test("files_chip_is_file_and_files", () => {
  expect(TYPE_CHIPS.map((c) => [c.id, c.label, c.kinds])).toEqual([
    ["all", "All", null],
    ["text", "Text", "text"],
    ["links", "Links", "link"],
    ["images", "Images", "image"],
    ["files", "Files", "file,files"],
    ["folders", "Folders", "dir"],
  ]);
  expect(filterQuery(f({ type: "files" }))).toBe("kind=file,files");
  const files = f({ type: "files" });
  expect(matchesFilters(makeItem({ kind: "file", entries: [entry("a.pdf")] }), files)).toBe(true);
  expect(matchesFilters(makeItem({ kind: "files", entries: [entry("a.pdf")] }), files)).toBe(true);
  expect(matchesFilters(makeItem({ kind: "file", entries: [entry("p.png", "image/png")] }), files)).toBe(true);
  expect(matchesFilters(makeItem({ kind: "dir" }), files)).toBe(false);
  expect(matchesFilters(makeItem({ kind: "text" }), files)).toBe(false);
});

test("matches_each_word_any_field", () => {
  const item = makeItem({
    kind: "dir",
    title: "Project",
    text: null,
    entries: [entry("src/Zebra-Quartz.py")],
  });
  expect(matchesFilters(item, f({ text: "proj" }))).toBe(true);
  expect(matchesFilters(item, f({ text: "zebra QUARTZ" }))).toBe(true);
  expect(matchesFilters(item, f({ text: "project src/zebra" }))).toBe(true);
  expect(matchesFilters(item, f({ text: "project missing" }))).toBe(false);
  const text = makeItem({ kind: "text", text: "Meeting notes on Tuesday", sender: SENDER });
  expect(matchesFilters(text, f({ text: "  notes   tues " }))).toBe(true);
  expect(matchesFilters(text, f({ text: "notes", type: "text", sender: SENDER.id }))).toBe(true);
  expect(matchesFilters(text, f({ text: "notes", type: "links" }))).toBe(false);
  expect(matchesFilters(text, f({ sender: "01JF00000000000000000LARK0" }))).toBe(false);
  expect(matchesFilters(makeItem({ sender: null }), f({ sender: SENDER.id }))).toBe(false);
  // A list answer may leave out a folder's entries.
  expect(matchesFilters({ ...item, entries: undefined } as Item, f({ text: "proj" }))).toBe(true);
  expect(searchWords("  a\tb\n c  ")).toEqual(["a", "b", "c"]);
  expect(searchWords("   ")).toEqual([]);
});

test("matches_image_chip_by_mime", () => {
  const images = f({ type: "images" });
  expect(matchesFilters(makeItem({ kind: "file", entries: [entry("p.png", "image/png")] }), images)).toBe(true);
  expect(matchesFilters(makeItem({ kind: "file", entries: [entry("a.pdf", "application/pdf")] }), images)).toBe(false);
  expect(matchesFilters(makeItem({ kind: "file", entries: [entry("x", null)] }), images)).toBe(false);
  expect(matchesFilters(makeItem({ kind: "files", entries: [entry("p.png", "image/png")] }), images)).toBe(false);
  expect(matchesFilters(makeItem({ kind: "file", entries: undefined }), images)).toBe(false);
});

test("result_count_text", () => {
  expect(resultCountText(0)).toBe("0 items");
  expect(resultCountText(1)).toBe("1 item");
  expect(resultCountText(2)).toBe("2 items");
  expect(resultCountText(1234)).toBe("1234 items");
});

test("isFiltering: any text, a chip other than All, or a sender", () => {
  expect(isFiltering(EMPTY_FILTERS)).toBe(false);
  expect(isFiltering(f({ text: "  " }))).toBe(false);
  expect(isFiltering(f({ text: "a" }))).toBe(true);
  expect(isFiltering(f({ type: "text" }))).toBe(true);
  expect(isFiltering(f({ sender: "x" }))).toBe(true);
});
