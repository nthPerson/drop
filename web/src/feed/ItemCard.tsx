import {
  Fragment,
  useCallback,
  useEffect,
  useRef,
  useState,
  type DragEvent,
  type MouseEvent,
  type PointerEvent,
  type ReactNode,
} from "react";
import { api, SignedOutError } from "../api/client";
import { FOR_THIS_DEVICE, UNREAD } from "../api/deliveries";
import { ApiError, type DeviceInfo, type Entry, type Item } from "../api/types";
import { expiryLabel, splitName, timeLabel } from "../lib/format";
import { ClockIcon, FileIcon, FilesIcon, FolderIcon, ImageIcon, LinkIcon, StarIcon } from "../ui/icons";
import { FileTree } from "./FileTree";
import { draggedCard, endCardDrag, ITEM_TYPE, startCardDrag } from "./ComposerContext";
import { ActionRow } from "./ItemActions";
import { Receipts } from "./Receipts";
import { baseName, fileUrl, INLINE_TYPES, itemName, singleFile, thumbUrl, typeParts } from "./itemInfo";
import { useSeen } from "./useSeen";

/** A picture without a thumbnail is shown from the file itself only below this size. */
const INLINE_IMAGE_MAX_BYTES = 5 * 1024 * 1024;

interface Props {
  item: Item;
  /** The live devices, for "Send to…"; `null` until the first answer. */
  devices: DeviceInfo[] | null;
  /** The last request for the devices failed. */
  devicesError?: boolean;
  /** Asks for the devices again. */
  onRetryDevices?: () => void;
  /** Cards sent from this device are tinted `--sent`. */
  thisDeviceId: string;
  /** The desktop layout (900 px and wider). */
  wide: boolean;
  /** Called with the server's copy after a pin or unpin, or after it was sent to a machine. */
  onChanged?: (item: Item) => void;
  /** Called after the item was deleted. */
  onRemoved?: (id: string) => void;
  /** Opens the item's preview. */
  onOpen: (id: string) => void;
}

/** "expires in N d" (with a clock in the last three days), or "pinned". */
export function Expiry({ item }: { item: Item }) {
  if (item.pinned) return <span className="expiry">pinned</span>;
  const expiry = expiryLabel(item.expires_at, new Date());
  if (!expiry) return null;
  return (
    <span className={expiry.urgent ? "expiry expiry-soon" : "expiry"}>
      {expiry.urgent && <ClockIcon />}
      {expiry.text}
    </span>
  );
}

/** A file name whose extension stays visible when the stem is cut short. */
function FileName({ name }: { name: string }) {
  const [stem, ext] = splitName(name);
  return (
    <>
      <span className="name-stem">{stem}</span>
      {ext && <span className="name-ext">{ext}</span>}
    </>
  );
}

