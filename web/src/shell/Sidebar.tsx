import { unreadCountText } from "../api/deliveries";
import type { DeviceInfo, ServerLimits } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import type { Route } from "../lib/route";
import { MachineList } from "../machines/MachineList";
import { FeedIcon, SettingsIcon, StarIcon } from "../ui/icons";
import { StorageMeter } from "../ui/StorageMeter";
import { RouteLink } from "./RouteLink";

/** The view the shell is showing (under an open preview, the list beneath it). */
export type ShellView = "feed" | "pinned" | "settings" | "machine";

/** A machine's page is titled with the machine's name instead. */
export const VIEW_TITLES: Record<ShellView, string> = {
  feed: "Feed",
  pinned: "Pinned",
  settings: "Settings",
  machine: "Machine",
};

interface Props {
  me: RegisteredMe;
  view: ShellView;
  /** The machine whose page is shown. */
  machine?: string;
  devices: DeviceInfo[] | null;
  /** The last request for the devices failed. */
  devicesError: boolean;
  onRetryDevices: () => void;
  onNavigate: (to: Route) => void;
  server: ServerLimits;
  /** Live pinned items, from `/me`. */
  pinned: number;
  /** Live items for this device it has not seen, from `/me`. */
  unread: number;
}

/** The desktop sidebar: who this is, the views, the machines and phones, and storage at the bottom. */
export function Sidebar({ me, view, machine, devices, devicesError, onRetryDevices, onNavigate, server, pinned, unread }: Props) {
  return (
    <aside className="sidebar" aria-label="Drop">
      <div className="sidebar-head">
        <span className="brand">Drop</span>
        <span className="this-device">
          this device: <strong>{me.device.name}</strong>
        </span>
      </div>
      <nav className="sidebar-nav" aria-label="Views">
        <RouteLink
          className="nav-row"
          route={{ view: "feed" }}
          onNavigate={onNavigate}
          aria-current={view === "feed" ? "page" : undefined}
        >
          <FeedIcon />
          Feed
          {/* Named as a graphic, so the row's name is "Feed" then the count's words (the space keeps
              the two apart). Not a live region: it changes quietly as items are seen. */}
          {unread > 0 && (
            <>
              {" "}
              <span className="nav-count" role="img" aria-label={unreadCountText(unread)}>
                {unread}
              </span>
            </>
          )}
        </RouteLink>
        <PinnedRow view={view} count={pinned} onNavigate={onNavigate} />
      </nav>
      <MachineList
        id="sidebar"
        me={me}
        devices={devices}
        error={devicesError}
        onRetry={onRetryDevices}
        onNavigate={onNavigate}
        current={machine}
        dropTargets
      />
      <div className="sidebar-foot">
        <RouteLink
          className="nav-row"
          route={{ view: "settings" }}
          onNavigate={onNavigate}
          aria-current={view === "settings" ? "page" : undefined}
        >
          <SettingsIcon />
          Settings
        </RouteLink>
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

/** The row that opens the Pinned view, with the number of pinned items when there are any. */
export function PinnedRow({
  view,
  count,
  onNavigate,
  onClick,
}: {
  view: ShellView;
  count: number;
  onNavigate: (to: Route) => void;
  onClick?: () => void;
}) {
  return (
    <RouteLink
      className="nav-row"
      route={{ view: "pinned" }}
      onNavigate={onNavigate}
      aria-current={view === "pinned" ? "page" : undefined}
      aria-label={count > 0 ? `Pinned, ${count} ${count === 1 ? "item" : "items"}` : undefined}
      onClick={onClick}
    >
      <StarIcon filled={false} />
      Pinned
      {count > 0 && <span className="nav-count">{count}</span>}
    </RouteLink>
  );
}
