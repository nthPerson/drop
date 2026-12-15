import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { controls } from "../test/controls";
import type { Delivery, DeviceInfo, Entry, Item } from "../api/types";
import { makeDevice, makeItem } from "../test/factories";
import { Preview } from "./Preview";

const ID = "01JFAKEITEM0000000000000000";
const me = "01JF0000000000000000000ME0";
const THINKPAD = makeDevice({ id: "01JF0000000000000000THINKP", name: "thinkpad" });
const DEVICES: DeviceInfo[] = [THINKPAD];

function item(over: Partial<Item>): Item {
  return makeItem({
    id: ID,
    kind: "file",
    sender: { id: me, name: "mf-pc", kind: "browser" },
    expires_at: new Date(Date.now() + 30 * 86_400_000 + 3_600_000).toISOString(),
    ...over,
  });
}
const file = (name: string, mime: string, size = 2048): Item =>
  item({ kind: "file", total_bytes: size, file_count: 1, entries: [{ idx: 0, path: name, type: "file", size, mime, has_thumb: false }] });

let fetchMock: ReturnType<typeof vi.fn>;
function serve(body: Item | null) {
  fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === `/api/v1/items/${ID}` && (init?.method ?? "GET") === "GET") {
      return body
        ? new Response(JSON.stringify(body), { status: 200 })
        : new Response(JSON.stringify({ error: { code: "not_found", message: "Not found." } }), { status: 404 });
    }
    if (url === `/api/v1/items/${ID}` && init?.method === "DELETE") return new Response(null, { status: 204 });
    if (url === `/api/v1/items/${ID}/deliveries` && init?.method === "POST" && body) {
      const sent = { ...body, pinned: true }; // the server's copy after the request
      return new Response(JSON.stringify({ delivery: {}, item: sent }), { status: 201 });
    }
    return new Response(null, { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
}

const open = (over: Partial<Parameters<typeof Preview>[0]> = {}) =>
  render(<Preview id={ID} devices={DEVICES} thisDeviceId={me} wide onClose={vi.fn()} onRemoved={vi.fn()} {...over} />);

afterEach(() => vi.unstubAllGlobals());

test.each([
  ["image/png", "img"], ["video/mp4", "video"], ["audio/mpeg", "audio"],
])("%s is shown in place as <%s>", async (mime, tag) => {
  serve(file("media.bin", mime));
  open();
  const dialog = await screen.findByRole("dialog", { name: "media.bin" });
  const el = await within(dialog).findByTestId("preview-media");
  expect(el.tagName.toLowerCase()).toBe(tag);
  expect(el.getAttribute("src")).toBe(`/api/v1/items/${ID}/files/0`);
  if (tag !== "img") expect(el).toHaveAttribute("controls");
  expect(fetchMock).toHaveBeenCalledWith(`/api/v1/items/${ID}`, expect.anything());
});

test("a PDF is download-only", async () => {
  serve(file("report.pdf", "application/pdf"));
  open();
  expect(await screen.findByText("Pictures, audio and video are shown here. Other types are download-only.")).toBeVisible();
  expect(screen.queryByTestId("preview-media")).toBeNull();
  // The first action is the main one.
  const actions = controls(screen.getByTestId("preview-actions"));
  expect(actions.map((a) => a.textContent)).toEqual(["Download", "Send to…", "Delete"]);
  expect(actions[0]).toHaveClass("primary-btn");
  expect(actions[0]).toHaveAttribute("href", `/api/v1/items/${ID}/files/0?download=1`);
});

test("text and links are shown in full with their actions", async () => {
  serve(item({ kind: "text", text: "line one\nline two" }));
  const { unmount } = open();
  expect(await screen.findByText(/line one\s+line two/)).toBeVisible();
  let actions = controls(screen.getByTestId("preview-actions"));
  expect(actions.map((a) => a.textContent)).toEqual(["Copy", "Send to…", "Delete"]);
  unmount();

  serve(item({ kind: "link", text: "https://example.com/x" }));
  open();
  expect(await screen.findByRole("link", { name: "https://example.com/x" })).toHaveAttribute("href", "https://example.com/x");
  actions = controls(screen.getByTestId("preview-actions"));
  expect(actions.map((a) => a.textContent)).toEqual(["Copy", "Open link", "Send to…", "Delete"]);
});

test("a folder of 60 files lists all 60 with sizes", async () => {
  const entries: Entry[] = Array.from({ length: 60 }, (_, i) => ({
    idx: i,
    path: `big/f${String(i).padStart(2, "0")}.txt`,
    type: "file",
    size: 1024 * (i + 1),
    mime: "text/plain",
    has_thumb: false,
  }));
  serve(item({ kind: "dir", title: "big", file_count: 60, total_bytes: 1024 * 1830, entries }));
  open();
  const files = await screen.findAllByRole("link", { name: /^f\d\d\.txt$/ });
  expect(files).toHaveLength(60);
  expect(screen.getByText("60 KB")).toBeVisible();
  expect(screen.getByText("1 KB")).toBeVisible();
  const actions = controls(screen.getByTestId("preview-actions"));
  expect(actions.map((a) => a.textContent)).toEqual(["Download .zip", "Send to…", "Delete"]);
});

test("details and deliveries", async () => {
  serve(file("report.pdf", "application/pdf", 4096));
  open();
  expect(await screen.findByText("In the feed for every device. Not sent to a folder.")).toBeVisible();
  const details = screen.getByRole("region", { name: "Details" });
  expect(within(details).getByText("report.pdf")).toBeVisible();
  expect(within(details).getByText("PDF · 4 KB")).toBeVisible();
  expect(within(details).getByText("expires in 30 d")).toBeVisible();
});

test("a missing item says so", async () => {
  serve(null);
  open();
  expect(await screen.findByText("This item is no longer in the feed.")).toBeVisible();
});

test("Escape closes", async () => {
  serve(file("report.pdf", "application/pdf"));
  const onClose = vi.fn();
  open({ onClose });
  await screen.findByRole("dialog", { name: "report.pdf" });
  fireEvent.keyDown(document, { key: "Escape" });
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("desktop has a Close button over a dimmed page; the phone a back arrow", async () => {
  serve(file("report.pdf", "application/pdf"));
  const onClose = vi.fn();
  const { unmount } = open({ onClose });
  fireEvent.click(await screen.findByRole("button", { name: "Close" }));
  expect(screen.getByTestId("preview-backdrop")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Back" })).toBeNull();
  unmount();

  open({ onClose, wide: false });
  fireEvent.click(await screen.findByRole("button", { name: "Back" }));
  expect(screen.queryByTestId("preview-backdrop")).toBeNull();
  expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
  expect(await screen.findByText("Save")).toBeVisible();
  expect(onClose).toHaveBeenCalledTimes(2);
});

test("Delete in the preview asks in place, then removes the item", async () => {
  serve(file("report.pdf", "application/pdf"));
  const onRemoved = vi.fn();
  const confirm = vi.spyOn(window, "confirm");
  open({ onRemoved });
  fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
  expect(screen.getByText("Delete this item for every device?")).toBeVisible();
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  });
  expect(fetchMock).toHaveBeenCalledWith(`/api/v1/items/${ID}`, expect.objectContaining({ method: "DELETE" }));
  expect(onRemoved).toHaveBeenCalledWith(ID);
  expect(confirm).not.toHaveBeenCalled();
});

test("a delete that finishes after the preview has closed does not navigate", async () => {
  serve(file("report.pdf", "application/pdf"));
  let finish: (r: Response) => void = () => {};
  const serveGet = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>;
  fetchMock.mockImplementation((url: string, init?: RequestInit) =>
    init?.method === "DELETE" ? new Promise<Response>((resolve) => (finish = resolve)) : serveGet(url, init),
  );
  const onRemoved = vi.fn();
  const { unmount } = open({ onRemoved });
  fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  expect(fetchMock).toHaveBeenCalledWith(`/api/v1/items/${ID}`, expect.objectContaining({ method: "DELETE" }));
  unmount(); // Escape or Back closed it while the DELETE was in flight
  await act(async () => finish(new Response(null, { status: 204 })));
  expect(onRemoved).not.toHaveBeenCalled();
});

test.each(["javascript:alert(1)", "data:text/html,<script>alert(1)</script>"])(
  "a %s link is text, never an anchor or an Open link action",
  async (url) => {
    serve(item({ kind: "link", text: url }));
    open();
    expect(await screen.findByText(url)).toBeVisible();
    expect(screen.queryByRole("link", { name: url })).toBeNull();
    expect(document.querySelector('a[href^="javascript:"], a[href^="data:"]')).toBeNull();
    const actions = controls(screen.getByTestId("preview-actions"));
    expect(actions.map((a) => a.textContent)).toEqual(["Copy", "Send to…", "Delete"]);
  },
);

test.each([["drawing.svg", "image/svg+xml"], ["page.html", "text/html"]])(
  "%s is download-only in the preview, never shown in place",
  async (name, mime) => {
    serve(file(name, mime));
    open();
    expect(await screen.findByText("Pictures, audio and video are shown here. Other types are download-only.")).toBeVisible();
    expect(screen.queryByTestId("preview-media")).toBeNull();
    expect(document.querySelector("img, iframe, object, embed")).toBeNull();
    const [download] = controls(screen.getByTestId("preview-actions"));
    expect(download).toHaveAttribute("href", `/api/v1/items/${ID}/files/0?download=1`);
  },
);

test("Send to… in the preview posts the destination and shows the returned item", async () => {
  serve(item({ kind: "text", text: "hello" }));
  open();
  fireEvent.click(await screen.findByRole("button", { name: "Send to…" }));
  const picker = screen.getByRole("dialog", { name: "Send this item to" });
  expect(within(picker).queryByRole("button", { name: "Feed" })).toBeNull();
  expect(screen.queryByText("pinned")).toBeNull();
  await act(async () => {
    fireEvent.click(within(within(picker).getByRole("group", { name: /^thinkpad\b/ })).getByRole("button", { name: "inbox" }));
  });
  const post = fetchMock.mock.calls.find(([url]) => url === `/api/v1/items/${ID}/deliveries`) as [string, RequestInit];
  expect(post[1].method).toBe("POST");
  expect(post[1].body).toBe(`{"to":"${THINKPAD.id}","mode":"folder","root":"inbox","sub":""}`);
  expect(screen.getByText("pinned")).toBeVisible();
  expect(screen.queryByRole("dialog", { name: "Send this item to" })).toBeNull();
});

test("Escape with the picker open closes the picker and leaves the preview open", async () => {
  serve(item({ kind: "text", text: "hello" }));
  const onClose = vi.fn();
  open({ onClose });
  fireEvent.click(await screen.findByRole("button", { name: "Send to…" }));
  expect(screen.getByRole("dialog", { name: "Send this item to" })).toBeVisible();
  fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
  expect(screen.queryByRole("dialog", { name: "Send this item to" })).toBeNull();
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("phone: the preview behind the Send to… sheet is inert until the sheet closes", async () => {
  serve(item({ kind: "text", text: "hello" }));
  open({ wide: false });
  fireEvent.click(await screen.findByRole("button", { name: "Send to…" }));
  const preview = document.querySelector(".preview") as HTMLElement;
  expect(preview.closest("[inert]")).not.toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(preview.closest("[inert]")).toBeNull();
});

const sentTo = (id: string, over: Partial<Delivery>): Delivery => ({
  id,
  item_id: ID,
  item_label: "report.pdf",
  target: { id: THINKPAD.id, name: "thinkpad", kind: "machine" },
  mode: "folder",
  root: "inbox",
  sub: "",
  status: "pending",
  attempt: 1,
  requested_via: "web",
  requested_by: null,
  created_at: "2026-12-14T10:40:00Z",
  updated_at: "2026-12-14T10:40:07Z",
  result: null,
  error: null,
  dismissed: false,
  ...over,
});

test("Deliveries lists a receipt line for each delivery, and no longer the feed-only sentence", async () => {
  serve({
    ...file("report.pdf", "application/pdf"),
    deliveries: [
      sentTo("01JF8Z3Q4X5Y6Z7A8B9C0DEL01", {
        status: "delivered",
        result: { path: "/home/o/Drop/report.pdf", placed: ["report.pdf"], renames: [] },
      }),
      sentTo("01JF8Z3Q4X5Y6Z7A8B9C0DEL02", { root: "downloads" }),
    ],
  });
  open();
  const section = await screen.findByRole("region", { name: "Deliveries" });
  expect(within(section).getAllByRole("listitem").map((l) => l.querySelector(".receipt-text")?.textContent)).toEqual([
    "Delivered to thinkpad:inbox/report.pdf",
    "Queued for thinkpad:downloads — thinkpad is offline",
  ]);
  expect(within(section).queryByText("In the feed for every device. Not sent to a folder.")).toBeNull();
});

test("the preview shows every receipt, never 'and N more'", async () => {
  const many = [1, 2, 3, 4, 5].map((n) => sentTo(`01JF8Z3Q4X5Y6Z7A8B9C0DEL0${n}`, {}));
  serve({ ...file("report.pdf", "application/pdf"), deliveries: many });
  open();
  const section = await screen.findByRole("region", { name: "Deliveries" });
  expect(within(section).getAllByRole("listitem")).toHaveLength(5);
  expect(within(section).queryByRole("button", { name: /more$/ })).toBeNull();
});

test("Retry in the preview shows the answered state at once", async () => {
  const failedOne = sentTo("01JF8Z3Q4X5Y6Z7A8B9C0DEL01", { status: "failed", error: { code: "x", message: "No." } });
  serve({ ...file("report.pdf", "application/pdf"), deliveries: [failedOne] });
  const serveItem = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>;
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) =>
    url === `/api/v1/deliveries/${failedOne.id}/retry`
      ? new Response(JSON.stringify({ ...failedOne, status: "pending", error: null, attempt: 2 }), { status: 200 })
      : serveItem(url, init),
  );
  open();
  const section = await screen.findByRole("region", { name: "Deliveries" });
  await act(async () => fireEvent.click(within(section).getByRole("button", { name: "Retry" })));
  expect(within(section).getByRole("listitem")).toHaveTextContent("Queued for thinkpad:inbox — thinkpad is offline");
});

test("a delivered receipt in the preview counts the names changed on arrival", async () => {
  serve({
    ...file("report.pdf", "application/pdf"),
    deliveries: [
      sentTo("01JF8Z3Q4X5Y6Z7A8B9C0DEL01", {
        status: "delivered",
        result: { path: "/home/o/Drop/report.pdf", placed: ["report.pdf"], renames: [{ from: "CON.pdf", to: "_CON.pdf" }] },
      }),
    ],
  });
  open();
  const section = await screen.findByRole("region", { name: "Deliveries" });
  expect(within(section).getByText("1 name changed on arrival")).toBeVisible();
});

// ---- Task 14, fix round 1: opening an item's preview is acting on it --------------------------

describe("an item for this device, opened in its preview", () => {
  const SEEN = `/api/v1/items/${ID}/seen`;
  let visibility: DocumentVisibilityState;
  let seenAnswer: () => Promise<Response>;
  const seenPuts = () => fetchMock.mock.calls.filter((c) => c[0] === SEEN && c[1]?.method === "PUT");

  function serveForMe(body: Item) {
    serve(body);
    const routes = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === SEEN && init?.method === "PUT") return seenAnswer();
      return routes(url, init);
    });
  }
  const forMe = (over: Partial<Item> = {}) => item({ kind: "text", text: "for you", for_this_device: true, seen: false, ...over });

  beforeEach(() => {
    visibility = "visible";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibility });
    seenAnswer = async () => new Response(JSON.stringify({ item_id: ID, seen_at: "2026-12-14T10:43:00Z" }), { status: 200 });
  });
  afterEach(() => {
    delete (document as { visibilityState?: unknown }).visibilityState;
  });

  test("opened by its address (no card pressed): marked seen once, as soon as it is loaded", async () => {
    serveForMe(forMe());
    open();
    const actions = await screen.findByTestId("preview-actions");
    // Already sent when its buttons first exist: none of them can run before it.
    expect(seenPuts()).toHaveLength(1);
    expect(seenPuts()[0][1]?.body).toBe("{}");
    // Acting in the preview sends nothing more, nor does a fresh copy of the item.
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText: vi.fn(async () => {}) } });
    await act(async () => fireEvent.click(within(actions).getByRole("button", { name: "Copy" })));
    expect(seenPuts()).toHaveLength(1);
  });

  test("an item seen already, or not for this device, sends nothing", async () => {
    serveForMe(forMe({ seen: true }));
    const first = open();
    await screen.findByTestId("preview-actions");
    first.unmount();
    serveForMe(item({ kind: "text", text: "for all", for_this_device: false }));
    open();
    await screen.findByTestId("preview-actions");
    expect(seenPuts()).toHaveLength(0);
  });

  test("loaded in a background tab: marked when the tab comes to the front, not before", async () => {
    visibility = "hidden";
    serveForMe(forMe());
    open();
    await screen.findByTestId("preview-actions");
    expect(seenPuts()).toHaveLength(0);
    visibility = "visible";
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    expect(seenPuts()).toHaveLength(1);
    act(() => void document.dispatchEvent(new Event("visibilitychange")));
    expect(seenPuts()).toHaveLength(1);
  });

  test("a failed seen PUT never breaks the preview", async () => {
    seenAnswer = async () => {
      throw new TypeError("offline");
    };
    serveForMe(forMe());
    open();
    expect(await screen.findByText("for you")).toBeVisible();
    await act(async () => {});
    expect(screen.queryByRole("alert")).toBeNull();
    expect(controls(screen.getByTestId("preview-actions")).map((a) => a.textContent)).toEqual(["Copy", "Send to…", "Delete"]);
    expect(seenPuts()).toHaveLength(1); // once per open
  });
});
