const DAY_MS = 86_400_000;
const URGENT_MS = 3 * DAY_MS;
const UNITS = ["B", "KB", "MB", "GB", "TB"];

/** Binary sizes: `0 B`, `512 B`, `3.1 MB`, `23 MB`. One decimal below 10, none above. */
export function formatBytes(n: number): string {
  let value = n;
  let unit = 0;
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  if (unit === 0) return `${n} B`;
  const shown = value < 10 ? Math.round(value * 10) / 10 : Math.round(value);
  return `${shown} ${UNITS[unit]}`;
}

/** `null` for pinned items; amber (`urgent`) in the last three days. */
export function expiryLabel(expiresAt: string | null, now: Date): { text: string; urgent: boolean } | null {
  if (expiresAt === null) return null;
  const left = Date.parse(expiresAt) - now.getTime();
  const days = Math.floor(left / DAY_MS);
  return {
    text: days >= 1 ? `expires in ${days} d` : "expires today",
    urgent: left < URGENT_MS,
  };
}

const MINUTE_MS = 60_000;
const HOUR_MS = 3_600_000;

const ago = (n: number, unit: string) => `${n} ${unit}${n === 1 ? "" : "s"} ago`;

/** `just now` under a minute (or a time ahead of this clock), then `5 minutes ago`, `2 hours ago`, `3 days ago`. */
export function formatAgo(iso: string, now: Date): string {
  const past = now.getTime() - Date.parse(iso);
  if (!(past >= MINUTE_MS)) return "just now";
  if (past < HOUR_MS) return ago(Math.floor(past / MINUTE_MS), "minute");
  if (past < DAY_MS) return ago(Math.floor(past / HOUR_MS), "hour");
  return ago(Math.floor(past / DAY_MS), "day");
}

function localDayStart(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

/** Separator text for the day an item was sent: `Today`, `Yesterday`, else `Mon 14 Dec`. */
export function dayLabel(iso: string, now: Date): string {
  const d = new Date(iso);
  const diffDays = Math.round((localDayStart(now) - localDayStart(d)) / DAY_MS);
  if (diffDays === 0) return "Today";
  if (diffDays === 1) return "Yesterday";
  return d.toLocaleDateString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: d.getFullYear() === now.getFullYear() ? undefined : "numeric",
  });
}

/** Local `10:42`. */
export function timeLabel(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

/** Key that groups items under one day separator. */
export function dayKey(iso: string): number {
  return localDayStart(new Date(iso));
}

/** The longest ending after the last dot that still counts as an extension. */
const MAX_EXT_CHARS = 10;

/**
 * `[stem, extension]`, so a name cut short can keep its extension visible: `report.final.pdf` is
 * `["report.final", ".pdf"]`. A leading dot (`.bashrc`) or a long ending is not an extension.
 */
export function splitName(name: string): [string, string] {
  const dot = name.lastIndexOf(".");
  const ext = name.length - dot - 1;
  if (dot <= 0 || ext < 1 || ext > MAX_EXT_CHARS) return [name, ""];
  return [name.slice(0, dot), name.slice(dot)];
}

/** A file's type in words, from its media type or else its extension: `PDF`, `Image`, `ZIP file`. */
export function typeLabel(mime: string | null, name: string): string {
  if (mime === "application/pdf") return "PDF";
  if (mime === "application/zip") return "Zip archive";
  const top = mime?.split("/")[0];
  if (top === "image") return "Image";
  if (top === "audio") return "Audio";
  if (top === "video") return "Video";
  if (top === "text") return "Text file";
  const ext = splitName(name)[1].slice(1);
  return ext ? `${ext.toUpperCase()} file` : "File";
}
