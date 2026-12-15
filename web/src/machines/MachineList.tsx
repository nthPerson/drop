import { useContext, useEffectEvent, useLayoutEffect, useRef, useState, type DragEvent as ReactDragEvent } from "react";
import { ACTION_TIMEOUT_MS, api } from "../api/client";
import { DEVICES_LOAD_FAILED, DROP_HINT, droppedText, NO_MACHINES, noInboxText } from "../api/deliveries";
import type { Delivery, DeviceInfo, Item } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import { ComposerContext, dragKind, takeDraggedCard } from "../feed/ComposerContext";
import { byName } from "../lib/names";
import type { Route } from "../lib/route";
import { deliverBody, deliverErrorText, rootsOf, type Target } from "../picker/target";
import { RouteLink } from "../shell/RouteLink";
import { ComputerIcon, PhoneIcon } from "../ui/icons";

interface Props {
  /** Prefixes the headings' ids: the sidebar and the menu sheet each have a list. */
  id: string;
  me: RegisteredMe;
  /** The live devices, `null` until the first answer. */
  devices: DeviceInfo[] | null;
  /** The last request for the devices failed. */
  error: boolean;
  onRetry: () => void;
  onNavigate: (to: Route) => void;
  /** The name of the machine whose page is shown. */
  current?: string;
  /** Called when a machine row is followed (the menu sheet closes). */
  onOpen?: () => void;
  /** The desktop sidebar: the machine rows are drop targets (UI §5.3). */
  dropTargets?: boolean;
}

/** A drop sends to the machine's `inbox`. */
const DROP_ROOT = "inbox";

/**
 * Whether something Drop can send is being dragged over the page (a card, or files from outside),
 * and when it is not. Counted per element entered, as the browser reports them, and ended by any
 * drop (seen on the way down, before a row stops it) or the end of a card drag.
 */
function useDragInProgress(enabled: boolean, onStart: () => void): boolean {
  const [dragging, setDragging] = useState(false);
  const started = useEffectEvent(onStart);
  useLayoutEffect(() => {
    if (!enabled) return;
    let depth = 0;
    const enter = (e: DragEvent) => {
      if (dragKind(e.dataTransfer) === null) return;
      if (depth === 0) started();
      depth += 1;
      setDragging(true);
    };
    const leave = (e: DragEvent) => {
      if (dragKind(e.dataTransfer) === null) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) setDragging(false);
    };
    const end = () => {
      depth = 0;
      setDragging(false);
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", end, true);
    window.addEventListener("dragend", end);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", end, true);
      window.removeEventListener("dragend", end);
    };
  }, [enabled]);
  return dragging;
}

/**
 * Machines (each opens its page, with its presence) and Phones and tablets (no page), in the
 * sidebar and the phone's menu sheet. Browsers are not listed: this one shows as "this device"
 * above. Presence dots are drawn on `--surface` only, which both containers are.
 */
