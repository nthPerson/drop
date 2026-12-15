import {
  useEffect,
  useEffectEvent,
  useLayoutEffect,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { ACTION_TIMEOUT_MS, api, lostAnswer, SignedOutError } from "../api/client";
import { ApiError, type DeviceInfo, type Item, type ServerLimits } from "../api/types";
import { sendEntries } from "../api/uploader";
import {
  checkGroup,
  displayPath,
  entriesFromDataTransfer,
  entriesFromFileList,
  groupSelection,
  skipDefaults,
  type PendingEntry,
  type SelectionGroup,
} from "../lib/folder";
import { formatBytes } from "../lib/format";
import {
  deliverBody,
  deliverErrorText,
  DROP_UNREADABLE,
  dropText,
  loadTarget,
  pendingToText,
  revalidate,
  saveTarget,
  targetGoneText,
  targetLabel,
  targetLine,
  type Target,
} from "../picker/target";
import { ignoreRepeatedPress, ToPicker } from "../picker/ToPicker";
import { sendOutcome, type SendOutcome } from "../share/outbox";
import { ChevronDownIcon } from "../ui/icons";
import { dragKind, type ComposerApi } from "./ComposerContext";
import { PendingCard } from "./PendingCard";
import { Skipped } from "./Skipped";

/** At most about ten progress updates a second, however many chunks and files report. */
const PROGRESS_INTERVAL_MS = 100;

interface Props {
  limits: ServerLimits;
  /** Uploads pause while signed out; their cards say so. */
  signedOut: boolean;
  /** Called with the server's copy of every item sent from here. */
  onSent: (item: Item) => void;
  /** Called when files arrive (picked, dropped anywhere on the window or pasted), before they are sent. */
  onFiles?: () => void;
  /** The live devices, for the "To:" picker and to check the kept choice; `null` until the first answer. */
  devices?: DeviceInfo[] | null;
  /** The last request for the devices failed. */
  devicesError?: boolean;
  /** Asks for the devices again. */
  onRetryDevices?: () => void;
  /** The desktop layout: the line beside "To:" and the picker as a popover. */
  wide?: boolean;
  /** Filled with the composer's `ComposerApi` while it is mounted (`useComposerBridge`). */
  handle?: RefObject<ComposerApi | null>;
}

const FEED: Target = { kind: "feed" };

interface Pending {
  key: number;
  name: string;
  /** `pendingToText` of where it goes. */
  to: string | null;
  total: number;
  sent: number;
  error: string | null;
  skipped: string[];
  controller: AbortController;
}

/** A send that finished with things left out: says what, until dismissed. */
interface Notice {
  key: number;
  name: string;
  skipped: string[];
}

function describe(e: unknown): string {
  return e instanceof ApiError ? e.message : "Can't reach the Drop server.";
}

/** Why sending to `to` failed: M1's words for the feed, `deliveryErrorText`'s for a machine. */
function failure(e: unknown, to: Target): string {
  return to.kind === "feed" ? describe(e) : deliverErrorText(e, to);
}

function pendingName({ kind, entries, emptyDirs, skipped }: SelectionGroup): string {
  if (kind === "file") return entries[0].file.name;
  if (kind === "files") return `${entries.length} files`;
  return (entries[0]?.path ?? emptyDirs[0] ?? skipped[0]).split("/")[0];
}

/** Why a group is not sent at all, or null: nothing left after skipping, a path the server would
 * refuse, or over the item size limit. */
function refusal(group: SelectionGroup, limits: ServerLimits): string | null {
  if (group.entries.length === 0 && group.emptyDirs.length === 0) {
    const where = group.kind === "dir" ? ` in "${displayPath(pendingName(group))}"` : "";
    return `Nothing to send${where}: ${group.skipped.length} skipped.`;
  }
  const problem = checkGroup(group, limits);
  if (problem) return problem;
  if (group.entries.reduce((sum, x) => sum + x.file.size, 0) > limits.max_item_bytes) {
    return `That's over the ${formatBytes(limits.max_item_bytes)} limit.`;
  }
  return null;
}

/**
 * All cancelled: cancelled. None sent nor to try again: refused. Any to try again: retry (a share is
 * then sent again whole). Else sent.
 */
function overall(outcomes: SendOutcome[]): SendOutcome {
  if (outcomes.every((o) => o === "cancelled")) return "cancelled";
  if (outcomes.every((o) => o === "refused" || o === "cancelled")) return "refused";
  return outcomes.includes("retry") ? "retry" : "sent";
}

/** Coarse pointers are phones and tablets, where folder picking is not offered. */
function canPickFolder(): boolean {
  return typeof window.matchMedia !== "function" || !window.matchMedia("(pointer: coarse)").matches;
}

export function Composer({
  limits,
  signedOut,
  onSent,
  onFiles,
  devices = null,
  devicesError,
  onRetryDevices,
  wide = true,
  handle,
}: Props) {
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  // Set at once, before the re-render that shows `sending`: a second press in the same frame sees it.
  const inFlight = useRef(false);
  const [target, setTargetState] = useState<Target>(FEED);
  // Storage is read once, for the first device list; from then on the choice is this page's.
  const loaded = useRef(false);
  // The choice went away and the composer fell back to the feed: said once, until the next pick or send.
  const [gone, setGone] = useState<string | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const toRef = useRef<HTMLButtonElement>(null);
  const refocusTo = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending[]>([]);
  const [notices, setNotices] = useState<Notice[]>([]);
  const [menuOpen, setMenuOpen] = useState(false);
  // Files are dragged over the window: a strip above the composer on the feed, where the composer
  // shows (UI §5.3); the window overlay on a view that hides it.
  const [dragging, setDragging] = useState<"strip" | "overlay" | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const [folderPicker] = useState(canPickFolder);

  const nextKey = useRef(0);
  const menuRef = useRef<HTMLDivElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const photoInput = useRef<HTMLInputElement>(null);

  const update = (key: number, patch: Partial<Pending>) =>
    setPending((list) => list.map((x) => (x.key === key ? { ...x, ...patch } : x)));

  // The choice changes only by an action in this tab. The kept one is read once, when the first
  // device list comes (until then the button says Feed, which is where a send made then goes); a
  // later list is checked against the choice in memory, never against storage, which another tab
  // may have written. A machine or folder that is gone falls back to the feed, and says so.
  const onDevices = useEffectEvent((list: DeviceInfo[]) => {
    if (!loaded.current) {
      loaded.current = true;
      setTargetState(loadTarget(list));
      return;
    }
    const next = revalidate(target, list);
    if (next === null) {
      setTargetState(FEED);
      setGone(targetGoneText(target));
    } else if (next.kind === "machine" && target.kind === "machine" && next.name !== target.name) {
      setTargetState(next);
    }
  });
  useEffect(() => {
    if (devices !== null) onDevices(devices);
  }, [devices]);

  // Kept for the next page as well, if storage takes it; this page's choice does not depend on that.
  const choose = (t: Target) => {
    loaded.current = true;
    setTargetState(t);
    setGone(null);
    saveTarget(t);
  };

  // When the picker closes and the focus went with it, it comes back to the "To:" button.
  useEffect(() => {
    if (pickerOpen || !refocusTo.current) return;
    refocusTo.current = false;
    const active = document.activeElement;
    if (active === null || active === document.body) toRef.current?.focus();
  }, [pickerOpen]);

  const closePicker = () => {
    refocusTo.current = true;
    setPickerOpen(false);
  };

  /**
   * Sends a selection as one item per top-level folder plus one for the loose files, leaving out
   * what the skip list names, each to `to`. A group the server would refuse is not sent; the first
   * refusal shows. Settles with how the whole selection ended (`sendFiles`).
   */
  function start(to: Target, picked: PendingEntry[], emptyDirs: string[], walkSkipped: string[] = []): Promise<SendOutcome> {
    const { entries, skipped } = skipDefaults(picked);
    const groups = groupSelection(entries, emptyDirs, [...walkSkipped, ...skipped]);
    if (groups.length === 0) return Promise.resolve("refused");
    onFiles?.();
    setGone(null);
    const refusals = groups.map((g) => refusal(g, limits));
    setError(refusals.find((r) => r !== null) ?? null);
    return Promise.all(groups.map((group, i) => (refusals[i] === null ? send(group, to) : ("refused" as const)))).then(overall);
  }

  function send(group: SelectionGroup, to: Target): Promise<SendOutcome> {
    const total = group.entries.reduce((sum, x) => sum + x.file.size, 0);
    const key = nextKey.current++;
    const controller = new AbortController();
    const name = pendingName(group);
    setPending((list) => [
      ...list,
      { key, name, to: pendingToText(to), total, sent: 0, error: null, skipped: group.skipped, controller },
    ]);

    let latest = 0;
    let lastShown = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const showProgress = () => {
      timer = undefined;
      lastShown = Date.now();
      update(key, { sent: latest });
    };
    const onProgress = (sent: number) => {
      latest = sent;
      if (timer === undefined) timer = setTimeout(showProgress, Math.max(0, lastShown + PROGRESS_INTERVAL_MS - Date.now()));
    };

    return sendEntries(group.entries, group.kind, {
      chunkBytes: limits.chunk_bytes,
      signal: controller.signal,
      emptyDirs: group.emptyDirs,
      deliver: deliverBody(to),
      onProgress,
    })
      .then(
        (item): SendOutcome => {
          setPending((list) => list.filter((x) => x.key !== key));
          if (group.skipped.length > 0) setNotices((list) => [...list, { key, name, skipped: group.skipped }]);
          onSent(item);
          return "sent";
        },
        (e: unknown): SendOutcome => {
          // A cancelled upload is already gone from the list and reports nothing; the owner chose
          // not to send it.
          if (controller.signal.aborted) return "cancelled";
          update(key, { error: failure(e, to) });
          return sendOutcome(e);
        },
      )
      .finally(() => clearTimeout(timer));
  }

  function cancel(key: number) {
    pending.find((x) => x.key === key)?.controller.abort();
    setPending((list) => list.filter((x) => x.key !== key));
  }

  /**
   * One request per press, as the other posting buttons: `inFlight` refuses a second one until the
   * first has answered, and one that never answers is given up after `ACTION_TIMEOUT_MS`.
   */
  async function sendText() {
    if (inFlight.current || !text.trim()) return;
    inFlight.current = true;
    setSending(true);
    setError(null);
    setGone(null);
    const to = target;
    const deliver = deliverBody(to);
    try {
      const item = await api<Item>("/items", {
        method: "POST",
        body: { kind: "text", text, ...(deliver !== null ? { deliver } : {}) },
        timeoutMs: ACTION_TIMEOUT_MS,
      });
      setText("");
      onSent(item);
    } catch (e) {
      // Signed out: the text stays in the field and the banner explains. With `deliver`, a lost
      // answer may have created the item and its delivery (`lostAnswer`).
      if (!(e instanceof SignedOutError)) setError(deliverErrorText(deliver !== null ? lostAnswer(e) : e, to));
    } finally {
      inFlight.current = false;
      setSending(false);
    }
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // Safari commits an input-method composition with an Enter whose `isComposing` is false.
    if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return;
    e.preventDefault();
    // A held Enter repeats its keydown: only the first press sends.
    if (e.repeat) return;
    void sendText();
  };

  const onPicked = (e: ChangeEvent<HTMLInputElement>) => {
    const input = e.currentTarget;
    if (input.files) void start(target, entriesFromFileList(input.files), []);
    input.value = ""; // so picking the same file again fires `change`
  };

  const pick = (input: HTMLInputElement | null) => {
    setMenuOpen(false);
    input?.click();
  };

  const onPaste = useEffectEvent((e: ClipboardEvent) => {
    const files = e.clipboardData?.files;
    if (!files || files.length === 0) return;
    e.preventDefault();
    void start(target, entriesFromFileList(files), []);
  });

  /** The files and folders of a drop, sent to `to`; read from `dt` before the drop event ends. */
  function receive(dt: DataTransfer, to: Target) {
    const items = Array.from(dt.items);
    if (items.length > 0 && typeof items[0].webkitGetAsEntry === "function") {
      entriesFromDataTransfer(dt.items).then(
        ({ entries, emptyDirs, skipped }) => start(to, entries, emptyDirs, skipped),
        () => setError(DROP_UNREADABLE),
      );
    } else {
      void start(to, entriesFromFileList(dt.files), []);
    }
  }

  const onDropped = useEffectEvent((dt: DataTransfer) => receive(dt, target));

  // The rest of the shell reaches the composer through `handle`; after every render, so it always
  // calls the current `receive` and `choose`.
  useLayoutEffect(() => {
    if (!handle) return;
    handle.current = {
      sendDropped: receive,
      setTarget: choose,
      sendFiles: (files, to) => start(to, entriesFromFileList(files), []),
    };
    return () => {
      handle.current = null;
    };
  });

  // The window listeners are layout effects: they are in place in the very commit that shows the
  // composer, so a file dropped at once is never left to the browser to open.
  useLayoutEffect(() => {
    const paste = (e: ClipboardEvent) => onPaste(e);
    window.addEventListener("paste", paste);
    return () => window.removeEventListener("paste", paste);
  }, []);

  // The whole window is a drop zone for files and folders; a card dragged from the feed is not files.
  useLayoutEffect(() => {
    let depth = 0;
    const hasFiles = (e: DragEvent) => dragKind(e.dataTransfer) === "files";
    const enter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth += 1;
      setDragging(rootRef.current?.closest("[hidden]") ? "overlay" : "strip");
    };
    const over = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    };
    const leave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) setDragging(null);
    };
    // Any drop ends the drag, also one a machine row took for itself and stopped there: this runs
    // first, on the way down.
    const ended = () => {
      depth = 0;
      setDragging(null);
    };
    const drop = (e: DragEvent) => {
      if (!hasFiles(e) || !e.dataTransfer) return;
      e.preventDefault();
      onDropped(e.dataTransfer);
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragover", over);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", ended, true);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragover", over);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", ended, true);
      window.removeEventListener("drop", drop);
    };
  }, []);

  // Close the "+" menu on a click outside it or on Escape.
  useEffect(() => {
    if (!menuOpen) return;
    const down = (e: PointerEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setMenuOpen(false);
    };
    const key = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") setMenuOpen(false);
    };
    document.addEventListener("pointerdown", down);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("pointerdown", down);
      document.removeEventListener("keydown", key);
    };
  }, [menuOpen]);

  return (
    <div className="composer" ref={rootRef}>
      {pending.length > 0 && (
        <div className="pending-list">
          {pending.map((p) => (
            <PendingCard
              key={p.key}
              name={p.name}
              to={p.to}
              sent={p.sent}
              total={p.total}
              paused={signedOut}
              error={p.error}
              skipped={p.skipped}
              onCancel={() => cancel(p.key)}
            />
          ))}
        </div>
      )}
      {notices.map((n) => (
        <div key={n.key} className="composer-notice" role="status">
          <div className="composer-notice-row">
            <span>Sent {n.name}</span>
            <button type="button" className="text-btn" onClick={() => setNotices((list) => list.filter((x) => x.key !== n.key))}>
              Dismiss
            </button>
          </div>
          <Skipped paths={n.skipped} />
        </div>
      ))}
      {error && (
        <p className="composer-error" role="alert">
          {error}
        </p>
      )}
      {/* Always there, so what it says is announced; empty, it takes no room. */}
      <p className="to-gone" role="status">
        {gone}
      </p>
      {dragging === "strip" && (
        <div className="drop-strip" aria-hidden="true">
          {dropText(target)}
        </div>
      )}
      {/* The "To:" row (UI §5.3); the popover opens above it, the composer being at the bottom. */}
      <div className="composer-to">
        <button
          type="button"
          className="text-btn to-btn"
          ref={toRef}
          aria-haspopup="dialog"
          aria-expanded={pickerOpen}
          onKeyDown={ignoreRepeatedPress}
          onClick={() => (pickerOpen ? closePicker() : setPickerOpen(true))}
        >
          {targetLabel(target)}
          <ChevronDownIcon />
        </button>
        {wide && <span className="to-line">{targetLine(target)}</span>}
        {pickerOpen && (
          <ToPicker
            title="Send to"
            includeFeed
            devices={devices}
            error={devicesError}
            onRetry={onRetryDevices}
            value={target}
            wide={wide}
            above
            onPick={(t) => {
              choose(t);
              closePicker();
            }}
            onClose={closePicker}
          />
        )}
      </div>
      <div className="composer-row">
        <div className="composer-menu" ref={menuRef}>
          <button
            type="button"
            className="icon-btn composer-plus"
            aria-label="Add files"
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen((open) => !open)}
          >
            +
          </button>
          {menuOpen && (
            <div className="menu" role="menu">
              <button type="button" role="menuitem" onClick={() => pick(photoInput.current)}>
                Photos
              </button>
              <button type="button" role="menuitem" onClick={() => pick(fileInput.current)}>
                Files
              </button>
              {folderPicker && (
                <button type="button" role="menuitem" onClick={() => pick(folderInput.current)}>
                  Folder
                </button>
              )}
            </div>
          )}
        </div>
        <textarea
          className="composer-text"
          rows={1}
          value={text}
          placeholder="Type, paste or drop anything…"
          aria-label="Message"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKeyDown}
        />
        {/* Busy or empty, but focusable still (`aria-disabled`): the focus is not lost while it sends. */}
        <button
          type="button"
          className="primary-btn"
          aria-disabled={sending || !text.trim() || undefined}
          onKeyDown={ignoreRepeatedPress}
          onClick={() => void sendText()}
        >
          Send
        </button>
      </div>
      <input ref={fileInput} type="file" multiple className="visually-hidden" tabIndex={-1} data-testid="file-input" onChange={onPicked} />
      <input
        ref={folderInput}
        type="file"
        webkitdirectory=""
        className="visually-hidden"
        tabIndex={-1}
        data-testid="folder-input"
        onChange={onPicked}
      />
      <input
        ref={photoInput}
        type="file"
        multiple
        accept="image/*,video/*"
        className="visually-hidden"
        tabIndex={-1}
        data-testid="photo-input"
        onChange={onPicked}
      />
      {/* On the body, so it shows over the views that hide the composer. */}
      {dragging === "overlay" &&
        createPortal(
          <div className="drop-overlay" aria-hidden="true">
            <span>{dropText(target)}</span>
          </div>,
          document.body,
        )}
    </div>
  );
}
