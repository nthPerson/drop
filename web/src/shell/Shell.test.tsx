import { act, fireEvent, render, screen, within } from "@testing-library/react";
import type { Device, Me } from "../api/types";
import { App } from "../App";

// The shell is under test, not the feed: no event stream, no item pages.
const feedActivity = vi.hoisted(() => ({ current: null as (() => void) | null }));
vi.mock("../feed/Feed", () => ({
  Feed: ({ query, empty, onActivity }: { query?: string; empty?: string; onActivity?: () => void }) => {
    if (!query) feedActivity.current = onActivity ?? null;
    return <main className="feed">{query ? `feed ${query}: ${empty}` : "feed"}</main>;
  },
}));
vi.mock("../feed/Composer", () => ({ Composer: () => <div>composer</div> }));

const THIS: Device = { id: "01JF0000000000000000000ME0", name: "mf-pc", kind: "browser" };
const OTHER: Device = { id: "01JF0000000000000000000OTH", name: "iPhone", kind: "phone" };
const ME: Me = {
  email: "owner@example.com",
  device: THIS,
  server: {
    chunk_bytes: 8388608,
    max_item_bytes: 104857600,
    quota_bytes: 21_474_836_480,
    used_bytes: 2_254_857_830,
    expiry_days: 30,
    max_manifest_entries: 10000,
    max_path_depth: 32,
    max_segment_bytes: 255,
  },
  counts: { pinned: 2 },
};

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

function serve() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url === "/api/v1/me") return json(ME);
      if (url === "/api/v1/devices") return json({ devices: [THIS, OTHER] });
      return new Response(null, { status: 404 });
    }),
  );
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
  serve();
});
afterEach(() => vi.unstubAllGlobals());

describe("wide", () => {
  test("the sidebar links Feed, Pinned and Settings and lists the devices and storage", async () => {
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    expect(within(sidebar).getByRole("link", { name: "Feed" })).toHaveAttribute("href", "#/");
    const pinned = within(sidebar).getByRole("link", { name: /^Pinned/ });
    expect(pinned).toHaveAttribute("href", "#/pinned");
    expect(pinned).toHaveTextContent(/^Pinned2$/);
    expect(within(sidebar).getByRole("link", { name: "Settings" })).toHaveAttribute("href", "#/settings");
    expect(within(sidebar).getByText(/this device:/)).toHaveTextContent("this device: mf-pc");

    const devices = await within(sidebar).findByRole("list", { name: "Devices" });
    const rows = within(devices).getAllByRole("listitem");
    expect(rows.map((r) => r.textContent)).toEqual(["mf-pcthis device", "iPhone"]);

    expect(within(sidebar).getByText("2.1 GB of 20 GB used")).toBeVisible();
    expect(within(sidebar).getByRole("meter")).toHaveAttribute("value", "2254857830");
  });

  test("the feed row is marked current; nothing from later milestones shows", async () => {
    render(<App />);
    const sidebar = await screen.findByRole("complementary");
    expect(within(sidebar).getByRole("link", { name: "Feed" })).toHaveAttribute("aria-current", "page");
    expect(within(sidebar).getByRole("link", { name: /^Pinned/ })).not.toHaveAttribute("aria-current");
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByText(/Machines/i)).toBeNull();
    expect(screen.queryByText(/To:/)).toBeNull();
    expect(screen.getByRole("heading", { level: 1, name: "Feed" })).toBeVisible();
    expect(screen.getByText("composer")).toBeVisible();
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
    expect(screen.queryByRole("searchbox")).toBeNull();
  });

  test("the Pinned count follows /me after feed activity", async () => {
    let pinned = 2;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url === "/api/v1/me") return json({ ...ME, counts: { pinned } });
        if (url === "/api/v1/devices") return json({ devices: [THIS, OTHER] });
        return new Response(null, { status: 404 });
      }),
    );
    render(<App />);
    const link = await screen.findByRole("link", { name: /^Pinned/ });
    expect(link).toHaveTextContent(/^Pinned2$/);
    pinned = 0;
    act(() => feedActivity.current?.());
    await vi.waitFor(() => expect(link).toHaveTextContent(/^Pinned$/));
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

  test("Menu opens a sheet with Settings, devices and storage; Escape and the backdrop close it", async () => {
    render(<App />);
    const menu = await screen.findByRole("button", { name: "Menu" });
    expect(screen.queryByRole("dialog")).toBeNull();

    fireEvent.click(menu);
    const sheet = screen.getByRole("dialog", { name: "Menu" });
    expect(within(sheet).getByRole("link", { name: "Settings" })).toHaveAttribute("href", "#/settings");
    expect(within(sheet).getByRole("link", { name: /^Pinned/ })).toHaveAttribute("href", "#/pinned");
    expect(within(sheet).getByRole("link", { name: /^Pinned/ })).toHaveTextContent(/^Pinned2$/);
    expect(await within(sheet).findByText("iPhone")).toBeVisible();
    expect(within(sheet).getByText("this device")).toBeVisible();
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
