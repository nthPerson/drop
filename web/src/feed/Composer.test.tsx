import { fireEvent, render, screen } from "@testing-library/react";
import type { Item, ServerLimits } from "../api/types";
import { Composer } from "./Composer";

const limits: ServerLimits = {
  chunk_bytes: 8388608,
  max_item_bytes: 104857600,
  quota_bytes: 21474836480,
  used_bytes: 0,
  expiry_days: 30,
  max_manifest_entries: 10000,
  max_path_depth: 32,
  max_segment_bytes: 255,
};

const item = (over: Partial<Item> = {}): Item => ({
  id: "01JFAKE",
  kind: "text",
  title: "",
  text: "hi",
  sender: null,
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
});

type Handler = (path: string, init: RequestInit) => Promise<Response>;

function serve(handler: Handler) {
  const f = vi.fn((url: string, init: RequestInit = {}) => handler(url.replace("/api/v1", ""), init));
  vi.stubGlobal("fetch", f);
  return f;
}

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });

function bigFile(name: string, size: number): File {
  const file = new File([], name);
  Object.defineProperty(file, "size", { value: size });
  return file;
}

test("Enter sends the text, Shift+Enter does not", async () => {
  const f = serve(async () => json(201, item()));
  const onSent = vi.fn();
  render(<Composer limits={limits} signedOut={false} onSent={onSent} />);
  const box = screen.getByPlaceholderText("Type, paste or drop anything…");
  fireEvent.change(box, { target: { value: "hi" } });
  fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
  expect(f).not.toHaveBeenCalled();
  fireEvent.keyDown(box, { key: "Enter" });
  await vi.waitFor(() => expect(onSent).toHaveBeenCalledWith(item()));
  const [path, init] = f.mock.calls[0];
  expect(path).toBe("/api/v1/items");
  expect(JSON.parse(init?.body as string)).toEqual({ kind: "text", text: "hi" });
  expect(box).toHaveValue("");
});

test("the Enter that commits an input-method composition does not send", () => {
  const f = serve(async () => json(201, item()));
  render(<Composer limits={limits} signedOut={false} onSent={() => {}} />);
  const box = screen.getByPlaceholderText("Type, paste or drop anything…");
  fireEvent.change(box, { target: { value: "にほん" } });
  fireEvent.keyDown(box, { key: "Enter", isComposing: true });
  fireEvent.keyDown(box, { key: "Enter", keyCode: 229 }); // Safari: isComposing is already false
  expect(f).not.toHaveBeenCalled();
  expect(box).toHaveValue("にほん");
});

test("a selection over the item limit is refused before uploading", () => {
  const f = serve(async () => json(500, {}));
  render(<Composer limits={limits} signedOut={false} onSent={() => {}} />);
  fireEvent.change(screen.getByTestId("file-input"), {
    target: { files: [bigFile("a.bin", 60 * 1024 * 1024), bigFile("b.bin", 50 * 1024 * 1024)] },
  });
  expect(screen.getByRole("alert")).toHaveTextContent("That's over the 100 MB limit.");
  expect(screen.queryByTestId("pending-card")).toBeNull();
  expect(f).not.toHaveBeenCalled();
});

test("picked files are sent as one item and the pending card goes away", async () => {
  const sent = item({ kind: "files", file_count: 2 });
  let posted: unknown;
  serve(async (path, init) => {
    if (path === "/blobs/check") return json(200, { present: JSON.parse(init.body as string).sha256 });
    posted = JSON.parse(init.body as string);
    return json(201, sent);
  });
  const onSent = vi.fn();
  render(<Composer limits={limits} signedOut={false} onSent={onSent} />);
  fireEvent.change(screen.getByTestId("file-input"), {
    target: { files: [new File(["a"], "a.txt", { type: "text/plain" }), new File(["b"], "b.txt")] },
  });
  expect(screen.getByTestId("pending-card")).toHaveTextContent("2 files");
  await vi.waitFor(() => expect(onSent).toHaveBeenCalledWith(sent));
  expect(screen.queryByTestId("pending-card")).toBeNull();
  expect(posted).toMatchObject({
    kind: "files",
    entries: [
      { path: "a.txt", size: 1, mime: "text/plain" },
      { path: "b.txt", size: 1 },
    ],
  });
});

