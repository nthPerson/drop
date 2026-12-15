import { useSyncExternalStore } from "react";

/** How long a toast stays up. */
const SHOW_MS = 2000;

let message = "";
let timer: ReturnType<typeof setTimeout> | undefined;
const listeners = new Set<() => void>();

function set(text: string) {
  message = text;
  for (const cb of listeners) cb();
}

/** Shows a short message in the toast above the composer (the phone's feedback for Copy), for `ms`. */
export function showToast(text: string, ms = SHOW_MS) {
  clearTimeout(timer);
  set(text);
  timer = setTimeout(() => set(""), ms);
}

function subscribe(cb: () => void): () => void {
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
  };
}

/** The live region the toast is read from; empty (and invisible) between messages. */
export function Toast() {
  const text = useSyncExternalStore(subscribe, () => message);
  return (
    <div className={text ? "toast toast-shown" : "toast"} role="status" data-testid="toast">
      {text}
    </div>
  );
}
