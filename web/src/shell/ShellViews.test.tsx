import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import type { Device, Me } from "../api/types";
import { App } from "../App";

// The real composer; the feed and the network below it are stand-ins.
const feedMounts = vi.hoisted(() => ({ count: 0 }));
vi.mock("../feed/Feed", () => ({
  Feed: () => {
    useEffect(() => {
      feedMounts.count += 1;
    }, []);
    return <main className="feed">feed</main>;
  },
}));
const sendEntries = vi.hoisted(() => vi.fn(() => new Promise<never>(() => {})));
vi.mock("../api/uploader", () => ({ sendEntries }));

const THIS: Device = { id: "01JF0000000000000000000ME0", name: "mf-pc", kind: "browser" };
const ITEM_ID = "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F";
const ME: Me = {
  email: "owner@example.com",
  device: THIS,
  server: {
    chunk_bytes: 8388608,
    max_item_bytes: 104857600,
    quota_bytes: 21_474_836_480,
    used_bytes: 0,
    expiry_days: 30,
    max_manifest_entries: 10000,
    max_path_depth: 32,
    max_segment_bytes: 255,
  },
  counts: { pinned: 2 },
};

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

beforeEach(() => {
  history.replaceState(null, "", "/");
  feedMounts.count = 0;
  sendEntries.mockClear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url === "/api/v1/me") return json(200, ME);
      if (url === "/api/v1/devices") return json(200, { devices: [THIS] });
      return json(404, { error: { code: "not_found", message: "Not found." } });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

function go(hash: string) {
  act(() => {
    location.hash = hash;
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
}

/** Files dragged over the window: the composer's listener claims them (`preventDefault`). */
function dragOver(): Event {
  const over = Object.assign(new Event("dragover", { cancelable: true }), { dataTransfer: { types: ["Files"] } });
  window.dispatchEvent(over);
  return over;
}

/** A file dragged in from the desktop and dropped anywhere on the window. */
function dropFile(name: string): Event {
  const file = new File(["x"], name);
  const dataTransfer = { types: ["Files"], files: [file], items: [] };
  const drop = Object.assign(new Event("drop", { cancelable: true }), { dataTransfer });
  act(() => {
    window.dispatchEvent(drop);
  });
  return drop;
}

test("leaving the feed for Settings and coming back keeps uploads, the draft and the feed", async () => {
  render(<App />);
  const message = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(message, { target: { value: "half-written" } });
  fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["x"], "big.iso")] } });
  expect(await screen.findByTestId("pending-card")).toHaveTextContent("big.iso");

  go("#/settings");
  expect(await screen.findByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  // Hidden, so out of the tab order and the accessibility tree.
  expect(screen.getByTestId("pending-card")).not.toBeVisible();
  expect(screen.queryByRole("textbox", { name: "Message" })).toBeNull();
  expect(screen.getByText("feed")).not.toBeVisible();

  go("#/");
  expect(screen.getByTestId("pending-card")).toBeVisible();
  expect(screen.getByTestId("pending-card")).toHaveTextContent("big.iso");
  expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("half-written");
  expect(sendEntries).toHaveBeenCalledOnce();
  expect(feedMounts.count).toBe(1);
});

test.each([
  ["Settings", "#/settings"],
  ["Pinned", "#/pinned"],
  ["an item preview", `#/item/${ITEM_ID}`],
])("a file dropped on %s is sent, and the app shows the feed", async (_name, hash) => {
  history.replaceState(null, "", `/${hash}`);
  render(<App />);
  await screen.findByRole("complementary");
  expect(location.hash).toBe(hash);
  // The precondition itself, not a delay: the window's drop listener is in place.
  await waitFor(() => expect(dragOver().defaultPrevented).toBe(true));

  const drop = dropFile("dropped.txt");
  expect(drop.defaultPrevented).toBe(true);
  expect(sendEntries).toHaveBeenCalledOnce();
  expect(location.hash).toBe("#/");
  expect(await screen.findByTestId("pending-card")).toBeVisible();
  expect(screen.getByTestId("pending-card")).toHaveTextContent("dropped.txt");
});
