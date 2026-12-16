import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { api, DEVICE_KEY } from "../api/client";
import type { Device, DeviceInfo, Item } from "../api/types";
import { App } from "../App";
import { FOLLOW_RETRIES, FOLLOW_RETRY_MS } from "../device/DeviceGate";
import { BROWSER_DEVICE_KEY } from "../machines/browserOn";
import { NO_MATCH } from "../lib/filters";
import { controls } from "../test/controls";
import { LIMITS, makeDevice, makeItem, makeMe } from "../test/factories";

// The shell is under test, not the feed: no event stream, no item pages. The tests of deleting from
// the preview switch the real feed on (`realFeed.on`), with an event stream that never sends.
const feedActivity = vi.hoisted(() => ({ current: null as (() => void) | null }));
const realFeed = vi.hoisted(() => ({ on: false }));
/** What a stand-in list with `onTotal` (a search) reports as its count. */
const stubTotal = vi.hoisted(() => ({ n: 3 }));
vi.mock("../feed/Feed", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../feed/Feed")>();
  const { useEffect } = await import("react");
  function Stub(props: Parameters<typeof actual.Feed>[0]) {
    const { query, empty, onActivity, onTotal } = props;
    if (!query) feedActivity.current = onActivity ?? null;
    useEffect(() => onTotal?.(stubTotal.n), [onTotal]);
    return <main className="feed">{query ? `feed ${query}: ${empty}` : "feed"}</main>;
  }
  return {
    Feed: (props: Parameters<typeof actual.Feed>[0]) => (realFeed.on ? <actual.Feed {...props} /> : <Stub {...props} />),
  };
});
// The composer is a stand-in too, unless a test switches the real one on (`realComposer.on`).
const realComposer = vi.hoisted(() => ({ on: false }));
vi.mock("../feed/Composer", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../feed/Composer")>();
  return {
    Composer: (props: Parameters<typeof actual.Composer>[0]) =>
      realComposer.on ? <actual.Composer {...props} /> : <div>composer</div>,
  };
});

// The installed app, when a test says so (`standalone.on`); leaving the page is recorded, not done.
const standalone = vi.hoisted(() => ({ on: false, goHome: vi.fn() }));
vi.mock("../lib/standalone", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/standalone")>();
  return { ...actual, isStandalone: () => standalone.on, goHome: () => standalone.goHome() };
});

const THIS: Device = { id: "01JF0000000000000000000ME0", name: "mf-pc", kind: "browser" };
const OTHER: Device = { id: "01JF0000000000000000000OTH", name: "iPhone", kind: "phone" };
const LARK = makeDevice({ id: "01JF00000000000000000LARK0", name: "lark-server", online: true });
const THINKPAD = makeDevice({ id: "01JF0000000000000000THNKPD", name: "thinkpad", online: false });
const ME = makeMe({ device: THIS, server: { ...LIMITS, used_bytes: 2_254_857_830 }, counts: { pinned: 2, unread: 0 } });

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
const asDevice = ({ id, name, kind }: Device): Device => ({ id, name, kind });

/** The server's live devices; `DELETE` and `PATCH` change them. */
let live: DeviceInfo[];
let failDevices: boolean;
/** `/me`'s `counts.unread` for each device id (0 for any other). */
let unreadFor: Record<string, number>;
let fetchMock: ReturnType<typeof vi.fn<(url: string, init?: RequestInit) => Promise<Response>>>;
const calls = (url: string, method = "GET") =>
  fetchMock.mock.calls.filter((c) => c[0] === url && (c[1]?.method ?? "GET") === method).length;

