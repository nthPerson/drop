import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { controls } from "../test/controls";
import type { Delivery, Device, DeviceInfo, Item, ItemKind } from "../api/types";
import { makeDevice, makeItem } from "../test/factories";
import { Toast } from "../ui/Toast";
import { draggedCard, endCardDrag } from "./ComposerContext";
import { ItemCard } from "./ItemCard";

const DAY_MS = 86_400_000;
const THINKPAD = makeDevice({ id: "01JF0000000000000000THINKP", name: "thinkpad", online: true });
const DEVICES: DeviceInfo[] = [THINKPAD];
const me = "01JF0000000000000000000ME0";
const dev = (id: string): Device => ({ id, name: id === me ? "mf-pc" : "iPhone – Safari", kind: "phone" });

const baseItem = (over: Partial<Item>): Item => makeItem({ sender: dev("01JFAKEDEVICE00000000000000"), ...over });
const textItem = (text: string): Item => baseItem({ kind: "text", text });
const linkItem = (url: string): Item => baseItem({ kind: "link", text: url });
const text = (over: Partial<Item> = {}): Item => baseItem({ kind: "text", text: "hello", ...over });

function make(kind: ItemKind | "image"): Item {
  switch (kind) {
    case "text":
      return text();
    case "link":
      return linkItem("https://example.com/drop");
    case "file":
    case "image": {
      const png = kind === "image";
      const name = png ? "pixel.png" : "report.pdf";
      return baseItem({
        kind: "file",
        total_bytes: 2048,
        file_count: 1,
        entries: [{ idx: 0, path: name, type: "file", size: 2048, mime: png ? "image/png" : "application/pdf", has_thumb: png }],
      });
    }
    case "files":
      return baseItem({
        kind: "files",
        total_bytes: 3072,
        file_count: 2,
        entries: [
          { idx: 0, path: "a.txt", type: "file", size: 1024, mime: "text/plain", has_thumb: false },
          { idx: 1, path: "b.txt", type: "file", size: 2048, mime: "text/plain", has_thumb: false },
        ],
      });
    case "dir":
      return baseItem({
        kind: "dir",
        title: "proj",
        total_bytes: 3072,
        file_count: 2,
        entries: [
          { idx: 0, path: "proj/README.md", type: "file", size: 1024, mime: "text/markdown", has_thumb: false },
          { idx: 1, path: "proj/src/main.py", type: "file", size: 2048, mime: "text/x-python", has_thumb: false },
        ],
      });
  }
}

const card = (item: Item, wide = true, over: Partial<Parameters<typeof ItemCard>[0]> = {}) => (
  <ItemCard item={item} devices={DEVICES} thisDeviceId={me} wide={wide} onOpen={vi.fn()} {...over} />
);
const actionNames = () =>
  controls(screen.getByTestId("card-actions"))
    .map((a) => a.getAttribute("aria-label") ?? a.textContent);

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test("text containing markup is shown literally", () => {
  render(card(textItem('<img src=x onerror="alert(1)">')));
  expect(screen.getByText('<img src=x onerror="alert(1)">')).toBeInTheDocument();
  expect(document.querySelector("img")).toBeNull();
});
test("javascript: links are not anchors", () => {
  render(card(linkItem("javascript:alert(1)")));
  expect(document.querySelector("a")).toBeNull();
});

test("cards from this device are tinted sent, others received", () => {
  const { container, rerender } = render(<ItemCard item={text({ sender: dev(me) })} devices={null} thisDeviceId={me} wide onOpen={vi.fn()} />);
  expect(container.querySelector(".card-sent")).not.toBeNull();
  rerender(<ItemCard item={text({ sender: dev("01JF0000000000000000000OTH") })} devices={null} thisDeviceId={me} wide onOpen={vi.fn()} />);
  expect(container.querySelector(".card-received")).not.toBeNull();
  expect(container.querySelector(".card-sent")).toBeNull();
});

test.each([
  ["text", true, ["Copy", "Send to…", "Delete"]], ["link", true, ["Copy", "Open link", "Send to…", "Delete"]],
  ["file", true, ["Download", "Send to…", "Delete"]], ["dir", true, ["Show files", "Download .zip", "Send to…", "Delete"]],
  ["files", true, ["Show files", "Download .zip", "Send to…", "Delete"]], ["image", true, ["Download", "Send to…", "Delete"]],
  ["text", false, ["Copy", "Send to…", "More actions"]], ["link", false, ["Copy", "Send to…", "More actions"]],
  ["file", false, ["Save", "Send to…", "More actions"]], ["dir", false, ["Show files", "Send to…", "More actions"]],
])("%s actions (wide=%s)", (kind, wide, names) => {
  render(<ItemCard item={make(kind as Parameters<typeof make>[0])} devices={null} thisDeviceId={me} wide={wide} onOpen={vi.fn()} />);
  const actions = controls(screen.getByTestId("card-actions"));
  expect(actions.map((a) => a.getAttribute("aria-label") ?? a.textContent)).toEqual(names);
});

