import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { ACTION_TIMEOUT_MS, api } from "../api/client";
import { deliveryErrorText, moreText, RENAME_ARROW, receiptText, renamesText, type ReceiptState } from "../api/deliveries";
import { ApiError, type Delivery, type DeliveryResult, type DeviceInfo, type Item } from "../api/types";
import { ignoreRepeatedPress } from "../picker/ToPicker";
import { CheckIcon, ClockIcon, RingIcon, TriangleIcon, XCircleIcon } from "../ui/icons";
import { COPIED_MS } from "./ItemActions";

/** A card shows this many receipts, the newest; the rest wait behind "and N more". */
const SHOWN = 3;
/** The preview lists this many renames of a delivery; a count says how many more there are. */
const RENAMES_SHOWN = 100;

interface Props {
  item: Item;
  /** The live devices, for whether a pending delivery's machine is online; `null` until known. */
  devices: DeviceInfo[] | null;
  /** Called with the item, the changed delivery in place, after a Retry or a Cancel. */
  onChanged?: (item: Item) => void;
  /** Every receipt, never collapsed (the preview's Deliveries). */
  all?: boolean;
  /**
   * Under a delivered line, the names the agent changed on arrival (the preview, which reads the
   * item whole; list pages cut `renames` to 100).
   */
  renames?: boolean;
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
    default:
      return null; // a status this page does not know: the words alone
  }
}

/**
 * An item's deliveries, one line each, oldest first (UI §5.2, §5.4): the state's icon in its
 * colour, then the C9 sentence in `--muted` (`--text` for a failure); the words say the state, so
 * colour is never all there is. A delivered folder line copies the full path; a failed one has
 * Retry, a pending or claimed one Cancel. Past three, a card shows the newest three and "and N
 * more". Results in list pages carry at most 100 renames; a card's lines do not read them, and the
 * preview's (`renames`, from the item read whole) list them.
 */
export function Receipts({ item, devices, onChanged, all = false, renames = false }: Props) {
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
          return <ReceiptLine key={d.id} delivery={d} online={online} renames={renames} onUpdated={updated} />;
        })}
      </ul>
      {hidden > 0 && (
        <button type="button" className="text-btn receipts-more" onClick={expand}>
          {moreText(hidden)}
        </button>
      )}
    </div>
  );
}

interface LineProps {
  delivery: Delivery;
  online: boolean | null;
  renames: boolean;
  onUpdated: (d: Delivery) => void;
}

function ReceiptLine({ delivery: d, online, renames, onUpdated }: LineProps) {
  const { state, text } = receiptText(d, online);
  const [busy, setBusy] = useState(false);
  // A sentence about the state it was written in: it goes once the delivery moves on (`stateKey`).
  const [error, setError] = useState<{ text: string; about: string } | null>(null);
  const stateKey = `${d.status}/${d.attempt}`;
  const [copied, setCopied] = useState(false);
  // Set at once, before the re-render that shows `busy`: a second press in the same frame sees it.
  const inFlight = useRef(false);
  const lineRef = useRef<HTMLLIElement>(null);

  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), COPIED_MS);
    return () => clearTimeout(t);
  }, [copied]);

  /**
   * The line from the server's copy. When the button pressed went with the old state (gone, or
   * replaced by the other action), the line takes the focus; when it is still there (the delivery
   * read again after a refusal is unchanged), it keeps it. A focus the reader moved elsewhere
   * meanwhile is left alone.
   */
  const show = (next: Delivery) => {
    flushSync(() => onUpdated(next));
    const active = document.activeElement;
    if (active === null || active === document.body) lineRef.current?.focus();
  };

  const act = async (action: "retry" | "cancel") => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      show(await api<Delivery>(`/deliveries/${d.id}/${action}`, { method: "POST", body: {}, timeoutMs: ACTION_TIMEOUT_MS }));
    } catch (e) {
      setError({ text: deliveryErrorText(e, action), about: stateKey });
      // Refused because the delivery has moved on (delivered meanwhile, say): show where it is now,
      // which takes away the button that no longer applies.
      if (e instanceof ApiError && e.status === 409) {
        try {
          show(await api<Delivery>(`/deliveries/${d.id}`, { timeoutMs: ACTION_TIMEOUT_MS }));
        } catch {
          // The sentence stands; the next event brings the line up to date.
        }
      }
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
  // Isolated: a receipt can end in a file name or the agent's message, which can hold bidi controls.
  const words = <bdi className="receipt-text">{text}</bdi>;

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
      {renames && state === "delivered" && d.result && d.result.renames.length > 0 && (
        <Renames renames={d.result.renames} />
      )}
      {error?.about === stateKey && (
        <p className="card-error" role="alert">
          {error.text}
        </p>
      )}
    </li>
  );
}

/**
 * What the agent renamed on arrival: a count (`renamesText`), then, opened by the reader (a
 * native disclosure), the first `RENAMES_SHOWN` pairs (each name in its own `<bdi>`) and how many are left out
 * (`moreText`). Names are text, never markup.
 */
function Renames({ renames }: { renames: DeliveryResult["renames"] }) {
  const rest = renames.length - RENAMES_SHOWN;
  return (
    <details className="receipt-renames">
      <summary>{renamesText(renames.length)}</summary>
      <ul className="rename-list">
        {renames.slice(0, RENAMES_SHOWN).map((r, i) => (
          <li key={i} className="rename">
            <bdi>{r.from}</bdi>
            {RENAME_ARROW}
            <bdi>{r.to}</bdi>
          </li>
        ))}
      </ul>
      {rest > 0 && <p className="rename-more">{moreText(rest)}</p>}
    </details>
  );
}