function serve() {
  live = [
    makeDevice({ ...THIS, online: null }),
    makeDevice({ ...OTHER, online: null }),
    LARK,
    THINKPAD,
  ];
  failDevices = false;
  unreadFor = {};
  fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    // `/me` answers for the device the request names, as the server does.
    const named = live.find((d) => d.id === new Headers(init?.headers).get("X-Drop-Device"));
    if (url === "/api/v1/me") {
      const unread = named ? (unreadFor[named.id] ?? 0) : 0;
      return json({ ...ME, device: named ? asDevice(named) : null, counts: { ...ME.counts, unread } });
    }
    if (url === "/api/v1/devices") {
      if (failDevices) return new Response(JSON.stringify({ error: { code: "internal", message: "No." } }), { status: 500 });
      return json({ devices: live });
    }
    if (url.startsWith("/api/v1/deliveries?")) return json({ deliveries: [], next_before: null });
    const device = /^\/api\/v1\/devices\/(\w+)$/.exec(url)?.[1];
    if (device && init?.method === "DELETE") {
      live = live.filter((d) => d.id !== device);
      return new Response(null, { status: 204 });
    }
    if (device && init?.method === "PATCH") {
      const { name } = JSON.parse(init.body as string) as { name: string };
      live = live.map((d) => (d.id === device ? { ...d, name } : d));
      return json(asDevice(live.find((d) => d.id === device)!));
    }
    return new Response(null, { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
}

function narrow() {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
}

beforeEach(() => {
  history.replaceState(null, "", "/");
  localStorage.clear();
  localStorage.setItem(DEVICE_KEY, THIS.id);
  serve();
});
afterEach(() => {
  standalone.on = false;
  standalone.goHome.mockReset();
  realFeed.on = false;
  realComposer.on = false;
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

/**
 * From here on, `setTimeout` is fake and never advanced, so a refetch that waits out the debounce
 * never happens. Rendering, promises and fetches still run (React's scheduler uses `setImmediate`).
 */
function holdTimers() {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
}
// Node's, which the fake timers leave alone; the test tsconfig has no Node types.
declare function setImmediate(callback: () => void): unknown;
/** Lets the fetches in flight answer and React render them, without moving the fake clock. */
async function settle() {
  for (let i = 0; i < 20; i++) await act(() => new Promise<void>((done) => setImmediate(done)));
}

/** Another tab writes `key`: the browser fires `storage` in this one. */
function otherTabWrites(key: string, value: string | null) {
  act(() => {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
    window.dispatchEvent(new StorageEvent("storage", { key, newValue: value }));
  });
}

describe("wide", () => {
  test("the sidebar links Feed, Pinned and Settings and lists the machines, the phones and storage", async () => {
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    expect(within(sidebar).getByRole("link", { name: "Feed" })).toHaveAttribute("href", "#/");
    const pinned = within(sidebar).getByRole("link", { name: /^Pinned/ });
    expect(pinned).toHaveAttribute("href", "#/pinned");
    expect(pinned).toHaveTextContent(/^Pinned2$/);
    expect(within(sidebar).getByRole("link", { name: "Settings" })).toHaveAttribute("href", "#/settings");
    expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: mf-pc");

    const machines = await within(sidebar).findByRole("list", { name: "Machines" });
    expect(within(machines).getAllByRole("link").map((r) => r.textContent)).toEqual([
      "lark-server online",
      "thinkpad offline",
    ]);
    const phones = within(sidebar).getByRole("list", { name: "Phones and tablets" });
    expect(within(phones).getAllByRole("listitem").map((r) => r.textContent)).toEqual(["iPhone"]);

    expect(within(sidebar).getByText("2.1 GB of 20 GB used")).toBeVisible();
    expect(within(sidebar).getByRole("meter")).toHaveAttribute("value", "2254857830");
  });

  test("the feed row is marked current; the composer has its To: row; the search field (M6) is in the title bar", async () => {
    realComposer.on = true;
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    expect(within(sidebar).getByRole("link", { name: "Feed" })).toHaveAttribute("aria-current", "page");
    expect(within(sidebar).getByRole("link", { name: /^Pinned/ })).not.toHaveAttribute("aria-current");
    expect(within(screen.getByRole("banner")).getByRole("searchbox", { name: "Search" })).toBeVisible();
    expect(screen.getByRole("button", { name: "To: Feed" })).toBeVisible();
    expect(screen.getByRole("heading", { level: 1, name: "Feed" })).toBeVisible();
    expect(screen.getByPlaceholderText("Type, paste or drop anything…")).toBeVisible();
  });

  test("#/settings shows Settings without the composer", async () => {
    history.replaceState(null, "", "/#/settings");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByText("composer")).not.toBeVisible();
  });

  test("#/pinned shows the pinned items without the composer; the feed stays mounted, hidden", async () => {
    history.replaceState(null, "", "/#/pinned");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Pinned" })).toBeVisible();
    expect(screen.getByRole("link", { name: /^Pinned/ })).toHaveAttribute("aria-current", "page");
    expect(
      screen.getByText("feed pinned=true: Nothing is pinned. Pin an item to keep it past 30 days."),
    ).toBeVisible();
    expect(screen.getByText("feed")).not.toBeVisible();
    expect(screen.getByText("composer")).not.toBeVisible();
    expect(screen.getByRole("searchbox", { name: "Search" })).toBeVisible();
  });

  test("the Pinned count follows /me after feed activity", async () => {
    let pinned = 2;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url === "/api/v1/me") return json({ ...ME, counts: { ...ME.counts, pinned } });
        if (url === "/api/v1/devices") return json({ devices: [THIS, OTHER] });
        return new Response(null, { status: 404 });
      }),
    );
    render(<App />);
    const link = await screen.findByRole("link", { name: /^Pinned/ });
    expect(link).toHaveTextContent(/^Pinned2$/);
    pinned = 0;
    act(() => feedActivity.current?.());
    await vi.waitFor(() => expect(link).toHaveTextContent(/^Pinned$/), { timeout: 2000 });
  });

  test("a failing /devices shows Couldn't load your devices. and Try again, which refetches, instead of Loading…", async () => {
    failDevices = true;
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    expect(await within(sidebar).findByText("Couldn't load your devices.")).toBeVisible();
    expect(within(sidebar).queryByText("Loading…")).toBeNull();
    failDevices = false;
    fireEvent.click(within(sidebar).getByRole("button", { name: "Try again" }));
    expect(await within(sidebar).findByRole("link", { name: "thinkpad offline" })).toBeVisible();
    expect(within(sidebar).queryByText("Couldn't load your devices.")).toBeNull();
    expect(calls("/api/v1/devices")).toBe(2);
  });

  test("the first render moves no focus; the sidebar's Settings link moves it to the h1 Settings", async () => {
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    await within(sidebar).findByRole("list", { name: "Machines" });
    expect(document.activeElement).toBe(document.body);

    fireEvent.click(within(sidebar).getByRole("link", { name: "Settings" }));
    expect(location.hash).toBe("#/settings");
    const title = screen.getByRole("heading", { level: 1, name: "Settings" });
    expect(title).toHaveAttribute("tabindex", "-1");
    expect(title).toHaveFocus();
  });

  test("an address typed or a Back of the browser's own moves no focus", async () => {
    render(<App />);
    await screen.findByRole("complementary");
    // Every fetch answered first: a late answer must not be what decides where the focus is.
    await settle();
    act(() => {
      history.pushState(null, "", "#/settings");
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(screen.getByRole("heading", { level: 1, name: "Settings" })).not.toHaveFocus();
    expect(document.activeElement).toBe(document.body);
  });

  test("a machine row opens its page: the name is the title and the row is current", async () => {
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    fireEvent.click(await within(sidebar).findByRole("link", { name: "thinkpad offline" }));
    expect(location.hash).toBe("#/machine/thinkpad");
    const title = screen.getByRole("heading", { level: 1, name: "thinkpad" });
    expect(title).toHaveFocus();
    expect(within(sidebar).getByRole("link", { name: "thinkpad offline" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByText("composer")).not.toBeVisible();
    expect(screen.getByRole("button", { name: "Send something here" })).toBeVisible();
  });

  test('"Send something here" returns to the feed and moves focus to its title', async () => {
    history.replaceState(null, "", "/#/machine/thinkpad");
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Send something here" }));
    expect(location.hash).toBe("#/");
    expect(screen.getByRole("heading", { level: 1, name: "Feed" })).toHaveFocus();
    expect(screen.getByText("composer")).toBeVisible();
  });

  test('"Send something here" sets the composer\'s To: to that machine\'s inbox, which sticks', async () => {
    realComposer.on = true;
    history.replaceState(null, "", "/#/machine/thinkpad");
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Send something here" }));
    expect(location.hash).toBe("#/");
    expect(screen.getByRole("button", { name: "To: thinkpad › inbox" })).toBeVisible();
    expect(JSON.parse(localStorage.getItem("drop.to") ?? "null")).toMatchObject({ id: THINKPAD.id, root: "inbox" });
  });

  test("files dropped on a sidebar machine are sent to its inbox, once, from the feed", async () => {
    realComposer.on = true;
    const posted: unknown[] = [];
    const served = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === "/api/v1/blobs/check") return json({ present: JSON.parse(init?.body as string).sha256 });
      if (url === "/api/v1/items" && init?.method === "POST") {
        posted.push(JSON.parse(init.body as string));
        return new Response(JSON.stringify(makeItem({ id: "01JFDROPPED0000000000000000", kind: "file" })), { status: 201 });
      }
      return served(url, init);
    });
    history.replaceState(null, "", "/#/settings");
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    const row = await within(sidebar).findByRole("link", { name: "thinkpad offline" });
    const dataTransfer = { types: ["Files"], items: [], files: [new File(["a"], "a.txt")] };
    fireEvent.dragEnter(window, { dataTransfer });
    expect(row).toHaveClass("drop-target");
    expect(screen.getByText("Drop on a machine to send it to its inbox.")).toBeVisible();
    fireEvent.drop(row, { dataTransfer });
    expect(location.hash).toBe("#/"); // shown where its pending card is
    await vi.waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatchObject({ kind: "file", deliver: { to: THINKPAD.id, mode: "folder", root: "inbox", sub: "" } });
    expect(row).not.toHaveClass("drop-target");
    expect(screen.queryByText(/^Drop to send\./)).toBeNull();
  });

  test("removing a machine lands on the feed and the list drops it at once", async () => {
    history.replaceState(null, "", "/#/machine/thinkpad");
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    await within(sidebar).findByRole("link", { name: "thinkpad offline" });
    fireEvent.click(await screen.findByRole("button", { name: "Remove this machine" }));
    holdTimers(); // not after the 500 ms the refetches after events wait
    fireEvent.click(within(screen.getByRole("group")).getByRole("button", { name: "Remove" }));
    await settle();
    expect(location.hash).toBe("#/");
    expect(calls(`/api/v1/devices/${THINKPAD.id}`, "DELETE")).toBe(1);
    expect(screen.getByRole("heading", { level: 1, name: "Feed" })).toHaveFocus();
    expect(within(sidebar).queryByText("thinkpad")).toBeNull();
  });

  test("renaming this browser refetches the devices at once", async () => {
    history.replaceState(null, "", "/#/settings");
    render(<App />);
    await screen.findByRole("list", { name: "Machines" });
    expect(calls("/api/v1/devices")).toBe(1);
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "mf-pc-chrome" } });
    holdTimers(); // not after the 500 ms the refetches after events wait
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await settle();
    expect(screen.getByText(/this device:/)).toHaveTextContent("this device: mf-pc-chrome");
    expect(calls("/api/v1/devices")).toBe(2);
  });

  test("a switch made in another tab is followed here: storage events on the device key", async () => {
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: mf-pc");

    otherTabWrites(BROWSER_DEVICE_KEY, THIS.id); // "This browser is on: lark-server" there
    otherTabWrites(DEVICE_KEY, LARK.id);
    await vi.waitFor(() => expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: lark-server"));

    otherTabWrites(BROWSER_DEVICE_KEY, null); // and back
    otherTabWrites(DEVICE_KEY, THIS.id);
    await vi.waitFor(() => expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: mf-pc"));
  });

  test("a storage event for another key fetches nothing", async () => {
    render(<App />);
    await screen.findByRole("complementary");
    await settle(); // the start's own fetches answered, so none is counted as the event's
    const before = calls("/api/v1/me");
    otherTabWrites("drop.to", "x");
    await settle();
    expect(calls("/api/v1/me")).toBe(before);
  });

  test("the storage listener goes with the app", async () => {
    const { unmount } = render(<App />);
    await screen.findByRole("complementary");
    const remove = vi.spyOn(window, "removeEventListener");
    unmount();
    expect(remove.mock.calls.map((c) => c[0])).toContain("storage");
    remove.mockRestore();
  });
});

