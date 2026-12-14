import { useCallback, useEffect, useState } from "react";
import { api, onSignedOut, waitForSignIn } from "./api/client";
import type { Device, Item, Me } from "./api/types";
import { DeviceGate, type RegisteredMe } from "./device/DeviceGate";
import { Composer } from "./feed/Composer";
import { Feed } from "./feed/Feed";
import { formatBytes } from "./lib/format";

export function App() {
  const [signedOut, setSignedOut] = useState(false);

  useEffect(() => onSignedOut(() => setSignedOut(true)), []);

  useEffect(() => {
    if (!signedOut) return;
    let live = true;
    void waitForSignIn().then(() => {
      if (live) setSignedOut(false);
    });
    return () => {
      live = false;
    };
  }, [signedOut]);

  return (
    <div className="app">
      {signedOut && <SignedOutBanner />}
      <DeviceGate>{(me) => <Shell me={me} signedOut={signedOut} />}</DeviceGate>
    </div>
  );
}

function SignedOutBanner() {
  return (
    <div className="banner" role="alert">
      <span>You're signed out. Uploads pause until you sign in again.</span>
      {/* A new tab keeps this page, and any upload in progress, alive while Access signs in. */}
      <button type="button" className="primary-btn" onClick={() => window.open("/", "_blank")}>
        Sign in again
      </button>
    </div>
  );
}

function Shell({ me, signedOut }: { me: RegisteredMe; signedOut: boolean }) {
  const [activity, setActivity] = useState(0);
  const [sent, setSent] = useState<Item | null>(null);
  const onActivity = useCallback(() => setActivity((n) => n + 1), []);
  const onSent = useCallback(
    (item: Item) => {
      setSent(item);
      onActivity();
    },
    [onActivity],
  );

  return (
    <div className="shell">
      <header className="topbar">
        <span className="brand">Drop</span>
        <span className="this-device">
          this device: <strong>{me.device.name}</strong>
        </span>
      </header>
      <Rail me={me} refreshKey={activity} />
      <Feed onActivity={onActivity} sent={sent} />
      <footer className="composer-slot">
        <Composer limits={me.server} signedOut={signedOut} onSent={onSent} />
      </footer>
    </div>
  );
}

/** Devices and storage; shown as a left rail on wide screens only. */
function Rail({ me, refreshKey }: { me: RegisteredMe; refreshKey: number }) {
  const [devices, setDevices] = useState<Device[] | null>(null);
  const [server, setServer] = useState(me.server);

  useEffect(() => {
    let live = true;
    void Promise.all([api<{ devices: Device[] }>("/devices"), api<Me>("/me")])
      .then(([list, fresh]) => {
        if (!live) return;
        setDevices(list.devices);
        setServer(fresh.server);
      })
      .catch(() => {
        // Keep the last figures; the feed and the banner report connection problems.
      });
    return () => {
      live = false;
    };
  }, [refreshKey]);

  return (
    <aside className="rail" aria-label="Devices and storage">
      <section>
        <h2 className="rail-title">Devices</h2>
        {devices === null ? (
          <p className="muted">Loading…</p>
        ) : (
          <ul className="device-list">
            {devices.map((d) => (
              <li key={d.id} className={d.id === me.device.id ? "device current" : "device"}>
                <span className="device-name">{d.name}</span>
                <span className="device-kind">{d.id === me.device.id ? "this device" : d.kind}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h2 className="rail-title">Storage</h2>
        <meter className="storage-meter" min={0} max={server.quota_bytes} value={server.used_bytes} />
        <p className="muted storage-text">
          {formatBytes(server.used_bytes)} of {formatBytes(server.quota_bytes)} used
        </p>
      </section>
    </aside>
  );
}
