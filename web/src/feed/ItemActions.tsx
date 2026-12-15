import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode, type Ref } from "react";
import { ACTION_TIMEOUT_MS, api } from "../api/client";
import { deleteErrorText, saveFailedText } from "../api/deliveries";
import type { Delivery, DeviceInfo, Entry, Item } from "../api/types";
import { canShareFiles, fetchAsFile } from "../lib/shareFile";
import { thisBrowser } from "../lib/userAgent";
import { deliverBody, deliverErrorText, type Target } from "../picker/target";
import { ignoreRepeatedPress, ToPicker } from "../picker/ToPicker";
import { CheckIcon, MoreIcon, TrashIcon } from "../ui/icons";
import { showToast } from "../ui/Toast";
import { baseName, downloadUrl, safeHttpUrl, singleFile, zipUrl } from "./itemInfo";

/** How long "Copied" shows after a copy. */
export const COPIED_MS = 1500;

/**
 * Copy, with "Copied" beside it, or (on a phone card) in the toast above the composer. `onError`
 * hears of a copy the browser refused (an insecure context, no permission); without it nothing is
 * said. `buttonRef` reaches the button, to give it focus. `text` may be a function, for a secret
 * kept in memory and never put in the page: it is read inside the press, so the copy is too.
 */
export function CopyButton({
  text,
  label = "Copy",
  className,
  toast,
  onError,
  buttonRef,
  describedBy,
}: {
  text: string | (() => string);
  /** The button's words; "Copy" unless the page has several. */
  label?: string;
  className: string;
  toast: boolean;
  onError?: () => void;
  buttonRef?: Ref<HTMLButtonElement>;
  /** The id of a note a screen reader reads after the button's name (`aria-describedby`). */
  describedBy?: string;
}) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), COPIED_MS);
    return () => clearTimeout(t);
  }, [copied]);

  const copy = async () => {
    try {
      // Called before anything is awaited: a browser allows the copy only inside the press.
      await navigator.clipboard.writeText(typeof text === "function" ? text() : text);
      if (toast) showToast("Copied");
      else setCopied(true);
    } catch {
      // Clipboard access denied (insecure context or no permission): only a caller that asks hears of it.
      onError?.();
    }
  };

  return (
    <>
      <button
        type="button"
        className={className}
        ref={buttonRef}
        aria-describedby={describedBy}
        onClick={() => void copy()}
      >
        {label}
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
  /** The live devices, for "Send to…"; `null` until the first answer. */
  devices: DeviceInfo[] | null;
  /** The last request for the devices failed. */
  devicesError?: boolean;
  /** Asks for the devices again. */
  onRetryDevices?: () => void;
  /** Called with the server's copy after the item was sent to a machine. */
  onChanged?: (item: Item) => void;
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
export function ActionRow({
  item,
  place,
  wide,
  devices,
  devicesError,
  onRetryDevices,
  onChanged,
  onOpen,
  files,
  trailing,
  onRemoved,
  onError,
}: Props) {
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

  // One DELETE per press: set at once, before the re-render that shows `busy`.
  const inFlight = useRef(false);
  const remove = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    onError(null);
    try {
      await api<void>(`/items/${item.id}`, { method: "DELETE", timeoutMs: ACTION_TIMEOUT_MS });
      onRemoved?.(item.id);
    } catch (e) {
      const text = deleteErrorText(e);
      if (text !== null) onError(text);
      ask(false);
    } finally {
      inFlight.current = false;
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
          {/* Busy while the DELETE is in flight, but focusable still (`aria-disabled`). */}
          <button
            type="button"
            className="text-btn"
            ref={cancelRef}
            aria-disabled={busy || undefined}
            onKeyDown={ignoreRepeatedPress}
            onClick={() => {
              if (!inFlight.current) ask(false);
            }}
          >
            Cancel
          </button>
          <button
            type="button"
            className="text-btn danger"
            aria-disabled={busy || undefined}
            onKeyDown={ignoreRepeatedPress}
            onClick={() => void remove()}
          >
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
    // The share sheet on iPhone and iPad only; everywhere else Save is the download link.
    if (!wide && thisBrowser().saveMode === "share" && canShareFiles()) {
      actions.push((c) => <ShareSave key="download" item={item} entry={entry} className={c} onError={onError} />);
    } else {
      actions.push((c) => (
        <a key="download" className={c} href={downloadUrl(item, entry.idx)} download>
          {wide ? "Download" : "Save"}
        </a>
      ));
    }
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
      <SendTo
        item={item}
        devices={devices}
        devicesError={devicesError}
        onRetryDevices={onRetryDevices}
        wide={wide}
        onChanged={onChanged}
        onError={onError}
      />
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

const isDomError = (e: unknown, name: string) => e instanceof DOMException && e.name === name;

/** Refusals of the share sheet (the owner's own cancel aside) after which Save is the download link. */
const SHARE_REFUSALS = 2;

/**
 * Save on an iPhone or iPad where the browser can share files: the file goes to the system share
 * sheet (Save to Files, Photos, another app). The first press fetches it and shares at once; when
 * the fetch took the tap's permission (`NotAllowedError`) the button becomes "Share <name>", holding
 * the file, and the next press shares it. Closing the sheet (`AbortError`) changes nothing. A file
 * the browser will not share (`canShare` says no once it is fetched), or a second refusal, turns the
 * button into the ordinary download link, so Save always ends in a saved file.
 */
function ShareSave({
  item,
  entry,
  className,
  onError,
}: {
  item: Item;
  entry: Entry;
  className: string;
  onError: (message: string | null) => void;
}) {
  const [held, setHeld] = useState<File | null>(null);
  const [asLink, setAsLink] = useState(false);
  const refusals = useRef(0);
  const inFlight = useRef(false);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const linkRef = useRef<HTMLAnchorElement>(null);
  const focusLink = useRef(false);
  const name = baseName(entry.path);

  useLayoutEffect(() => {
    if (!asLink || !focusLink.current) return;
    focusLink.current = false;
    linkRef.current?.focus();
  }, [asLink]);

  const toLink = () => {
    focusLink.current = document.activeElement === buttonRef.current;
    setHeld(null);
    setAsLink(true);
  };

  const sharable = (file: File) => {
    try {
      return navigator.canShare({ files: [file] });
    } catch {
      return false;
    }
  };

  // `navigator.share` is called before this function's first await: inside the press, when held.
  const share = async (file: File) => {
    try {
      await navigator.share({ files: [file] });
      refusals.current = 0;
      setHeld(null);
    } catch (e) {
      if (isDomError(e, "AbortError")) return;
      if (++refusals.current >= SHARE_REFUSALS) toLink();
      else if (isDomError(e, "NotAllowedError")) setHeld(file);
      else onError(saveFailedText(name));
    }
  };

  const press = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    onError(null);
    try {
      if (held) {
        await share(held);
        return;
      }
      let file: File;
      try {
        file = await fetchAsFile(item, entry);
      } catch {
        onError(saveFailedText(name));
        return;
      }
      if (sharable(file)) await share(file);
      else toLink();
    } finally {
      inFlight.current = false;
    }
  };

  if (asLink) {
    return (
      <a key="link" ref={linkRef} className={className} href={downloadUrl(item, entry.idx)} download>
        Save
      </a>
    );
  }
  return (
    <button key="share" ref={buttonRef} type="button" className={className} onKeyDown={ignoreRepeatedPress} onClick={() => void press()}>
      {held ? `Share ${name}` : "Save"}
    </button>
  );
}

interface SendToProps {
  item: Item;
  devices: DeviceInfo[] | null;
  devicesError?: boolean;
  onRetryDevices?: () => void;
  wide: boolean;
  onChanged?: (item: Item) => void;
  onError: (message: string | null) => void;
}

/**
 * "Send to…" (UI §5.3): the picker titled "Send this item to", without the Feed row; a choice posts
 * `POST /items/{id}/deliveries` and passes on the item the server returns, whose receipts then
 * show the new delivery. One request per pick: while it is in flight the button reads "Sending…",
 * is `aria-disabled` (it keeps focus) and opens nothing, and a held key never presses it again; a
 * request that never answers is given up after `ACTION_TIMEOUT_MS`. When the picker closes and
 * focus went with it, focus comes back to the button.
 */
function SendTo({ item, devices, devicesError, onRetryDevices, wide, onChanged, onError }: SendToProps) {
  const [open, setOpen] = useState(false);
  const [sending, setSending] = useState(false);
  // Set at once, before the re-render that shows `sending`: a second press in the same frame sees it.
  const inFlight = useRef(false);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const refocus = useRef(false);

  useEffect(() => {
    if (open || !refocus.current) return;
    refocus.current = false;
    const active = document.activeElement;
    if (active === null || active === document.body) buttonRef.current?.focus();
  }, [open]);

  const close = () => {
    refocus.current = true;
    setOpen(false);
  };

  const send = async (to: Target) => {
    close();
    if (inFlight.current) return;
    inFlight.current = true;
    setSending(true);
    onError(null);
    try {
      const sent = await api<{ delivery: Delivery; item: Item }>(`/items/${item.id}/deliveries`, {
        method: "POST",
        body: deliverBody(to),
        timeoutMs: ACTION_TIMEOUT_MS,
      });
      onChanged?.(sent.item);
    } catch (e) {
      onError(deliverErrorText(e, to));
    } finally {
      inFlight.current = false;
      setSending(false);
    }
  };

  const toggle = () => {
    if (open) close();
    else if (!inFlight.current) setOpen(true);
  };

  // The span holds the button and the popover, so a press on the button is not a press outside.
  return (
    <span className="send-to">
      <button
        type="button"
        className="text-btn"
        ref={buttonRef}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-disabled={sending || undefined}
        onKeyDown={ignoreRepeatedPress}
        onClick={toggle}
      >
        {sending ? "Sending…" : "Send to…"}
      </button>
      {open && (
        <ToPicker
          title="Send this item to"
          includeFeed={false}
          devices={devices}
          error={devicesError}
          onRetry={onRetryDevices}
          value={null}
          wide={wide}
          onPick={(to) => void send(to)}
          onClose={close}
        />
      )}
    </span>
  );
}
