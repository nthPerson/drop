import { useCallback, useEffect, useRef, useState } from "react";
import { DEVICE_KEY, onSignedOut, waitForSignIn } from "./api/client";
import type { Device, Item } from "./api/types";
import { DeviceGate, type RegisteredMe } from "./device/DeviceGate";
import { Composer } from "./feed/Composer";
import { ComposerContext, useComposerBridge } from "./feed/ComposerContext";
import { Feed } from "./feed/Feed";
import { onSeenRecorded } from "./feed/useSeen";
import { useRoute } from "./lib/route";
import { goHome, isStandalone } from "./lib/standalone";
import { useWide } from "./lib/useWide";
import { leaveMachine } from "./machines/browserOn";
import { MachinePage } from "./machines/MachinePage";
import { useDevices, useFigures } from "./machines/useDevices";
import { Preview } from "./preview/Preview";
import { Settings } from "./settings/Settings";
import { MenuSheet } from "./shell/MenuSheet";
import { PhoneBar } from "./shell/PhoneBar";
import { Sidebar, VIEW_TITLES, type ShellView } from "./shell/Sidebar";
import { drainOutbox, feedSink, pageOutbox } from "./share/outbox";
import { showToast, Toast } from "./ui/Toast";

const isPinned = (item: Item) => item.pinned;
const PINNED_EMPTY = "Nothing is pinned. Pin an item to keep it past 30 days.";
/** A share Drop could not take is said for longer than a "Copied". */
const SHARE_TOAST_MS = 6000;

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
      <DeviceGate>
        {(me, setDevice, followDevice) => (
          <Shell me={me} signedOut={signedOut} setDevice={setDevice} followDevice={followDevice} />
        )}
      </DeviceGate>
    </div>
  );
}

function SignedOutBanner() {
  // In a browser, a new tab keeps this page, and any upload in progress, alive while Access signs
  // in. The installed app signs in in place: a new window would be the browser, with its own
  // cookies. Shares waiting in the outbox are sent once the app is back.
  const standalone = isStandalone();
  return (
    <div className="banner" role="alert">
      <span>
        {standalone
          ? "You're signed out. Uploads in progress start again after you sign in."
          : "You're signed out. Uploads pause until you sign in again."}
      </span>
      <button type="button" className="primary-btn" onClick={() => (standalone ? goHome() : window.open("/", "_blank"))}>
        Sign in again
      </button>
    </div>
  );
}

interface ShellProps {
  me: RegisteredMe;
  signedOut: boolean;
  setDevice: (device: Device | null) => void;
  /** Shows the device this browser's requests now name (another tab may have changed it). */
  followDevice: () => void;
}

