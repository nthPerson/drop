import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { SHARE_ADDING, SHARE_FAILED, SHARE_NOT_SENT } from "../api/deliveries";
import type { Share } from "./idb";
import type { SendOutcome, ShareSink } from "./outbox";
import { SHARE_CLIP_CHARS, ShareCards } from "./ShareCards";

function memoryStore(entries: Share[]) {
  const map = new Map(entries.map((e) => [e.id, e]));
  return {
    map,
    all: async () => [...map.values()],
    put: async (s: Share) => {
      map.set(s.id, s);
    },
    remove: async (id: string) => {
      map.delete(id);
    },
  };
}

function sized(name: string, size: number): File {
  const file = new File([], name);
  Object.defineProperty(file, "size", { value: size });
  return file;
}

function sink(files: SendOutcome = "sent") {
  return {
    postText: vi.fn(async (_text: string): Promise<SendOutcome> => "sent"),
    sendFiles: vi.fn(async (_files: File[]): Promise<SendOutcome> => files),
    toast: vi.fn(),
  } satisfies ShareSink;
}

const HOSTILE = `<img src=x onerror="alert(1)">.png`;

async function show(entries: Share[], s: ShareSink = sink()) {
  const store = memoryStore(entries);
  render(<ShareCards open={async () => store} sink={s} locks={undefined} />);
  await act(async () => {});
  return store;
}

const cards = () => screen.queryAllByRole("region", { name: "Shared to Drop" });

test("a waiting share shows as a card: names, sizes, clipped text and both buttons; nothing is sent", async () => {
  const s = sink();
  const long = "word ".repeat(400);
  await show(
    [
      { id: "b", created_at: "2026-12-15T10:00:02.000Z", text: long },
      {
        id: "a",
        created_at: "2026-12-15T10:00:01.000Z",
        title: "Holiday",
        files: [sized("photo.jpg", 2_400_000), sized(HOSTILE, 512)],
      },
    ],
    s,
  );
  const [first, second] = cards();
  expect(cards()).toHaveLength(2);
  // Oldest first.
  expect(within(first).getByText("Holiday")).toBeVisible();
  expect(within(first).getByText("photo.jpg")).toBeVisible();
  expect(within(first).getByText("2.3 MB")).toBeVisible();
  expect(within(first).getByText("512 B")).toBeVisible();
  // A hostile name is only text: no element is made from it.
  expect(within(first).getByText(HOSTILE)).toBeVisible();
  expect(document.querySelector("img")).toBeNull();
  expect(within(first).getByRole("button", { name: "Add to feed" })).toBeVisible();
  expect(within(first).getByRole("button", { name: "Discard" })).toBeVisible();
  // Long text is cut, and the rest clamped by its class.
  const text = within(second).getByText(/^word word/);
  expect(text).toHaveClass("share-card-text");
  expect(text.textContent!.length).toBeLessThanOrEqual(SHARE_CLIP_CHARS + 1);
  expect(text.textContent!.endsWith("…")).toBe(true);
  expect(s.postText).not.toHaveBeenCalled();
  expect(s.sendFiles).not.toHaveBeenCalled();
});

test("Add to feed sends that share alone and its card goes", async () => {
  const s = sink();
  const store = await show([
    { id: "a", created_at: "2026-12-15T10:00:01.000Z", text: "first", files: [sized("a.txt", 3)] },
    { id: "b", created_at: "2026-12-15T10:00:02.000Z", text: "second" },
  ]);
  await act(async () => {
    fireEvent.click(within(cards()[0]).getByRole("button", { name: "Add to feed" }));
  });
  expect(store.map.has("a")).toBe(false);
  expect(store.map.has("b")).toBe(true);
  expect(cards()).toHaveLength(1);
  expect(within(cards()[0]).getByText("second")).toBeVisible();
  void s;
});

test("while it sends the card says so, and a second press sends nothing more", async () => {
  let finish: (o: SendOutcome) => void = () => {};
  const s = sink();
  s.sendFiles.mockImplementation(() => new Promise<SendOutcome>((r) => (finish = r)));
  const store = await show([{ id: "a", created_at: "2026-12-15T10:00:01.000Z", files: [sized("a.txt", 3)] }], s);
  const add = within(cards()[0]).getByRole("button", { name: "Add to feed" });
  await act(async () => {
    fireEvent.click(add);
  });
  expect(within(cards()[0]).getByRole("status")).toHaveTextContent(SHARE_ADDING);
  expect(add).toHaveAttribute("aria-disabled", "true");
  await act(async () => {
    fireEvent.click(add);
    fireEvent.click(within(cards()[0]).getByRole("button", { name: "Discard" }));
  });
  expect(s.sendFiles).toHaveBeenCalledTimes(1);
  expect(store.map.has("a")).toBe(true);
  await act(async () => finish("sent"));
  expect(cards()).toHaveLength(0);
});

test("on retry the card stays, with its buttons and why", async () => {
  const s = sink("retry");
  const store = await show([{ id: "a", created_at: "2026-12-15T10:00:01.000Z", files: [sized("a.txt", 3)] }], s);
  await act(async () => {
    fireEvent.click(within(cards()[0]).getByRole("button", { name: "Add to feed" }));
  });
  expect(cards()).toHaveLength(1);
  expect(within(cards()[0]).getByRole("status")).toHaveTextContent(SHARE_NOT_SENT);
  expect(within(cards()[0]).getByRole("button", { name: "Add to feed" })).not.toHaveAttribute("aria-disabled");
  expect(store.map.has("a")).toBe(true);
});

test("Discard removes the share unsent", async () => {
  const s = sink();
  const store = await show([{ id: "a", created_at: "2026-12-15T10:00:01.000Z", text: "no thanks", files: [sized("a.txt", 3)] }], s);
  await act(async () => {
    fireEvent.click(within(cards()[0]).getByRole("button", { name: "Discard" }));
  });
  expect(cards()).toHaveLength(0);
  expect(store.map.size).toBe(0);
  expect(s.postText).not.toHaveBeenCalled();
  expect(s.sendFiles).not.toHaveBeenCalled();
});

test("a share the worker could not take is a toast, not a card", async () => {
  const s = sink();
  const store = await show([{ id: "a", created_at: "2026-12-15T10:00:01.000Z", failed: true }], s);
  expect(cards()).toHaveLength(0);
  expect(s.toast).toHaveBeenCalledWith(SHARE_FAILED);
  expect(store.map.size).toBe(0);
});

test("a share that arrives while the app is in the background shows when it comes back", async () => {
  const store = await show([]);
  expect(cards()).toHaveLength(0);
  await store.put({ id: "a", created_at: "2026-12-15T10:00:01.000Z", text: "later" });
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(cards()).toHaveLength(1);
});
