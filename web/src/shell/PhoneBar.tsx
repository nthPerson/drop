import type { RefObject } from "react";
import type { RegisteredMe } from "../device/DeviceGate";
import { BackIcon, MenuIcon } from "../ui/icons";
import type { ShellView } from "./Sidebar";

interface Props {
  me: RegisteredMe;
  view: ShellView;
  /** The view's name: `VIEW_TITLES[view]`, or the machine's name on its page. */
  title: string;
  onBack: () => void;
  onMenu: () => void;
  /** The Menu button, for the sheet to hand focus back to when it closes. */
  menuRef: RefObject<HTMLButtonElement | null>;
  /** The view's `h1`, which gets focus when the app changes the view. */
  titleRef: RefObject<HTMLHeadingElement | null>;
}

/** The phone layout's top bar: "Drop" and this device in the feed; a back arrow and the view's name elsewhere. */
export function PhoneBar({ me, view, title, onBack, onMenu, menuRef, titleRef }: Props) {
  return (
    <header className="topbar phonebar">
      {view === "feed" ? (
        <div className="phonebar-title">
          <h1 className="brand" tabIndex={-1} ref={titleRef}>
            Drop
          </h1>
          <span className="this-device">
            this device: <strong>{me.device.name}</strong>
          </span>
        </div>
      ) : (
        <div className="phonebar-title">
          <button type="button" className="icon-btn" aria-label="Back" onClick={onBack}>
            <BackIcon />
          </button>
          <h1 className="view-title" tabIndex={-1} ref={titleRef}>
            {title}
          </h1>
        </div>
      )}
      <button type="button" className="icon-btn" aria-label="Menu" aria-haspopup="dialog" ref={menuRef} onClick={onMenu}>
        <MenuIcon />
      </button>
    </header>
  );
}
