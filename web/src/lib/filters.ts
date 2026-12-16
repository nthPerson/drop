import type { Item } from "../api/types";

/** The type chips of the filter bar (UI §8): single choice. */
export type TypeChipId = "all" | "text" | "links" | "images" | "files" | "folders";

/** Each chip and the server's `kind` filter it asks for (`null`: no filter). Files includes images. */
export const TYPE_CHIPS: readonly { id: TypeChipId; label: string; kinds: string | null }[] = [
  { id: "all", label: "All", kinds: null },
  { id: "text", label: "Text", kinds: "text" },
  { id: "links", label: "Links", kinds: "link" },
  { id: "images", label: "Images", kinds: "image" },
  { id: "files", label: "Files", kinds: "file,files" },
  { id: "folders", label: "Folders", kinds: "dir" },
];

/** What Feed and Pinned are filtered by. Kept in the shell, never in the address. */
export interface Filters {
  /** The search text as applied (trimmed). */
  text: string;
  type: TypeChipId;
  /** A device id, or `null` for "From anyone". */
  sender: string | null;
}

export const EMPTY_FILTERS: Filters = { text: "", type: "all", sender: null };

/** The server takes at most 200 characters of search text. */
export const MAX_QUERY_CHARS = 200;

export const NO_MATCH = "Nothing matches. Clear the search or the filters to see everything.";

export function isFiltering(f: Filters): boolean {
  return f.text.trim() !== "" || f.type !== "all" || f.sender !== null;
}

/** A lone surrogate cannot be encoded into a URL (`encodeURIComponent` throws): it becomes U+FFFD. */
const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g;

/** The text as sent: well formed, trimmed, and cut to 200 characters (code points, as the server counts). */
export function queryText(text: string): string {
  const t = text.replace(LONE_SURROGATE, "�").trim();
  return Array.from(t).slice(0, MAX_QUERY_CHARS).join("").trim();
}

/** The words of a search, split on whitespace as the server's `parse_query` splits them. */
export function searchWords(text: string): string[] {
  return queryText(text)
    .split(/\s+/)
    .filter((w) => w !== "");
}

/** `q=…&kind=…&from=…` for `GET /items`, each part left out when it does not filter. */
export function filterQuery(f: Filters): string {
  const parts: string[] = [];
  const q = queryText(f.text);
  if (q) parts.push(`q=${encodeURIComponent(q)}`);
  const kinds = TYPE_CHIPS.find((c) => c.id === f.type)?.kinds ?? null;
  if (kinds) parts.push(`kind=${kinds}`);
  if (f.sender) parts.push(`from=${encodeURIComponent(f.sender)}`);
  return parts.join("&");
}

function isImage(item: Item): boolean {
  return item.kind === "file" && (item.entries?.[0]?.mime ?? "").startsWith("image/");
}

function typeMatches(item: Item, type: TypeChipId): boolean {
  switch (type) {
    case "all":
      return true;
    case "text":
      return item.kind === "text";
    case "links":
      return item.kind === "link";
    case "images":
      return isImage(item);
    case "files":
      return item.kind === "file" || item.kind === "files";
    case "folders":
      return item.kind === "dir";
  }
}

/**
 * Whether one fresh copy of an item belongs in a filtered list (for live events; the lists
 * themselves come from the server): its kind as the chip says, its sender, and every word found in
 * its title, its text or an entry's path, without regard to case. A list answer leaves out the
 * entries of an item with more than 50; the newest page, asked again on each event, settles those.
 */
export function matchesFilters(item: Item, f: Filters): boolean {
  if (!typeMatches(item, f.type)) return false;
  if (f.sender !== null && item.sender?.id !== f.sender) return false;
  const words = searchWords(f.text).map((w) => w.toLowerCase());
  if (words.length === 0) return true;
  const fields = [item.title, item.text ?? "", ...(item.entries ?? []).map((e) => e.path)].map((s) => s.toLowerCase());
  return words.every((w) => fields.some((s) => s.includes(w)));
}

/** "1 item", "N items". */
export function resultCountText(n: number): string {
  return n === 1 ? "1 item" : `${n} items`;
}
