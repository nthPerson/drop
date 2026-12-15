import { useState, type FormEvent } from "react";
import { api, SignedOutError } from "../api/client";
import { ApiError, type Device } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import { StorageMeter } from "../ui/StorageMeter";
import { AddMachine } from "./AddMachine";

interface Props {
  me: RegisteredMe;
  /** Called with the server's copy of this device after a rename. */
  onRenamed: (device: Device) => void;
}

/** Settings: the sections whose milestones have landed (This device, Add a machine, Storage). */
export function Settings({ me, onRenamed }: Props) {
  return (
    <main className="view settings">
      <div className="settings-inner">
        <DeviceName me={me} onRenamed={onRenamed} />
        <AddMachine />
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

function DeviceName({ me, onRenamed }: Props) {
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
    <section className="settings-section" aria-labelledby="settings-device">
      <h2 id="settings-device" className="settings-heading">
        This device
      </h2>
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
    </section>
  );
}
