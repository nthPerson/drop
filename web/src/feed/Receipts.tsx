import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { ACTION_TIMEOUT_MS, api } from "../api/client";
import { deliveryErrorText, receiptText, type ReceiptState } from "../api/deliveries";
import type { Delivery, DeviceInfo, Item } from "../api/types";
import { ignoreRepeatedPress } from "../picker/ToPicker";
import { CheckIcon, ClockIcon, RingIcon, TriangleIcon, XCircleIcon } from "../ui/icons";
import { COPIED_MS } from "./ItemActions";

/** A card shows this many receipts, the newest; the rest wait behind "and N more". */
const SHOWN = 3;

interface Props {
  item: Item;
  /** The live devices, for whether a pending delivery's machine is online; `null` until known. */
  devices: DeviceInfo[] | null;
  /** Called with the item, the changed delivery in place, after a Retry or a Cancel. */
  onChanged?: (item: Item) => void;
  /** Every receipt, never collapsed (the preview's Deliveries). */
  all?: boolean;
}

/** The state's icon (UI §5.4); its colour comes from the line's `data-state`. */
function StateIcon({ state }: { state: ReceiptState }) {
  const className = "receipt-icon";
  switch (state) {
    case "progress":
      return <RingIcon className={className} />;
    case "queued":
      return <ClockIcon className={className} />;
    case "delivered":
    case "notified":
      return <CheckIcon className={className} />;
    case "failed":
      return <TriangleIcon className={className} />;
    case "cancelled":
    case "expired":
      return <XCircleIcon className={className} />;
  }
}

/**
 * An item's deliveries, one line each, oldest first (UI §5.2, §5.4): the state's icon in its
 * colour, then the C9 sentence in `--muted` (`--text` for a failure); the words say the state, so
 * colour is never all there is. A delivered folder line copies the full path; a failed one has
 * Retry, a pending or claimed one Cancel. Past three, a card shows the newest three and "and N
 * more". Results in list pages carry at most 100 renames; no line reads them.
 */
export function Receipts({ item, devices, onChanged, all = false }: Props) {
  const [expanded, setExpanded] = useState(false);
  const listRef = useRef<HTMLUListElement>(null);
  // The newest copy, for merging an answer that arrives after the item has changed again.
  const latest = useRef(item);
  useLayoutEffect(() => {
    latest.current = item;
  }, [item]);

  const deliveries = item.deliveries;
  if (deliveries.length === 0) return null;
  const hidden = all || expanded ? 0 : Math.max(0, deliveries.length - SHOWN);
  const shown = deliveries.slice(hidden);

  const updated = (d: Delivery) => {
    const current = latest.current;
    onChanged?.({ ...current, deliveries: current.deliveries.map((x) => (x.id === d.id ? d : x)) });
  };

  const expand = () => {
    flushSync(() => setExpanded(true));
    // The button is gone; the oldest line, just shown, takes the focus.
    listRef.current?.querySelector<HTMLElement>("li")?.focus();
  };

  return (
    <div className="receipts">
      <ul className="receipt-list" aria-label="Deliveries" ref={listRef}>
        {shown.map((d) => {
          const online = devices?.find((x) => x.id === d.target.id)?.online ?? null;
          return <ReceiptLine key={d.id} delivery={d} online={online} onUpdated={updated} />;
        })}
      </ul>
      {hidden > 0 && (
        <button type="button" className="text-btn receipts-more" onClick={expand}>
          and {hidden} more
        </button>
      )}
    </div>
  );
}

interface LineProps {
  delivery: Delivery;
  online: boolean | null;
  onUpdated: (d: Delivery) => void;
}

function ReceiptLine({ delivery: d, online, onUpdated }: LineProps) {
  const { state, text } = receiptText(d, online);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  // Set at once, before the re-render that shows `busy`: a second press in the same frame sees it.
  const inFlight = useRef(false);
  const lineRef = useRef<HTMLLIElement>(null);

  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), COPIED_MS);
    return () => clearTimeout(t);
  }, [copied]);

  const act = async (action: "retry" | "cancel") => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      const next = await api<Delivery>(`/deliveries/${d.id}/${action}`, {
        method: "POST",
        body: {},
        timeoutMs: ACTION_TIMEOUT_MS,
      });
      flushSync(() => onUpdated(next));
      // Its button went with the old state: the line, now saying the new one, takes the focus,
      // unless the reader has moved it elsewhere meanwhile.
      const active = document.activeElement;
      if (active === null || active === document.body || lineRef.current?.contains(active)) lineRef.current?.focus();
    } catch (e) {
      setError(deliveryErrorText(e, action));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  const copy = async (path: string) => {
    try {
      await navigator.clipboard.writeText(path);
      setCopied(true);
    } catch {
      // Clipboard access denied (insecure context or no permission): nothing to report.
    }
  };

  const action = state === "failed" ? "retry" : d.status === "pending" || d.status === "claimed" ? "cancel" : null;
  const path = state === "delivered" ? d.result?.path : undefined;
  const words = <span className="receipt-text">{text}</span>;

  return (
    <li className="receipt" data-state={state} tabIndex={-1} ref={lineRef}>
      <span className="receipt-line">
        <StateIcon state={state} />
        {path !== undefined ? (
          <span className="receipt-main">
            <button type="button" className="receipt-copy" onClick={() => void copy(path)}>
              {words}
              <span className="visually-hidden"> (copies the full path)</span>
            </button>
            <span className="copy-status" role="status">
              {copied && (
                <>
                  <CheckIcon />
                  Copied
                </>
              )}
            </span>
          </span>
        ) : (
          words
        )}
        {action && (
          // Keyed by its action: Retry never turns into Cancel under the focus or the pointer.
          <button
            key={action}
            type="button"
            className="text-btn receipt-action"
            aria-disabled={busy || undefined}
            onKeyDown={ignoreRepeatedPress}
            onClick={() => void act(action)}
          >
            {action === "retry" ? "Retry" : "Cancel"}
          </button>
        )}
      </span>
      {error && (
        <p className="card-error" role="alert">
          {error}
        </p>
      )}
    </li>
  );
}
