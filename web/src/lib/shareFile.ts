import { SignedOutError } from "../api/client";
import type { Entry, Item } from "../api/types";
import { baseName, downloadUrl } from "../feed/itemInfo";

/** The browser can hand a file to the system share sheet (Save on the phone, UI §5.2). */
export function canShareFiles(): boolean {
  if (typeof navigator.share !== "function" || typeof navigator.canShare !== "function") return false;
  try {
    return navigator.canShare({ files: [new File(["x"], "x.txt", { type: "text/plain" })] });
  } catch {
    return false;
  }
}

/**
 * The file of `entry`, fetched as its download and named as it was sent. A sign-in redirect or a
 * 401 is `SignedOutError`, any other refusal an `Error`: never an empty or wrong file.
 */
export async function fetchAsFile(item: Item, entry: Entry): Promise<File> {
  const res = await fetch(downloadUrl(item, entry.idx), { credentials: "same-origin", redirect: "manual" });
  if (res.type === "opaqueredirect" || res.status === 401) throw new SignedOutError();
  if (!res.ok) throw new Error(`Download refused with status ${res.status}`);
  const body = await res.arrayBuffer();
  const type = entry.mime ?? (res.headers.get("Content-Type") || "application/octet-stream");
  return new File([body], baseName(entry.path), { type });
}
