import { useCallback, useEffect, useId, useRef, useState } from "react";
import { SHARE_ADD, SHARE_ADDING, SHARE_DISCARD, SHARE_HEADING, SHARE_NOT_SENT } from "../api/deliveries";
import { formatBytes } from "../lib/format";
import type { OutboxStore, Share } from "./idb";
import { discardShare, sendShare, shareText, waitingShares, type Locks, type ShareSink } from "./outbox";

/** A share's text is cut to this many characters on its card (and clamped to a few lines). */
export const SHARE_CLIP_CHARS = 600;

const clip = (text: string) => (text.length > SHARE_CLIP_CHARS ? `${text.slice(0, SHARE_CLIP_CHARS)}…` : text);

interface Props {
  /** The outbox; a failure (no IndexedDB) shows nothing. */
  open: () => Promise<OutboxStore>;
  /** Where "Add to feed" sends: the feed (`feedSink`). */
  sink: ShareSink;
  /** `navigator.locks` unless given; `undefined` runs one at a time in this page. */
  locks?: Locks;
}

/**
 * Shares from other apps, waiting in the outbox, one card each, oldest first. Nothing in a share is
 * sent until the owner presses "Add to feed": any page can post a form to the share target, so the
 * tap is the gate. Everything from a share (text, names) is untrusted and shown only as text.
 */
export function ShareCards({ open, sink, ...rest }: Props) {
  const locks = "locks" in rest ? rest.locks : (navigator.locks as Locks | undefined);
  const [shares, setShares] = useState<Share[]>([]);
  const [states, setStates] = useState<Record<string, "busy" | "retry">>({});
  // Set at once, before the re-render: a second press in the same frame sees it.
  const busy = useRef(new Set<string>());
  const store = useRef<OutboxStore | null>(null);

  const refresh = useCallback(async () => {
    try {
      store.current = await open();
      setShares(await waitingShares(store.current, sink.toast, locks));
    } catch {
      // No outbox: nothing can have been shared.
    }
  }, [open, sink, locks]);

  useEffect(() => {
    void refresh();
    const onVisible = () => {
      if (document.visibilityState === "visible") void refresh();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [refresh]);

  const setState = (id: string, state: "busy" | "retry" | null) =>
    setStates((all) => {
      const next = { ...all };
      if (state === null) delete next[id];
      else next[id] = state;
      return next;
    });
  const drop = (id: string) => {
    setState(id, null);
    setShares((list) => list.filter((s) => s.id !== id));
  };

  const add = async (id: string) => {
    const outbox = store.current;
    if (!outbox || busy.current.has(id)) return;
    busy.current.add(id);
    setState(id, "busy");
    let result: Awaited<ReturnType<typeof sendShare>>;
    try {
      result = await sendShare(outbox, id, sink, locks);
    } catch {
      result = "retry";
    }
    busy.current.delete(id);
    if (result === "retry") {
      setState(id, "retry");
      void refresh(); // its text may have gone already
    } else {
      drop(id);
    }
  };

  const discard = async (id: string) => {
    const outbox = store.current;
    if (!outbox || busy.current.has(id)) return;
    try {
      await discardShare(outbox, id);
      drop(id);
    } catch {
      void refresh();
    }
  };

  if (shares.length === 0) return null;
  return (
    <div className="share-cards">
      {shares.map((share) => (
        <ShareCard
          key={share.id}
          share={share}
          state={states[share.id] ?? null}
          onAdd={() => void add(share.id)}
          onDiscard={() => void discard(share.id)}
        />
      ))}
    </div>
  );
}

interface CardProps {
  share: Share;
  state: "busy" | "retry" | null;
  onAdd: () => void;
  onDiscard: () => void;
}

function ShareCard({ share, state, onAdd, onDiscard }: CardProps) {
  const headingId = useId();
  const text = shareText(share);
  const files = share.files ?? [];
  const busy = state === "busy";
  return (
    <section className="share-card" aria-labelledby={headingId}>
      <h2 id={headingId} className="share-card-title">
        {SHARE_HEADING}
      </h2>
      {text !== null && <p className="share-card-text">{clip(text)}</p>}
      {files.length > 0 && (
        <ul className="share-card-files">
          {files.map((file, i) => (
            <li key={i}>
              <span className="share-card-name">{file.name}</span>{" "}
              <span className="share-card-size">{formatBytes(file.size)}</span>
            </li>
          ))}
        </ul>
      )}
      {/* Always there, so what it says is announced. */}
      <p className="share-card-status" role="status">
        {busy ? SHARE_ADDING : state === "retry" ? SHARE_NOT_SENT : ""}
      </p>
      <div className="share-card-actions">
        <button type="button" className="primary-btn" aria-disabled={busy || undefined} onClick={onAdd}>
          {SHARE_ADD}
        </button>
        <button type="button" className="text-btn" aria-disabled={busy || undefined} onClick={onDiscard}>
          {SHARE_DISCARD}
        </button>
      </div>
    </section>
  );
}
