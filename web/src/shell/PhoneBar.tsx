import type { RefObject } from "react";
import { unreadCountText } from "../api/deliveries";
import type { RegisteredMe } from "../device/DeviceGate";
import { BackIcon, MenuIcon, SearchIcon } from "../ui/icons";
import type { ShellView } from "./Sidebar";

/** The phone's search panel, which the Search button opens and names. */
export const SEARCH_PANEL_ID = "search-panel";

interface Props {
  me: RegisteredMe;
  view: ShellView;
  /** The view's name: `VIEW_TITLES[view]`, or the machine's name on its page. */
  title: string;
  /** Live items for this device it has not seen, from `/me`. */
  unread: number;
  /** Whether the search panel is open (Feed and Pinned only). */
  searchOpen: boolean;
  /** Opens the search panel, or closes it (which clears the filters). */
  onSearch: () => void;
  /** The Search button, for Clear to hand focus to when the panel closes. */
  searchRef?: RefObject<HTMLButtonElement | null>;
  onBack: () => void;
  onMenu: () => void;
  /** The Menu button, for the sheet to hand focus back to when it closes. */
  menuRef: RefObject<HTMLButtonElement | null>;
  /** The view's `h1`, which gets focus when the app changes the view. */
  titleRef: RefObject<HTMLHeadingElement | null>;
}

/**
 * The phone layout's top bar: "Drop" and this device in the feed; a back arrow and the view's name
 * elsewhere. Beside the title, the unread count; in Feed and Pinned, the Search button.
 */
export function PhoneBar({ me, view, title, unread, searchOpen, onSearch, searchRef, onBack, onMenu, menuRef, titleRef }: Props) {
  // Named as a graphic and no live region, as on the sidebar's Feed row.
  const count =
    unread > 0 ? (
      <>
        {" "}
        <span className="nav-count" role="img" aria-label={unreadCountText(unread)}>
          {unread}
        </span>
      </>
    ) : null;
  return (
    <header className="topbar phonebar">
      {view === "feed" ? (
        <div className="phonebar-title">
          <h1 className="brand" tabIndex={-1} ref={titleRef}>
            Drop
          </h1>
          {count}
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
          {count}
        </div>
      )}
      {(view === "feed" || view === "pinned") && (
        <button
          type="button"
          className="icon-btn"
          aria-label={searchOpen ? "Close search" : "Search"}
          aria-expanded={searchOpen}
          aria-controls={SEARCH_PANEL_ID}
          ref={searchRef}
          onClick={onSearch}
        >
          <SearchIcon />
        </button>
      )}
      <button type="button" className="icon-btn" aria-label="Menu" aria-haspopup="dialog" ref={menuRef} onClick={onMenu}>
        <MenuIcon />
      </button>
    </header>
  );
}
