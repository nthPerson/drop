import { useEffect, useRef, type RefObject } from "react";
import type { Device, ServerLimits } from "../api/types";
import type { RegisteredMe } from "../device/DeviceGate";
import { hrefFor } from "../lib/route";
import { CloseIcon, SettingsIcon } from "../ui/icons";
import { StorageMeter } from "../ui/StorageMeter";
import { DeviceList, type ShellView } from "./Sidebar";

interface Props {
  me: RegisteredMe;
  view: ShellView;
  devices: Device[] | null;
  server: ServerLimits;
  onClose: () => void;
  /** Gets focus back when the sheet closes. */
  returnFocus: RefObject<HTMLElement | null>;
}

/**
 * The phone layout's menu: a bottom sheet over a dimmed screen. It is not a history entry; the
 * close button, Escape and a tap on the dimmed area close it. The shell behind it is inert.
 */
export function MenuSheet({ me, view, devices, server, onClose, returnFocus }: Props) {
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
          <a
            className="nav-row"
            href={hrefFor({ view: "settings" })}
            aria-current={view === "settings" ? "page" : undefined}
            onClick={onClose}
          >
            <SettingsIcon />
            Settings
          </a>
        </nav>
        <DeviceList me={me} devices={devices} id="menu-devices" />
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
