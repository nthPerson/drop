import { useRef, useState } from "react";
import { flushSync } from "react-dom";
import { ACTION_TIMEOUT_MS, api } from "../api/client";
import { deliveryErrorText, noticeParts } from "../api/deliveries";
import type { Delivery } from "../api/types";
import { useRefreshed } from "../machines/useDevices";
import { ignoreRepeatedPress } from "../picker/ToPicker";
import { XCircleIcon } from "../ui/icons";

/** C3: the expired deliveries the owner has not dismissed, newest first. */
const EXPIRED = "/deliveries?status=expired&dismissed=false";

interface Props {
  /** Goes up on every `delivery.expired` event (and stream reopen); the list is fetched again after it. */
  refreshKey: number;
  /** The last notice was dismissed while focus was on it: the caller places the focus next. */
  onEmptied?: () => void;
}

/**
 * Above the feed: one line per expired delivery not yet dismissed (`noticeParts`, the label isolated in a `<bdi>`), naming the item and
 * the machine it waited for, each with Dismiss (`PUT /deliveries/{id}/dismissed`). A dismissed
 * line goes at once; focus moves to the next line's Dismiss, else the previous one's, else
 * `onEmptied` places it.
 */
export function Notices({ refreshKey, onEmptied }: Props) {
  const { data } = useRefreshed<{ deliveries?: Delivery[] }>(EXPIRED, refreshKey);
  // Dismissed here: gone at once, before the list is fetched again.
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const listRef = useRef<HTMLUListElement>(null);

  const notices = (data?.deliveries ?? []).filter((d) => !gone.has(d.id));
  if (notices.length === 0) return null;

  const dismissed = (id: string) => {
    const at = notices.findIndex((d) => d.id === id);
    const hadFocus = listRef.current?.contains(document.activeElement) ?? false;
    flushSync(() => setGone((g) => new Set(g).add(id)));
    if (!hadFocus) return;
    const buttons = listRef.current?.querySelectorAll<HTMLElement>(".notice-dismiss");
    if (buttons && buttons.length > 0) buttons[Math.min(at, buttons.length - 1)].focus();
    else onEmptied?.();
  };

  return (
    <section className="notices" aria-label="Notices">
      <ul className="notice-list" ref={listRef}>
        {notices.map((d) => (
          <Notice key={d.id} delivery={d} onDismissed={dismissed} />
        ))}
      </ul>
    </section>
  );
}

function Notice({ delivery: d, onDismissed }: { delivery: Delivery; onDismissed: (id: string) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Set at once, before the re-render that shows `busy`: a second press in the same frame sees it.
  const inFlight = useRef(false);

  const dismiss = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      await api<Delivery>(`/deliveries/${d.id}/dismissed`, { method: "PUT", body: {}, timeoutMs: ACTION_TIMEOUT_MS });
      onDismissed(d.id);
    } catch (e) {
      setError(deliveryErrorText(e, "dismiss"));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const text = noticeParts(d);
  return (
    <li className="notice">
      <span className="notice-line">
        <XCircleIcon className="notice-icon" />
        <span className="notice-text">
          {text.before}
          <bdi>{text.label}</bdi>
          {text.after}
        </span>
        <button
          type="button"
          className="text-btn notice-dismiss"
          aria-disabled={busy || undefined}
          onKeyDown={ignoreRepeatedPress}
          onClick={() => void dismiss()}
        >
          Dismiss
        </button>
      </span>
      {error && (
        <p className="card-error" role="alert">
          {error}
        </p>
      )}
    </li>
  );
}
