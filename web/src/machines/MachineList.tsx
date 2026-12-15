import type { HTMLAttributes } from "react";
import type { DeviceInfo } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import type { Route } from "../lib/route";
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
  /** Makes a machine row a drop target (Task 13). */
  dropProps?: (machine: DeviceInfo) => HTMLAttributes<HTMLAnchorElement>;
}

const byName = (a: DeviceInfo, b: DeviceInfo) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0);

/**
 * Machines (each opens its page, with its presence) and Phones and tablets (no page), in the
 * sidebar and the phone's menu sheet. Browsers are not listed: this one shows as "this device"
 * above. Presence dots are drawn on `--surface` only, which both containers are.
 */
export function MachineList({ id, me, devices, error, onRetry, onNavigate, current, onOpen, dropProps }: Props) {
  const machines = (devices ?? []).filter((d) => d.kind === "machine").sort(byName);
  const phones = (devices ?? []).filter((d) => d.kind === "phone").sort(byName);
  const thisDevice = (d: DeviceInfo) =>
    d.id === me.device.id && (
      <>
        {" "}
        <span className="device-note">this device</span>
      </>
    );

  return (
    <>
      <section className="devices" aria-labelledby={`${id}-machines`}>
        <h2 id={`${id}-machines`} className="section-label">
          Machines
        </h2>
        {devices === null ? (
          !error && <p className="muted devices-loading">Loading…</p>
        ) : machines.length === 0 ? (
          <p className="muted devices-loading">No machines yet.</p>
        ) : (
          <ul className="device-list" aria-labelledby={`${id}-machines`}>
            {machines.map((d) => {
              const online = d.online === true;
              return (
                <li key={d.id}>
                  <RouteLink
                    className="nav-row machine-row"
                    route={{ view: "machine", name: d.name }}
                    onNavigate={onNavigate}
                    onClick={onOpen}
                    aria-current={d.name === current ? "page" : undefined}
                    {...dropProps?.(d)}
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
        {error && (
          <div className="devices-error">
            <p className="devices-error-text">Could not load devices.</p>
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
