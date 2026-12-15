import { useEffect, useRef, type RefObject } from "react";
import type { DeviceInfo, ServerLimits } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import type { Route } from "../lib/route";
import { MachineList } from "../machines/MachineList";
import { CloseIcon, SettingsIcon } from "../ui/icons";
import { StorageMeter } from "../ui/StorageMeter";
import { RouteLink } from "./RouteLink";
import { PinnedRow, type ShellView } from "./Sidebar";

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
  onClose: () => void;
  /** Gets focus back when the sheet closes. */
  returnFocus: RefObject<HTMLElement | null>;
}

/**
 * The phone layout's menu: a bottom sheet over a dimmed screen. It is not a history entry; the
 * close button, Escape and a tap on the dimmed area close it, and so does following any of its
 * links. The shell behind it is inert.
 */
export function MenuSheet({
  me,
  view,
  machine,
  devices,
  devicesError,
  onRetryDevices,
  onNavigate,
  server,
  pinned,
  onClose,
  returnFocus,
}: Props) {
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      returnFocus.current?.focus();
    };
  }, [onClose, returnFocus]);

  return (
    <div className="sheet-layer">
      <div className="backdrop" data-testid="sheet-backdrop" onClick={onClose} />
      <div className="bottom-sheet" role="dialog" aria-modal="true" aria-labelledby="menu-sheet-title">
        <div className="bottom-sheet-head">
          <h2 id="menu-sheet-title" className="bottom-sheet-title">
            Menu
          </h2>
          <button type="button" className="icon-btn" aria-label="Close" ref={closeRef} onClick={onClose}>
            <CloseIcon />
          </button>
        </div>
        <nav aria-label="Views">
          <PinnedRow view={view} count={pinned} onNavigate={onNavigate} onClick={onClose} />
          <RouteLink
            className="nav-row"
            route={{ view: "settings" }}
            onNavigate={onNavigate}
            aria-current={view === "settings" ? "page" : undefined}
            onClick={onClose}
          >
            <SettingsIcon />
            Settings
          </RouteLink>
        </nav>
        <MachineList
          id="menu"
          me={me}
          devices={devices}
          error={devicesError}
          onRetry={onRetryDevices}
          onNavigate={onNavigate}
          current={machine}
          onOpen={onClose}
        />
        <section aria-labelledby="menu-storage-title">
          <h2 id="menu-storage-title" className="section-label">
            Storage
          </h2>
          <StorageMeter server={server} id="menu-storage" />
        </section>
      </div>
    </div>
  );
}
