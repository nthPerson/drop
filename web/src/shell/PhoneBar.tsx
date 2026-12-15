import type { RefObject } from "react";
import type { RegisteredMe } from "../device/DeviceGate";
import { BackIcon, MenuIcon } from "../ui/icons";
import { VIEW_TITLES, type ShellView } from "./Sidebar";

interface Props {
  me: RegisteredMe;
  view: ShellView;
  onBack: () => void;
  onMenu: () => void;
  /** The Menu button, for the sheet to hand focus back to when it closes. */
  menuRef: RefObject<HTMLButtonElement | null>;
}

/** The phone layout's top bar: "Drop" and this device in the feed; a back arrow and the view's name elsewhere. */
export function PhoneBar({ me, view, onBack, onMenu, menuRef }: Props) {
  return (
    <header className="topbar phonebar">
      {view === "feed" ? (
        <div className="phonebar-title">
          <h1 className="brand">Drop</h1>
          <span className="this-device">
            this device: <strong>{me.device.name}</strong>
          </span>
        </div>
      ) : (
        <div className="phonebar-title">
          <button type="button" className="icon-btn" aria-label="Back" onClick={onBack}>
            <BackIcon />
          </button>
          <h1 className="view-title">{VIEW_TITLES[view]}</h1>
        </div>
      )}
      <button type="button" className="icon-btn" aria-label="Menu" aria-haspopup="dialog" ref={menuRef} onClick={onMenu}>
        <MenuIcon />
      </button>
    </header>
  );
}