describe("a browser on a machine", () => {
  beforeEach(() => {
    localStorage.setItem(BROWSER_DEVICE_KEY, THIS.id);
    localStorage.setItem(DEVICE_KEY, LARK.id);
  });

  test("is that machine: this device names it, and its row says so", async () => {
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: lark-server");
    expect(await within(sidebar).findByRole("link", { name: "lark-server this device online" })).toBeVisible();
  });

  test("removing that machine here falls back to the browser's own device, without an error", async () => {
    history.replaceState(null, "", "/#/machine/lark-server");
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Remove this machine" }));
    fireEvent.click(within(screen.getByRole("group")).getByRole("button", { name: "Remove" }));
    const sidebar = screen.getByRole("complementary");
    await vi.waitFor(() => expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: mf-pc"));
    expect(location.hash).toBe("#/");
    expect(localStorage.getItem(DEVICE_KEY)).toBe(THIS.id);
    expect(localStorage.getItem(BROWSER_DEVICE_KEY)).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/Couldn't/)).toBeNull();
  });

  test("a machine removed elsewhere falls back once the device list follows the event", async () => {
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    await within(sidebar).findByRole("link", { name: "lark-server this device online" });
    live = live.filter((d) => d.id !== LARK.id); // revoked by another tab or the CLI
    act(() => feedActivity.current?.()); // its device.updated event
    await vi.waitFor(() => expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: mf-pc"), {
      timeout: 2000,
    });
    expect(localStorage.getItem(DEVICE_KEY)).toBe(THIS.id);
  });

  test("when the browser's own device is gone too, a name is asked for", async () => {
    live = live.filter((d) => d.id !== THIS.id);
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    live = live.filter((d) => d.id !== LARK.id);
    act(() => feedActivity.current?.());
    expect(await screen.findByLabelText("Name this device", {}, { timeout: 2000 })).toBeVisible();
    expect(sidebar).not.toBeInTheDocument();
    expect(localStorage.getItem(DEVICE_KEY)).toBeNull();
  });

  test("when another tab has already fallen back, this one follows it: no name sheet, the device key kept", async () => {
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    await within(sidebar).findByRole("link", { name: "lark-server this device online" });
    // The other tab learnt first and restored the browser device; its storage event is not here yet.
    localStorage.setItem(DEVICE_KEY, THIS.id);
    localStorage.removeItem(BROWSER_DEVICE_KEY);
    live = live.filter((d) => d.id !== LARK.id);
    act(() => feedActivity.current?.());
    await vi.waitFor(() => expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: mf-pc"), {
      timeout: 2000,
    });
    expect(screen.queryByLabelText("Name this device")).toBeNull();
    expect(localStorage.getItem(DEVICE_KEY)).toBe(THIS.id);
  });

  test("the other tab's fallback reaching this tab as a storage event is followed too", async () => {
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    await within(sidebar).findByRole("link", { name: "lark-server this device online" });
    live = live.filter((d) => d.id !== LARK.id);
    otherTabWrites(BROWSER_DEVICE_KEY, null);
    otherTabWrites(DEVICE_KEY, THIS.id);
    await vi.waitFor(() => expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: mf-pc"));
    // The list catching up later changes nothing.
    act(() => feedActivity.current?.());
    await new Promise((done) => setTimeout(done, 700));
    expect(screen.queryByLabelText("Name this device")).toBeNull();
    expect(localStorage.getItem(DEVICE_KEY)).toBe(THIS.id);
  });

  test("a stored machine that was removed while the page was closed falls back at start", async () => {
    live = live.filter((d) => d.id !== LARK.id);
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: mf-pc");
    expect(screen.queryByLabelText("Name this device")).toBeNull();
    expect(localStorage.getItem(DEVICE_KEY)).toBe(THIS.id);
    expect(localStorage.getItem(BROWSER_DEVICE_KEY)).toBeNull();
  });
});

