import { Fragment, useContext, useEffect, useId, useRef, useState } from "react";
import { ACTION_TIMEOUT_MS, api } from "../api/client";
import {
  DELIVERIES_LOAD_FAILED,
  DEVICES_LOAD_FAILED,
  noDeliveriesText,
  receiptText,
  removeErrorText,
  removeQuestion,
} from "../api/deliveries";
import type { AgentInfo, Delivery, DeviceInfo } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import { ComposerContext } from "../feed/ComposerContext";
import { formatAgo } from "../lib/format";
import { sameName } from "../lib/names";
import { rootsOf, type Target } from "../picker/target";
import { ignoreRepeatedPress } from "../picker/ToPicker";
import { TrashIcon } from "../ui/icons";
import { useRefreshed } from "./useDevices";

interface Props {
  name: string;
  me: RegisteredMe;
  /** The live devices, `null` until the first answer. */
  devices: DeviceInfo[] | null;
  /** The last request for the devices failed. */
  error: boolean;
  onRetry: () => void;
  /** Goes up on every live event; the recent deliveries are fetched again after it. */
  refreshKey: number;
  /** "Send something here", after the composer's "To:" was set to the machine. */
  onSendHere: (machine: DeviceInfo) => void;
  /** The machine was removed (revoked) on the server. */
  onRemoved: (machine: DeviceInfo) => void;
}

const RUNS_AS: Record<AgentInfo["runs_as"], string> = {
  systemd: "As a systemd user service",
  startup: "Starts when you sign in to Windows",
  foreground: "Started by hand",
};

const FOLDERS_NOTE =
  "These are set on the machine itself. Drop can only choose among them, and never overwrites a file that is already there.";

/** How many recent deliveries the page lists. */
const RECENT = 20;

/** A machine's page (UI §8): its status, its agent, the folders it accepts, what was sent to it. */
export function MachinePage({ name, devices, error, onRetry, ...rest }: Props) {
  const machine = devices?.find((d) => d.kind === "machine" && sameName(d.name, name));
  let body;
  if (devices === null) {
    body = error ? <LoadError onRetry={onRetry} /> : <p className="muted">Loading…</p>;
  } else if (!machine) {
    body = <p>No machine is called {name}.</p>;
  } else {
    body = <Machine key={machine.id} machine={machine} {...rest} />;
  }
  return (
    <main className="view machine-page">
      <div className="page-inner">{body}</div>
    </main>
  );
}

function LoadError({ onRetry }: { onRetry: () => void }) {
  return (
    <div className="devices-error">
      <p className="devices-error-text">{DEVICES_LOAD_FAILED}</p>
      <button type="button" className="text-btn" onClick={onRetry}>
        Try again
      </button>
    </div>
  );
}

type MachineProps = Omit<Props, "name" | "devices" | "error" | "onRetry"> & { machine: DeviceInfo };

/**
 * Where "Send something here" points the composer (UI §8): the machine's `inbox`, else (an agent
 * that reports none) its first folder, else a notification.
 */
function sendHereTarget(machine: DeviceInfo): Target {
  const { id, name } = machine;
  const roots = rootsOf(machine);
  const root = roots.includes("inbox") ? "inbox" : roots[0];
  return root === undefined ? { kind: "machine", id, name, mode: "notify" } : { kind: "machine", id, name, mode: "folder", root };
}