test("the header shows the sender and the pin toggle; no emoji anywhere", () => {
  const { container } = render(card(make("dir")));
  expect(screen.getByText("iPhone – Safari")).toBeVisible();
  // The label says which way it goes; `aria-pressed` as well would read "Unpin, pressed".
  expect(screen.getByRole("button", { name: "Pin" })).not.toHaveAttribute("aria-pressed");
  expect(container.textContent).not.toMatch(/\p{Extended_Pictographic}/u);
});

test("an item from the connector shows the sender Claude (claude.ai)", () => {
  const connector: Device = { id: "01JF0000000000000000CNNCTR", name: "Claude (claude.ai)", kind: "connector" };
  const { container } = render(card(text({ sender: connector })));
  expect(container.querySelector(".card-sender")).toHaveTextContent(/^Claude \(claude\.ai\)$/);
  expect(container.querySelector(".card-received")).not.toBeNull();
});

test("an item from the iPhone Shortcut shows the sender iPhone Shortcut", () => {
  const shortcut: Device = { id: "01JF0000000000000000SHRTCT", name: "iPhone Shortcut", kind: "shortcut" };
  const { container } = render(card(text({ sender: shortcut })));
  expect(container.querySelector(".card-sender")).toHaveTextContent(/^iPhone Shortcut$/);
  expect(container.querySelector(".card-received")).not.toBeNull();
});

test("the name and the thumbnail open the preview", () => {
  const onOpen = vi.fn();
  render(card(make("image"), true, { onOpen }));
  fireEvent.click(screen.getByRole("button", { name: "pixel.png" }));
  expect(onOpen).toHaveBeenCalledWith("01JFAKEITEM0000000000000000");
  const thumb = document.querySelector("img.thumb") as HTMLImageElement;
  expect(thumb.getAttribute("src")).toBe("/api/v1/items/01JFAKEITEM0000000000000000/files/0/thumb");
  fireEvent.click(thumb);
  expect(onOpen).toHaveBeenCalledTimes(2);
});

test("a link card's name is the URL and opens the preview; only Open link leaves the app", () => {
  const onOpen = vi.fn();
  render(card(linkItem("https://example.com/drop"), true, { onOpen }));
  fireEvent.click(screen.getByRole("button", { name: "https://example.com/drop" }));
  expect(onOpen).toHaveBeenCalledWith("01JFAKEITEM0000000000000000");
  const links = screen.getAllByRole("link");
  expect(links.map((a) => a.textContent)).toEqual(["Open link"]);
  expect(links[0]).toHaveAttribute("href", "https://example.com/drop");
});

test("a long name keeps its extension apart", () => {
  render(card(baseItem({
    kind: "file",
    entries: [{ idx: 0, path: "a-very-long-report-name.final.pdf", type: "file", size: 10, mime: "application/pdf", has_thumb: false }],
  })));
  const name = screen.getByRole("button", { name: "a-very-long-report-name.final.pdf" });
  expect(name.querySelector(".name-stem")).toHaveTextContent("a-very-long-report-name.final");
  expect(name.querySelector(".name-ext")).toHaveTextContent(".pdf");
});

test("on the phone More actions opens the preview", () => {
  const onOpen = vi.fn();
  render(card(text(), false, { onOpen }));
  fireEvent.click(screen.getByRole("button", { name: "More actions" }));
  expect(onOpen).toHaveBeenCalledWith("01JFAKEITEM0000000000000000");
});

test("Show files lists the folder in the card", () => {
  render(card(make("dir")));
  const show = screen.getByRole("button", { name: "Show files" });
  expect(show).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText("main.py")).toBeNull();
  fireEvent.click(show);
  expect(show).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("link", { name: "main.py" })).toHaveAttribute("href", "/api/v1/items/01JFAKEITEM0000000000000000/files/1?download=1");
});

test("Show files on a folder too large to list opens the preview", () => {
  const onOpen = vi.fn();
  render(card(baseItem({ kind: "dir", title: "big", file_count: 60, entries: undefined, entries_truncated: true }), true, { onOpen }));
  fireEvent.click(screen.getByRole("button", { name: "Show files" }));
  expect(onOpen).toHaveBeenCalledWith("01JFAKEITEM0000000000000000");
});

test("Delete asks in place and never uses window.confirm", async () => {
  const confirm = vi.spyOn(window, "confirm");
  const fetchMock = vi.fn(async () => new Response(null, { status: 204 }));
  vi.stubGlobal("fetch", fetchMock);
  const onRemoved = vi.fn();
  render(card(text(), true, { onRemoved }));

  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  expect(screen.getByText("Delete this item for every device?")).toBeVisible();
  expect(screen.queryByTestId("card-actions")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByText("Delete this item for every device?")).toBeNull();
  expect(actionNames()).toEqual(["Copy", "Send to…", "Delete"]);
  expect(fetchMock).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  });
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toBe("/api/v1/items/01JFAKEITEM0000000000000000");
  expect(init.method).toBe("DELETE");
  expect(onRemoved).toHaveBeenCalledWith("01JFAKEITEM0000000000000000");
  expect(confirm).not.toHaveBeenCalled();
});

