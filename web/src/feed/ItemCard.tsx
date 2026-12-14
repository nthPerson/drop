import { useEffect, useState } from "react";
import { api, API_PREFIX, SignedOutError } from "../api/client";
import { ApiError, type Entry, type Item } from "../api/types";
import { expiryLabel, formatBytes, timeLabel } from "../lib/format";

/** MIME types the server serves inline (Task 7, `INLINE_TYPES`). */
export const INLINE_TYPES = new Set([
  "image/png",
  "image/jpeg",
  "image/gif",
  "image/webp",
  "image/avif",
  "audio/mpeg",
  "audio/mp4",
  "audio/ogg",
  "audio/wav",
  "video/mp4",
  "video/webm",
]);
const INLINE_IMAGE_MAX_BYTES = 5 * 1024 * 1024;

interface Props {
  item: Item;
  /** Called with the server's copy after a pin or unpin. */
  onChanged?: (item: Item) => void;
  /** Called after the item was deleted. */
  onRemoved?: (id: string) => void;
}

const fileUrl = (item: Item, idx: number) => `${API_PREFIX}/items/${item.id}/files/${idx}`;
const thumbUrl = (item: Item, idx: number) => `${fileUrl(item, idx)}/thumb`;
const downloadUrl = (item: Item, idx: number) => `${fileUrl(item, idx)}?download=1`;
const zipUrl = (item: Item) => `${API_PREFIX}/items/${item.id}/zip`;

const baseName = (path: string) => path.slice(path.lastIndexOf("/") + 1);
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** The URL itself when it is http(s), else `null` — anything else is rendered as plain text. */
export function safeHttpUrl(text: string): string | null {
  try {
    const url = new URL(text);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

export function ItemCard({ item, onChanged, onRemoved }: Props) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(action: () => Promise<void>, failure: string) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      // A signed-out error is shown by the app-wide banner instead.
      if (e instanceof ApiError) setError(`${failure}: ${e.message}`);
      else if (!(e instanceof SignedOutError)) setError(`${failure}.`);
    } finally {
      setBusy(false);
    }
  }

  const togglePin = () =>
    run(async () => {
      const updated = await api<Item>(`/items/${item.id}/pin`, { method: item.pinned ? "DELETE" : "PUT" });
      onChanged?.(updated);
    }, item.pinned ? "Couldn't unpin" : "Couldn't pin");

  const remove = () => {
    if (!window.confirm("Delete this item for every device?")) return;
    void run(async () => {
      await api<void>(`/items/${item.id}`, { method: "DELETE" });
      onRemoved?.(item.id);
    }, "Couldn't delete");
  };

  const expiry = item.pinned ? null : expiryLabel(item.expires_at, new Date());

  return (
    <article className={`card card-${item.kind}`} data-testid="item-card">
      <CardBody item={item} />
      <footer className="card-meta">
        <span className="card-sender">
          {item.sender?.name ?? "Unknown device"} · <time dateTime={item.created_at}>{timeLabel(item.created_at)}</time>
        </span>
        <span className="card-actions">
          {expiry && <span className={expiry.urgent ? "badge badge-urgent" : "badge"}>{expiry.text}</span>}
          <button
            type="button"
            className={item.pinned ? "icon-btn pinned" : "icon-btn"}
            aria-label={item.pinned ? "Unpin" : "Pin"}
            aria-pressed={item.pinned}
            title={item.pinned ? "Unpin" : "Pin — keep until unpinned"}
            disabled={busy}
            onClick={() => void togglePin()}
          >
            {item.pinned ? "★" : "☆"}
          </button>
          <button type="button" className="text-btn danger" disabled={busy} onClick={remove}>
            Delete
          </button>
        </span>
      </footer>
      {error && (
        <p className="card-error" role="alert">
          {error}
        </p>
      )}
    </article>
  );
}

function CardBody({ item }: { item: Item }) {
  switch (item.kind) {
    case "text":
      return <TextBody text={item.text ?? ""} />;
    case "link":
      return <LinkBody text={item.text ?? ""} />;
    case "file": {
      const entry = item.entries?.[0];
      return entry ? <FileBody item={item} entry={entry} /> : <BundleBody item={item} />;
    }
    case "files":
    case "dir":
      return <BundleBody item={item} />;
  }
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(t);
  }, [copied]);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
    } catch {
      // Clipboard access denied (insecure context or no permission): nothing to report.
    }
  };

  return (
    <span className="copy">
      <button type="button" className="text-btn" onClick={() => void copy()}>
        Copy
      </button>
      <span className="copy-status" role="status">
        {copied ? "Copied" : ""}
      </span>
    </span>
  );
}