describe("narrow", () => {
  beforeEach(narrow);

  test("no sidebar; a top bar with the device name", async () => {
    render(<App />);
    expect(await screen.findByText(/this device:/)).toHaveTextContent("this device: mf-pc");
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(screen.getByText("composer")).toBeVisible();
  });

  test("Menu opens a sheet with Settings, machines, phones and storage; Escape and the backdrop close it", async () => {
    render(<App />);
    const menu = await screen.findByRole("button", { name: "Menu" });
    expect(screen.queryByRole("dialog")).toBeNull();

    fireEvent.click(menu);
    const sheet = screen.getByRole("dialog", { name: "Menu" });
    expect(within(sheet).getByRole("link", { name: "Settings" })).toHaveAttribute("href", "#/settings");
    expect(within(sheet).getByRole("link", { name: /^Pinned/ })).toHaveAttribute("href", "#/pinned");
    expect(within(sheet).getByRole("link", { name: /^Pinned/ })).toHaveTextContent(/^Pinned2$/);
    expect(await within(sheet).findByText("iPhone")).toBeVisible();
    expect(within(sheet).getByRole("link", { name: "thinkpad offline" })).toHaveAttribute("href", "#/machine/thinkpad");
    expect(within(sheet).getByText("2.1 GB of 20 GB used")).toBeVisible();
    expect(location.hash).toBe("#/");

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(location.hash).toBe("#/");

    fireEvent.click(menu);
    expect(screen.getByRole("dialog")).toBeVisible();
    fireEvent.click(screen.getByTestId("sheet-backdrop"));
    expect(screen.queryByRole("dialog")).toBeNull();

    fireEvent.click(menu);
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(location.hash).toBe("#/");
  });

  test("Pinned has a back arrow and the view's name", async () => {
    history.replaceState(null, "", "/#/pinned");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Pinned" })).toBeVisible();
    expect(screen.queryByText(/this device:/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(location.hash).toBe("#/");
  });

  test("Settings has a back arrow and the view's name instead of the device name", async () => {
    history.replaceState(null, "", "/#/settings");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
    expect(screen.queryByText(/this device:/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(location.hash).toBe("#/");
    expect(await screen.findByText(/this device:/)).toBeVisible();
  });

  test("the phone's back arrow moves focus to the feed's h1", async () => {
    history.replaceState(null, "", "/#/settings");
    render(<App />);
    await screen.findByRole("heading", { level: 1, name: "Settings" });
    expect(document.activeElement).toBe(document.body);
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    // On the phone the feed's title is "Drop" with this device beside it (UI §7).
    const title = screen.getByRole("heading", { level: 1, name: "Drop" });
    expect(title).toHaveAttribute("tabindex", "-1");
    expect(title).toHaveFocus();
  });

  test("a machine row in the menu closes the sheet and opens the page, focus on its title", async () => {
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Menu" }));
    const sheet = screen.getByRole("dialog", { name: "Menu" });
    fireEvent.click(await within(sheet).findByRole("link", { name: "lark-server online" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(location.hash).toBe("#/machine/lark-server");
    expect(screen.getByRole("heading", { level: 1, name: "lark-server" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Back" })).toBeVisible();
  });

  test("the menu shows a failing /devices with Try again", async () => {
    failDevices = true;
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Menu" }));
    const sheet = screen.getByRole("dialog", { name: "Menu" });
    expect(await within(sheet).findByText("Couldn't load your devices.")).toBeVisible();
    failDevices = false;
    fireEvent.click(within(sheet).getByRole("button", { name: "Try again" }));
    expect(await within(sheet).findByRole("link", { name: "thinkpad offline" })).toBeVisible();
  });

  test("widening the window closes the menu sheet for good: narrowing again does not reopen it", async () => {
    let wide = false;
    const listeners = new Set<() => void>();
    vi.stubGlobal("matchMedia", (query: string) => ({
      get matches() {
        return wide;
      },
      media: query,
      addEventListener: (_: string, f: () => void) => listeners.add(f),
      removeEventListener: (_: string, f: () => void) => listeners.delete(f),
    }));
    const resize = (to: boolean) =>
      act(() => {
        wide = to;
        for (const f of [...listeners]) f();
      });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Menu" }));
    expect(screen.getByRole("dialog", { name: "Menu" })).toBeVisible();

    resize(true);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await screen.findByRole("complementary")).toBeVisible();
    resize(false);
    expect(await screen.findByRole("button", { name: "Menu" })).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("deleting from the preview", () => {
  const A = "01JF0000000000000000000AAA";
  const B = "01JF0000000000000000000BBB";
  const C = "01JF0000000000000000000CCC";
  const fileItem = (id: string, name: string): Item =>
    makeItem({
      id,
      kind: "file",
      sender: THIS,
      total_bytes: 10,
      file_count: 1,
      entries: [{ idx: 0, path: name, type: "file", size: 10, mime: "application/pdf", has_thumb: false }],
    });
  let items: Item[];
  /** The real feed's event stream: open, and silent unless a test emits on it. */
  let emit: ((type: string, itemId: string) => void) | null;
  /** The server's `item.deleted` reaches the page before the DELETE's own answer, as it can. */
  let eventFirst: boolean;

  /** Serves `/items` (newest first) and the items, with the shell's routes from `serve()`. */
  function serveItems(...listed: Item[]) {
    items = listed;
    const shellRoutes = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === "/api/v1/items?limit=50") return json({ items: [...items].reverse(), next_before: null });
      const id = /^\/api\/v1\/items\/(\w+)$/.exec(url)?.[1];
      const found = items.find((x) => x.id === id);
      if (found && init?.method === "DELETE") {
        items = items.filter((x) => x.id !== id); // the server deletes it
        if (eventFirst) act(() => emit?.("item.deleted", found.id));
        return new Response(null, { status: 204 });
      }
      if (found) return json(found);
      return shellRoutes(url, init);
    });
  }

  beforeEach(() => {
    realFeed.on = true;
    emit = null;
    eventFirst = false;
    let seq = 0;
    vi.stubGlobal(
      "EventSource",
      class {
        static CLOSED = 2;
        readyState = 1;
        listeners = new Map<string, (e: MessageEvent<string>) => void>();
        constructor() {
          emit = (type, itemId) =>
            this.listeners.get(type)?.(
              new MessageEvent(type, { data: JSON.stringify({ seq: ++seq, type, item_id: itemId, at: "2026-12-14T10:43:00Z" }) }),
            );
        }
        addEventListener(type: string, cb: (e: MessageEvent<string>) => void) {
          this.listeners.set(type, cb);
        }
        close() {}
      },
    );
  });

  async function deleteInPreview(name: string) {
    fireEvent.click(await screen.findByRole("button", { name }));
    const preview = await screen.findByRole("dialog", { name });
    await within(preview).findByTestId("preview-actions");
    fireEvent.click(within(preview).getByRole("button", { name: "Delete" }));
    await act(async () => {
      fireEvent.click(within(within(preview).getByTestId("delete-confirm")).getByRole("button", { name: "Delete" }));
    });
    await vi.waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  }

  test("the preview closes, the card is gone before any event, and focus is on the next card's name", async () => {
    serveItems(fileItem(A, "a.pdf"), fileItem(B, "b.pdf"), fileItem(C, "c.pdf"));
    render(<App />);
    await deleteInPreview("b.pdf");
    expect(location.hash).toBe("#/");
    expect(screen.queryByRole("button", { name: "b.pdf" })).toBeNull();
    expect(screen.getAllByTestId("item-card")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "c.pdf" })).toHaveFocus();
  });

  test("when item.deleted arrives before the DELETE's answer, focus still moves to the next card", async () => {
    serveItems(fileItem(A, "a.pdf"), fileItem(B, "b.pdf"), fileItem(C, "c.pdf"));
    eventFirst = true;
    render(<App />);
    await deleteInPreview("b.pdf");
    expect(screen.queryByRole("button", { name: "b.pdf" })).toBeNull();
    expect(screen.getByRole("button", { name: "c.pdf" })).toHaveFocus();
  });

  test("deleting the newest card moves focus to the card before it", async () => {
    serveItems(fileItem(A, "a.pdf"), fileItem(B, "b.pdf"));
    render(<App />);
    await deleteInPreview("b.pdf");
    expect(screen.queryByRole("button", { name: "b.pdf" })).toBeNull();
    expect(screen.getByRole("button", { name: "a.pdf" })).toHaveFocus();
  });

  test("deleting the last card puts focus on the feed's h1", async () => {
    serveItems(fileItem(A, "a.pdf"));
    render(<App />);
    await deleteInPreview("a.pdf");
    expect(screen.queryByTestId("item-card")).toBeNull();
    expect(screen.getByRole("heading", { level: 1, name: "Feed" })).toHaveFocus();
  });

  test("on the phone, dismissing the feed's last notice puts focus on the top bar's h1, not on the page", async () => {
    narrow();
    const notice = {
      id: "01JF8Z3Q4X5Y6Z7A8B9C0DEL01", item_id: null, item_label: "report.pdf",
      target: { id: THINKPAD.id, name: "thinkpad", kind: "machine" },
      mode: "folder", root: "inbox", sub: "", status: "expired", attempt: 1, requested_via: "web", requested_by: null,
      created_at: "2026-12-14T10:40:00Z", updated_at: "2027-01-13T10:40:00Z", result: null,
      error: { code: "expired", message: "Expired." }, dismissed: false,
    };
    let dismissed = false;
    serveItems(fileItem(A, "a.pdf"));
    const routes = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.startsWith("/api/v1/deliveries?")) return json({ deliveries: dismissed ? [] : [notice], next_before: null });
      if (url === `/api/v1/deliveries/${notice.id}/dismissed` && init?.method === "PUT") {
        dismissed = true;
        return json({ ...notice, dismissed: true });
      }
      return routes(url, init);
    });
    render(<App />);
    const dismiss = await screen.findByRole("button", { name: "Dismiss" });
    await screen.findByRole("button", { name: "a.pdf" });
    dismiss.focus();
    await act(async () => dismiss.click());
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
    const title = screen.getByRole("heading", { level: 1, name: "Drop" });
    expect(title).toHaveAttribute("tabindex", "-1");
    expect(title).toHaveFocus();
    expect(document.activeElement).not.toBe(document.body);
  });
});

// ---- Task 14: the unread count, following the device -----------------------------------------

describe("the unread count on the Feed row", () => {
  const feedRow = async () => within(await screen.findByRole("complementary")).getByRole("link", { name: /^Feed/ });

  test("counts.unread: 2 shows 2 on the Feed row, labelled 2 unread for this device", async () => {
    unreadFor[THIS.id] = 2;
    render(<App />);
    const row = await feedRow();
    await vi.waitFor(() => expect(row).toHaveTextContent(/^Feed 2$/));
    const count = within(row).getByText("2");
    expect(count).toHaveAttribute("aria-label", "2 unread for this device");
    expect(row).toHaveAccessibleName("Feed 2 unread for this device");
  });

  test("0 shows nothing", async () => {
    render(<App />);
    const row = await feedRow();
    await settle();
    expect(row).toHaveTextContent(/^Feed$/);
    expect(row).toHaveAccessibleName("Feed");
    expect(screen.queryByLabelText(/unread for this device/)).toBeNull();
  });

  test("it follows /me after feed activity, and is no live region that speaks on each change", async () => {
    unreadFor[THIS.id] = 2;
    render(<App />);
    const row = await feedRow();
    await vi.waitFor(() => expect(row).toHaveTextContent(/^Feed 2$/));
    for (let el: HTMLElement | null = within(row).getByText("2"); el; el = el.parentElement) {
      expect(el).not.toHaveAttribute("aria-live");
      expect(el.getAttribute("role") ?? "").not.toMatch(/status|alert|log/);
    }
    unreadFor[THIS.id] = 1;
    act(() => feedActivity.current?.());
    await vi.waitFor(() => expect(row).toHaveTextContent(/^Feed 1$/), { timeout: 2000 });
    expect(within(row).getByText("1")).toHaveAttribute("aria-label", "1 unread for this device");
    unreadFor[THIS.id] = 0;
    act(() => feedActivity.current?.());
    await vi.waitFor(() => expect(row).toHaveTextContent(/^Feed$/), { timeout: 2000 });
  });

  test("the phone layout shows the count beside the bar's title (M6) in every view, and none in the menu", async () => {
    narrow();
    unreadFor[THIS.id] = 2;
    render(<App />);
    const bar = await screen.findByRole("banner");
    const count = await within(bar).findByRole("img", { name: "2 unread for this device" });
    expect(count).toHaveTextContent(/^2$/);
    expect(count).toHaveClass("nav-count");
    fireEvent.click(await screen.findByRole("button", { name: "Menu" }));
    await settle();
    expect(within(screen.getByRole("dialog")).queryByLabelText(/unread for this device/)).toBeNull();
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("link", { name: "Settings" }));
    expect(await within(screen.getByRole("banner")).findByRole("img", { name: "2 unread for this device" })).toBeVisible();
    unreadFor[THIS.id] = 0;
    act(() => feedActivity.current?.());
    await vi.waitFor(() => expect(screen.queryByLabelText(/unread for this device/)).toBeNull(), { timeout: 2000 });
  });

  test("the tab's title counts the unread items (M6)", async () => {
    unreadFor[THIS.id] = 2;
    render(<App />);
    await vi.waitFor(() => expect(document.title).toBe("(2) Drop"));
    unreadFor[THIS.id] = 0;
    act(() => feedActivity.current?.());
    await vi.waitFor(() => expect(document.title).toBe("Drop"), { timeout: 2000 });
  });
});

describe("when the device this browser is on changes", () => {
  const ITEM = "01JF00000000000000000ITEM1";
  /** One text, delivered to lark-server: for this device only when the request names lark-server. */
  function serveFeed() {
    const shellRoutes = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const viewer = new Headers(init?.headers).get("X-Drop-Device");
      const item = makeItem({ id: ITEM, kind: "text", text: "for lark", sender: OTHER, for_this_device: viewer === LARK.id });
      if (url === "/api/v1/items?limit=50") return json({ items: [item], next_before: null });
      if (url === `/api/v1/items/${ITEM}`) return json(item);
      return shellRoutes(url, init);
    });
  }
  const label = () => document.querySelector(".card-for-me");
  const sidebarDevice = () => within(screen.getByRole("complementary")).getByText(/this device:/);

  beforeEach(() => {
    realFeed.on = true;
    vi.stubGlobal(
      "EventSource",
      class {
        static CLOSED = 2;
        readyState = 1;
        addEventListener() {}
        close() {}
      },
    );
    localStorage.setItem(BROWSER_DEVICE_KEY, THIS.id);
    localStorage.setItem(DEVICE_KEY, LARK.id);
    unreadFor[LARK.id] = 1;
    serveFeed();
  });

  test("picked in Settings or cleared there: the feed and /me are fetched again at once, no stale mark stays", async () => {
    unreadFor[THINKPAD.id] = 3;
    history.replaceState(null, "", "/#/settings");
    render(<App />);
    await vi.waitFor(() => expect(label()).not.toBeNull());
    expect(screen.getByRole("img", { name: "Unread", hidden: true })).toBeInTheDocument();
    const row = within(screen.getByRole("complementary")).getByRole("link", { name: /^Feed/ });
    await vi.waitFor(() => expect(row).toHaveTextContent(/^Feed 1$/));
    await screen.findByRole("option", { name: "thinkpad" });

    holdTimers(); // nothing below may wait for the 500 ms refetch after events
    const browserOn = screen.getByLabelText("This browser is on");
    fireEvent.change(browserOn, { target: { value: THINKPAD.id } }); // another machine
    await settle();
    expect(sidebarDevice()).toHaveTextContent("this device: thinkpad");
    expect(label()).toBeNull();
    expect(screen.queryByText("for this device")).toBeNull();
    expect(screen.queryByRole("img", { name: "Unread", hidden: true })).toBeNull();
    expect(row).toHaveTextContent(/^Feed 3$/); // thinkpad's own count, fetched at once

    fireEvent.change(browserOn, { target: { value: "" } }); // Not on a machine
    await settle();
    expect(sidebarDevice()).toHaveTextContent("this device: mf-pc");
    expect(label()).toBeNull();
    expect(row).toHaveTextContent(/^Feed$/);

    unreadFor[LARK.id] = 2; // changed meanwhile: an old answer would say 1
    fireEvent.change(browserOn, { target: { value: LARK.id } });
    await settle();
    expect(sidebarDevice()).toHaveTextContent("this device: lark-server");
    expect(label()).not.toBeNull();
    expect(row).toHaveTextContent(/^Feed 2$/);
  });

  test("followed from another tab: the same", async () => {
    unreadFor[THINKPAD.id] = 3;
    render(<App />);
    await vi.waitFor(() => expect(label()).not.toBeNull());
    const row = within(screen.getByRole("complementary")).getByRole("link", { name: /^Feed/ });
    await vi.waitFor(() => expect(row).toHaveTextContent(/^Feed 1$/));
    holdTimers();
    otherTabWrites(DEVICE_KEY, THINKPAD.id);
    await settle();
    expect(sidebarDevice()).toHaveTextContent("this device: thinkpad");
    expect(label()).toBeNull();
    expect(screen.queryByText("for this device")).toBeNull();
    expect(row).toHaveTextContent(/^Feed 3$/);
  });
});

describe("following another tab's device", () => {
  /** Holds `/me` answers while `held` is set; `release()` lets them through. */
  let held: (() => void)[];
  let holding: boolean;
  let failMe: number;
  beforeEach(() => {
    held = [];
    holding = false;
    failMe = 0;
    const routes = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === "/api/v1/me" && failMe > 0) {
        failMe--;
        return new Response(JSON.stringify({ error: { code: "internal", message: "No." } }), { status: 500 });
      }
      if (url === "/api/v1/me" && holding) {
        const answer = await routes(url, init); // answered for the device named now
        return new Promise<Response>((resolve) => held.push(() => resolve(answer)));
      }
      return routes(url, init);
    });
  });
  const shown = () => within(screen.getByRole("complementary")).getByText(/this device:/);

  test("a late answer to a follow never overwrites a choice made in this tab since", async () => {
    history.replaceState(null, "", "/#/settings");
    render(<App />);
    await screen.findByRole("complementary");
    await screen.findByRole("option", { name: "thinkpad" });
    await settle();
    holding = true;
    otherTabWrites(DEVICE_KEY, LARK.id); // another tab: "This browser is on: lark-server"
    await settle();
    expect(held.length).toBeGreaterThan(0);
    holding = false;
    // Here, before that answer: the owner picks thinkpad.
    fireEvent.change(screen.getByLabelText("This browser is on"), { target: { value: THINKPAD.id } });
    expect(shown()).toHaveTextContent("this device: thinkpad");
    await act(async () => held.splice(0).forEach((release) => release()));
    await settle();
    expect(shown()).toHaveTextContent("this device: thinkpad");
    expect(localStorage.getItem(DEVICE_KEY)).toBe(THINKPAD.id);
  });

  test(`a failed follow is tried again, up to ${FOLLOW_RETRIES} times, ${FOLLOW_RETRY_MS} ms apart and doubling`, async () => {
    render(<App />);
    await screen.findByRole("complementary");
    await settle();
    holdTimers();
    failMe = 1;
    otherTabWrites(BROWSER_DEVICE_KEY, THIS.id);
    otherTabWrites(DEVICE_KEY, LARK.id);
    await settle();
    expect(shown()).toHaveTextContent("this device: mf-pc"); // the first try failed
    act(() => vi.advanceTimersByTime(FOLLOW_RETRY_MS));
    await settle();
    expect(shown()).toHaveTextContent("this device: lark-server");
  });

  test("signed out during a follow: it waits for the sign-in, then follows with every retry still to spend", async () => {
    render(<App />);
    await screen.findByRole("complementary");
    await settle();
    holdTimers();
    // The follow is signed out; the sign-in poll then succeeds; the follow fails three times more.
    const answers = ["signed-out", "ok", "fail", "fail", "fail"];
    const routes = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const next = url === "/api/v1/me" ? answers.shift() : undefined;
      if (next === "signed-out") return new Response(null, { status: 401 });
      if (next === "fail") return new Response(JSON.stringify({ error: { code: "internal", message: "No." } }), { status: 500 });
      return routes(url, init);
    });
    otherTabWrites(BROWSER_DEVICE_KEY, THIS.id);
    otherTabWrites(DEVICE_KEY, LARK.id);
    await settle();
    expect(screen.getByText("You're signed out. Uploads pause until you sign in again.")).toBeVisible();
    act(() => vi.advanceTimersByTime(3000)); // the sign-in poll
    await settle();
    expect(answers).toEqual(["fail", "fail"]); // signed in, and the follow tried again at once (and failed)
    for (const wait of [1000, 2000, 4000]) {
      expect(shown()).toHaveTextContent("this device: mf-pc");
      act(() => vi.advanceTimersByTime(wait));
      await settle();
    }
    expect(answers).toEqual([]);
    expect(shown()).toHaveTextContent("this device: lark-server");
  });

  test("a follow that keeps failing stops after the last retry", async () => {
    render(<App />);
    await screen.findByRole("complementary");
    await settle();
    holdTimers();
    failMe = 1000;
    const before = calls("/api/v1/me");
    otherTabWrites(DEVICE_KEY, LARK.id);
    await settle();
    const tries = () => calls("/api/v1/me") - before;
    expect(tries()).toBe(1);
    // 1 s, then 2 s, then 4 s.
    for (let retry = 0; retry < FOLLOW_RETRIES; retry++) {
      act(() => vi.advanceTimersByTime(FOLLOW_RETRY_MS * 2 ** retry - 1));
      await settle();
      expect(tries()).toBe(1 + retry);
      act(() => vi.advanceTimersByTime(1));
      await settle();
      expect(tries()).toBe(2 + retry);
    }
    for (let i = 0; i < 10; i++) {
      act(() => vi.advanceTimersByTime(60_000));
      await settle();
    }
    expect(tries()).toBe(1 + FOLLOW_RETRIES);
    expect(shown()).toHaveTextContent("this device: mf-pc");
  });
});

