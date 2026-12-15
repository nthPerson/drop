import { useId, useLayoutEffect, useRef, useState } from "react";
import { ACTION_TIMEOUT_MS, api, DEVICE_KEY } from "../api/client";
import { removeDeviceQuestion, removeErrorText } from "../api/deliveries";
import { ApiError, type Device, type DeviceInfo } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import { byName } from "../lib/names";
import { ignoreRepeatedPress } from "../picker/ToPicker";
import { ComputerIcon, PhoneIcon, TrashIcon } from "../ui/icons";

interface Props {
  me: RegisteredMe;
  /** The live devices, `null` until the first answer. */
  devices: DeviceInfo[] | null;
  /** Asks for the devices again, after one is removed. */
  onChanged: () => void;
  /** This browser's own device was removed: it has none left, and a name is asked for. */
  onDeviceChanged: (device: Device | null) => void;
}

/**
 * Settings → Phones, tablets and browsers: every live phone, tablet and browser, each with Remove
 * (a machine is removed on its own page; the Claude connector and the iPhone Shortcut are turned
 * off in their own sections, never removed). The device in use can be removed too: this browser
 * then has no device, and the name sheet appears, as on a first visit.
 */
export function Devices({ me, devices, onChanged, onDeviceChanged }: Props) {
  // Removed here: the row goes at once, before the list is asked for again.
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const headingRef = useRef<HTMLHeadingElement>(null);
  if (devices === null) return null;
  const live = devices.filter((d) => !gone.has(d.id));
  const phones = live.filter((d) => d.kind === "phone").sort(byName);
  const browsers = live.filter((d) => d.kind === "browser").sort(byName);
  if (phones.length + browsers.length === 0) return null;

  const removed = (device: DeviceInfo) => {
    setGone((g) => new Set(g).add(device.id));
    // The row and its button are gone: focus goes to the section rather than the page's body.
    headingRef.current?.focus();
    if (device.id === me.device.id) {
      localStorage.removeItem(DEVICE_KEY);
      onDeviceChanged(null);
    }
    onChanged();
  };

  const list = (title: string, id: string, rows: DeviceInfo[]) =>
    rows.length > 0 && (
      <div className="settings-form">
        <h3 id={id} className="settings-label">
          {title}
        </h3>
        <ul className="device-list" aria-labelledby={id}>
          {rows.map((d) => (
            <DeviceRow key={d.id} device={d} thisDevice={d.id === me.device.id} onRemoved={removed} />
          ))}
        </ul>
      </div>
    );

  return (
    <section className="settings-section" aria-labelledby="settings-devices">
      <h2 id="settings-devices" className="settings-heading" ref={headingRef} tabIndex={-1}>
        Phones, tablets and browsers
      </h2>
      {list("Phones and tablets", "settings-phones", phones)}
      {list("Browsers", "settings-browsers", browsers)}
    </section>
  );
}

/**
 * One device with Remove, asked in place as "Remove this machine" is on a machine's page: focus
 * moves between Remove and the question's Cancel, a second press while the DELETE is in flight
 * sends nothing, and one that never answers is given up after `ACTION_TIMEOUT_MS`. A device that is
 * already gone (404) counts as removed.
 */
function DeviceRow({ device, thisDevice, onRemoved }: { device: DeviceInfo; thisDevice: boolean; onRemoved: (d: DeviceInfo) => void }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const questionId = useId();
  const removeRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const refocus = useRef<"cancel" | "remove" | null>(null);
  const inFlight = useRef(false);

  useLayoutEffect(() => {
    if (refocus.current === "cancel") cancelRef.current?.focus();
    if (refocus.current === "remove") removeRef.current?.focus();
    refocus.current = null;
  });

  const ask = (yes: boolean) => {
    refocus.current = yes ? "cancel" : "remove";
    setAsking(yes);
  };

  const remove = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setFailure(null);
    try {
      try {
        await api<void>(`/devices/${device.id}`, { method: "DELETE", timeoutMs: ACTION_TIMEOUT_MS });
      } catch (e) {
        if (!(e instanceof ApiError && e.status === 404)) throw e;
      }
      onRemoved(device);
    } catch (e) {
      // `null` when signed out: the app-wide banner says so instead.
      setFailure(removeErrorText(e, device.name));
      ask(false);
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };

  return (
    <li>
      <div className="device-row">
        {device.kind === "phone" ? <PhoneIcon /> : <ComputerIcon />}
        <span className="device-name">{device.name}</span>
        {thisDevice && <span className="device-note">this device</span>}
        {!asking && (
          // Named for its row (the visible word starts the name): the list has one Remove per device.
          <button type="button" className="text-btn danger" ref={removeRef} aria-label={`Remove ${device.name}`} onClick={() => ask(true)}>
            <TrashIcon />
            Remove
          </button>
        )}
      </div>
      {asking && (
        <div className="action-row confirm-row" role="group" aria-labelledby={questionId}>
          <span id={questionId} className="confirm-question">
            {removeDeviceQuestion(device.name, thisDevice)}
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
      )}
      {failure && (
        <p className="field-error" role="alert">
          {failure}
        </p>
      )}
    </li>
  );
}
