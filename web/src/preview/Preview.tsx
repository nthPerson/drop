import { useEffect, useEffectEvent, useId, useRef, useState, type ReactNode } from "react";
import { api, SignedOutError, waitForSignIn } from "../api/client";
import { FEED_ONLY } from "../api/deliveries";
import { ApiError, type DeviceInfo, type Item } from "../api/types";
import { FileTree } from "../feed/FileTree";
import { ActionRow } from "../feed/ItemActions";
import { Expiry } from "../feed/ItemCard";
import { Receipts } from "../feed/Receipts";
import { baseName, fileUrl, INLINE_TYPES, itemName, safeHttpUrl, singleFile, typeParts } from "../feed/itemInfo";
import { useSeenOnOpen } from "../feed/useSeen";
import { BackIcon, CloseIcon, FileIcon } from "../ui/icons";

interface Props {
  id: string;
  /** The live devices, for "Send to…"; `null` until the first answer. */
  devices: DeviceInfo[] | null;
  /** The last request for the devices failed. */
  devicesError?: boolean;
  /** Asks for the devices again. */
  onRetryDevices?: () => void;
  thisDeviceId: string;
  /** Desktop: a 480 px panel over a dimmed page. Phone: the whole screen, with a back arrow. */
  wide: boolean;
  onClose: () => void;
  /** Called after the item was deleted from here. */
  onRemoved: (id: string) => void;
}

type State =
  | { status: "loading" }
  | { status: "ready"; item: Item }
  | { status: "missing" }
  | { status: "error"; message: string };

/**
 * One item in full (UI §8): its content, Details, Deliveries and every action. It always fetches
 * the item, so a folder of more than 50 entries is listed whole and an `#/item/<id>` address
 * opened directly works. Escape, the close button and the back arrow call `onClose`.
 */
export function Preview({ id, devices, devicesError, onRetryDevices, thisDeviceId, wide, onClose, onRemoved }: Props) {
  const [state, setState] = useState<State>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const titleId = useId();
  const closeRef = useRef<HTMLButtonElement>(null);
  // Whatever had focus when the preview opened (the card's name) gets it back on close.
  const [opener] = useState(() => document.activeElement as HTMLElement | null);
  const close = useEffectEvent(onClose);
  // A delete can finish after the preview has closed; navigating then would move the reader on
  // from wherever they went meanwhile.
  const shown = useRef(false);
  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
    };
  }, []);
  const removed = (removedId: string) => {
    if (shown.current) onRemoved(removedId);
  };

  useEffect(() => {
    let live = true;
    void (async () => {
      for (;;) {
        try {
          const item = await api<Item>(`/items/${id}`);
          if (live) setState({ status: "ready", item });
          return;
        } catch (e) {
          if (e instanceof SignedOutError) {
            await waitForSignIn();
            if (!live) return;
            continue;
          }
          if (!live) return;
          if (e instanceof ApiError && e.status === 404) setState({ status: "missing" });
          else setState({ status: "error", message: e instanceof ApiError ? e.message : "Can't reach the Drop server." });
          return;
        }
      }
    })();
    return () => {
      live = false;
    };
  }, [id, attempt]);

  useEffect(() => {
    closeRef.current?.focus();
    return () => opener?.focus();
  }, [opener]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  // Opened is acted on: an item for this device is marked seen, however the preview was opened.
  useSeenOnOpen(state.status === "ready" ? state.item : null);

  const changed = (item: Item) => setState({ status: "ready", item });

  const retry = () => {
    setState({ status: "loading" });
    setAttempt((n) => n + 1);
  };

  return (
    <div className="preview-layer">
      {wide && <div className="backdrop" data-testid="preview-backdrop" onClick={onClose} />}
      <section
        className={wide ? "preview preview-wide" : "preview"}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <header className="preview-head">
          {!wide && (
            <button type="button" className="icon-btn" aria-label="Back" ref={closeRef} onClick={onClose}>
              <BackIcon />
            </button>
          )}
          <h2 id={titleId} className="preview-title">
            {state.status === "ready" ? itemName(state.item) : "Item"}
          </h2>
          {wide && (
            <button type="button" className="icon-btn" aria-label="Close" ref={closeRef} onClick={onClose}>
              <CloseIcon />
            </button>
          )}
        </header>
        <div className="preview-body">
          {state.status === "loading" && <p className="muted">Loading…</p>}
          {state.status === "missing" && <p>This item is no longer in the feed.</p>}
          {state.status === "error" && (
            <>
              <p className="card-error" role="alert">
                {state.message}
              </p>
              <div>
                <button type="button" className="primary-btn" onClick={retry}>
                  Try again
                </button>
              </div>
            </>
          )}
          {state.status === "ready" && (
            <>
              <Content item={state.item} />
              <Details item={state.item} thisDeviceId={thisDeviceId} />
              <PreviewSection title="Deliveries">
                {state.item.deliveries.length === 0 ? (
                  <p className="preview-note">{FEED_ONLY}</p>
                ) : (
                  <Receipts item={state.item} devices={devices} onChanged={changed} all renames />
                )}
              </PreviewSection>
              {error && (
                <p className="card-error" role="alert">
                  {error}
                </p>
              )}
              <ActionRow
                item={state.item}
                place="preview"
                wide={wide}
                devices={devices}
                devicesError={devicesError}
                onRetryDevices={onRetryDevices}
                onChanged={changed}
                onRemoved={removed}
                onError={setError}
              />
            </>
          )}
        </div>
      </section>
    </div>
  );
}

