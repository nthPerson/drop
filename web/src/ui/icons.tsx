import type { ReactNode } from "react";

/**
 * Inline stroke icons on a 24-unit grid, drawn in `currentColor` so a CSS class colours them.
 * Always decorative: the control around an icon carries the words.
 */
function Icon({ children, filled = false, className }: { children: ReactNode; filled?: boolean; className?: string }) {
  return (
    <svg
      className={className ? `icon ${className}` : "icon"}
      viewBox="0 0 24 24"
      width="20"
      height="20"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

/** A chevron pointing down: a button that opens a list (the composer's "To:"). */
export const ChevronDownIcon = () => (
  <Icon>
    <path d="m7 10 5 5 5-5" />
  </Icon>
);

/** A tray: the feed. */
export const FeedIcon = () => (
  <Icon>
    <path d="M4 13.5h4.5l1.5 2.5h4l1.5-2.5H20" />
    <path d="M6.2 5.5h11.6L20 13.5V18a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 18v-4.5z" />
  </Icon>
);

/** Three sliders: settings. */
export const SettingsIcon = () => (
  <Icon>
    <path d="M4 7h3M11 7h9M4 12h9M17 12h3M4 17h3M11 17h9" />
    <circle cx="9" cy="7" r="2" />
    <circle cx="15" cy="12" r="2" />
    <circle cx="9" cy="17" r="2" />
  </Icon>
);

export const MenuIcon = () => (
  <Icon>
    <path d="M4 7h16M4 12h16M4 17h16" />
  </Icon>
);

/** A magnifier: the phone's Search button. */
export const SearchIcon = () => (
  <Icon>
    <circle cx="11" cy="11" r="6.5" />
    <path d="m20 20-4.4-4.4" />
  </Icon>
);

export const BackIcon = () => (
  <Icon>
    <path d="M19 12H5M11 6l-6 6 6 6" />
  </Icon>
);

export const CloseIcon = () => (
  <Icon>
    <path d="M6 6l12 12M18 6L6 18" />
  </Icon>
);

/** A screen: a computer or a browser on one. */
export const ComputerIcon = () => (
  <Icon>
    <rect x="3.5" y="4.5" width="17" height="11.5" rx="1.5" />
    <path d="M9 20h6M12 16v4" />
  </Icon>
);

/** A handset: a phone or tablet. */
export const PhoneIcon = () => (
  <Icon>
    <rect x="7" y="3" width="10" height="18" rx="2" />
    <path d="M11 17.5h2" />
  </Icon>
);

/** A chain link: a link item. */
export const LinkIcon = () => (
  <Icon>
    <path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1" />
    <path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1" />
  </Icon>
);

/** A page with a folded corner: a file. */
export const FileIcon = () => (
  <Icon>
    <path d="M6.5 3.5h7l4 4v12a1 1 0 0 1-1 1h-10a1 1 0 0 1-1-1v-15a1 1 0 0 1 1-1z" />
    <path d="M13.5 3.5v4h4" />
  </Icon>
);

/** Two pages: several loose files. */
export const FilesIcon = () => (
  <Icon>
    <path d="M8.5 6.5V4.5a1 1 0 0 1 1-1h6l3.5 3.5v10a1 1 0 0 1-1 1h-2" />
    <path d="M5.5 7.5h6l3.5 3.5v8.5a1 1 0 0 1-1 1H5.5a1 1 0 0 1-1-1v-11a1 1 0 0 1 1-1z" />
  </Icon>
);

/** A folder. */
export const FolderIcon = () => (
  <Icon>
    <path d="M3.5 7a1.5 1.5 0 0 1 1.5-1.5h4.2l2 2.5H19a1.5 1.5 0 0 1 1.5 1.5V18a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 18z" />
  </Icon>
);

/** A framed landscape: a picture without a thumbnail. */
export const ImageIcon = () => (
  <Icon>
    <rect x="3.5" y="4.5" width="17" height="15" rx="1.5" />
    <circle cx="9" cy="9.5" r="1.5" />
    <path d="M20.5 15.5l-5-5-9 9" />
  </Icon>
);

/** The pin toggle: an outline star, filled when pinned. */
export const StarIcon = ({ filled }: { filled: boolean }) => (
  <Icon filled={filled}>
    <path d="M12 3.8l2.5 5.1 5.6.8-4 4 .9 5.6-5-2.6-5 2.6.9-5.6-4-4 5.6-.8z" />
  </Icon>
);

/** A clock: an item about to expire. */
export const ClockIcon = ({ className }: { className?: string }) => (
  <Icon className={className}>
    <circle cx="12" cy="12" r="8.5" />
    <path d="M12 7.5V12l3 2" />
  </Icon>
);

/** A bin: Delete. */
export const TrashIcon = () => (
  <Icon>
    <path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l1 12.5h9l1-12.5M10 11v5M14 11v5" />
  </Icon>
);

/** Three dots: more actions. */
export const MoreIcon = () => (
  <Icon>
    <path d="M5.5 12h.01M12 12h.01M18.5 12h.01" strokeWidth="3" />
  </Icon>
);

/** A ring with a gap: a delivery in progress. */
export const RingIcon = ({ className }: { className?: string }) => (
  <Icon className={className}>
    <path d="M12 3.5a8.5 8.5 0 1 1-8.5 8.5" />
  </Icon>
);

/** A warning triangle: a delivery that failed. */
export const TriangleIcon = ({ className }: { className?: string }) => (
  <Icon className={className}>
    <path d="M12 4.2l8.6 15.3H3.4z" />
    <path d="M12 10v4.2M12 16.9h.01" />
  </Icon>
);

/** A crossed circle: a delivery that was cancelled or expired. */
export const XCircleIcon = ({ className }: { className?: string }) => (
  <Icon className={className}>
    <circle cx="12" cy="12" r="8.5" />
    <path d="M9.2 9.2l5.6 5.6M14.8 9.2l-5.6 5.6" />
  </Icon>
);

/** A tick: done (Copied). */
export const CheckIcon = ({ className }: { className?: string }) => (
  <Icon className={className}>
    <path d="M5 12.5l4.5 4.5L19 7.5" />
  </Icon>
);