test("expiry: in N d, soon within three days, pinned", () => {
  const inDays = (d: number) => new Date(Date.now() + d * DAY_MS + 3_600_000).toISOString();
  const { container, rerender } = render(card(text({ expires_at: inDays(30) })));
  expect(screen.getByText("expires in 30 d")).toBeVisible();
  expect(container.querySelector(".expiry-soon")).toBeNull();

  rerender(card(text({ expires_at: inDays(2) })));
  expect(screen.getByText("expires in 2 d")).toBeVisible();
  expect(container.querySelector(".expiry-soon")).toHaveTextContent("expires in 2 d");
  expect(container.querySelector(".expiry-soon svg")).not.toBeNull();

  rerender(card(text({ pinned: true, expires_at: null })));
  expect(screen.getByText("pinned")).toBeVisible();
  expect(screen.queryByText(/expires/)).toBeNull();
  expect(screen.getByRole("button", { name: "Unpin" })).not.toHaveAttribute("aria-pressed");
});

test("on the phone the expiry ends the action row", () => {
  render(card(text(), false));
  expect(within(screen.getByTestId("card-actions")).getByText(/expires in/)).toBeVisible();
});

test("Copy says Copied beside the button on desktop", async () => {
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText: vi.fn(async () => {}) } });
  render(card(text()));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
  });
  expect(navigator.clipboard.writeText).toHaveBeenCalledWith("hello");
  expect(within(screen.getByTestId("card-actions")).getByText("Copied")).toBeVisible();
});

test("Copy shows a toast on the phone", async () => {
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText: vi.fn(async () => {}) } });
  render(
    <>
      {card(text(), false)}
      <Toast />
    </>,
  );
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
  });
  expect(within(screen.getByTestId("card-actions")).queryByText("Copied")).toBeNull();
  expect(screen.getByTestId("toast")).toHaveTextContent("Copied");
});

/** Answers `POST /items/<id>/deliveries` with `answer`, and records the request. */
function serveDelivery(answer: Response) {
  const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => answer);
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}
const pick = (machine: string, choice: string) =>
  fireEvent.click(within(screen.getByRole("group", { name: new RegExp(`^${machine}\\b`) })).getByRole("button", { name: choice }));

test("Send to… opens the picker for an item, without the Feed row", () => {
  render(card(text()));
  const sendTo = screen.getByRole("button", { name: "Send to…" });
  expect(sendTo).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(sendTo);
  expect(sendTo).toHaveAttribute("aria-expanded", "true");
  const dialog = screen.getByRole("dialog", { name: "Send this item to" });
  expect(within(dialog).queryByRole("button", { name: "Feed" })).toBeNull();
  expect(within(dialog).getByRole("group", { name: "thinkpad online" })).toBeVisible();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(sendTo).toHaveFocus();
});

test("picking thinkpad › downloads posts the destination and passes on the returned item", async () => {
  const returned = text({ pinned: true });
  const fetchMock = serveDelivery(new Response(JSON.stringify({ delivery: {}, item: returned }), { status: 201 }));
  const onChanged = vi.fn();
  render(card(text(), true, { onChanged }));
  fireEvent.click(screen.getByRole("button", { name: "Send to…" }));
  await act(async () => pick("thinkpad", "downloads"));
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
  expect(url).toBe("/api/v1/items/01JFAKEITEM0000000000000000/deliveries");
  expect(init.method).toBe("POST");
  expect(init.body).toBe(`{"to":"${THINKPAD.id}","mode":"folder","root":"downloads","sub":""}`);
  expect(onChanged).toHaveBeenCalledWith(returned);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByRole("button", { name: "Send to…" })).toHaveFocus();
});

test("on the phone Send to… is a bottom sheet", () => {
  render(card(text(), false));
  fireEvent.click(screen.getByRole("button", { name: "Send to…" }));
  expect(screen.getByRole("dialog", { name: "Send this item to" })).toHaveClass("bottom-sheet");
});

test("a refused send says why in a sentence", async () => {
  serveDelivery(
    new Response(JSON.stringify({ error: { code: "bad_target", message: "Deliveries go to an enrolled machine.", machines: [] } }), {
      status: 422,
    }),
  );
  const onChanged = vi.fn();
  render(card(text(), true, { onChanged }));
  fireEvent.click(screen.getByRole("button", { name: "Send to…" }));
  await act(async () => pick("thinkpad", "inbox"));
  expect(screen.getByRole("alert")).toHaveTextContent("Couldn't send: thinkpad is no longer one of your machines.");
  expect(onChanged).not.toHaveBeenCalled();
});

// ---- Fix round 1 ----

const refusal = () =>
  new Response(JSON.stringify({ error: { code: "unknown_root", message: "That machine has no folder by this name." } }), {
    status: 422,
  });

test("a repeated Enter on Send to… does not reopen the picker", () => {
  render(card(text()));
  const sendTo = screen.getByRole("button", { name: "Send to…" });
  expect(fireEvent.keyDown(sendTo, { key: "Enter", repeat: true })).toBe(false);
  expect(fireEvent.keyDown(sendTo, { key: " ", repeat: true })).toBe(false);
  expect(fireEvent.keyDown(sendTo, { key: "Enter" })).toBe(true);
});