describe("a seen recorded here (fix round 1)", () => {
  const ITEM = "01JF0000000000000000SEEN02";
  let seen: boolean;
  let puts: number;
  beforeEach(() => {
    realFeed.on = true;
    seen = false;
    puts = 0;
    vi.stubGlobal(
      "EventSource",
      class {
        static CLOSED = 2;
        readyState = 1;
        addEventListener() {}
        close() {} // silent: no item.seen event ever arrives
      },
    );
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText: vi.fn(async () => {}) } });
    localStorage.setItem(BROWSER_DEVICE_KEY, THIS.id);
    localStorage.setItem(DEVICE_KEY, LARK.id);
    unreadFor[LARK.id] = 1;
    const shellRoutes = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const viewer = new Headers(init?.headers).get("X-Drop-Device");
      const item = makeItem({ id: ITEM, kind: "text", text: "for lark", sender: OTHER, for_this_device: viewer === LARK.id, seen });
      if (url === `/api/v1/items/${ITEM}/seen` && init?.method === "PUT") {
        puts++;
        seen = true;
        unreadFor[LARK.id] = 0;
        return json({ item_id: ITEM, seen_at: "2026-12-14T10:43:00Z" });
      }
      if (url === "/api/v1/items?limit=50") return json({ items: [item], next_before: null });
      if (url === `/api/v1/items/${ITEM}`) return json(item);
      return shellRoutes(url, init);
    });
  });
  const feedRow = () => within(screen.getByRole("complementary")).getByRole("link", { name: /^Feed/ });

  test("its preview opened by address marks it once; the card behind and the count follow without any event", async () => {
    history.replaceState(null, "", `/#/item/${ITEM}`);
    render(<App />);
    await screen.findByTestId("preview-actions");
    await settle();
    expect(puts).toBe(1);
    const card = document.querySelector(`[data-item-id="${ITEM}"]`) as HTMLElement;
    expect(card).toHaveClass("card-for-me");
    expect(card).not.toHaveClass("card-unread");
    expect(within(card).queryByRole("img", { name: "Unread", hidden: true })).toBeNull();
    expect(feedRow()).toHaveTextContent(/^Feed$/);
  });

  test("a card used: the count is fetched again at once, not when the event comes", async () => {
    render(<App />);
    const card = await screen.findByTestId("item-card");
    await vi.waitFor(() => expect(feedRow()).toHaveTextContent(/^Feed 1$/));
    holdTimers(); // the 500 ms refetch after events cannot help
    await act(async () => fireEvent.click(within(card).getByRole("button", { name: "Copy" })));
    await settle();
    expect(puts).toBe(1);
    expect(card).not.toHaveClass("card-unread");
    expect(feedRow()).toHaveTextContent(/^Feed$/);
  });
});

