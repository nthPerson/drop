import type { Device, ServerLimits } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import { hrefFor } from "../lib/route";
import { ComputerIcon, FeedIcon, PhoneIcon, SettingsIcon } from "../ui/icons";
import { StorageMeter } from "../ui/StorageMeter";

/** The view the shell is showing (under an open preview, the list beneath it). */
export type ShellView = "feed" | "settings";

export const VIEW_TITLES: Record<ShellView, string> = { feed: "Feed", settings: "Settings" };

interface Props {
  me: RegisteredMe;
  view: ShellView;
  devices: Device[] | null;
  server: ServerLimits;
}

/** The desktop sidebar: who this is, the views, the devices, and storage at the bottom. */
export function Sidebar({ me, view, devices, server }: Props) {
  return (
    <aside className="sidebar" aria-label="Drop">
      <div className="sidebar-head">
        <span className="brand">Drop</span>
        <span className="this-device">
          this device: <strong>{me.device.name}</strong>
        </span>
      </div>
      <nav className="sidebar-nav" aria-label="Views">
        <a className="nav-row" href={hrefFor({ view: "feed" })} aria-current={view === "feed" ? "page" : undefined}>
          <FeedIcon />
          Feed
        </a>
      </nav>
      <DeviceList me={me} devices={devices} id="sidebar-devices" />
      <div className="sidebar-foot">
        <a
          className="nav-row"
          href={hrefFor({ view: "settings" })}
          aria-current={view === "settings" ? "page" : undefined}
        >
          <SettingsIcon />
          Settings
        </a>
        <section className="sidebar-storage" aria-labelledby="sidebar-storage-title">
          <h2 id="sidebar-storage-title" className="section-label">
            Storage
          </h2>
          <StorageMeter server={server} id="sidebar-storage" />
        </section>
      </div>
    </aside>
  );
}

/** Today's registered devices, this one marked; M2 turns this into Machines and Phones and tablets. */
export function DeviceList({ me, devices, id }: { me: RegisteredMe; devices: Device[] | null; id: string }) {
  return (
    <section className="devices">
      <h2 id={`${id}-title`} className="section-label">
        Devices
      </h2>
      {devices === null ? (
        <p className="muted devices-loading">Loading…</p>
      ) : (
        <ul className="device-list" aria-labelledby={`${id}-title`}>
          {devices.map((d) => (
            <li key={d.id} className="device-row">
              {d.kind === "phone" ? <PhoneIcon /> : <ComputerIcon />}
              <span className="device-name">{d.name}</span>
              {d.id === me.device.id && <span className="device-note">this device</span>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
