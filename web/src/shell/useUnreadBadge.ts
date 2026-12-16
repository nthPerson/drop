import { useEffect } from "react";

/** The Badging API, where the browser has it (installed apps on most platforms). */
interface Badging {
  setAppBadge?: (contents?: number) => Promise<void>;
  clearAppBadge?: () => Promise<void>;
}

const TITLE = "Drop";

/**
 * Shows the number of unread items for this device in the tab's title ("(3) Drop") and on the
 * installed app's icon, and clears both at 0. A browser without the Badging API, or one that
 * refuses it, changes only the title.
 */
export function useUnreadBadge(unread: number): void {
  useEffect(() => {
    document.title = unread > 0 ? `(${unread}) ${TITLE}` : TITLE;
    const nav = navigator as Navigator & Badging;
    try {
      const done = unread > 0 ? nav.setAppBadge?.(unread) : nav.clearAppBadge?.();
      void done?.catch(() => {});
    } catch {
      // A refusal is no reason to break the page.
    }
  }, [unread]);
}