describe("the installed app", () => {
  /** Some request answers 401: the app-wide banner comes up. */
  async function signOut() {
    const routes = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>;
    fetchMock.mockImplementationOnce(async () => new Response(null, { status: 401 }));
    await act(async () => {
      await api("/me").catch(() => {});
    });
    fetchMock.mockImplementation(routes);
  }

  test("standalone_sign_in_navigates_in_place", async () => {
    standalone.on = true;
    const open = vi.fn();
    vi.stubGlobal("open", open);
    render(<App />);
    await screen.findByRole("complementary");
    await signOut();
    const banner = screen.getByRole("alert");
    expect(banner).toHaveTextContent(
      "You're signed out. Waiting shares stay; an upload that was running stops and must be sent again.",
    );
    fireEvent.click(within(banner).getByRole("button", { name: "Sign in again" }));
    expect(standalone.goHome).toHaveBeenCalledTimes(1);
    expect(open).not.toHaveBeenCalled();
  });

  test("in a browser tab, signing in again opens a new tab and keeps this page", async () => {
    const open = vi.fn();
    vi.stubGlobal("open", open);
    render(<App />);
    await screen.findByRole("complementary");
    await signOut();
    const banner = screen.getByRole("alert");
    expect(banner).toHaveTextContent("You're signed out. Uploads pause until you sign in again.");
    fireEvent.click(within(banner).getByRole("button", { name: "Sign in again" }));
    expect(open).toHaveBeenCalledWith("/", "_blank");
    expect(standalone.goHome).not.toHaveBeenCalled();
  });

});