test("while a send is in flight Send to… is unavailable, so a second pick cannot post; it comes back when the send settles", async () => {
  let settle: (r: Response) => void = () => {};
  const fetchMock = vi.fn(() => new Promise<Response>((resolve) => (settle = resolve)));
  vi.stubGlobal("fetch", fetchMock);
  render(card(text()));
  const sendTo = screen.getByRole("button", { name: "Send to…" });
  fireEvent.click(sendTo);
  const inbox = within(screen.getByRole("group", { name: /^thinkpad\b/ })).getByRole("button", { name: "inbox" });
  fireEvent.click(inbox);
  fireEvent.click(inbox); // a second, quick press on the same choice
  expect(sendTo).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(sendTo); // and opening it again
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(fetchMock).toHaveBeenCalledTimes(1);

  await act(async () => settle(refusal()));
  expect(sendTo).not.toHaveAttribute("aria-disabled");
  expect(screen.getByRole("alert")).toHaveTextContent("Couldn't send: thinkpad no longer has a folder called inbox.");
  fireEvent.click(sendTo);
  expect(screen.getByRole("dialog", { name: "Send this item to" })).toBeVisible();
});

test("two picks before the picker has closed post once: the second meets the request in flight", () => {
  const fetchMock = vi.fn(() => new Promise<Response>(() => {}));
  vi.stubGlobal("fetch", fetchMock);
  render(card(text()));
  fireEvent.click(screen.getByRole("button", { name: "Send to…" }));
  const group = screen.getByRole("group", { name: /^thinkpad\b/ });
  const inbox = within(group).getByRole("button", { name: "inbox" });
  const downloads = within(group).getByRole("button", { name: "downloads" });
  // Both presses land before React renders the closed picker: the choices are still there.
  act(() => {
    inbox.click();
    downloads.click();
  });
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test("after a refused send, a second pick succeeds and clears the sentence", async () => {
  const returned = text({ pinned: true });
  const answers = [refusal(), new Response(JSON.stringify({ delivery: {}, item: returned }), { status: 201 })];
  const fetchMock = vi.fn(async () => answers.shift() as Response);
  vi.stubGlobal("fetch", fetchMock);
  const onChanged = vi.fn();
  render(card(text(), true, { onChanged }));
  fireEvent.click(screen.getByRole("button", { name: "Send to…" }));
  await act(async () => pick("thinkpad", "inbox"));
  expect(screen.getByRole("alert")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Send to…" }));
  await act(async () => pick("thinkpad", "downloads"));
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(onChanged).toHaveBeenCalledWith(returned);
  expect(screen.queryByRole("alert")).toBeNull();
});

test.each(["Escape", "a pick", "the backdrop"])(
  "phone: the page behind the sheet is inert until it closes by %s",
  async (how) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ delivery: {}, item: text() }), { status: 201 })));
    const { container } = render(card(text(), false));
    fireEvent.click(screen.getByRole("button", { name: "Send to…" }));
    expect(container).toHaveAttribute("inert");
    if (how === "Escape") fireEvent.keyDown(document, { key: "Escape" });
    else if (how === "the backdrop") fireEvent.click(screen.getByTestId("picker-backdrop"));
    else await act(async () => pick("thinkpad", "inbox"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(container).not.toHaveAttribute("inert");
    expect(screen.getByRole("button", { name: "Send to…" })).toHaveFocus();
  },
);

test("desktop: one popover at a time; leaving one for another card's Send to… closes it, and Escape closes the open one", () => {
  render(
    <>
      {card(text({ id: "01JFAKEITEMA000000000000000" }))}
      {card(text({ id: "01JFAKEITEMB000000000000000" }))}
    </>,
  );
  const [first, second] = screen.getAllByRole("button", { name: "Send to…" });
  fireEvent.click(first);
  const focused = document.activeElement as HTMLElement;
  expect(screen.getByRole("dialog")).toContainElement(focused);
  fireEvent.focusOut(focused, { relatedTarget: second }); // Tab, or a click, onto the other card
  second.focus();
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(second);
  expect(screen.getAllByRole("dialog")).toHaveLength(1);
  expect(second).toHaveAttribute("aria-expanded", "true");
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(second).toHaveFocus();
});

// ---- Task 12b: receipts ----

const failedDelivery: Delivery = {
  id: "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F",
  item_id: "01JFAKEITEM0000000000000000",
  item_label: "hello",
  target: { id: THINKPAD.id, name: "thinkpad", kind: "machine" },
  mode: "folder",
  root: "inbox",
  sub: "",
  status: "failed",
  attempt: 1,
  requested_via: "web",
  requested_by: null,
  created_at: "2026-12-14T10:40:00Z",
  updated_at: "2026-12-14T10:40:07Z",
  result: null,
  error: { code: "denied", message: "Drop never writes there: a protected folder, or a file tools load on their own." },
  dismissed: false,
};

