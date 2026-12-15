import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { api, SignedOutError } from "../api/client";
import { ApiError, type Item } from "../api/types";
import { CheckIcon, MoreIcon, TrashIcon } from "../ui/icons";
import { showToast } from "../ui/Toast";
import { downloadUrl, safeHttpUrl, singleFile, zipUrl } from "./itemInfo";

const COPIED_MS = 1500;

/** Copy, with "Copied" beside it, or (on a phone card) in the toast above the composer. */
export function CopyButton({ text, className, toast }: { text: string; className: string; toast: boolean }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), COPIED_MS);
    return () => clearTimeout(t);
  }, [copied]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      if (toast) showToast("Copied");
      else setCopied(true);
    } catch {
      // Clipboard access denied (insecure context or no permission): nothing to report.
    }
  };

  return (
    <>
      <button type="button" className={className} onClick={() => void copy()}>
        Copy
      </button>
      {!toast && (
        <span className="copy-status" role="status">
          {copied && (
            <>
              <CheckIcon />
              Copied
            </>
          )}
        </span>
      )}
    </>
  );
}

interface Props {
  item: Item;
  /** A card's action row, or the preview's (first action main, Delete on every layout). */
  place: "card" | "preview";
  wide: boolean;
  /** Opens the preview: the phone card's "More actions". */
  onOpen?: (id: string) => void;
  /** A card's "Show files" for a folder or several files. `shown` is left out when it opens the preview instead. */
  files?: { shown?: boolean; controls?: string; onToggle: () => void };
  /** Ends the row (the expiry on a phone card). */
  trailing?: ReactNode;
  onRemoved?: (id: string) => void;
  /** Reports why an action failed, or `null` when a new attempt starts. */
  onError: (message: string | null) => void;
}

/**
 * The actions for an item (UI §5.2). Delete asks in place: the row becomes the question with
 * Cancel and Delete, and focus moves between the two rows so the keyboard keeps its place.
 */
export function ActionRow({ item, place, wide, onOpen, files, trailing, onRemoved, onError }: Props) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const questionId = useId();
  const deleteRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const refocus = useRef<"cancel" | "delete" | null>(null);

  useEffect(() => {
    if (refocus.current === "cancel") cancelRef.current?.focus();
    if (refocus.current === "delete") deleteRef.current?.focus();
    refocus.current = null;
  }, [asking]);

  const ask = (yes: boolean) => {
    refocus.current = yes ? "cancel" : "delete";
    setAsking(yes);
  };

  const remove = async () => {
    setBusy(true);
    onError(null);
    try {
      await api<void>(`/items/${item.id}`, { method: "DELETE" });
      onRemoved?.(item.id);
    } catch (e) {
      // A signed-out error is shown by the app-wide banner instead.
      if (e instanceof ApiError) onError(`Couldn't delete: ${e.message}`);
      else if (!(e instanceof SignedOutError)) onError("Couldn't delete.");
      ask(false);
    } finally {
      setBusy(false);
    }
  };

  if (asking) {
    return (
      <div className="action-row confirm-row" role="group" aria-labelledby={questionId} data-testid="delete-confirm">
        <span id={questionId} className="confirm-question">
          Delete this item for every device?
        </span>
        <span className="confirm-buttons">
          <button type="button" className="text-btn" ref={cancelRef} disabled={busy} onClick={() => ask(false)}>
            Cancel
          </button>
          <button type="button" className="text-btn danger" disabled={busy} onClick={() => void remove()}>
            <TrashIcon />
            Delete
          </button>
        </span>
      </div>
    );
  }

  const preview = place === "preview";
  const actions: ((className: string) => ReactNode)[] = [];
  const entry = singleFile(item);
  if (item.kind === "text" || item.kind === "link") {
    const text = item.text ?? "";
    actions.push((c) => <CopyButton key="copy" text={text} className={c} toast={!preview && !wide} />);
    const href = item.kind === "link" ? safeHttpUrl(text) : null;
    if (href && (wide || preview)) {
      actions.push((c) => (
        <a key="open" className={c} href={href} target="_blank" rel="noopener noreferrer">
          Open link
        </a>
      ));
    }
  } else if (entry) {
    actions.push((c) => (
      <a key="download" className={c} href={downloadUrl(item, entry.idx)} download>
        {wide ? "Download" : "Save"}
      </a>
    ));
  } else {
    if (!preview && files) {
      actions.push((c) => (
        <button
          key="show"
          type="button"
          className={c}
          aria-expanded={files.shown}
          aria-controls={files.shown ? files.controls : undefined}
          onClick={files.onToggle}
        >
          Show files
        </button>
      ));
    }
    if (wide || preview) {
      actions.push((c) => (
        <a key="zip" className={c} href={zipUrl(item)} download>
          Download .zip
        </a>
      ));
    }
  }

  return (
    <div className="action-row" data-testid={preview ? "preview-actions" : "card-actions"}>
      {actions.map((render, i) => render(preview && i === 0 ? "primary-btn" : "text-btn"))}
      {preview || wide ? (
        <button type="button" className="text-btn danger action-end" ref={deleteRef} onClick={() => ask(true)}>
          <TrashIcon />
          Delete
        </button>
      ) : (
        <button type="button" className="icon-btn" aria-label="More actions" onClick={() => onOpen?.(item.id)}>
          <MoreIcon />
        </button>
      )}
      {trailing}
    </div>
  );
}
