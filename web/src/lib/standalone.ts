import { useSyncExternalStore } from "react";

/** Running as the installed app (Home Screen on iPhone, an installed app on Android or desktop). */
export function isStandalone(): boolean {
  if (typeof window === "undefined") return false;
  if ((navigator as Navigator & { standalone?: boolean }).standalone === true) return true;
  return typeof window.matchMedia === "function" && window.matchMedia("(display-mode: standalone)").matches;
}

/**
 * Signs in again inside the installed app: the app itself goes to the sign-in page and comes back.
 * A new window would open the browser instead, with its own cookies (iPhone: Safari).
 */
export function goHome(): void {
  window.location.assign("/");
}

/** Chrome's `beforeinstallprompt` event, kept to show its install dialog from Settings. */
interface InstallPromptEvent extends Event {
  prompt(): Promise<unknown>;
}

let installPrompt: InstallPromptEvent | null = null;
const listeners = new Set<() => void>();
const changed = () => {
  for (const cb of listeners) cb();
};

/** Called once at start (`main.tsx`), before the browser fires the event. */
export function captureInstallPrompt(): void {
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault(); // shown from Settings → This device instead of the browser's own banner
    installPrompt = e as InstallPromptEvent;
    changed();
  });
  window.addEventListener("appinstalled", () => {
    installPrompt = null;
    changed();
  });
}

function subscribe(cb: () => void): () => void {
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
  };
}

/** Opens the browser's install dialog, or `null` when the browser has not offered one. */
export function useInstall(): (() => void) | null {
  const prompt = useSyncExternalStore(subscribe, () => installPrompt);
  if (!prompt) return null;
  return () => {
    // The event can be used once.
    installPrompt = null;
    changed();
    void prompt.prompt().catch(() => {});
  };
}
