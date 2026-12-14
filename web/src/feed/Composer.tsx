import { useEffect, useEffectEvent, useRef, useState, type ChangeEvent, type KeyboardEvent } from "react";
import { api, SignedOutError } from "../api/client";
import { ApiError, type Item, type ServerLimits } from "../api/types";
import { sendEntries } from "../api/uploader";
import { entriesFromDataTransfer, entriesFromFileList, kindFor, type PendingEntry } from "../lib/folder";
import { formatBytes } from "../lib/format";
import { PendingCard } from "./PendingCard";

interface Props {
  limits: ServerLimits;
  /** Uploads pause while signed out; their cards say so. */
  signedOut: boolean;
  /** Called with the server's copy of every item sent from here. */
  onSent: (item: Item) => void;
}

interface Pending {
  key: number;
  name: string;
  total: number;
  sent: number;
  error: string | null;
  controller: AbortController;
}

function describe(e: unknown): string {
  return e instanceof ApiError ? e.message : "Can't reach the Drop server.";
}

function pendingName(entries: PendingEntry[], emptyDirs: string[]): string {
  const kind = kindFor(entries, emptyDirs);
  if (kind === "file") return entries[0].file.name;
  if (kind === "files") return `${entries.length} files`;
  return (entries[0]?.path ?? emptyDirs[0]).split("/")[0];
}

/** Coarse pointers are phones and tablets, where folder picking is not offered. */
function canPickFolder(): boolean {
  return typeof window.matchMedia !== "function" || !window.matchMedia("(pointer: coarse)").matches;
}

export function Composer({ limits, signedOut, onSent }: Props) {
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<Pending[]>([]);
  const [menuOpen, setMenuOpen] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [folderPicker] = useState(canPickFolder);

  const nextKey = useRef(0);
  const menuRef = useRef<HTMLDivElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const photoInput = useRef<HTMLInputElement>(null);

  const update = (key: number, patch: Partial<Pending>) =>
    setPending((list) => list.map((x) => (x.key === key ? { ...x, ...patch } : x)));

  function start(entries: PendingEntry[], emptyDirs: string[]) {
    if (entries.length === 0 && emptyDirs.length === 0) return;
    const total = entries.reduce((sum, x) => sum + x.file.size, 0);
    if (total > limits.max_item_bytes) {
      setError(`That's over the ${formatBytes(limits.max_item_bytes)} limit.`);
      return;
    }
    setError(null);
    const key = nextKey.current++;
    const controller = new AbortController();
    setPending((list) => [...list, { key, name: pendingName(entries, emptyDirs), total, sent: 0, error: null, controller }]);
    sendEntries(entries, kindFor(entries, emptyDirs), {
      chunkBytes: limits.chunk_bytes,
      signal: controller.signal,
      emptyDirs,
      onProgress: (sent) => update(key, { sent }),
    }).then(
      (item) => {
        setPending((list) => list.filter((x) => x.key !== key));
        onSent(item);
      },
      (e: unknown) => {
        // A cancelled upload is already gone from the list and reports nothing.
        if (!controller.signal.aborted) update(key, { error: describe(e) });
      },
    );
  }

  function cancel(key: number) {
    pending.find((x) => x.key === key)?.controller.abort();
    setPending((list) => list.filter((x) => x.key !== key));
  }

  async function sendText() {
    if (!text.trim() || sending) return;
    setSending(true);
    setError(null);
    try {
      const item = await api<Item>("/items", { method: "POST", body: { kind: "text", text } });
      setText("");
      onSent(item);
    } catch (e) {
      // Signed out: the text stays in the field and the banner explains.
      if (!(e instanceof SignedOutError)) setError(describe(e));
    } finally {
      setSending(false);
    }
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
    e.preventDefault();
    void sendText();
  };

  const onPicked = (e: ChangeEvent<HTMLInputElement>) => {
    const input = e.currentTarget;
    if (input.files) start(entriesFromFileList(input.files), []);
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
    start(entriesFromFileList(files), []);
  });

  const onDropped = useEffectEvent((dt: DataTransfer) => {
    const items = Array.from(dt.items);
    if (items.length > 0 && typeof items[0].webkitGetAsEntry === "function") {
      entriesFromDataTransfer(dt.items).then(
        ({ entries, emptyDirs }) => start(entries, emptyDirs),
        () => setError("Couldn't read what was dropped."),
      );
    } else {
      start(entriesFromFileList(dt.files), []);
    }
  });

  useEffect(() => {
    const paste = (e: ClipboardEvent) => onPaste(e);
    window.addEventListener("paste", paste);
    return () => window.removeEventListener("paste", paste);
  }, []);

  // The whole window is a drop zone for files and folders.
  useEffect(() => {
    let depth = 0;
    const hasFiles = (e: DragEvent) => e.dataTransfer?.types.includes("Files") ?? false;
    const enter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth += 1;
      setDragging(true);
    };
    const over = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    };
    const leave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) setDragging(false);
    };
    const drop = (e: DragEvent) => {
      if (!hasFiles(e) || !e.dataTransfer) return;
      e.preventDefault();
      depth = 0;
      setDragging(false);
      onDropped(e.dataTransfer);
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragover", over);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragover", over);
      window.removeEventListener("dragleave", leave);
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
    <div className="composer">
      {pending.length > 0 && (
        <div className="pending-list">
          {pending.map((p) => (
            <PendingCard
              key={p.key}
              name={p.name}
              sent={p.sent}
              total={p.total}
              paused={signedOut}
              error={p.error}
              onCancel={() => cancel(p.key)}
            />
          ))}
        </div>
      )}
      {error && (
        <p className="composer-error" role="alert">
          {error}
        </p>
      )}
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
        <button type="button" className="primary-btn" disabled={sending || !text.trim()} onClick={() => void sendText()}>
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
      {dragging && (
        <div className="drop-overlay" aria-hidden="true">
          <span>Drop to send</span>
        </div>
      )}
    </div>
  );
}
