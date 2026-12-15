import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { DeviceInfo, Me, ServerLimits } from "../api/types";

/**
 * How long a refetch after activity waits for the activity to stop (trailing): a burst of events
 * (a CLI sending 55 items) costs one `/devices` and one `/me`, not one of each per event.
 */
export const REFRESH_DEBOUNCE_MS = 500;

/**
 * `GET <path>` at once on mount and on `reload()`, and again `REFRESH_DEBOUNCE_MS` after the last
 * change of `refreshKey`. An answer older than the newest request is dropped; a failure keeps the
 * last data and sets `error` until the next success.
 */
export function useRefreshed<T>(path: string, refreshKey: number): { data: T | null; error: boolean; reload: () => void } {
  const [state, setState] = useState<{ data: T | null; error: boolean }>({ data: null, error: false });
  const latest = useRef(0);
  const mounted = useRef(true);
  /** The `refreshKey` last acted on; `null` before the first load. */
  const seenKey = useRef<number | null>(null);

  const reload = useCallback(() => {
    const request = ++latest.current;
    const current = () => mounted.current && request === latest.current;
    api<T>(path).then(
      (data) => {
        if (current()) setState({ data, error: false });
      },
      () => {
        if (current()) setState((s) => ({ data: s.data, error: true }));
      },
    );
  }, [path]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    if (seenKey.current === refreshKey) return; // StrictMode's second run of the same effect
    const first = seenKey.current === null;
    seenKey.current = refreshKey;
    if (first) {
      reload();
      return;
    }
    const timer = setTimeout(reload, REFRESH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [refreshKey, reload]);

  return { data: state.data, error: state.error, reload };
}

/**
 * The live devices (`GET /devices`, contract C7), fetched again after activity: `refreshKey` goes
 * up on every live event, so `device.online`, `device.offline` and `device.updated` (a revoke
 * included) are followed. `devices` is `null` until the first answer; `error` is true while the
 * last request failed.
 */
export function useDevices(refreshKey: number): { devices: DeviceInfo[] | null; error: boolean; reload(): void } {
  const { data, error, reload } = useRefreshed<{ devices: DeviceInfo[] }>("/devices", refreshKey);
  return { devices: data?.devices ?? null, error, reload };
}

/**
 * `/me`'s figures (storage, the pinned count, the unread count), starting from the copy the app was
 * opened with and fetched again after activity, under the same debounce as the devices. A failure
 * keeps the last figures; the feed and the banner report connection problems.
 *
 * `unread` is per device: when `me.device` changes (Settings, another tab, a fallback) `/me` is
 * fetched again at once, and until an answer for that device is in, the count is 0 rather than
 * another device's. `reload()` fetches `/me` at once (after a seen this page recorded).
 */
export function useFigures(
  me: Me,
  refreshKey: number,
): { server: ServerLimits; pinned: number; unread: number; reload: () => void } {
  const { data, reload } = useRefreshed<Me>("/me", refreshKey);
  const device = me.device?.id ?? null;
  // The device the copy the app was opened with answered for: its counts are good for that one only.
  const [opened] = useState(device);
  const shownFor = useRef(device);
  useEffect(() => {
    if (shownFor.current === device) return;
    shownFor.current = device;
    reload();
  }, [device, reload]);
  const fresh = data ?? me;
  const answeredFor = data ? (data.device?.id ?? null) : opened;
  const unread = answeredFor === device ? fresh.counts.unread : 0;
  return { server: fresh.server, pinned: fresh.counts.pinned, unread, reload };
}