function Shell({ me, signedOut, setDevice, followDevice }: ShellProps) {
  const wide = useWide();
  const { route, base, origin, back, navigate } = useRoute();
  const [activity, setActivity] = useState(0);
  const [sent, setSent] = useState<Item | null>(null);
  // The last item deleted from its preview; the list under it drops the card once the preview is gone.
  const [removed, setRemoved] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLButtonElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  // Both refetch after any activity in the feed: every live event, a pin or unpin elsewhere included.
  // The user's own changes to the devices reload them at once instead.
  const { devices, error: devicesError, reload: reloadDevices } = useDevices(activity);
  // The composer's sending and its "To:", for the machine list's drop targets and a machine's page.
  const composer = useComposerBridge();
  const { server, pinned, unread, reload: reloadFigures } = useFigures(me, activity);
  // A seen recorded here: the count follows at once, not when the `item.seen` event comes.
  useEffect(() => onSeenRecorded(reloadFigures), [reloadFigures]);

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
      reloadDevices();
    },
    [setDevice, reloadDevices],
  );
  const closeMenu = useCallback(() => setMenuOpen(false), []);
  const openItem = useCallback((id: string) => navigate({ view: "item", id }), [navigate]);
  const removedInPreview = useCallback(
    (id: string) => {
      setRemoved(id);
      back();
    },
    [back],
  );
  // Files dropped or pasted in any other view are sent from the feed, which is shown so their cards are seen.
  const onFeed = route.view === "feed";
  const showFeed = useCallback(() => {
    if (!onFeed) navigate({ view: "feed" });
  }, [onFeed, navigate]);
  const sendHere = useCallback(() => navigate({ view: "feed" }), [navigate]);
  const onMachineRemoved = useCallback(() => {
    // Its page is gone: Back should not lead there.
    navigate({ view: "feed" }, { replace: true });
    reloadDevices();
  }, [navigate, reloadDevices]);

  // This browser was on a machine that is no longer live (removed here, in another tab or from the
  // command line): it is its own browser device again, or, if that is gone too, it asks for a name.
  // Tabs share the stored device: when another tab has already moved on, this one follows it and
  // touches nothing, or it would undo that tab's fallback.
  useEffect(() => {
    if (me.device.kind !== "machine" || devices === null) return;
    if (devices.some((d) => d.id === me.device.id)) return;
    if (localStorage.getItem(DEVICE_KEY) === me.device.id) setDevice(leaveMachine(devices));
    else followDevice();
  }, [devices, me.device, setDevice, followDevice]);

  // Shares from other apps wait in the outbox (the service worker's share target) until a page with a
  // device sends them, to the feed: now, and whenever the app comes back to the front.
  const composerApi = composer.api;
  useEffect(() => {
    const sink = feedSink(composerApi, (message) => showToast(message, SHARE_TOAST_MS));
    const drain = () => {
      if (document.visibilityState !== "visible") return;
      pageOutbox().then(
        (store) => drainOutbox(store, sink).catch(() => {}),
        () => {}, // no IndexedDB: nothing can have been shared
      );
    };
    drain();
    document.addEventListener("visibilitychange", drain);
    return () => document.removeEventListener("visibilitychange", drain);
  }, [composerApi]);

  // An item address keeps the list it was opened from mounted (and scrolled) under the preview.
  const previewId = route.view === "item" ? route.id : null;
  const view: ShellView = route.view === "item" ? base.view : route.view;
  const machineName = route.view === "machine" ? route.name : undefined;
  const title = machineName ?? VIEW_TITLES[view];

  // When the app changes the view (a link in the sidebar or the menu, the back arrow, a button),
  // focus moves to the new view's title. Not on the first render, not for an address typed or the
  // browser's own Back, and not when the preview opens or closes: the view under it stays.
  const viewKey = machineName === undefined ? view : `machine/${machineName}`;
  const shownView = useRef(viewKey);
  useEffect(() => {
    if (shownView.current === viewKey) return;
    shownView.current = viewKey;
    if (origin === "app") titleRef.current?.focus();
  }, [viewKey, origin]);

  const current = { ...me, server };
  // The sheet belongs to the phone layout; widening the window closes it (and frees the inert
  // shell) for good, so narrowing again does not bring it back unasked.
  if (wide && menuOpen) setMenuOpen(false);
  const sheetOpen = menuOpen && !wide;
  const deviceProps = { devices, devicesError, onRetryDevices: reloadDevices, onNavigate: navigate };
  // Given to the lists only after the preview has closed and the shell is no longer inert, so the
  // focus they move lands. Both lists drop the card; only the one shown moves the focus.
  const removedProps = { removed: previewId === null ? removed : null, titleRef };

  return (
    <ComposerContext value={composer.api}>
      <div className={wide ? "shell shell-wide" : "shell"} inert={sheetOpen || previewId !== null || undefined}>
        {wide ? (
          <>
            <Sidebar
              me={me}
              view={view}
              machine={machineName}
              server={server}
              pinned={pinned}
              unread={unread}
              {...deviceProps}
            />
            <header className="topbar titlebar">
              <h1 className="view-title" tabIndex={-1} ref={titleRef}>
                {title}
              </h1>
            </header>
          </>
        ) : (
          <PhoneBar
            me={me}
            view={view}
            title={title}
            onBack={back}
            onMenu={() => setMenuOpen(true)}
            menuRef={menuRef}
            titleRef={titleRef}
          />
        )}
        {/* The feed and the composer stay mounted in every view, hidden outside the feed, so uploads,
            a half-written message, the scroll position and the event stream survive a visit elsewhere.
            A list is loaded afresh for each device this browser is on: which items are marked for it,
            and which it has seen, are that device's. */}
        <div className="feed-view" hidden={view !== "feed"}>
          <Feed
            key={me.device.id}
            onActivity={onActivity}
            sent={sent}
            devices={devices}
            devicesError={devicesError}
            onRetryDevices={reloadDevices}
            thisDeviceId={me.device.id}
            wide={wide}
            onOpen={openItem}
            {...removedProps}
          />
          <footer className="composer-slot">
            <Toast />
            <Composer
              limits={me.server}
              signedOut={signedOut}
              onSent={onSent}
              onFiles={showFeed}
              devices={devices}
              devicesError={devicesError}
              onRetryDevices={reloadDevices}
              wide={wide}
              handle={composer.handle}
            />
          </footer>
        </div>
        {view === "pinned" && (
          <>
            <Feed
              key={me.device.id}
              query="pinned=true"
              matches={isPinned}
              empty={PINNED_EMPTY}
              devices={devices}
              devicesError={devicesError}
              onRetryDevices={reloadDevices}
              thisDeviceId={me.device.id}
              wide={wide}
              onOpen={openItem}
              {...removedProps}
            />
            {/* No composer here; the phone's Copy feedback still needs its toast. */}
            <div className="toast-anchor">
              <Toast />
            </div>
          </>
        )}
        {machineName !== undefined && (
          <MachinePage
            key={machineName}
            name={machineName}
            me={me}
            devices={devices}
            error={devicesError}
            onRetry={reloadDevices}
            refreshKey={activity}
            onSendHere={sendHere}
            onRemoved={onMachineRemoved}
          />
        )}
        {view === "settings" && (
          <Settings
            me={current}
            devices={devices}
            devicesError={devicesError}
            onRetryDevices={reloadDevices}
            onRenamed={onRenamed}
            onDeviceChanged={setDevice}
          />
        )}
      </div>
      {previewId !== null && (
        <Preview
          key={previewId}
          id={previewId}
          devices={devices}
          devicesError={devicesError}
          onRetryDevices={reloadDevices}
          thisDeviceId={me.device.id}
          wide={wide}
          onClose={back}
          onRemoved={removedInPreview}
        />
      )}
      {sheetOpen && (
        <MenuSheet
          me={me}
          view={view}
          machine={machineName}
          server={server}
          pinned={pinned}
          onClose={closeMenu}
          returnFocus={menuRef}
          {...deviceProps}
        />
      )}
    </ComposerContext>
  );
}
