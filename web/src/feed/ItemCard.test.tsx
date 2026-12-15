import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { controls } from "../test/controls";
import type { Device, Item, ItemKind } from "../api/types";
import { Toast } from "../ui/Toast";
import { ItemCard } from "./ItemCard";

const DAY_MS = 86_400_000;
const me = "01JF0000000000000000000ME0";
const dev = (id: string): Device => ({ id, name: id === me ? "mf-pc" : "iPhone – Safari", kind: "phone" });

function baseItem(over: Partial<Item>): Item {
  return {
    id: "01JFAKEITEM0000000000000000",
    kind: "text",
    title: "",
    text: null,
    sender: dev("01JFAKEDEVICE00000000000000"),
    target_device: null,
    origin: "web",
    total_bytes: 0,
    file_count: 0,
    created_at: "2026-12-14T10:42:00Z",
    expires_at: "2027-01-13T10:42:00Z",
    pinned: false,
    entries: [],
    deliveries: [],
    ...over,
  };
}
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
  <ItemCard item={item} thisDeviceId={me} wide={wide} onOpen={vi.fn()} {...over} />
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
  const { container, rerender } = render(<ItemCard item={text({ sender: dev(me) })} thisDeviceId={me} wide onOpen={vi.fn()} />);
  expect(container.querySelector(".card-sent")).not.toBeNull();
  rerender(<ItemCard item={text({ sender: dev("01JF0000000000000000000OTH") })} thisDeviceId={me} wide onOpen={vi.fn()} />);
  expect(container.querySelector(".card-received")).not.toBeNull();
  expect(container.querySelector(".card-sent")).toBeNull();
});

test.each([
  ["text", true, ["Copy", "Delete"]], ["link", true, ["Copy", "Open link", "Delete"]],
  ["file", true, ["Download", "Delete"]], ["dir", true, ["Show files", "Download .zip", "Delete"]],
  ["files", true, ["Show files", "Download .zip", "Delete"]], ["image", true, ["Download", "Delete"]],
  ["text", false, ["Copy", "More actions"]], ["link", false, ["Copy", "More actions"]],
  ["file", false, ["Save", "More actions"]], ["dir", false, ["Show files", "More actions"]],
])("%s actions (wide=%s)", (kind, wide, names) => {
  render(<ItemCard item={make(kind as Parameters<typeof make>[0])} thisDeviceId={me} wide={wide} onOpen={vi.fn()} />);
  const actions = controls(screen.getByTestId("card-actions"));
  expect(actions.map((a) => a.getAttribute("aria-label") ?? a.textContent)).toEqual(names);
  expect(screen.queryByText(/Send to/)).toBeNull();
});

test("the header shows the sender and the pin toggle; no emoji anywhere", () => {
  const { container } = render(card(make("dir")));
  expect(screen.getByText("iPhone – Safari")).toBeVisible();
  // The label says which way it goes; `aria-pressed` as well would read "Unpin, pressed".
  expect(screen.getByRole("button", { name: "Pin" })).not.toHaveAttribute("aria-pressed");
  expect(container.textContent).not.toMatch(/\p{Extended_Pictographic}/u);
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
  expect(actionNames()).toEqual(["Copy", "Delete"]);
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