test("an item with a failed delivery shows its receipt line between the body and the action row", () => {
  const { container } = render(card(text({ deliveries: [failedDelivery] })));
  const line = screen.getByRole("listitem");
  expect(line).toHaveTextContent(
    "Failed on thinkpad:inbox — Drop never writes there: a protected folder, or a file tools load on their own.",
  );
  expect(within(line).getByRole("button", { name: "Retry" })).toBeVisible();
  const body = container.querySelector(".card-text") as HTMLElement;
  const actions = screen.getByTestId("card-actions");
  expect(body.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(line.compareDocumentPosition(actions) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test("a card without deliveries has no receipts", () => {
  render(card(text()));
  expect(screen.queryByRole("list", { name: "Deliveries" })).toBeNull();
});

test("Send to… reads Sending… while its request is in flight; the new receipt shows once it is answered", async () => {
  const pending: Delivery = { ...failedDelivery, status: "pending", error: null };
  let settle: (r: Response) => void = () => {};
  vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => (settle = resolve))));
  function Live() {
    const [it, setIt] = useState(text());
    return <ItemCard item={it} devices={[{ ...THINKPAD, online: false }]} thisDeviceId={me} wide onOpen={vi.fn()} onChanged={setIt} />;
  }
  render(<Live />);
  const sendTo = screen.getByRole("button", { name: "Send to…" });
  fireEvent.click(sendTo);
  pick("thinkpad", "inbox");
  expect(sendTo).toHaveTextContent("Sending…");
  expect(sendTo).toHaveAttribute("aria-disabled", "true");
  await act(async () => settle(new Response(JSON.stringify({ delivery: pending, item: text({ deliveries: [pending] }) }), { status: 201 })));
  expect(sendTo).toHaveTextContent("Send to…");
  expect(screen.getByRole("listitem")).toHaveTextContent("Queued for thinkpad:inbox — thinkpad is offline");
});

/** A fetch that never answers, but rejects as a browser's does once its signal aborts. */
const hangingFetch = () =>
  vi.fn(
    (_url: string, init?: RequestInit) =>
      new Promise<Response>((_, reject) =>
        init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))),
      ),
  );

describe("requests that never answer", () => {
  beforeEach(() => vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] }));
  afterEach(() => vi.useRealTimers());

  test("a send gives up after 20 seconds with a sentence, and Send to… is usable again", async () => {
    vi.stubGlobal("fetch", hangingFetch());
    render(card(text()));
    const sendTo = screen.getByRole("button", { name: "Send to…" });
    fireEvent.click(sendTo);
    pick("thinkpad", "inbox");
    expect(sendTo).toHaveAttribute("aria-disabled", "true");
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "The Drop server took too long to answer. If nothing changes here, try again.",
    );
    expect(sendTo).not.toHaveAttribute("aria-disabled");
    fireEvent.click(sendTo);
    expect(screen.getByRole("dialog", { name: "Send this item to" })).toBeVisible();
  });

  test("a delete gives up after 20 seconds with a sentence, and the actions come back", async () => {
    vi.stubGlobal("fetch", hangingFetch());
    const onRemoved = vi.fn();
    render(card(text(), true, { onRemoved }));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Couldn't delete: the Drop server took too long to answer. If the item is still here, try again.",
    );
    expect(screen.getByRole("button", { name: "Delete" })).toHaveFocus();
    expect(onRemoved).not.toHaveBeenCalled();
  });
});

test("two presses on the confirming Delete before it re-renders delete once; a held key presses nothing", () => {
  const fetchMock = vi.fn(() => new Promise<Response>(() => {}));
  vi.stubGlobal("fetch", fetchMock);
  render(card(text()));
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  const confirm = within(screen.getByTestId("delete-confirm")).getByRole("button", { name: "Delete" });
  expect(fireEvent.keyDown(confirm, { key: "Enter", repeat: true })).toBe(false);
  act(() => {
    confirm.click();
    confirm.click();
  });
  expect(fetchMock).toHaveBeenCalledTimes(1);
  // Busy, but still focusable: the keyboard keeps its place.
  expect(confirm).toHaveAttribute("aria-disabled", "true");
  expect(confirm).not.toBeDisabled();
  const cancel = within(screen.getByTestId("delete-confirm")).getByRole("button", { name: "Cancel" });
  fireEvent.click(cancel);
  expect(screen.getByTestId("delete-confirm")).toBeVisible();
});