export function MachineList({ id, me, devices, error, onRetry, onNavigate, current, onOpen, dropTargets = false }: Props) {
  const composer = useContext(ComposerContext);
  // What the last card drop became, or why the last drop sent nothing; a new drag takes either away.
  const [sent, setSent] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const dragging = useDragInProgress(dropTargets, () => {
    setSent(null);
    setFailure(null);
  });
  // The card drops whose request is in flight, as "item machine": the same drop again sends nothing
  // until it is answered. The ref is set at once, before the re-render that marks the row busy.
  const inFlight = useRef(new Set<string>());
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const machines = (devices ?? []).filter((d) => d.kind === "machine").sort(byName);
  const phones = (devices ?? []).filter((d) => d.kind === "phone").sort(byName);
  const thisDevice = (d: DeviceInfo) =>
    d.id === me.device.id && (
      <>
        {" "}
        <span className="device-note">this device</span>
      </>
    );

  /**
   * A card: one delivery request per drop, as the other posting actions (a second identical drop
   * while it runs is ignored; one that never answers is given up after `ACTION_TIMEOUT_MS`). Its
   * answer is said at once under the list in its receipt's words (sending, or queued for an offline
   * machine); the card's receipt follows with the `delivery.created` event. A refusal is said in
   * `deliveryErrorText`'s words.
   */
  const sendItem = async (itemId: string, machine: DeviceInfo, to: Target) => {
    const key = `${itemId} ${machine.id}`;
    if (inFlight.current.has(key)) return;
    inFlight.current.add(key);
    setBusy(new Set(inFlight.current));
    try {
      const answer = await api<{ delivery: Delivery; item: Item }>(`/items/${encodeURIComponent(itemId)}/deliveries`, {
        method: "POST",
        body: deliverBody(to),
        timeoutMs: ACTION_TIMEOUT_MS,
      });
      setSent(droppedText(answer.delivery, machine.online));
    } catch (e) {
      setFailure(deliverErrorText(e, to));
    } finally {
      inFlight.current.delete(key);
      setBusy(new Set(inFlight.current));
    }
  };

  /**
   * A drop on a machine row (UI §5.3: to its `inbox`): taken here, so the composer's window
   * listener does not also send it to its own target. Files go through the composer (its pending
   * cards, one item per folder plus one for the loose files); a card is one delivery request. A
   * machine whose agent reports no `inbox` gets nothing, and a sentence.
   */
  const onDrop = (e: ReactDragEvent<HTMLAnchorElement>, machine: DeviceInfo) => {
    const kind = dragKind(e.dataTransfer);
    if (kind === null) return;
    e.preventDefault();
    e.stopPropagation();
    // Only the card this tab is dragging, by a well-formed id: anything else sends nothing.
    const itemId = kind === "item" ? takeDraggedCard(e.dataTransfer) : null;
    if (kind === "item" && itemId === null) return;
    if (!rootsOf(machine).includes(DROP_ROOT)) {
      setSent(null);
      setFailure(noInboxText(machine.name));
      return;
    }
    setFailure(null);
    setSent(null);
    const to: Target = { kind: "machine", id: machine.id, name: machine.name, mode: "folder", root: DROP_ROOT };
    if (itemId !== null) void sendItem(itemId, machine, to);
    else composer.sendDropped(e.dataTransfer, to);
  };

  /** Accepts a drag Drop can send, as a copy; anything else is left to the browser. */
  const accept = (e: ReactDragEvent<HTMLAnchorElement>) => {
    if (dragKind(e.dataTransfer) === null) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  };

  const dropProps = (d: DeviceInfo) =>
    dropTargets ? { onDragEnter: accept, onDragOver: accept, onDrop: (e: ReactDragEvent<HTMLAnchorElement>) => onDrop(e, d) } : {};

  return (
    <>
      <section className="devices" aria-labelledby={`${id}-machines`}>
        <h2 id={`${id}-machines`} className="section-label">
          Machines
        </h2>
        {devices === null ? (
          !error && <p className="muted devices-loading">Loading…</p>
        ) : machines.length === 0 ? (
          <p className="muted devices-loading">{NO_MACHINES}</p>
        ) : (
          <ul className="device-list" aria-labelledby={`${id}-machines`}>
            {machines.map((d) => {
              const online = d.online === true;
              const sending = [...busy].some((key) => key.endsWith(` ${d.id}`));
              return (
                <li key={d.id}>
                  <RouteLink
                    className={dragging ? "nav-row machine-row drop-target" : "nav-row machine-row"}
                    route={{ view: "machine", name: d.name }}
                    onNavigate={onNavigate}
                    onClick={onOpen}
                    aria-current={d.name === current ? "page" : undefined}
                    aria-busy={sending || undefined}
                    {...dropProps(d)}
                  >
                    <ComputerIcon />
                    <span className="device-name">{d.name}</span>
                    {thisDevice(d)}
                    {" "}
                    {online ? (
                      <span className="visually-hidden">online</span>
                    ) : (
                      <span className="device-note">offline</span>
                    )}
                    {/* Filled when online, hollow when not; the words above say the same. */}
                    <span className={online ? "dot dot-online" : "dot dot-offline"} aria-hidden="true" />
                  </RouteLink>
                </li>
              );
            })}
          </ul>
        )}
        {dragging && machines.length > 0 && <p className="muted drop-hint">{DROP_HINT}</p>}
        {/* Always there on desktop, so what it says is announced; empty, it takes no room. */}
        {dropTargets && (
          <div className={sent ? "drop-sent" : undefined}>
            <p className="drop-sent-text" role="status">
              {sent}
            </p>
            {sent && (
              <button type="button" className="text-btn" onClick={() => setSent(null)}>
                Dismiss
              </button>
            )}
          </div>
        )}
        {failure && (
          <div className="drop-failure">
            <p className="field-error" role="alert">
              {failure}
            </p>
            <button type="button" className="text-btn" onClick={() => setFailure(null)}>
              Dismiss
            </button>
          </div>
        )}
        {error && (
          <div className="devices-error">
            <p className="devices-error-text">{DEVICES_LOAD_FAILED}</p>
            <button type="button" className="text-btn" onClick={onRetry}>
              Try again
            </button>
          </div>
        )}
      </section>
      {phones.length > 0 && (
        <section className="devices" aria-labelledby={`${id}-phones`}>
          <h2 id={`${id}-phones`} className="section-label">
            Phones and tablets
          </h2>
          <ul className="device-list" aria-labelledby={`${id}-phones`}>
            {phones.map((d) => (
              <li key={d.id} className="device-row">
                <PhoneIcon />
                <span className="device-name">{d.name}</span>
                {thisDevice(d)}
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
