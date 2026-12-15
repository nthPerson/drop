import { useCallback, useEffect, useRef, useState } from "react";
import { api, onSignedOut, waitForSignIn } from "./api/client";
import type { Device, Item, Me } from "./api/types";
import { DeviceGate, type RegisteredMe } from "./device/DeviceGate";
import { Composer } from "./feed/Composer";
import { Feed } from "./feed/Feed";
import { useRoute } from "./lib/route";
import { useWide } from "./lib/useWide";
import { Preview } from "./preview/Preview";
import { Settings } from "./settings/Settings";
import { MenuSheet } from "./shell/MenuSheet";
import { PhoneBar } from "./shell/PhoneBar";
import { Sidebar, VIEW_TITLES, type ShellView } from "./shell/Sidebar";
import { Toast } from "./ui/Toast";

const isPinned = (item: Item) => item.pinned;
const PINNED_EMPTY = "Nothing is pinned. Pin an item to keep it past 30 days.";

export function App() {
  const [signedOut, setSignedOut] = useState(false);

  useEffect(() => onSignedOut(() => setSignedOut(true)), []);

  useEffect(() => {
    if (!signedOut) return;
    let live = true;
    void waitForSignIn().then(() => {
      if (live) setSignedOut(false);
    });
    return () => {
      live = false;
    };
  }, [signedOut]);

  return (
    <div className="app">
      {signedOut && <SignedOutBanner />}
      <DeviceGate>{(me, setDevice) => <Shell me={me} signedOut={signedOut} setDevice={setDevice} />}</DeviceGate>
    </div>
  );
}

function SignedOutBanner() {
  return (
    <div className="banner" role="alert">
      <span>You're signed out. Uploads pause until you sign in again.</span>
      {/* A new tab keeps this page, and any upload in progress, alive while Access signs in. */}
      <button type="button" className="primary-btn" onClick={() => window.open("/", "_blank")}>
        Sign in again
      </button>
    </div>
  );
}

function Shell({ me, signedOut, setDevice }: { me: RegisteredMe; signedOut: boolean; setDevice: (d: Device) => void }) {
  const wide = useWide();
  const { route, base, back, navigate } = useRoute();
  const [activity, setActivity] = useState(0);
  const [sent, setSent] = useState<Item | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLButtonElement>(null);
  const { devices, server, pinned } = useDevicesAndFigures(me, activity);

  const onActivity = useCallback(() => setActivity((n) => n + 1), []);
  const onSent = useCallback(
    (item: Item) => {
      setSent(item);
      onActivity();
    },
    [onActivity],
  );
  const onRenamed = useCallback(
    (device: Device) => {
      setDevice(device);
      onActivity(); // the device list shows the new name too
    },
    [setDevice, onActivity],
  );
  const closeMenu = useCallback(() => setMenuOpen(false), []);
  const openItem = useCallback((id: string) => navigate({ view: "item", id }), [navigate]);
  // Files dropped or pasted in any other view are sent from the feed, which is shown so their cards are seen.
  const onFeed = route.view === "feed";
  const showFeed = useCallback(() => {
    if (!onFeed) navigate({ view: "feed" });
  }, [onFeed, navigate]);

  // An item address keeps the list it was opened from mounted (and scrolled) under the preview.
  const previewId = route.view === "item" ? route.id : null;
  const view: ShellView = route.view === "item" ? base.view : route.view;
  const current = { ...me, server };
  // The sheet belongs to the phone layout; widening the window closes it (and frees the inert
  // shell) for good, so narrowing again does not bring it back unasked.
  if (wide && menuOpen) setMenuOpen(false);
  const sheetOpen = menuOpen && !wide;

  return (
    <>
      <div className={wide ? "shell shell-wide" : "shell"} inert={sheetOpen || previewId !== null || undefined}>
        {wide ? (
          <>
            <Sidebar me={me} view={view} devices={devices} server={server} pinned={pinned} />
            <header className="topbar titlebar">
              <h1 className="view-title">{VIEW_TITLES[view]}</h1>
            </header>
          </>
        ) : (
          <PhoneBar me={me} view={view} onBack={back} onMenu={() => setMenuOpen(true)} menuRef={menuRef} />
        )}
        {/* The feed and the composer stay mounted in every view, hidden outside the feed, so uploads,
            a half-written message, the scroll position and the event stream survive a visit elsewhere. */}
        <div className="feed-view" hidden={view !== "feed"}>
          <Feed onActivity={onActivity} sent={sent} thisDeviceId={me.device.id} wide={wide} onOpen={openItem} />
          <footer className="composer-slot">
            <Toast />
            <Composer limits={me.server} signedOut={signedOut} onSent={onSent} onFiles={showFeed} />
          </footer>
        </div>
        {view === "pinned" && (
          <>
            <Feed
              query="pinned=true"
              matches={isPinned}
              empty={PINNED_EMPTY}
              thisDeviceId={me.device.id}
              wide={wide}
              onOpen={openItem}
            />
            {/* No composer here; the phone's Copy feedback still needs its toast. */}
            <div className="toast-anchor">
              <Toast />
            </div>
          </>
        )}
        {view === "settings" && <Settings me={current} onRenamed={onRenamed} />}
      </div>
      {previewId !== null && (
        <Preview key={previewId} id={previewId} thisDeviceId={me.device.id} wide={wide} onClose={back} onRemoved={back} />
      )}
      {sheetOpen && (
        <MenuSheet
          me={me}
          view={view}
          devices={devices}
          server={server}
          pinned={pinned}
          onClose={closeMenu}
          returnFocus={menuRef}
        />
      )}
    </>
  );
}

/**
 * The device list and `/me`'s figures (storage, the pinned count), fetched again after any
 * activity in the feed: every live event, a pin or unpin elsewhere included.
 */
function useDevicesAndFigures(me: RegisteredMe, refreshKey: number) {
  const [devices, setDevices] = useState<Device[] | null>(null);
  const [server, setServer] = useState(me.server);
  const [pinned, setPinned] = useState(me.counts.pinned);

  useEffect(() => {
    let live = true;
    void Promise.all([api<{ devices: Device[] }>("/devices"), api<Me>("/me")])
      .then(([list, fresh]) => {
        if (!live) return;
        setDevices(list.devices);
        setServer(fresh.server);
        setPinned(fresh.counts.pinned);
      })
      .catch(() => {
        // Keep the last figures; the feed and the banner report connection problems.
      });
    return () => {
      live = false;
    };
  }, [refreshKey]);

  return { devices, server, pinned };
}