describe("dragging a card onto a machine (desktop)", () => {
  const props = { devices: DEVICES, thisDeviceId: me, onOpen: () => {} };

  test("a desktop card is draggable and carries its id as application/x-drop-item, a copy", () => {
    render(<ItemCard item={text({ id: "01JFDRAGGED0000000000000000" })} wide {...props} />);
    const card = screen.getByTestId("item-card");
    expect(card).toHaveAttribute("draggable", "true");
    const data = new Map<string, string>();
    const dataTransfer = { setData: (t: string, v: string) => data.set(t, v), effectAllowed: "all" };
    fireEvent.dragStart(card, { dataTransfer });
    expect([...data]).toEqual([["application/x-drop-item", "01JFDRAGGED0000000000000000"]]);
    expect(dataTransfer.effectAllowed).toBe("copy");
  });

  test("dragstart records the card's id for this tab; dragend clears it", () => {
    render(<ItemCard item={text({ id: "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F" })} wide {...props} />);
    const card = screen.getByTestId("item-card");
    fireEvent.dragStart(card, { dataTransfer: { setData: () => {}, effectAllowed: "all" } });
    expect(draggedCard()).toBe("01JF8Z3Q4X5Y6Z7A8B9C0D1E2F");
    fireEvent.dragEnd(card);
    expect(draggedCard()).toBeNull();
  });

  test("a card that goes away mid-drag (deleted, or its page left) clears the recorded id", () => {
    const { unmount } = render(<ItemCard item={text({ id: "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F" })} wide {...props} />);
    fireEvent.dragStart(screen.getByTestId("item-card"), { dataTransfer: { setData: () => {}, effectAllowed: "all" } });
    expect(draggedCard()).toBe("01JF8Z3Q4X5Y6Z7A8B9C0D1E2F");
    unmount(); // its dragend now goes to a node outside the page, and reaches no listener here
    expect(draggedCard()).toBeNull();
  });

  test("another card going away leaves the dragged one recorded", () => {
    render(<ItemCard item={text({ id: "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F" })} wide {...props} />);
    const other = render(<ItemCard item={text({ id: "01JF8Z3Q4X5Y6Z7A8B9C0D1E2G" })} wide {...props} />);
    fireEvent.dragStart(screen.getAllByTestId("item-card")[0], { dataTransfer: { setData: () => {}, effectAllowed: "all" } });
    other.unmount();
    expect(draggedCard()).toBe("01JF8Z3Q4X5Y6Z7A8B9C0D1E2F");
    endCardDrag();
  });

  test("a phone card is not draggable", () => {
    render(<ItemCard item={text()} wide={false} {...props} />);
    expect(screen.getByTestId("item-card")).not.toHaveAttribute("draggable");
  });
});

test("pressing on a text card's words keeps them selectable (not draggable); pressing anywhere else grabs the card", () => {
  render(<ItemCard item={text()} wide devices={DEVICES} thisDeviceId={me} onOpen={() => {}} />);
  const card = screen.getByTestId("item-card");
  fireEvent.pointerDown(screen.getByText("hello"));
  expect(card).toHaveAttribute("draggable", "false");
  fireEvent.pointerDown(card.querySelector(".card-head") as Element);
  expect(card).toHaveAttribute("draggable", "true");
});

// ---- Task 14: for this device, the seen rule -------------------------------------------------