/** Files as a folder picker gives them, each with its `webkitRelativePath`. */
function inFolder(path: string, file: File): File {
  Object.defineProperty(file, "webkitRelativePath", { value: path });
  return file;
}

const hangUntilAborted = (_path: string, init: RequestInit) =>
  new Promise<Response>((_, fail) => init.signal?.addEventListener("abort", () => fail(init.signal?.reason)));

test("a selection spanning two folders is sent as two items, each with its own card", async () => {
  const posted: unknown[] = [];
  serve(async (path, init) => {
    if (path === "/blobs/check") return json(200, { present: JSON.parse(init.body as string).sha256 });
    posted.push(JSON.parse(init.body as string));
    return json(201, item({ id: `I${posted.length}`, kind: "dir" }));
  });
  const onSent = vi.fn();
  render(<Composer limits={limits} signedOut={false} onSent={onSent} />);
  fireEvent.change(screen.getByTestId("folder-input"), {
    target: { files: [inFolder("p/a.txt", new File(["a"], "a.txt")), inFolder("q/b.txt", new File(["b"], "b.txt"))] },
  });
  expect(screen.getAllByTestId("pending-card").map((c) => c.querySelector(".file-name")?.textContent)).toEqual([
    "p",
    "q",
  ]);
  await vi.waitFor(() => expect(onSent).toHaveBeenCalledTimes(2));
  expect(posted).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ kind: "dir", entries: [expect.objectContaining({ path: "p/a.txt" })] }),
      expect.objectContaining({ kind: "dir", entries: [expect.objectContaining({ path: "q/b.txt" })] }),
    ]),
  );
});

test("the item limit applies to each item of a split selection", () => {
  serve(hangUntilAborted);
  render(<Composer limits={limits} signedOut={false} onSent={() => {}} />);
  fireEvent.change(screen.getByTestId("folder-input"), {
    target: {
      files: [
        inFolder("p/a.bin", bigFile("a.bin", 60 * 1024 * 1024)),
        inFolder("q/b.bin", bigFile("b.bin", 50 * 1024 * 1024)),
        inFolder("r/c.bin", bigFile("c.bin", 101 * 1024 * 1024)),
      ],
    },
  });
  // p and q are each under the limit and go; r alone is over it and is refused.
  expect(screen.getAllByTestId("pending-card")).toHaveLength(2);
  expect(screen.getByRole("alert")).toHaveTextContent("That's over the 100 MB limit.");
  for (const button of screen.getAllByRole("button", { name: "Cancel" })) fireEvent.click(button);
});

test("the server's refusal is shown on the pending card", async () => {
  serve(async (path, init) => {
    if (path === "/blobs/check") return json(200, { present: JSON.parse(init.body as string).sha256 });
    return json(428, { error: { code: "device_required", message: "Name this device first." } });
  });
  render(<Composer limits={limits} signedOut={false} onSent={() => {}} />);
  fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["a"], "a.txt")] } });
  expect(await screen.findByRole("alert")).toHaveTextContent("Name this device first.");
});

test("a paused upload says so, and Cancel removes it without an error", async () => {
  // Every request hangs until it is aborted.
  serve(
    (_path, init) =>
      new Promise((_, fail) => init.signal?.addEventListener("abort", () => fail(init.signal?.reason))),
  );
  render(<Composer limits={limits} signedOut onSent={() => {}} />);
  fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["a"], "a.txt")] } });
  const card = screen.getByTestId("pending-card");
  expect(card).toHaveTextContent("a.txt");
  expect(card).toHaveTextContent("Paused — sign in to continue");
  expect(card.querySelector("progress")).not.toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByTestId("pending-card")).toBeNull();
  await new Promise((r) => setTimeout(r, 20));
  expect(screen.queryByRole("alert")).toBeNull();
});