function Content({ item }: { item: Item }) {
  if (item.kind === "text") return <p className="preview-text">{item.text ?? ""}</p>;
  if (item.kind === "link") {
    const text = item.text ?? "";
    const href = safeHttpUrl(text);
    return href ? (
      <a className="preview-text preview-link" href={href} target="_blank" rel="noopener noreferrer">
        {text}
      </a>
    ) : (
      <p className="preview-text">{text}</p>
    );
  }
  const entry = singleFile(item);
  if (!entry) return item.entries ? <FileTree item={item} entries={item.entries} /> : null;

  const src = fileUrl(item, entry.idx);
  const mime = entry.mime ?? "";
  if (INLINE_TYPES.has(mime)) {
    if (mime.startsWith("image/")) {
      return <img className="preview-media" data-testid="preview-media" src={src} alt={baseName(entry.path)} />;
    }
    if (mime.startsWith("audio/")) {
      return <audio className="preview-media" data-testid="preview-media" src={src} controls preload="metadata" />;
    }
    return <video className="preview-media" data-testid="preview-media" src={src} controls playsInline preload="metadata" />;
  }
  return (
    <div className="preview-other">
      <span className="tile" aria-hidden="true">
        <FileIcon />
      </span>
      <p>Pictures, audio and video are shown here. Other types are download-only.</p>
    </div>
  );
}

function Details({ item, thisDeviceId }: { item: Item; thisDeviceId: string }) {
  const named = item.kind !== "text" && item.kind !== "link";
  const sender = item.sender;
  return (
    <PreviewSection title="Details">
      <dl className="details">
        {named && (
          <>
            <dt>Name</dt>
            <dd>{itemName(item)}</dd>
          </>
        )}
        <dt>From</dt>
        <dd>{sender ? (sender.id === thisDeviceId ? `${sender.name} (this device)` : sender.name) : "Unknown device"}</dd>
        <dt>Type and size</dt>
        <dd>{typeParts(item).join(" · ")}</dd>
        <dt>Expiry</dt>
        <dd>
          <Expiry item={item} />
        </dd>
      </dl>
    </PreviewSection>
  );
}

function PreviewSection({ title, children }: { title: string; children: ReactNode }) {
  const headingId = useId();
  return (
    <section className="preview-section" aria-labelledby={headingId}>
      <h3 id={headingId} className="section-label">
        {title}
      </h3>
      {children}
    </section>
  );
}