describe("for this device", () => {
  const SEEN = "/api/v1/items/01JFAKEITEM0000000000000000/seen";
  const forMe = (over: Partial<Item> = {}) => text({ for_this_device: true, seen: false, ...over });
  /** Records the order of the seen PUT and other calls; `seenAnswer` is what the PUT gets. */
  let order: string[];
  let seenAnswer: () => Promise<Response>;
  const seenPuts = () => order.filter((o) => o === "seen").length;
  beforeEach(() => {
    order = [];
    seenAnswer = async () => new Response(JSON.stringify({ item_id: "x", seen_at: "2026-12-14T10:43:00Z" }), { status: 200 });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === SEEN && init?.method === "PUT") {
          order.push("seen");
          return seenAnswer();
        }
        order.push(`${init?.method ?? "GET"} ${url}`);
        return new Response(JSON.stringify(forMe({ pinned: true })), { status: 200 });
      }),
    );
    vi.stubGlobal("navigator", {
      ...navigator,
      clipboard: { writeText: vi.fn(async () => void order.push("clipboard")) },
    });
  });

  test("an unseen card for this device has .card-for-me.card-unread, the label and the Unread dot", () => {
    const { container } = render(card(forMe()));
    const article = container.querySelector("article") as HTMLElement;
    expect(article).toHaveClass("card", "card-received", "card-for-me", "card-unread");
    expect(within(article).getByText("for this device")).toBeVisible();
    expect(within(article).getByRole("img", { name: "Unread" })).toBeVisible();
  });

  test("clicking Copy sends the seen PUT before the clipboard write", async () => {
    render(card(forMe()));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    });
    expect(order).toEqual(["seen", "clipboard"]);
    expect(within(screen.getByTestId("card-actions")).getByText("Copied")).toBeVisible();
  });

  test("once the server has it, the card loses .card-unread and the dot but keeps the label", async () => {
    const { container } = render(card(forMe()));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    });
    const article = container.querySelector("article") as HTMLElement;
    expect(article).toHaveClass("card-for-me");
    expect(article).not.toHaveClass("card-unread");
    expect(screen.queryByRole("img", { name: "Unread" })).toBeNull();
    expect(screen.getByText("for this device")).toBeVisible();
  });

  test("a seen card keeps the label but loses .card-unread", () => {
    const { container } = render(card(forMe({ seen: true })));
    const article = container.querySelector("article") as HTMLElement;
    expect(article).toHaveClass("card-for-me");
    expect(article).not.toHaveClass("card-unread");
    expect(screen.getByText("for this device")).toBeVisible();
    expect(screen.queryByRole("img", { name: "Unread" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(seenPuts()).toBe(0);
  });

  test("a card not for this device has none of it and sends nothing when used", () => {
    const { container } = render(card(text()));
    const article = container.querySelector("article") as HTMLElement;
    expect(article).not.toHaveClass("card-for-me");
    expect(article).not.toHaveClass("card-unread");
    expect(screen.queryByText("for this device")).toBeNull();
    expect(screen.queryByRole("img", { name: "Unread" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(seenPuts()).toBe(0);
  });

  test.each([
    ["Send to…", true],
    ["Pin", true],
    ["Delete", true],
    ["More actions", false],
  ])("%s marks it seen first (wide=%s)", (name, wide) => {
    render(card(forMe(), wide));
    fireEvent.click(screen.getByRole("button", { name }));
    expect(order[0]).toBe("seen");
  });

  test("opening its own preview from the name marks it seen; a receipt's button does too", () => {
    const onOpen = vi.fn();
    const file = forMe({
      kind: "file",
      text: null,
      file_count: 1,
      entries: [{ idx: 0, path: "report.pdf", type: "file", size: 10, mime: "application/pdf", has_thumb: false }],
    });
    const { unmount } = render(card(file, true, { onOpen }));
    fireEvent.click(screen.getByRole("button", { name: "report.pdf" }));
    expect(onOpen).toHaveBeenCalled();
    expect(seenPuts()).toBe(1);
    unmount();

    order = [];
    render(card(forMe({ deliveries: [failedDelivery] })));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(order[0]).toBe("seen");
  });

  test("a failing seen PUT never breaks the action: Copy still copies, and the card stays unread", async () => {
    seenAnswer = async () => {
      throw new TypeError("offline");
    };
    const { container } = render(card(forMe()));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    });
    expect(order).toEqual(["seen", "clipboard"]);
    expect(within(screen.getByTestId("card-actions")).getByText("Copied")).toBeVisible();
    expect(container.querySelector("article")).toHaveClass("card-unread");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  test("a seen PUT that never answers does not hold the action up", async () => {
    seenAnswer = () => new Promise<Response>(() => {});
    render(card(forMe()));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    });
    expect(order).toEqual(["seen", "clipboard"]);
    // A second use while it is in flight sends no second PUT.
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    });
    expect(seenPuts()).toBe(1);
  });

  test("an answer with seen_at null (not recorded for this device) keeps the dot, and a second use sends nothing", async () => {
    seenAnswer = async () => new Response(JSON.stringify({ item_id: "x", seen_at: null }), { status: 200 });
    const { container } = render(card(forMe()));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    });
    expect(container.querySelector("article")).toHaveClass("card-unread");
    expect(screen.getByRole("img", { name: "Unread" })).toBeVisible();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    });
    expect(seenPuts()).toBe(1);
  });

  test("on the phone the label has its own line under the header; the dot stays in the header", () => {
    const { container } = render(card(forMe(), false));
    const head = container.querySelector(".card-head") as HTMLElement;
    expect(within(head).getByRole("img", { name: "Unread" })).toBeVisible();
    expect(within(head).queryByText("for this device")).toBeNull();
    const label = screen.getByText("for this device");
    expect(head.compareDocumentPosition(label) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  test("on desktop the label and the dot follow the time in the header", () => {
    const { container } = render(card(forMe()));
    const head = container.querySelector(".card-head") as HTMLElement;
    expect(within(head).getByText("for this device")).toBeVisible();
    expect(within(head).getByRole("img", { name: "Unread" })).toBeVisible();
  });
});

// ---- M4: Save through the system share sheet on the phone ---------------------------------------

const IPHONE_UA =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1";
const ANDROID_UA = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36";

/**
 * A browser that can share files (an iPhone unless `userAgent` says otherwise), whose `share`
 * answers each call in turn from `answers`.
 */
function offerShare(...answers: (Error | undefined)[]) {
  const share = vi.fn(async (_data: ShareData) => {
    const answer = answers.shift();
    if (answer) throw answer;
  });
  vi.stubGlobal("navigator", { ...navigator, share, canShare: () => true, userAgent: IPHONE_UA, maxTouchPoints: 5 });
  const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response("%PDF", { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);
  return { share, fetchMock };
}
const shared = (share: ReturnType<typeof offerShare>["share"], call: number) => share.mock.calls[call][0].files![0];

test("phone_save_shares_file_when_supported", async () => {
  const { share, fetchMock } = offerShare();
  const item = make("file");
  render(card(item, false));
  const save = screen.getByRole("button", { name: "Save" });
  expect(screen.queryByRole("link", { name: "Save" })).toBeNull();
  await act(async () => {
    fireEvent.click(save);
  });
  expect(fetchMock.mock.calls[0][0]).toBe(`/api/v1/items/${item.id}/files/0?download=1`);
  expect(share).toHaveBeenCalledTimes(1);
  expect(shared(share, 0).name).toBe("report.pdf");
  expect(save).toHaveTextContent("Save");

  // Closing the share sheet is no failure: nothing is said, and Save stays Save.
  share.mockRejectedValueOnce(new DOMException("Share canceled", "AbortError"));
  await act(async () => {
    fireEvent.click(save);
  });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(save).toHaveTextContent("Save");
});

test("phone_save_second_tap_after_not_allowed", async () => {
  // The fetch took the tap's activation: the first share is refused, the second press shares.
  const { share, fetchMock } = offerShare(new DOMException("Must be handling a user gesture", "NotAllowedError"));
  render(card(make("file"), false));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
  });
  const again = screen.getByRole("button", { name: "Share report.pdf" });
  expect(screen.queryByRole("alert")).toBeNull();
  await act(async () => {
    fireEvent.click(again);
  });
  expect(fetchMock).toHaveBeenCalledTimes(1); // the file held, not fetched again
  expect(share).toHaveBeenCalledTimes(2);
  expect(shared(share, 1)).toBe(shared(share, 0));
  expect(screen.getByRole("button", { name: "Save" })).toBe(again);
});