export function ItemCard({
  item,
  devices,
  devicesError,
  onRetryDevices,
  thisDeviceId,
  wide,
  onChanged,
  onRemoved,
  onOpen,
}: Props) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [filesShown, setFilesShown] = useState(false);
  // A press on a text card's words selects them: a draggable element's text cannot be selected.
  const [grabbable, setGrabbable] = useState(true);

  // For this device (UI §5.2): seen once on screen for two seconds, or as soon as it is used. The
  // server's copy says so with the `item.seen` event; until then this card knows it already.
  const ref = useRef<HTMLElement>(null);
  const [seenHere, setSeenHere] = useState(false);
  const forMe = item.for_this_device;
  const unread = forMe && !item.seen && !seenHere;
  const markSeen = useSeen(ref, { itemId: item.id, active: unread, onSeen: useCallback(() => setSeenHere(true), []) });
  // Capturing, so the PUT goes before whatever the button or link does; it never waits for it.
  const onUse = (e: MouseEvent<HTMLElement>) => {
    if (e.target instanceof Element && e.target.closest("button, a")) markSeen();
  };

  const togglePin = async () => {
    setBusy(true);
    setError(null);
    try {
      const updated = await api<Item>(`/items/${item.id}/pin`, { method: item.pinned ? "DELETE" : "PUT" });
      onChanged?.(updated);
    } catch (e) {
      const failure = item.pinned ? "Couldn't unpin" : "Couldn't pin";
      // A signed-out error is shown by the app-wide banner instead.
      if (e instanceof ApiError) setError(`${failure}: ${e.message}`);
      else if (!(e instanceof SignedOutError)) setError(`${failure}.`);
    } finally {
      setBusy(false);
    }
  };

  const filesId = `files-${item.id}`;
  const entries = item.entries;
  const bundle = !singleFile(item) && item.kind !== "text" && item.kind !== "link";
  const files = !bundle
    ? undefined
    : entries && !item.entries_truncated
      ? { shown: filesShown, controls: filesId, onToggle: () => setFilesShown((s) => !s) }
      : { onToggle: () => onOpen(item.id) }; // too many to list here: the preview fetches them all
  const sent = item.sender !== null && item.sender.id === thisDeviceId;

  // Desktop only: the card can be dragged onto a machine in the sidebar (UI §5.3), grabbed anywhere
  // but on a text's words. Its "Send to…" does the same from the keyboard.
  const onPointerDown = (e: PointerEvent<HTMLElement>) =>
    setGrabbable(!(e.target instanceof Element && e.target.closest(".card-text")));
  // Gone mid-drag (deleted, or the view left): its `dragend` would fire outside the page.
  useEffect(
    () => () => {
      if (draggedCard() === item.id) endCardDrag();
    },
    [item.id],
  );
  const onDragStart = (e: DragEvent<HTMLElement>) => {
    markSeen(); // dragged onto a machine: used
    e.dataTransfer.setData(ITEM_TYPE, item.id);
    e.dataTransfer.effectAllowed = "copy";
    startCardDrag(item.id);
  };

  const classes = ["card", sent ? "card-sent" : "card-received"];
  if (forMe) classes.push("card-for-me");
  if (unread) classes.push("card-unread");
  const label = forMe && <span className="for-me-label">{FOR_THIS_DEVICE}</span>;

  return (
    <article
      ref={ref}
      className={classes.join(" ")}
      data-testid="item-card"
      data-item-id={item.id}
      onClickCapture={unread ? onUse : undefined}
      draggable={wide ? grabbable : undefined}
      onPointerDown={wide ? onPointerDown : undefined}
      onDragStart={wide ? onDragStart : undefined}
      onDragEnd={wide ? endCardDrag : undefined}
    >
      <header className="card-head">
        <span className="card-from">
          <strong className="card-sender">{item.sender?.name ?? "Unknown device"}</strong>
          <time dateTime={item.created_at}>{timeLabel(item.created_at)}</time>
          {wide && label}
          {unread && <span className="unread-dot" role="img" aria-label={UNREAD} />}
        </span>
        {wide && <Expiry item={item} />}
        <button
          type="button"
          className={item.pinned ? "icon-btn pin pinned" : "icon-btn pin"}
          aria-label={item.pinned ? "Unpin" : "Pin"}
          title={item.pinned ? "Unpin" : "Pin — keep until unpinned"}
          disabled={busy}
          onClick={() => void togglePin()}
        >
          <StarIcon filled={item.pinned} />
        </button>
      </header>
      {!wide && label && <div className="for-me-row">{label}</div>}
      <CardBody item={item} onOpen={onOpen} />
      {files?.shown && entries && (
        <div className="card-files" id={filesId}>
          <FileTree item={item} entries={entries} />
        </div>
      )}
      <Receipts item={item} devices={devices} onChanged={onChanged} />
      {error && (
        <p className="card-error" role="alert">
          {error}
        </p>
      )}
      <ActionRow
        item={item}
        place="card"
        wide={wide}
        devices={devices}
        devicesError={devicesError}
        onRetryDevices={onRetryDevices}
        onChanged={onChanged}
        onOpen={onOpen}
        files={files}
        trailing={wide ? undefined : <Expiry item={item} />}
        onRemoved={onRemoved}
        onError={setError}
      />
    </article>
  );
}

function CardBody({ item, onOpen }: { item: Item; onOpen: (id: string) => void }) {
  if (item.kind === "text") {
    return <p className="card-text">{item.text ?? ""}</p>;
  }
  const open = () => onOpen(item.id);
  if (item.kind === "link") {
    // The name opens the preview like any other; leaving the app is the Open link action.
    return (
      <Tile icon={<LinkIcon />} item={item}>
        <button type="button" className="name-btn file-name" onClick={open}>
          <span className="name-stem">{item.text ?? ""}</span>
        </button>
      </Tile>
    );
  }
  const name = itemName(item);
  const nameButton = (
    <button type="button" className="name-btn file-name" onClick={open}>
      <FileName name={name} />
    </button>
  );
  const entry = singleFile(item);
  if (entry?.mime?.startsWith("image/")) {
    const src = thumbnailSrc(item, entry);
    if (src) {
      return (
        <div className="card-body card-image">
          <button type="button" className="thumb-btn" aria-label={`Preview ${baseName(entry.path)}`} onClick={open}>
            <img className="thumb" src={src} alt="" loading="lazy" decoding="async" />
          </button>
          <Info item={item}>{nameButton}</Info>
        </div>
      );
    }
    return <Tile icon={<ImageIcon />} item={item}>{nameButton}</Tile>;
  }
  const icon = entry ? <FileIcon /> : item.kind === "dir" ? <FolderIcon /> : <FilesIcon />;
  return <Tile icon={icon} item={item}>{nameButton}</Tile>;
}

/** The 40 px canvas tile with its icon, then the name and the type-and-size line. */
function Tile({ icon, item, children }: { icon: ReactNode; item: Item; children: ReactNode }) {
  return (
    <div className="card-body file-row">
      <span className="tile" aria-hidden="true">
        {icon}
      </span>
      <Info item={item}>{children}</Info>
    </div>
  );
}

function Info({ item, children }: { item: Item; children: ReactNode }) {
  const parts = typeParts(item);
  return (
    <span className="file-info">
      {children}
      <span className="file-size">
        {parts.map((part, i) => (
          <Fragment key={i}>
            {i > 0 && " · "}
            <span>{part}</span>
          </Fragment>
        ))}
      </span>
    </span>
  );
}

function thumbnailSrc(item: Item, entry: Entry): string | null {
  if (entry.has_thumb) return thumbUrl(item, entry.idx);
  if (entry.mime && INLINE_TYPES.has(entry.mime) && entry.size < INLINE_IMAGE_MAX_BYTES) {
    return fileUrl(item, entry.idx);
  }
  return null;
}
