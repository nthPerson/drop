import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, DEVICE_KEY, SignedOutError, waitForSignIn } from "../api/client";
import { ApiError, type Device, type Me } from "../api/types";
import { isStandalone } from "../lib/standalone";
import { fallBackToBrowser } from "../machines/browserOn";

export type RegisteredMe = Me & { device: Device };

/** A failed follow of another tab's device is tried again this many times… */
export const FOLLOW_RETRIES = 3;
/** …after this long, doubling each time (1, 2 and 4 seconds). */
export const FOLLOW_RETRY_MS = 1000;

interface UaInfo {
  name: string;
  kind: "browser" | "phone";
  platform: string;
}

/**
 * A `"iPhone – Safari"` style default name, the device kind and the platform, from the user agent.
 * The installed app is "app" (`"iPhone – app"`): on iPhone the Home Screen app and the Safari tab
 * keep separate storage, so they are separate devices.
 */
export function describeUserAgent(ua: string, maxTouchPoints = 0, standalone = false): UaInfo {
  const browser = standalone
    ? "app"
    : /EdgiOS|Edg\//.test(ua)
    ? "Edge"
    : /SamsungBrowser/.test(ua)
      ? "Samsung Internet"
      : /OPR\//.test(ua)
        ? "Opera"
        : /FxiOS|Firefox\//.test(ua)
          ? "Firefox"
          : /CriOS|Chrome\//.test(ua)
            ? "Chrome"
            : /Safari\//.test(ua)
              ? "Safari"
              : "Browser";

  let device: string;
  let platform: string;
  let kind: UaInfo["kind"] = "browser";
  if (/iPhone/.test(ua)) {
    [device, platform, kind] = ["iPhone", "iOS", "phone"];
  } else if (/iPad/.test(ua) || (/Macintosh/.test(ua) && maxTouchPoints > 1)) {
    [device, platform, kind] = ["iPad", "iPadOS", "phone"];
  } else if (/Android/.test(ua)) {
    [device, platform, kind] = [/Mobile/.test(ua) ? "Android phone" : "Android tablet", "Android", "phone"];
  } else if (/Macintosh|Mac OS X/.test(ua)) {
    [device, platform] = ["Mac", "macOS"];
  } else if (/Windows/.test(ua)) {
    [device, platform] = ["Windows", "Windows"];
  } else if (/CrOS/.test(ua)) {
    [device, platform] = ["Chromebook", "ChromeOS"];
  } else if (/Linux/.test(ua)) {
    [device, platform] = ["Linux", "Linux"];
  } else {
    [device, platform] = ["Device", ""];
  }
  return { name: `${device} – ${browser}`, kind, platform };
}

interface Props {
  /**
   * `setDevice` replaces this device's record, as after a rename in Settings or a change of
   * "This browser is on"; `null` leaves this browser without a device, and a name is asked for.
   * `followDevice` asks `/me` which device this browser's requests now name, and shows that one.
   */
  children: (me: RegisteredMe, setDevice: (device: Device | null) => void, followDevice: () => void) => ReactNode;
}

/** Loads `/me`; asks for a device name first when this browser is not registered yet. */
export function DeviceGate({ children }: Props) {
  const [me, setMe] = useState<Me | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoadError(null);
    for (;;) {
      try {
        const me = await api<Me>("/me");
        // The machine this browser was on is gone (removed while the page was closed): be the
        // browser's own device again.
        if (me.device === null && fallBackToBrowser()) continue;
        setMe(me);
        return;
      } catch (e) {
        if (e instanceof SignedOutError) {
          await waitForSignIn();
          continue;
        }
        setLoadError(e instanceof ApiError ? e.message : "Can't reach the Drop server.");
        return;
      }
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Every request reads the device from `localStorage`, which all tabs share. When another tab
  // changes it ("This browser is on", its fallback after a removal, naming this browser), this
  // tab shows what its requests now send. Only the newest follow, or this tab's own change made
  // since, counts: a late answer to an older one is dropped. A failed follow is tried again
  // `FOLLOW_RETRIES` times, `FOLLOW_RETRY_MS` apart and doubling; signed out, it waits for the
  // sign-in first, without spending a try. After the last, what is shown stays: the feed and the
  // banner report connection problems, and the next change or reload follows again.
  const following = useRef(0);
  const retryTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const followDevice = useCallback(() => {
    const request = ++following.current;
    clearTimeout(retryTimer.current);
    const current = () => request === following.current;
    const attempt = (retries: number) => {
      api<Me>("/me").then(
        (fresh) => {
          if (current()) setMe(fresh);
        },
        (e: unknown) => {
          if (!current()) return;
          if (e instanceof SignedOutError) {
            void waitForSignIn().then(() => {
              if (current()) attempt(retries);
            });
          } else if (retries < FOLLOW_RETRIES) {
            retryTimer.current = setTimeout(() => attempt(retries + 1), FOLLOW_RETRY_MS * 2 ** retries);
          }
        },
      );
    };
    attempt(0);
  }, []);
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === DEVICE_KEY || e.key === null) followDevice();
    };
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener("storage", onStorage);
      following.current++; // nothing in flight may land after this
      clearTimeout(retryTimer.current);
    };
  }, [followDevice]);

  // This tab's own change (Settings, a rename, a fallback) is newer than any follow in flight.
  const setDevice = useCallback((device: Device | null) => {
    following.current++;
    clearTimeout(retryTimer.current);
    setMe((m) => m && { ...m, device });
  }, []);

  if (loadError) {
    return (
      <div className="gate">
        <p role="alert">{loadError}</p>
        <button type="button" className="primary-btn" onClick={() => void load()}>
          Try again
        </button>
      </div>
    );
  }
  if (!me) return <div className="gate muted">Loading…</div>;
  if (!me.device) {
    return <NameDeviceSheet onRegistered={setDevice} />;
  }
  return <>{children(me as RegisteredMe, setDevice, followDevice)}</>;
}

function NameDeviceSheet({ onRegistered }: { onRegistered: (device: Device) => void }) {
  const [info] = useState(() => describeUserAgent(navigator.userAgent, navigator.maxTouchPoints, isStandalone()));
  const [name, setName] = useState(info.name);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return;
    setBusy(true);
    setError(null);
    try {
      const device = await api<Device>("/devices", {
        method: "POST",
        body: { name: trimmed, kind: info.kind, platform: info.platform },
      });
      localStorage.setItem(DEVICE_KEY, device.id);
      onRegistered(device);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) setError("That name is taken");
      else if (err instanceof ApiError) setError(err.message);
      else if (!(err instanceof SignedOutError)) setError("Can't reach the Drop server.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="gate">
      <form className="sheet" onSubmit={(e) => void submit(e)}>
        <h1 className="sheet-title">Drop</h1>
        <label htmlFor="device-name">Name this device</label>
        <p className="muted sheet-hint">Other devices see this name next to what you send.</p>
        <input
          id="device-name"
          type="text"
          value={name}
          autoComplete="off"
          autoFocus
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? "device-name-error" : undefined}
          onChange={(e) => setName(e.target.value)}
        />
        {error && (
          <p id="device-name-error" className="field-error" role="alert">
            {error}
          </p>
        )}
        <button type="submit" className="primary-btn" disabled={busy || !name.trim()}>
          Continue
        </button>
      </form>
    </div>
  );
}
