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
