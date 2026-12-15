import { API_PREFIX } from "../api/client";
import type { Entry, Item } from "../api/types";
import { formatBytes, typeLabel } from "../lib/format";

/** MIME types the server serves inline (`INLINE_TYPES` in `drop/server/downloads.py`). */
export const INLINE_TYPES = new Set([
  "image/png",
  "image/jpeg",
  "image/gif",
  "image/webp",
  "image/avif",
  "audio/mpeg",
  "audio/mp4",
  "audio/ogg",
  "audio/wav",
  "video/mp4",
  "video/webm",
]);

export const fileUrl = (item: Item, idx: number) => `${API_PREFIX}/items/${item.id}/files/${idx}`;
export const thumbUrl = (item: Item, idx: number) => `${fileUrl(item, idx)}/thumb`;
export const downloadUrl = (item: Item, idx: number) => `${fileUrl(item, idx)}?download=1`;
export const zipUrl = (item: Item) => `${API_PREFIX}/items/${item.id}/zip`;

export const baseName = (path: string) => path.slice(path.lastIndexOf("/") + 1);
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** The URL itself when it is http(s), else `null` — anything else is rendered as plain text. */
export function safeHttpUrl(text: string): string | null {
  try {
    const url = new URL(text);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

/** The single file of a `file` item; `undefined` for every other kind. */
export const singleFile = (item: Item): Entry | undefined => (item.kind === "file" ? item.entries?.[0] : undefined);

/** What a card or the preview calls the item. */
export function itemName(item: Item): string {
  if (item.kind === "text") return "Text";
  if (item.kind === "link") return "Link";
  const first = item.entries?.[0];
  return item.title || (first ? baseName(first.path) : "Files");
}

/** The pieces of the item's type-and-size line, shown joined by " · ": `["Folder", "3 files", "1 KB"]`. */
export function typeParts(item: Item): string[] {
  const entry = singleFile(item);
  switch (item.kind) {
    case "text":
      return ["Text"];
    case "link": {
      const href = safeHttpUrl(item.text ?? "");
      return href ? ["Link", new URL(href).host] : ["Link"];
    }
    case "file":
      if (entry) return [typeLabel(entry.mime, baseName(entry.path)), formatBytes(entry.size)];
      return [plural(item.file_count, "file"), formatBytes(item.total_bytes)];
    case "files":
      return [plural(item.file_count, "file"), formatBytes(item.total_bytes)];
    case "dir":
      return ["Folder", plural(item.file_count, "file"), formatBytes(item.total_bytes)];
  }
}
