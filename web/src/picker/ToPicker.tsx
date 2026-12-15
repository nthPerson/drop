import { useEffect, useEffectEvent, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { DEVICES_LOAD_FAILED, PHONE_PUSH_OFF } from "../api/deliveries";
import type { DeviceInfo } from "../api/types";
import { byName } from "../lib/names";
import { CloseIcon, ComputerIcon, FeedIcon, PhoneIcon } from "../ui/icons";
import { inertOutside } from "../ui/inertOutside";
import { NO_MACHINES_TO_PICK, rootsOf, type Target } from "./target";

interface Props {
  /** "Send to" (the composer) or "Send this item to" (a card or the preview). */
  title: string;
  /** The Feed row; an item already in the feed is sent to machines only. */
  includeFeed: boolean;
  /** The live devices, `null` until the first answer. Machines and phones are listed, nothing else. */
  devices: DeviceInfo[] | null;
  /** The last request for the devices failed. */
  error?: boolean;
  /** Asks for the devices again ("Try again"). */
  onRetry?: () => void;
  /** The current choice, marked in the list; `null` when there is none. */
  value: Target | null;
  /** Desktop: a popover above the element it is rendered in. Phone: a bottom sheet. */
  wide: boolean;
  /**
   * The popover always opens above, never flipping below (the composer, at the bottom of the
   * view, where below is off-screen); its stylesheet keeps it inside the window.
   */
  above?: boolean;
  onPick: (t: Target) => void;
  onClose: () => void;
}

const FEED: Target = { kind: "feed" };

/**
 * A held Enter or Space repeats its keydown, and each repeated Enter would activate the focused
 * button again: an opener would reopen and a choice would send again. Use as a button's `onKeyDown`.
 */
export function ignoreRepeatedPress(e: { key: string; repeat: boolean; preventDefault(): void }): void {
  if (e.repeat && (e.key === "Enter" || e.key === " ")) e.preventDefault();
}

function same(a: Target | null, b: Target): boolean {
  if (a === null || a.kind !== b.kind) return false;
  if (a.kind === "feed" || b.kind === "feed") return true;
  if (a.kind === "phone" || b.kind === "phone") return a.id === b.id;
  if (a.id !== b.id || a.mode !== b.mode) return false;
  return a.mode === "notify" || (b.mode === "folder" && a.root === b.root);
}

/** The top of the nearest box that clips `el` (a scrolling feed or preview), else the window's. */
function clipTop(el: HTMLElement): number {
  for (let node = el.parentElement; node; node = node.parentElement) {
    if (/(auto|scroll|hidden)/.test(getComputedStyle(node).overflowY)) return node.getBoundingClientRect().top;
  }
  return 0;
}

/**
 * The "To:" picker (UI §5.3): the Feed, then each machine with its presence and one button per
 * choice, "notify" and then each folder it accepts, then "Phones and tablets", each with "notify"
 * only and no presence (a phone without push says so, and can still be chosen). Desktop: a popover above the element it is
 * rendered in (below when there is no room above, unless `above`); a press outside that element
 * closes it, and a press inside it is its opener's to handle, and so does focus leaving for
 * outside it, so at most one popover is open. Phone: a bottom sheet over a dimmed screen with a close button; everything
 * behind it is inert while it is open. Escape closes either and goes no further, so a preview
 * behind it stays open. A repeated Enter or Space inside it activates nothing. Not a history
 * entry. Rows never take a fill, so presence dots stay on `--surface`.
 */
export function ToPicker({ title, includeFeed, devices, error, onRetry, value, wide, above = false, onPick, onClose }: Props) {
  const titleId = useId();
  const ref = useRef<HTMLDivElement>(null);
  const layerRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const [below, setBelow] = useState(false);
  const close = useEffectEvent(onClose);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof Node && ref.current?.contains(e.target)) ignoreRepeatedPress(e);
      if (e.key !== "Escape") return;
      e.stopPropagation();
      close();
    };
    // Capturing at the document runs before the listeners of whatever is open behind the picker.
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, []);

  useEffect(() => {
    if (!wide) return;
    const onDown = (e: PointerEvent) => {
      const home = ref.current?.parentElement;
      if (home && e.target instanceof Node && home.contains(e.target)) return;
      close();
    };
    document.addEventListener("pointerdown", onDown, true);
    return () => document.removeEventListener("pointerdown", onDown, true);
  }, [wide]);

  // Before the focus moves in, and undone before an opener takes focus back.
  useLayoutEffect(() => {
    const layer = layerRef.current;
    if (wide || !layer) return;
    return inertOutside(layer);
  }, [wide]);

  useEffect(() => {
    if (!wide) {
      closeRef.current?.focus();
      return;
    }
    const el = ref.current;
    (el?.querySelector<HTMLElement>('[aria-current="true"]') ?? el?.querySelector<HTMLElement>("button"))?.focus();
  }, [wide]);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!wide || !el || above) return;
    if (!below && el.getBoundingClientRect().top < clipTop(el)) setBelow(true);
    else el.scrollIntoView?.({ block: "nearest" });
  }, [wide, below, above]);

  const machines = (devices ?? []).filter((d) => d.kind === "machine").sort(byName);
  const phones = (devices ?? []).filter((d) => d.kind === "phone").sort(byName);
  const list = (
    <div className="picker-list">
      {includeFeed && (
        <button
          type="button"
          className="picker-feed"
          aria-current={same(value, FEED) || undefined}
          onClick={() => onPick(FEED)}
        >
          <FeedIcon />
          Feed
        </button>
      )}
      {devices === null ? (
        !error && <p className="muted picker-note">Loading…</p>
      ) : machines.length === 0 ? (
        <p className="muted picker-note">{NO_MACHINES_TO_PICK}</p>
      ) : (
        machines.map((d) => <MachineRow key={d.id} device={d} value={value} onPick={onPick} />)
      )}
      {phones.length > 0 && (
        <>
          <h3 className="picker-section">Phones and tablets</h3>
          {phones.map((d) => (
            <PhoneRow key={d.id} device={d} value={value} onPick={onPick} />
          ))}
        </>
      )}
      {error && (
        <div className="devices-error">
          <p className="devices-error-text">{DEVICES_LOAD_FAILED}</p>
          {onRetry && (
            <button type="button" className="text-btn" onClick={onRetry}>
              Try again
            </button>
          )}
        </div>
      )}
    </div>
  );

  if (wide) {
    return (
      <div
        ref={ref}
        className={below ? "picker-popover picker-below" : above ? "picker-popover picker-above" : "picker-popover"}
        role="dialog"
        aria-labelledby={titleId}
        onBlur={(e) => {
          // Tab, or a click, onto something outside: not the window losing focus (no next element).
          const home = ref.current?.parentElement;
          const next = e.relatedTarget;
          if (home && next instanceof Node && !home.contains(next)) onClose();
        }}
      >
        <h2 id={titleId} className="picker-title">
          {title}
        </h2>
        {list}
      </div>
    );
  }
  // On the body, so no card, scrolling list or stacking order around the opener can clip it.
  return createPortal(
    <div className="sheet-layer" ref={layerRef}>
      <div className="backdrop" data-testid="picker-backdrop" onClick={onClose} />
      <div ref={ref} className="bottom-sheet" role="dialog" aria-modal="true" aria-labelledby={titleId}>
        <div className="bottom-sheet-head">
          <h2 id={titleId} className="bottom-sheet-title">
            {title}
          </h2>
          <button type="button" className="icon-btn" aria-label="Close" ref={closeRef} onClick={onClose}>
            <CloseIcon />
          </button>
        </div>
        {list}
      </div>
    </div>,
    document.body,
  );
}

