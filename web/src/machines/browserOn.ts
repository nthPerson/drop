import { DEVICE_KEY } from "../api/client";
import type { Device } from "../api/types";
import { isUlid } from "../lib/ids";

/**
 * "This browser is on <machine>" (Settings): the browser sends the machine's id as its device
 * (`DEVICE_KEY`), so items for that machine are marked for it here. Its own browser device's id
 * is kept under this key, to switch back.
 */
export const BROWSER_DEVICE_KEY = "drop.browserDevice";

const record = ({ id, name, kind }: Device): Device => ({ id, name, kind });

/** This browser becomes `machine`; the browser's own id is kept (moving between machines keeps the first). */
export function adoptMachine(current: Device, machine: Device): Device {
  if (current.kind !== "machine") localStorage.setItem(BROWSER_DEVICE_KEY, current.id);
  localStorage.setItem(DEVICE_KEY, machine.id);
  return record(machine);
}

/**
 * This browser is its own device again: the kept one when `devices` (the live ones) still has it,
 * else `null` and no device at all, so the app asks for a name. The device key is written first:
 * another tab reading between the two writes then never finds the kept id gone while the device
 * key still names the machine.
 */
export function leaveMachine(devices: readonly Device[]): Device | null {
  const own = localStorage.getItem(BROWSER_DEVICE_KEY);
  // A browser or phone only: never a machine, the Claude connector or the iPhone Shortcut (the
  // server ignores a device header naming either of the last two).
  const browser = devices.find((d) => d.id === own && (d.kind === "browser" || d.kind === "phone"));
  if (browser) localStorage.setItem(DEVICE_KEY, browser.id);
  else localStorage.removeItem(DEVICE_KEY);
  localStorage.removeItem(BROWSER_DEVICE_KEY);
  return browser ? record(browser) : null;
}

/**
 * At start, when `/me` knows no device: if the stored device was a machine that is gone and the
 * browser's own id is kept, use that instead. True when the caller should ask `/me` again.
 */
export function fallBackToBrowser(): boolean {
  const own = localStorage.getItem(BROWSER_DEVICE_KEY);
  localStorage.removeItem(BROWSER_DEVICE_KEY);
  // Storage is not the server: every request sends the device key, so only a ULID becomes it.
  if (own === null || !isUlid(own) || own === localStorage.getItem(DEVICE_KEY)) return false;
  localStorage.setItem(DEVICE_KEY, own);
  return true;
}