test("phone Save that cannot fetch the file says so", async () => {
  offerShare();
  vi.stubGlobal("fetch", vi.fn(async () => new Response("", { status: 404 })));
  render(card(make("file"), false));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
  });
  expect(screen.getByRole("alert")).toHaveTextContent("Couldn't save report.pdf");
});

test("save_is_download_link_without_share", () => {
  const item = make("file");
  const { unmount } = render(card(item, false));
  const save = screen.getByRole("link", { name: "Save" });
  expect(save).toHaveAttribute("href", `/api/v1/items/${item.id}/files/0?download=1`);
  expect(save).toHaveAttribute("download");
  unmount();
  // Desktop keeps its Download link even where the browser could share.
  offerShare();
  render(card(item, true));
  expect(screen.getByRole("link", { name: "Download" })).toHaveAttribute("download");
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
});

// ---- Final fix wave F1: Save on a phone always ends in a saved file ------------------------------

const notAllowed = () => new DOMException("Permission denied", "NotAllowedError");
const cancelled = () => new DOMException("Share canceled", "AbortError");

test("on an Android phone Save is the download link, though the browser could share", () => {
  offerShare();
  vi.stubGlobal("navigator", { ...navigator, userAgent: ANDROID_UA, maxTouchPoints: 5 });
  const item = make("file");
  render(card(item, false));
  const save = screen.getByRole("link", { name: "Save" });
  expect(save).toHaveAttribute("href", `/api/v1/items/${item.id}/files/0?download=1`);
  expect(save).toHaveAttribute("download");
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
});

test("on an Android tablet asking for the desktop site Save is the download link too", () => {
  offerShare();
  vi.stubGlobal("navigator", {
    ...navigator,
    userAgent: "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    maxTouchPoints: 10,
  });
  render(card(make("file"), false));
  expect(screen.getByRole("link", { name: "Save" })).toHaveAttribute("download");
});

test("on an iPad (a Mac with touch) Save shares", async () => {
  const { share } = offerShare();
  vi.stubGlobal("navigator", {
    ...navigator,
    userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15",
  });
  render(card(make("file"), false));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
  });
  expect(share).toHaveBeenCalledTimes(1);
});

test("ios_save_falls_back_to_the_link_after_the_second_refusal", async () => {
  const { share, fetchMock } = offerShare(notAllowed(), notAllowed());
  const item = make("file");
  render(card(item, false));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
  });
  const again = screen.getByRole("button", { name: "Share report.pdf" });
  again.focus();
  await act(async () => {
    fireEvent.click(again);
  });
  expect(share).toHaveBeenCalledTimes(2);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const link = screen.getByRole("link", { name: "Save" });
  expect(link).toHaveAttribute("href", `/api/v1/items/${item.id}/files/0?download=1`);
  expect(link).toHaveAttribute("download");
  expect(link).toHaveFocus();
  expect(screen.queryByRole("button", { name: /^(Save|Share )/ })).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("ios save: any refusal but a cancel counts towards the link", async () => {
  const { share } = offerShare(new TypeError("not shareable"), notAllowed());
  render(card(make("file"), false));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
  });
  expect(screen.getByRole("alert")).toHaveTextContent("Couldn't save report.pdf");
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
  });
  expect(share).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("link", { name: "Save" })).toHaveAttribute("download");
});

test("ios save: a cancel changes nothing", async () => {
  const { share, fetchMock } = offerShare(notAllowed(), cancelled(), cancelled(), undefined);
  render(card(make("file"), false));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
  });
  const held = screen.getByRole("button", { name: "Share report.pdf" });
  for (let i = 0; i < 2; i++) {
    await act(async () => {
      fireEvent.click(held);
    });
    // still holding the file, no message, and no step towards the link
    expect(held).toHaveTextContent("Share report.pdf");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("link", { name: "Save" })).toBeNull();
  }
  await act(async () => {
    fireEvent.click(held);
  });
  expect(share).toHaveBeenCalledTimes(4);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(held).toHaveTextContent("Save");
});

test("ios save: a file the browser will not share becomes the link at once", async () => {
  const { share } = offerShare();
  vi.stubGlobal("navigator", {
    ...navigator,
    canShare: (data: ShareData) => !data.files?.some((f) => f.name === "report.pdf"),
  });
  render(card(make("file"), false));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
  });
  expect(share).not.toHaveBeenCalled();
  expect(screen.getByRole("link", { name: "Save" })).toHaveAttribute("download");
});