function Machine({ machine, me, refreshKey, onSendHere, onRemoved }: MachineProps) {
  const online = machine.online === true;
  const ids = useId();
  const composer = useContext(ComposerContext);
  return (
    <>
      <section className="page-section" aria-label="Status">
        <p className="machine-status">
          <span className={online ? "dot dot-online" : "dot dot-offline"} aria-hidden="true" />
          {online ? "Online now" : machine.last_seen_at ? `Last seen ${formatAgo(machine.last_seen_at, new Date())}` : "Not seen yet"}
          {machine.id === me.device.id && <span className="device-note">this device</span>}
        </p>
        <div>
          <button
            type="button"
            className="primary-btn"
            onClick={() => {
              composer.setTarget(sendHereTarget(machine));
              onSendHere(machine);
            }}
          >
            Send something here
          </button>
        </div>
      </section>

      <section className="page-section" aria-labelledby={`${ids}-agent`}>
        <h2 id={`${ids}-agent`} className="page-heading">
          How its agent runs
        </h2>
        {machine.agent ? (
          <>
            <p className="page-text">{RUNS_AS[machine.agent.runs_as]}</p>
            <p className="muted page-note">version {machine.agent.version}</p>
          </>
        ) : (
          <p className="page-text">No agent has connected yet.</p>
        )}
      </section>

      {machine.agent && (
        <section className="page-section" aria-labelledby={`${ids}-folders`}>
          <h2 id={`${ids}-folders`} className="page-heading">
            Folders it accepts
          </h2>
          <dl className="details">
            {machine.agent.roots.map((r) => (
              <Fragment key={r.alias}>
                <dt className="folder-alias">{r.alias}</dt>
                <dd className="folder-path">{r.configured}</dd>
              </Fragment>
            ))}
          </dl>
          <p className="muted page-note">{FOLDERS_NOTE}</p>
        </section>
      )}

      <section className="page-section" aria-labelledby={`${ids}-recent`}>
        <h2 id={`${ids}-recent`} className="page-heading">
          Recent deliveries
        </h2>
        <RecentDeliveries machine={machine} refreshKey={refreshKey} />
      </section>

      <section className="page-section" aria-label="Remove">
        <RemoveMachine machine={machine} onRemoved={onRemoved} />
      </section>
    </>
  );
}

/** The newest deliveries to the machine, one receipt line each (contract C9), the item's label first. */
function RecentDeliveries({ machine, refreshKey }: { machine: DeviceInfo; refreshKey: number }) {
  const { data, error, reload } = useRefreshed<{ deliveries: Delivery[] }>(
    `/deliveries?target=${machine.id}&limit=${RECENT}`,
    refreshKey,
  );
  if (data === null) {
    if (!error) return <p className="muted page-note">Loading…</p>;
    return (
      <div className="devices-error">
        <p className="devices-error-text">{DELIVERIES_LOAD_FAILED}</p>
        <button type="button" className="text-btn" onClick={reload}>
          Try again
        </button>
      </div>
    );
  }
  if (data.deliveries.length === 0) return <p className="muted page-note">{noDeliveriesText(machine.name)}</p>;
  return (
    <ul className="delivery-list">
      {data.deliveries.map((d) => (
        <li key={d.id} className="delivery-line">
          <bdi className="delivery-label">{d.item_label}</bdi>
          <bdi className="muted">{receiptText(d, machine.online).text}</bdi>
        </li>
      ))}
    </ul>
  );
}

/**
 * "Remove this machine", asked in place; focus moves between the button and the question's Cancel.
 * While the DELETE is in flight both buttons are `aria-disabled` (they keep focus) and a second press
 * sends nothing; a request that never answers is given up after `ACTION_TIMEOUT_MS`.
 */
function RemoveMachine({ machine, onRemoved }: { machine: DeviceInfo; onRemoved: (machine: DeviceInfo) => void }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const questionId = useId();
  const removeRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const refocus = useRef<"cancel" | "remove" | null>(null);

  useEffect(() => {
    if (refocus.current === "cancel") cancelRef.current?.focus();
    if (refocus.current === "remove") removeRef.current?.focus();
    refocus.current = null;
  }, [asking]);

  const ask = (yes: boolean) => {
    refocus.current = yes ? "cancel" : "remove";
    setAsking(yes);
  };

  // One DELETE per press: set at once, before the re-render that shows `busy`.
  const inFlight = useRef(false);
  const remove = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setFailure(null);
    try {
      await api<void>(`/devices/${machine.id}`, { method: "DELETE", timeoutMs: ACTION_TIMEOUT_MS });
      onRemoved(machine);
    } catch (e) {
      // `null` when signed out: the app-wide banner says so instead.
      setFailure(removeErrorText(e, machine.name));
      ask(false);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  return (
    <>
      {asking ? (
        <div className="action-row confirm-row" role="group" aria-labelledby={questionId}>
          <span id={questionId} className="confirm-question">
            {removeQuestion(machine.name)}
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
              Remove
            </button>
          </span>
        </div>
      ) : (
        <div>
          <button type="button" className="text-btn danger" ref={removeRef} onClick={() => ask(true)}>
            <TrashIcon />
            Remove this machine
          </button>
        </div>
      )}
      {failure && (
        <p className="field-error" role="alert">
          {failure}
        </p>
      )}
    </>
  );
}