describe("search and filters (M6)", () => {
  /** Types into the search field and applies it at once (Enter). */
  function search(field: HTMLElement, text: string) {
    fireEvent.change(field, { target: { value: text } });
    fireEvent.keyDown(field, { key: "Enter" });
  }
  const countText = () => document.querySelector(".result-count")?.textContent;

  test("slash_focuses_search_not_from_composer", async () => {
    realComposer.on = true;
    render(<App />);
    const field = await screen.findByRole("searchbox", { name: "Search" });
    const text = screen.getByPlaceholderText("Type, paste or drop anything…");
    await settle();

    // From anywhere else, `/` focuses the field and types nothing.
    expect(fireEvent.keyDown(document.body, { key: "/" })).toBe(false);
    expect(field).toHaveFocus();
    expect(field).toHaveValue("");

    // In the composer (or any field), `/` is a character.
    text.focus();
    expect(fireEvent.keyDown(text, { key: "/" })).toBe(true);
    expect(text).toHaveFocus();
    const to = screen.getByRole("combobox", { name: "Sender" });
    to.focus();
    fireEvent.keyDown(to, { key: "/" });
    expect(to).toHaveFocus();

    // With Ctrl, Alt or Meta held it is someone else's shortcut.
    to.blur();
    for (const mod of ["ctrlKey", "altKey", "metaKey"]) {
      expect(fireEvent.keyDown(document.body, { key: "/", [mod]: true })).toBe(true);
      expect(field).not.toHaveFocus();
    }
  });

  test("filtering_hides_feed_and_clear_restores_scroll", async () => {
    render(<App />);
    const feed = await screen.findByText("feed");
    feed.scrollTop = 420;
    const field = screen.getByRole("searchbox", { name: "Search" });
    expect(document.querySelector(".result-count")).toBeNull();

    search(field, "zebra quartz");
    // The result list shows above the composer; the feed stays mounted, hidden, where it was.
    expect(screen.getByText(`feed q=zebra%20quartz: ${NO_MATCH}`)).toBeVisible();
    expect(feed).not.toBeVisible();
    expect(feed.closest("[hidden]")).not.toBeNull();
    expect(screen.getByText("composer")).toBeVisible();
    await vi.waitFor(() => expect(countText()).toBe("3 items"));

    // A chip changes the query (and asks again); the count is the new list's.
    stubTotal.n = 1;
    fireEvent.click(screen.getByRole("button", { name: "Links" }));
    expect(screen.getByText(`feed q=zebra%20quartz&kind=link: ${NO_MATCH}`)).toBeVisible();
    await vi.waitFor(() => expect(countText()).toBe("1 item"));
    stubTotal.n = 3;

    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByText(/^feed q=/)).toBeNull();
    expect(screen.getByText("feed")).toBe(feed);
    expect(feed).toBeVisible();
    expect(feed.scrollTop).toBe(420);
    expect(field).toHaveFocus();
    expect(field).toHaveValue("");
    expect(document.querySelector(".result-count")).toBeNull();
  });

  test("filters_apply_in_pinned", async () => {
    history.replaceState(null, "", "/#/pinned");
    render(<App />);
    const field = await screen.findByRole("searchbox", { name: "Search" });
    search(field, "notes");
    expect(screen.getByText(`feed pinned=true&q=notes: ${NO_MATCH}`)).toBeVisible();
    await vi.waitFor(() => expect(countText()).toBe("3 items"));

    // The same filters in the feed, after Settings, and back in Pinned; never in the address.
    const sidebar = screen.getByRole("complementary");
    fireEvent.click(within(sidebar).getByRole("link", { name: "Feed" }));
    expect(screen.getByText(`feed q=notes: ${NO_MATCH}`)).toBeVisible();
    expect(screen.getByRole("searchbox", { name: "Search" })).toHaveValue("notes");
    fireEvent.click(within(sidebar).getByRole("link", { name: "Settings" }));
    expect(screen.queryByRole("searchbox")).toBeNull();
    fireEvent.click(within(sidebar).getByRole("link", { name: /^Pinned/ }));
    expect(screen.getByText(`feed pinned=true&q=notes: ${NO_MATCH}`)).toBeVisible();
    expect(screen.getByRole("searchbox", { name: "Search" })).toHaveValue("notes");
    expect(location.hash).toBe("#/pinned");

    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.getByText("feed pinned=true: Nothing is pinned. Pin an item to keep it past 30 days.")).toBeVisible();
  });

  test("a sender chosen in the bar asks the server for that device's items", async () => {
    render(<App />);
    const select = await screen.findByRole("combobox", { name: "Sender" });
    await vi.waitFor(() => expect(within(select).getByRole("option", { name: "lark-server" })).toBeDefined());
    fireEvent.change(select, { target: { value: LARK.id } });
    expect(screen.getByText(`feed from=${LARK.id}: ${NO_MATCH}`)).toBeVisible();
  });

  test("phone_search_button_opens_panel_and_close_clears", async () => {
    narrow();
    render(<App />);
    const button = await screen.findByRole("button", { name: "Search" });
    const bar = screen.getByRole("banner");
    expect(controls(bar).map((c) => c.getAttribute("aria-label"))).toEqual(["Search", "Menu"]);
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("searchbox")).toBeNull();

    fireEvent.click(button);
    expect(button).toHaveAccessibleName("Close search");
    expect(button).toHaveAttribute("aria-expanded", "true");
    const panel = document.getElementById(button.getAttribute("aria-controls") ?? "");
    expect(panel).toHaveClass("search-panel");
    const field = within(panel!).getByRole("searchbox", { name: "Search" });
    expect(field).toHaveFocus();
    expect(panel!.querySelector(".filter-bar-panel")).not.toBeNull();

    search(field, "zebra");
    expect(screen.getByText(`feed q=zebra: ${NO_MATCH}`)).toBeVisible();
    expect(screen.getByText("feed")).not.toBeVisible();

    // Closing the panel clears the filters: the feed is back.
    fireEvent.click(button);
    expect(document.querySelector(".search-panel")).toBeNull();
    expect(button).toHaveAccessibleName("Search");
    expect(screen.queryByText(/^feed q=/)).toBeNull();
    expect(screen.getByText("feed")).toBeVisible();
    fireEvent.click(button);
    expect(screen.getByRole("searchbox", { name: "Search" })).toHaveValue("");
  });

  test("phone Clear that closes the panel puts the focus on the Search button", async () => {
    // Filters chosen on the desktop layout keep the phone's panel open after the window narrows;
    // Clear then takes the panel, and its own field, away.
    let wide = true;
    const listeners = new Set<() => void>();
    vi.stubGlobal("matchMedia", (query: string) => ({
      get matches() {
        return wide;
      },
      media: query,
      addEventListener: (_: string, f: () => void) => listeners.add(f),
      removeEventListener: (_: string, f: () => void) => listeners.delete(f),
    }));
    render(<App />);
    search(await screen.findByRole("searchbox", { name: "Search" }), "zebra");
    act(() => {
      wide = false;
      for (const f of [...listeners]) f();
    });
    const button = await screen.findByRole("button", { name: "Close search" });
    const panel = document.querySelector(".search-panel");
    expect(panel).not.toBeNull();
    fireEvent.click(within(panel as HTMLElement).getByRole("button", { name: "Clear" }));
    expect(document.querySelector(".search-panel")).toBeNull();
    expect(button).toHaveAccessibleName("Search");
    expect(button).toHaveFocus();
  });

  test("phone Clear in a panel that stays open keeps the focus in its field", async () => {
    narrow();
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Search" }));
    const field = screen.getByRole("searchbox", { name: "Search" });
    search(field, "zebra");
    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(document.querySelector(".search-panel")).not.toBeNull();
    expect(field).toHaveFocus();
  });

  test("no_filter_bar_in_settings_or_machine", async () => {
    history.replaceState(null, "", "/#/settings");
    const { unmount } = render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByRole("group", { name: "Type" })).toBeNull();
    unmount();

    history.replaceState(null, "", "/#/machine/thinkpad");
    const machine = render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "thinkpad" })).toBeVisible();
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Sender" })).toBeNull();
    machine.unmount();

    narrow();
    history.replaceState(null, "", "/#/settings");
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Search" })).toBeNull();
    expect(screen.queryByRole("searchbox")).toBeNull();
  });
});