function TextBody({ text }: { text: string }) {
  return (
    <div className="card-body">
      <p className="card-text">{text}</p>
      <CopyButton text={text} />
    </div>
  );
}

function LinkBody({ text }: { text: string }) {
  const href = safeHttpUrl(text);
  return (
    <div className="card-body">
      {href ? (
        <a className="card-link" href={href} target="_blank" rel="noopener noreferrer">
          {text}
        </a>
      ) : (
        <p className="card-text">{text}</p>
      )}
      <CopyButton text={text} />
    </div>
  );
}

function previewSrc(item: Item, entry: Entry): string | null {
  if (entry.has_thumb) return thumbUrl(item, entry.idx);
  if (entry.mime && INLINE_TYPES.has(entry.mime) && entry.size < INLINE_IMAGE_MAX_BYTES) {
    return fileUrl(item, entry.idx);
  }
  return null;
}

function FileBody({ item, entry }: { item: Item; entry: Entry }) {
  const name = baseName(entry.path);
  const isImage = entry.mime?.startsWith("image/") ?? false;
  const src = isImage ? previewSrc(item, entry) : null;
  return (
    <div className="card-body file-row">
      {isImage &&
        (src ? (
          <img className="thumb" src={src} alt={name} loading="lazy" decoding="async" />
        ) : (
          <span className="file-icon" aria-hidden="true">
            🖼
          </span>
        ))}
      {!isImage && (
        <span className="file-icon" aria-hidden="true">
          📄
        </span>
      )}
      <span className="file-info">
        <span className="file-name">{name}</span>
        <span className="file-size">{formatBytes(entry.size)}</span>
      </span>
      <a className="text-btn" href={downloadUrl(item, entry.idx)} download>
        Download
      </a>
    </div>
  );
}

interface TreeNode {
  name: string;
  entry?: Entry;
  children: Map<string, TreeNode>;
}

function buildTree(entries: Entry[]): TreeNode {
  const root: TreeNode = { name: "", children: new Map() };
  for (const entry of entries) {
    let node = root;
    for (const part of entry.path.split("/")) {
      let child = node.children.get(part);
      if (!child) {
        child = { name: part, children: new Map() };
        node.children.set(part, child);
      }
      node = child;
    }
    node.entry = entry;
  }
  return root;
}

function TreeList({ item, node }: { item: Item; node: TreeNode }) {
  const children = [...node.children.values()].sort((a, b) => {
    const aDir = a.children.size > 0 || a.entry?.type === "dir";
    const bDir = b.children.size > 0 || b.entry?.type === "dir";
    return aDir === bDir ? a.name.localeCompare(b.name) : aDir ? -1 : 1;
  });
  return (
    <ul className="tree">
      {children.map((child) => (
        <li key={child.name}>
          {child.entry?.type === "file" ? (
            <span className="tree-file">
              <a href={downloadUrl(item, child.entry.idx)} download>
                {child.name}
              </a>
              <span className="file-size">{formatBytes(child.entry.size)}</span>
            </span>
          ) : (
            <details open>
              <summary className="tree-dir">{child.name}/</summary>
              {child.children.size > 0 && <TreeList item={item} node={child} />}
            </details>
          )}
        </li>
      ))}
    </ul>
  );
}

function BundleBody({ item }: { item: Item }) {
  const entries = item.entries ?? [];
  const title = item.title || (entries[0] ? baseName(entries[0].path) : "Files");
  return (
    <div className="card-body card-bundle">
      <div className="file-row">
        <span className="file-icon" aria-hidden="true">
          {item.kind === "dir" ? "📁" : "🗂"}
        </span>
        <span className="file-info">
          <span className="file-name">{title}</span>
          <span className="file-size">
            <span>{plural(item.file_count, "file")}</span> · {formatBytes(item.total_bytes)}
          </span>
        </span>
        <a className="text-btn" href={zipUrl(item)} download>
          Download .zip
        </a>
      </div>
      <details className="bundle-tree">
        <summary>Show files</summary>
        {item.entries_truncated ? (
          <p className="muted">Too many files to list here — download the .zip to see them all.</p>
        ) : (
          <TreeList item={item} node={buildTree(entries)} />
        )}
      </details>
    </div>
  );
}
