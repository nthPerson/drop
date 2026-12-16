import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { DEVICE_KEY, onSignedOut, waitForSignIn } from "./api/client";
import { SIGNED_OUT_STANDALONE } from "./api/deliveries";
import type { Device, Item } from "./api/types";
import { DeviceGate, type RegisteredMe } from "./device/DeviceGate";
import { Composer } from "./feed/Composer";
import { ComposerContext, useComposerBridge } from "./feed/ComposerContext";
import { Feed } from "./feed/Feed";
import { FilterBar } from "./feed/FilterBar";
import { onSeenRecorded } from "./feed/useSeen";
import { EMPTY_FILTERS, type Filters, filterQuery, isFiltering, matchesFilters, NO_MATCH } from "./lib/filters";
import { useRoute } from "./lib/route";
import { goHome, isStandalone } from "./lib/standalone";
import { useWide } from "./lib/useWide";
import { leaveMachine } from "./machines/browserOn";
import { MachinePage } from "./machines/MachinePage";
import { useDevices, useFigures } from "./machines/useDevices";
import { Preview } from "./preview/Preview";
import { Settings } from "./settings/Settings";
import { MenuSheet } from "./shell/MenuSheet";
import { PhoneBar, SEARCH_PANEL_ID } from "./shell/PhoneBar";
import { Sidebar, VIEW_TITLES, type ShellView } from "./shell/Sidebar";
import { useUnreadBadge } from "./shell/useUnreadBadge";
import { feedSink, pageOutbox } from "./share/outbox";
import { ShareCards } from "./share/ShareCards";
import { showToast, Toast } from "./ui/Toast";

const isPinned = (item: Item) => item.pinned;
const PINNED_EMPTY = "Nothing is pinned. Pin an item to keep it past 30 days.";
const PINNED_QUERY = "pinned=true";

/** Whether `/` was pressed to reach the search field: no modifier, and not typed into a field. */
function isSearchKey(e: KeyboardEvent): boolean {
  if (e.key !== "/" || e.ctrlKey || e.altKey || e.metaKey || e.defaultPrevented || e.isComposing) return false;
  const target = e.target instanceof Element ? e.target : null;
  return !target?.closest("input, textarea, select, [contenteditable]:not([contenteditable='false'])");
}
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
  // cookies. Shares waiting in the outbox stay; an upload in the composer is lost with the page.
  const standalone = isStandalone();
  return (
    <div className="banner" role="alert">
      <span>
        {standalone
          ? SIGNED_OUT_STANDALONE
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
  useUnreadBadge(unread);

  // Search and filters (UI §8): one set for Feed and Pinned, kept across a preview and Settings,
  // and never in the address. The phone's search panel; closing it clears them.
  const [filters, setFilters] = useState<Filters>(EMPTY_FILTERS);
  const [searchOpen, setSearchOpen] = useState(false);
  const searchRef = useRef<HTMLInputElement>(null);
  const searchButtonRef = useRef<HTMLButtonElement>(null);
  // The count belongs to the list that reported it: a new query shows nothing until its list answers.
  const [counted, setCounted] = useState<{ query: string; total: number } | null>(null);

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

  // Shares from other apps wait in the outbox (the service worker's share target) for the owner's
  // "Add to feed", which sends them to the feed through the composer.
  const composerApi = composer.api;
  const shareSink = useMemo(() => feedSink(composerApi, (message) => showToast(message, SHARE_TOAST_MS)), [composerApi]);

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

  const filtering = isFiltering(filters);
  const q = filterQuery(filters);
  const listView = view === "feed" || view === "pinned";
  const resultQuery = view === "pinned" ? (q ? `${PINNED_QUERY}&${q}` : PINNED_QUERY) : q;
  const total = counted !== null && counted.query === resultQuery ? counted.total : null;
  const onTotal = useCallback((n: number) => setCounted({ query: resultQuery, total: n }), [resultQuery]);
  const resultMatches = useCallback((item: Item) => matchesFilters(item, filters), [filters]);
  const pinnedMatches = useCallback((item: Item) => isPinned(item) && matchesFilters(item, filters), [filters]);
  // On the phone the panel shows while it is open, and whenever something filters (the filters may
  // have been chosen on the desktop layout before the window narrowed).
  const panelOpen = !wide && listView && (searchOpen || filtering);
  const toggleSearch = () => {
    if (panelOpen) {
      setSearchOpen(false);
      setFilters(EMPTY_FILTERS);
    } else {
      setSearchOpen(true);
    }
  };
  // Opening the panel puts the focus in its field.
  useLayoutEffect(() => {
    if (searchOpen) searchRef.current?.focus();
  }, [searchOpen]);

  // `/` focuses the search field from anywhere but another field.
  const searchable = listView && previewId === null && !(menuOpen && !wide);
  useEffect(() => {
    if (!searchable) return;
    const onKey = (e: KeyboardEvent) => {
      const field = searchRef.current;
      if (!field || !isSearchKey(e)) return;
      e.preventDefault();
      field.focus();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [searchable]);

  const filterBar = (layout: "bar" | "panel") => (
    <FilterBar
      filters={filters}
      onChange={setFilters}
      total={total}
      devices={devices}
      thisDeviceId={me.device.id}
      layout={layout}
      inputRef={searchRef}
      // A panel shown only because something filtered closes on Clear, field and all.
      focusAfterClear={layout === "panel" && !searchOpen ? searchButtonRef : undefined}
    />
  );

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
              {listView && filterBar("bar")}
            </header>
          </>
        ) : (
          <div className="phone-top">
            <PhoneBar
              me={me}
              view={view}
              title={title}
              unread={unread}
              searchOpen={panelOpen}
              onSearch={toggleSearch}
              searchRef={searchButtonRef}
              onBack={back}
              onMenu={() => setMenuOpen(true)}
              menuRef={menuRef}
              titleRef={titleRef}
            />
            {panelOpen && (
              <div className="search-panel" id={SEARCH_PANEL_ID}>
                {filterBar("panel")}
              </div>
            )}
          </div>
        )}
        {/* The feed and the composer stay mounted in every view, hidden outside the feed, so uploads,
            a half-written message, the scroll position and the event stream survive a visit elsewhere.
            A list is loaded afresh for each device this browser is on: which items are marked for it,
            and which it has seen, are that device's. */}
        <div className="feed-view" hidden={view !== "feed"}>
          {/* While a search shows, the whole feed stays mounted under it, hidden, and keeps its place. */}
          <div className="feed-all" hidden={filtering}>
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
          </div>
          {/* The search's list asks the server for every match. It takes no `sent`: an item sent from
              here joins through its own event, if it matches. */}
          {filtering && view === "feed" && (
            <Feed
              key={`${me.device.id}:${q}`}
              query={q}
              matches={resultMatches}
              empty={NO_MATCH}
              onTotal={onTotal}
              devices={devices}
              devicesError={devicesError}
              onRetryDevices={reloadDevices}
              thisDeviceId={me.device.id}
              wide={wide}
              onOpen={openItem}
              {...removedProps}
            />
          )}
          <footer className="composer-slot">
            <Toast />
            <ShareCards open={pageOutbox} sink={shareSink} />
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
              key={`${me.device.id}:${q}`}
              query={resultQuery}
              matches={filtering ? pinnedMatches : isPinned}
              empty={filtering ? NO_MATCH : PINNED_EMPTY}
              onTotal={filtering ? onTotal : undefined}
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