/** A machine: its name, "offline" when it is, its dot, then "notify" and each folder. */
function MachineRow({ device, value, onPick }: { device: DeviceInfo; value: Target | null; onPick: (t: Target) => void }) {
  const nameId = useId();
  const stateId = useId();
  const online = device.online === true;
  const { id, name } = device;
  const choices: Target[] = [
    { kind: "machine", id, name, mode: "notify" },
    ...rootsOf(device).map((root): Target => ({ kind: "machine", id, name, mode: "folder", root })),
  ];
  return (
    <div className="picker-row" role="group" aria-labelledby={`${nameId} ${stateId}`}>
      <span className="picker-machine">
        <ComputerIcon />
        <span id={nameId} className="device-name">
          {name}
        </span>
        <span id={stateId} className={online ? "visually-hidden" : "device-note"}>
          {online ? "online" : "offline"}
        </span>
        {/* Filled when online, hollow when not; the words beside it say the same. */}
        <span className={online ? "dot dot-online" : "dot dot-offline"} aria-hidden="true" />
      </span>
      <span className="picker-choices">
        {choices.map((t) => (
          <button
            key={t.kind === "machine" && t.mode === "folder" ? t.root : "notify"}
            type="button"
            className="choice"
            aria-describedby={nameId}
            aria-current={same(value, t) || undefined}
            onClick={() => onPick(t)}
          >
            {t.kind === "machine" && t.mode === "folder" ? t.root : "notify"}
          </button>
        ))}
      </span>
    </div>
  );
}

/** A phone or tablet: its name, "Notifications are off on this device" when it has no push, then "notify". */
function PhoneRow({ device, value, onPick }: { device: DeviceInfo; value: Target | null; onPick: (t: Target) => void }) {
  const nameId = useId();
  const noteId = useId();
  const t: Target = { kind: "phone", id: device.id, name: device.name };
  const off = device.push === false;
  return (
    <div className="picker-row" role="group" aria-labelledby={off ? `${nameId} ${noteId}` : nameId}>
      <span className="picker-machine">
        <PhoneIcon />
        <span id={nameId} className="device-name">
          {device.name}
        </span>
      </span>
      {off && (
        <span id={noteId} className="device-note picker-push-off">
          {PHONE_PUSH_OFF}
        </span>
      )}
      <span className="picker-choices">
        <button
          type="button"
          className="choice"
          aria-describedby={nameId}
          aria-current={same(value, t) || undefined}
          onClick={() => onPick(t)}
        >
          notify
        </button>
      </span>
    </div>
  );
}