// ---- final review: skipped files and the pre-check (F5) -----------------------------------

test("a folder's skipped files are named on its card and after it is sent", async () => {
  let release: () => void = () => {};
  const held = new Promise<void>((r) => (release = r));
  const posted: { entries: { path: string }[] }[] = [];
  serve(async (path, init) => {
    if (path === "/blobs/check") return json(200, { present: JSON.parse(init.body as string).sha256 });
    await held;
    posted.push(JSON.parse(init.body as string));
    return json(201, item({ kind: "dir" }));
  });
  const onSent = vi.fn();
  render(<Composer limits={limits} signedOut={false} onSent={onSent} />);
  fireEvent.change(screen.getByTestId("folder-input"), {
    target: {
      files: [
        inFolder("p/a.txt", new File(["a"], "a.txt")),
        inFolder("p/node_modules/x/i.js", new File(["x"], "i.js")),
        inFolder("p/.DS_Store", new File(["d"], ".DS_Store")),
      ],
    },
  });
  const card = screen.getByTestId("pending-card");
  expect(card).toHaveTextContent("2 skipped");
  expect(card).toHaveTextContent("p/node_modules");
  release();
  await vi.waitFor(() => expect(onSent).toHaveBeenCalled());
  expect(posted[0].entries.map((x) => x.path)).toEqual(["p/a.txt"]);
  const notice = screen.getByRole("status");
  expect(notice).toHaveTextContent("Sent p");
  expect(notice).toHaveTextContent("2 skipped");
  expect(notice).toHaveTextContent("p/.DS_Store");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByRole("status")).toBeNull();
});

test("only the first five skipped names are listed", () => {
  serve(hangUntilAborted);
  render(<Composer limits={limits} signedOut={false} onSent={() => {}} />);
  const junk = Array.from({ length: 7 }, (_, i) => inFolder(`p/d${i}/.DS_Store`, new File(["d"], ".DS_Store")));
  fireEvent.change(screen.getByTestId("folder-input"), {
    target: { files: [inFolder("p/a.txt", new File(["a"], "a.txt")), ...junk] },
  });
  const card = screen.getByTestId("pending-card");
  expect(card).toHaveTextContent("7 skipped");
  expect(card.querySelectorAll("li")).toHaveLength(6);
  expect(card).toHaveTextContent("and 2 more");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
});

test("a path the server would refuse stops that item before any byte is sent", () => {
  const f = serve(hangUntilAborted);
  render(<Composer limits={limits} signedOut={false} onSent={() => {}} />);
  fireEvent.change(screen.getByTestId("folder-input"), {
    target: {
      files: [
        inFolder("p/ok.txt", new File(["a"], "ok.txt")),
        inFolder("p/bad\\name.txt", new File(["b"], "bad.txt")),
        inFolder("q/fine.txt", new File(["c"], "fine.txt")),
      ],
    },
  });
  expect(screen.getByRole("alert")).toHaveTextContent('Can\'t send "p/bad\\name.txt": a name contains a backslash.');
  expect(screen.getAllByTestId("pending-card").map((c) => c.querySelector(".file-name")?.textContent)).toEqual(["q"]);
  expect(f.mock.calls.every(([url]) => !String(url).includes("/uploads"))).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
});

test("a folder holding only skipped things is not sent, and says so", () => {
  const f = serve(hangUntilAborted);
  render(<Composer limits={limits} signedOut={false} onSent={() => {}} />);
  fireEvent.change(screen.getByTestId("folder-input"), {
    target: { files: [inFolder("p/node_modules/x.js", new File(["x"], "x.js"))] },
  });
  expect(screen.getByRole("alert")).toHaveTextContent('Nothing to send in "p": 1 skipped.');
  expect(screen.queryByTestId("pending-card")).toBeNull();
  expect(f).not.toHaveBeenCalled();
});
