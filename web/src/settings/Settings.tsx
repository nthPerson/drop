import { useState, type FormEvent } from "react";
import { api, SignedOutError } from "../api/client";
import { BROWSER_ON_HINT, DEVICES_LOAD_FAILED, INSTALL_HINT } from "../api/deliveries";
import { ApiError, type Device, type DeviceInfo } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import { byName } from "../lib/names";
import { isStandalone, useInstall } from "../lib/standalone";
import { adoptMachine, leaveMachine } from "../machines/browserOn";
import { StorageMeter } from "../ui/StorageMeter";
import { AddMachine } from "./AddMachine";
import { Connector } from "./Connector";
import { Devices } from "./Devices";
import { Notifications } from "./Notifications";
import { ShareFromApps } from "./ShareFromApps";

interface Props {
  me: RegisteredMe;
  /** The live devices, `null` until the first answer: the machines this browser can be on. */
  devices: DeviceInfo[] | null;
  /** The last request for the devices failed. */
  devicesError: boolean;
  onRetryDevices: () => void;
  /** Called with the server's copy of this device after a rename. */
  onRenamed: (device: Device) => void;
  /** "This browser is on" changed which device this browser is; `null` when it has none left. */
  onDeviceChanged: (device: Device | null) => void;
}

/**
 * Settings: the sections whose milestones have landed (This device, Add a machine, Phones, tablets
 * and browsers, Claude connector, Share from other apps, Storage).
 */
export function Settings({ me, devices, devicesError, onRetryDevices, onRenamed, onDeviceChanged }: Props) {
  const kind = me.device.kind;
  // This browser is a machine whose agent shows its own notification for each delivery.
  const agentNotifies =
    kind === "machine" && devices?.find((d) => d.id === me.device.id)?.agent?.notifies === true;
  return (
    <main className="view settings">
      <div className="settings-inner">
        <section className="settings-section" aria-labelledby="settings-device">
          <h2 id="settings-device" className="settings-heading">
            This device
          </h2>
          {kind === "machine" ? (
            <FixedName name={me.device.name} />
          ) : (
            <DeviceName key={me.device.id} me={me} onRenamed={onRenamed} />
          )}
          {(kind === "browser" || kind === "machine") && (
            <BrowserOn
              me={me}
              devices={devices}
              devicesError={devicesError}
              onRetryDevices={onRetryDevices}
              onDeviceChanged={onDeviceChanged}
            />
          )}
          <Notifications kind={kind} agentNotifies={agentNotifies} />
          {!isStandalone() && <Install />}
        </section>
        <AddMachine />
        <Devices me={me} devices={devices} onChanged={onRetryDevices} onDeviceChanged={onDeviceChanged} />
        <Connector />
        <ShareFromApps />
        <section className="settings-section" aria-labelledby="settings-storage">
          <h2 id="settings-storage" className="settings-heading">
            Storage
          </h2>
          <StorageMeter server={me.server} id="settings-storage-meter" />
          <p className="muted settings-note">Items expire after {me.server.expiry_days} days unless pinned.</p>
        </section>
      </div>
    </main>
  );
}

/** Installing Drop as an app: the browser's own dialog when it offers one, else how to. */
function Install() {
  const install = useInstall();
  return (
    <div className="settings-form">
      <p className="settings-label">Install as an app</p>
      {install ? (
        <div className="field-row">
          <button type="button" className="primary-btn" onClick={install}>
            Install Drop
          </button>
        </div>
      ) : (
        <p className="muted settings-note">{INSTALL_HINT}</p>
      )}
    </div>
  );
}

/** A machine's name, which only enrolment sets (`PATCH` answers `machine_name_fixed`). */
function FixedName({ name }: { name: string }) {
  return (
    <div className="settings-form">
      <p className="settings-label">Name</p>
      <p className="settings-value">{name}</p>
      <p className="muted settings-note">A machine keeps the name it was enrolled with.</p>
    </div>
  );
}

/**
 * "This browser is on": a browser on an enrolled machine takes the machine's device, so items sent
 * to that machine are for it here. Its own device is kept to switch back (`machines/browserOn.ts`).
 */
function BrowserOn({ me, devices, devicesError, onRetryDevices, onDeviceChanged }: Omit<Props, "onRenamed">) {
  const machines: Device[] = (devices ?? []).filter((d) => d.kind === "machine").sort(byName);
  const onMachine = me.device.kind === "machine";
  // Until the list has loaded, the machine this browser is on is still the one shown.
  if (onMachine && !machines.some((m) => m.id === me.device.id)) machines.unshift(me.device);

  const choose = (id: string) => {
    if (id === "") {
      onDeviceChanged(leaveMachine(devices ?? []));
      return;
    }
    const machine = machines.find((m) => m.id === id);
    if (machine) onDeviceChanged(adoptMachine(me.device, machine));
  };

  return (
    <div className="settings-form">
      <label htmlFor="settings-browser-on">This browser is on</label>
      <p id="settings-browser-on-hint" className="muted settings-note">
        {BROWSER_ON_HINT}
      </p>
      <div className="field-row">
        <select
          id="settings-browser-on"
          className="field"
          value={onMachine ? me.device.id : ""}
          disabled={devices === null}
          aria-describedby="settings-browser-on-hint"
          onChange={(e) => choose(e.target.value)}
        >
          <option value="">Not on a machine</option>
          {machines.map((m) => (
            <option key={m.id} value={m.id}>
              {m.name}
            </option>
          ))}
        </select>
      </div>
      {/* Without the list there is nothing to choose; on the phone nothing else would say why. */}
      {devicesError && (
        <div className="devices-error">
          <p className="devices-error-text">{DEVICES_LOAD_FAILED}</p>
          <button type="button" className="text-btn" onClick={onRetryDevices}>
            Try again
          </button>
        </div>
      )}
    </div>
  );
}

function DeviceName({ me, onRenamed }: Pick<Props, "me" | "onRenamed">) {
  const [name, setName] = useState(me.device.name);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const trimmed = name.trim();

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!trimmed || trimmed === me.device.name) return;
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const device = await api<Device>(`/devices/${me.device.id}`, { method: "PATCH", body: { name: trimmed } });
      setName(device.name);
      setSaved(true);
      onRenamed(device);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) setError("Another device already has this name.");
      else if (err instanceof ApiError) setError(err.message);
      // Signed out: the app-wide banner says so.
      else if (!(err instanceof SignedOutError)) setError("Can't reach the Drop server.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="settings-form" onSubmit={(e) => void submit(e)}>
      <label htmlFor="settings-device-name">Name</label>
      <p id="settings-device-hint" className="muted settings-note">
        Other devices see this name next to what you send.
      </p>
      <div className="field-row">
        <input
          id="settings-device-name"
          className="field"
          type="text"
          value={name}
          maxLength={64}
          autoComplete="off"
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? "settings-device-error" : "settings-device-hint"}
          onChange={(e) => {
            setName(e.target.value);
            setSaved(false);
          }}
        />
        <button type="submit" className="primary-btn" disabled={busy || !trimmed || trimmed === me.device.name}>
          Save
        </button>
      </div>
      {error && (
        <p id="settings-device-error" className="field-error" role="alert">
          {error}
        </p>
      )}
      <p className="muted settings-note" role="status">
        {saved ? "Saved." : ""}
      </p>
    </form>
  );
}
