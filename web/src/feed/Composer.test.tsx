import { act, fireEvent, render, screen, within } from "@testing-library/react";
import type { Item } from "../api/types";
import type { Target } from "../picker/target";
import { LIMITS, makeDevice, makeItem } from "../test/factories";
import { Composer } from "./Composer";
import { endCardDrag, startCardDrag, type ComposerApi } from "./ComposerContext";

const item = (over: Partial<Item> = {}): Item => makeItem({ id: "01JFAKE", text: "hi", ...over });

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
  render(<Composer limits={LIMITS} signedOut={false} onSent={onSent} />);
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
  render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} />);
  const box = screen.getByPlaceholderText("Type, paste or drop anything…");
  fireEvent.change(box, { target: { value: "にほん" } });
  fireEvent.keyDown(box, { key: "Enter", isComposing: true });
  fireEvent.keyDown(box, { key: "Enter", keyCode: 229 }); // Safari: isComposing is already false
  expect(f).not.toHaveBeenCalled();
  expect(box).toHaveValue("にほん");
});

test("a selection over the item limit is refused before uploading", () => {
  const f = serve(async () => json(500, {}));
  render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} />);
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
  render(<Composer limits={LIMITS} signedOut={false} onSent={onSent} />);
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

test("sendFiles_reports_outcome", async () => {
  // The share outbox's files: sent, refused by the server or here, cancelled, or to be tried again.
  let answer = 201;
  serve(async (path, init) => {
    if (path === "/blobs/check") return json(200, { present: JSON.parse(init.body as string).sha256 });
    return answer === 201 ? json(201, item({ kind: "files" })) : json(answer, { error: { code: "x", message: `Answered ${answer}.` } });
  });
  const onSent = vi.fn();
  const handle: { current: ComposerApi | null } = { current: null };
  render(<Composer limits={LIMITS} signedOut={false} onSent={onSent} handle={handle} />);
  const feed: Target = { kind: "feed" };
  const files = () => [new File(["a"], "a.txt"), new File(["b"], "b.txt")];

  let outcome: Promise<string> | undefined;
  act(() => {
    outcome = handle.current!.sendFiles(files(), feed);
  });
  // A pending card shows, as for picked files.
  expect(screen.getByTestId("pending-card")).toHaveTextContent("2 files");
  expect(await outcome).toBe("sent");
  expect(onSent).toHaveBeenCalledTimes(1);

  answer = 400;
  expect(await act(() => handle.current!.sendFiles(files(), feed))).toBe("refused");
  answer = 503;
  expect(await act(() => handle.current!.sendFiles(files(), feed))).toBe("retry");
  answer = 428;
  expect(await act(() => handle.current!.sendFiles(files(), feed))).toBe("retry");
  // Refused here, before any byte is sent.
  expect(await act(() => handle.current!.sendFiles([bigFile("huge.bin", 200 * 1024 * 1024)], feed))).toBe("refused");
  expect(await act(() => handle.current!.sendFiles([], feed))).toBe("refused");
});

test("a shared upload the owner cancels reports cancelled", async () => {
  serve(hangUntilAborted);
  const handle: { current: ComposerApi | null } = { current: null };
  render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} handle={handle} />);
  let outcome: Promise<string> | undefined;
  act(() => {
    outcome = handle.current!.sendFiles([new File(["a"], "a.txt")], { kind: "feed" });
  });
  fireEvent.click(within(screen.getByTestId("pending-card")).getByRole("button", { name: /Cancel/ }));
  expect(await outcome).toBe("cancelled");
});


test("a selection spanning two folders is sent as two items, each with its own card", async () => {
  const posted: unknown[] = [];
  serve(async (path, init) => {
    if (path === "/blobs/check") return json(200, { present: JSON.parse(init.body as string).sha256 });
    posted.push(JSON.parse(init.body as string));
    return json(201, item({ id: `I${posted.length}`, kind: "dir" }));
  });
  const onSent = vi.fn();
  render(<Composer limits={LIMITS} signedOut={false} onSent={onSent} />);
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
  render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} />);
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
  render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} />);
  fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["a"], "a.txt")] } });
  expect(await screen.findByRole("alert")).toHaveTextContent("Name this device first.");
});

test("a paused upload says so, and Cancel removes it without an error", async () => {
  // Every request hangs until it is aborted.
  serve(
    (_path, init) =>
      new Promise((_, fail) => init.signal?.addEventListener("abort", () => fail(init.signal?.reason))),
  );
  render(<Composer limits={LIMITS} signedOut onSent={() => {}} />);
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
  render(<Composer limits={LIMITS} signedOut={false} onSent={onSent} />);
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
  const notice = screen.getByText("Sent p").closest(".composer-notice")!;
  expect(notice).toHaveAttribute("role", "status");
  expect(notice).toHaveTextContent("Sent p");
  expect(notice).toHaveTextContent("2 skipped");
  expect(notice).toHaveTextContent("p/.DS_Store");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByText("Sent p")).toBeNull();
});

test("only the first five skipped names are listed", () => {
  serve(hangUntilAborted);
  render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} />);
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
  render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} />);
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
  render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} />);
  fireEvent.change(screen.getByTestId("folder-input"), {
    target: { files: [inFolder("p/node_modules/x.js", new File(["x"], "x.js"))] },
  });
  expect(screen.getByRole("alert")).toHaveTextContent('Nothing to send in "p": 1 skipped.');
  expect(screen.queryByTestId("pending-card")).toBeNull();
  expect(f).not.toHaveBeenCalled();
});

// ---- M2: the "To:" row, and files sent straight to a machine (Task 13) ----------------------

describe("the To: row", () => {
  const THINKPAD = makeDevice({ id: "01JF0000000000000000THNKPD", name: "thinkpad", online: false });
  const LARK = makeDevice({ id: "01JF00000000000000000LARK0", name: "lark-server", online: true });
  const DEVICES = [THINKPAD, LARK];
  const TO_INBOX = { to: THINKPAD.id, mode: "folder", root: "inbox", sub: "" };

  beforeEach(() => localStorage.clear());
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  function composer(over: Partial<Parameters<typeof Composer>[0]> = {}) {
    const props = { limits: LIMITS, signedOut: false, onSent: vi.fn(), devices: DEVICES, wide: true, ...over };
    const view = render(<Composer {...props} />);
    /** The devices fetched again: the same composer, a new list. */
    const refetch = (devices: typeof DEVICES) => view.rerender(<Composer {...props} devices={devices} />);
    return { ...props, ...view, refetch };
  }
  const toButton = () => screen.getByRole("button", { name: /^To: / });
  const box = () => screen.getByPlaceholderText("Type, paste or drop anything…");

  /** Opens the picker from the To: button and picks `root` on `machine`. */
  function pick(machine: string, root: string) {
    fireEvent.click(toButton());
    const picker = screen.getByRole("dialog", { name: "Send to" });
    fireEvent.click(within(within(picker).getByRole("group", { name: new RegExp(`^${machine} `) })).getByRole("button", { name: root }));
  }

  test('reads "To: Feed" with its line on desktop; the phone has the button and no line', () => {
    const { unmount } = composer();
    expect(toButton()).toHaveTextContent(/^To: Feed$/);
    expect(screen.getByText("Every device sees it. Nothing is written to disk.")).toBeVisible();
    unmount();
    composer({ wide: false });
    expect(toButton()).toHaveTextContent(/^To: Feed$/);
    expect(screen.queryByText("Every device sees it. Nothing is written to disk.")).toBeNull();
  });

  test("the To: row sits above Add files, the text field and Send", () => {
    composer();
    const order = [toButton(), screen.getByRole("button", { name: "Add files" }), box(), screen.getByRole("button", { name: "Send" })];
    for (let i = 1; i < order.length; i++) {
      expect(order[i - 1].compareDocumentPosition(order[i]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
  });

  test("after picking thinkpad › inbox a text send carries deliver, and the choice sticks", async () => {
    const f = serve(async () => json(201, item()));
    const { unmount } = composer();
    pick("thinkpad", "inbox");
    expect(toButton()).toHaveTextContent(/^To: thinkpad › inbox$/);
    expect(screen.getByText("Written into that folder. Never overwrites a file.")).toBeVisible();
    fireEvent.change(box(), { target: { value: "hi" } });
    fireEvent.keyDown(box(), { key: "Enter" });
    await vi.waitFor(() => expect(f).toHaveBeenCalledTimes(1));
    expect(f.mock.calls[0][1]?.body).toBe('{"kind":"text","text":"hi","deliver":{"to":"01JF0000000000000000THNKPD","mode":"folder","root":"inbox","sub":""}}');
    unmount();
    composer();
    expect(toButton()).toHaveTextContent(/^To: thinkpad › inbox$/);
  });

  test("until the devices are known it reads To: Feed, then the kept choice", () => {
    localStorage.setItem("drop.to", JSON.stringify({ kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "folder", root: "inbox" }));
    const { rerender, ...props } = composer({ devices: null });
    expect(toButton()).toHaveTextContent(/^To: Feed$/);
    rerender(<Composer limits={props.limits} signedOut={false} onSent={props.onSent} devices={DEVICES} wide />);
    expect(toButton()).toHaveTextContent(/^To: thinkpad › inbox$/);
  });

  test("picked files go with deliver too", async () => {
    const posted: unknown[] = [];
    serve(async (path, init) => {
      if (path === "/blobs/check") return json(200, { present: JSON.parse(init.body as string).sha256 });
      posted.push(JSON.parse(init.body as string));
      return json(201, item({ kind: "file" }));
    });
    const { onSent } = composer();
    pick("thinkpad", "inbox");
    fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["a"], "a.txt")] } });
    await vi.waitFor(() => expect(onSent).toHaveBeenCalled());
    expect(posted).toEqual([expect.objectContaining({ kind: "file", deliver: TO_INBOX })]);
  });

  describe("the picker in the composer", () => {
    test("opens above its button even with no room above, and is the composer's (titled Send to, with Feed)", () => {
      // The popover's top is above the window: on a card it would flip below; in the composer, below is off-screen.
      vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(0, -200, 300, 400));
      composer();
      fireEvent.click(toButton());
      const picker = screen.getByRole("dialog", { name: "Send to" });
      expect(picker).toHaveClass("picker-popover");
      expect(picker).not.toHaveClass("picker-below");
      expect(within(picker).getByRole("button", { name: "Feed" })).toHaveAttribute("aria-current", "true");
      expect(toButton()).toHaveAttribute("aria-expanded", "true");
    });

    test("keeps its keyboard behaviour: focus on the current choice, Escape closes it and gives the focus back", () => {
      composer();
      toButton().focus();
      fireEvent.click(toButton());
      const picker = screen.getByRole("dialog", { name: "Send to" });
      expect(within(picker).getByRole("button", { name: "Feed" })).toHaveFocus();
      fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(toButton()).toHaveFocus();
    });

    test("a pick closes it and gives the focus back to the button", () => {
      composer();
      toButton().focus();
      fireEvent.click(toButton());
      pickIn("lark-server", "downloads");
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(toButton()).toHaveTextContent(/^To: lark-server › downloads$/);
      expect(toButton()).toHaveFocus();
    });

    function pickIn(machine: string, root: string) {
      const picker = screen.getByRole("dialog", { name: "Send to" });
      fireEvent.click(within(within(picker).getByRole("group", { name: new RegExp(`^${machine} `) })).getByRole("button", { name: root }));
    }

    test("a held Enter on the To: button opens it once", () => {
      composer();
      expect(fireEvent.keyDown(toButton(), { key: "Enter", repeat: true })).toBe(false);
    });
  });

  // Final fix wave, C1: where a dropped or pasted file goes is shown before and after.
  describe("where a drop goes", () => {
    const files = { types: ["Files"] };

    test("on the feed: a strip above the composer names the To:, and no window overlay", () => {
      composer();
      pick("thinkpad", "inbox");
      fireEvent.dragEnter(window, { dataTransfer: files });
      const strip = document.querySelector(".drop-strip");
      expect(strip).toHaveTextContent(/^Drop to send\. To: thinkpad › inbox$/);
      expect(document.querySelector(".composer")?.contains(strip ?? null)).toBe(true);
      expect(document.querySelector(".drop-overlay")).toBeNull();
      fireEvent.dragLeave(window, { dataTransfer: files });
      expect(document.querySelector(".drop-strip")).toBeNull();
    });

    test("off the feed (the composer hidden): the window overlay names the To:", () => {
      localStorage.setItem("drop.to", JSON.stringify({ kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "folder", root: "downloads" }));
      render(
        <div hidden>
          <Composer limits={LIMITS} signedOut={false} onSent={vi.fn()} devices={DEVICES} />
        </div>,
      );
      fireEvent.dragEnter(window, { dataTransfer: files });
      expect(document.querySelector(".drop-overlay")).toHaveTextContent(/^Drop to send\. To: thinkpad › downloads$/);
      expect(document.querySelector(".drop-strip")).toBeNull();
    });

    test("the pending card of a send to a machine names where it goes; one to the feed does not", () => {
      serve(hangUntilAborted);
      composer();
      fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["a"], "a.txt")] } });
      expect(screen.getByTestId("pending-card")).not.toHaveTextContent("To:");
      pick("thinkpad", "inbox");
      fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["b"], "b.txt")] } });
      const cards = screen.getAllByTestId("pending-card");
      expect(cards).toHaveLength(2);
      expect(cards[1]).toHaveTextContent("To: thinkpad › inbox");
      // Cancelled, so the uploads stop here and do not reach the next test's fetch.
      for (const card of cards) fireEvent.click(within(card).getByRole("button", { name: "Cancel" }));
    });
  });

  describe("Send: one request per press", () => {
    test("two Enters before it re-renders send once; while in flight Send is aria-disabled and keeps the focus", () => {
      const f = serve(() => new Promise<Response>(() => {}));
      composer();
      fireEvent.change(box(), { target: { value: "hi" } });
      const send = screen.getByRole("button", { name: "Send" });
      send.focus();
      act(() => {
        send.click();
        send.click();
      });
      expect(f).toHaveBeenCalledTimes(1);
      expect(send).toHaveAttribute("aria-disabled", "true");
      expect(send).not.toBeDisabled();
      expect(send).toHaveFocus();
      fireEvent.keyDown(box(), { key: "Enter" });
      expect(f).toHaveBeenCalledTimes(1);
    });

    test("a held Enter in the text field sends once", async () => {
      let answer: (r: Response) => void = () => {};
      const f = serve(() => new Promise<Response>((r) => (answer = r)));
      composer();
      fireEvent.change(box(), { target: { value: "hi" } });
      fireEvent.keyDown(box(), { key: "Enter" });
      expect(fireEvent.keyDown(box(), { key: "Enter", repeat: true })).toBe(false);
      await act(async () => answer(json(201, item())));
      // The field still holds the text when a late repeat arrives after the answer: still nothing.
      fireEvent.change(box(), { target: { value: "hi again" } });
      expect(fireEvent.keyDown(box(), { key: "Enter", repeat: true })).toBe(false);
      expect(f).toHaveBeenCalledTimes(1);
    });

    test("a held Enter or Space on Send presses nothing", () => {
      composer();
      const send = screen.getByRole("button", { name: "Send" });
      expect(fireEvent.keyDown(send, { key: "Enter", repeat: true })).toBe(false);
      expect(fireEvent.keyDown(send, { key: " ", repeat: true })).toBe(false);
    });

    test("an empty field: Send is aria-disabled, not disabled, and sends nothing", () => {
      const f = serve(async () => json(201, item()));
      composer();
      const send = screen.getByRole("button", { name: "Send" });
      expect(send).toHaveAttribute("aria-disabled", "true");
      expect(send).not.toBeDisabled();
      fireEvent.click(send);
      expect(f).not.toHaveBeenCalled();
    });

    test("a send that never answers is given up after 20 seconds with a sentence; the text stays", async () => {
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
      serve(hangUntilAborted);
      composer();
      fireEvent.change(box(), { target: { value: "hi" } });
      fireEvent.keyDown(box(), { key: "Enter" });
      await act(() => vi.advanceTimersByTimeAsync(20_000));
      expect(screen.getByRole("alert")).toHaveTextContent("The Drop server took too long to answer. If nothing changes here, try again.");
      expect(box()).toHaveValue("hi");
      expect(screen.getByRole("button", { name: "Send" })).not.toHaveAttribute("aria-disabled");
    });
  });

  describe("a refused deliver says why in deliveryErrorText's words, and nothing is sent twice", () => {
    const gone = () => json(422, { error: { code: "bad_target", message: "No such machine.", machines: ["lark-server"] } });

    test("a text", async () => {
      const f = serve(async () => gone());
      composer();
      pick("thinkpad", "inbox");
      fireEvent.change(box(), { target: { value: "hi" } });
      fireEvent.keyDown(box(), { key: "Enter" });
      expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't send: thinkpad is no longer one of your machines.");
      expect(box()).toHaveValue("hi");
      expect(f).toHaveBeenCalledTimes(1);
    });

    test("files: the pending card says it", async () => {
      serve(async (path, init) => {
        if (path === "/blobs/check") return json(200, { present: JSON.parse(init.body as string).sha256 });
        return gone();
      });
      composer();
      pick("thinkpad", "inbox");
      fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["a"], "a.txt")] } });
      expect(await within(screen.getByTestId("pending-card")).findByRole("alert")).toHaveTextContent(
        "Couldn't send: thinkpad is no longer one of your machines.",
      );
    });
  });

  // Final fix wave, C7: the item request went out and the connection dropped before an answer.
  describe("a dropped connection on a send to a machine says it may have been sent", () => {
    const LOST =
      "The connection dropped before the Drop server answered, so it may have been sent. If it is not in the feed, try again.";

    test("a text", async () => {
      const f = serve(async () => {
        throw new TypeError("Failed to fetch");
      });
      composer();
      pick("thinkpad", "inbox");
      fireEvent.change(box(), { target: { value: "hi" } });
      fireEvent.keyDown(box(), { key: "Enter" });
      expect(await screen.findByRole("alert")).toHaveTextContent(LOST);
      expect(box()).toHaveValue("hi");
      expect(f).toHaveBeenCalledTimes(1);
    });

    test("files: the pending card says it, and the item is not posted again", async () => {
      const f = serve(async (path, init) => {
        if (path === "/blobs/check") return json(200, { present: JSON.parse(init.body as string).sha256 });
        throw new TypeError("Failed to fetch");
      });
      composer();
      pick("thinkpad", "inbox");
      fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["a"], "a.txt")] } });
      expect(await within(screen.getByTestId("pending-card")).findByRole("alert")).toHaveTextContent(LOST);
      expect(f.mock.calls.filter(([url]) => String(url).endsWith("/items"))).toHaveLength(1);
    });

    test("a text to the feed keeps M1's words", async () => {
      serve(async () => {
        throw new TypeError("Failed to fetch");
      });
      composer();
      fireEvent.change(box(), { target: { value: "hi" } });
      fireEvent.keyDown(box(), { key: "Enter" });
      expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't send: can't reach the Drop server.");
    });
  });

  describe("sendDropped and setTarget, for the machine list and the machine page", () => {
    const toThinkpad: Target = { kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "folder", root: "inbox" };

    function withHandle(over: Partial<Parameters<typeof Composer>[0]> = {}) {
      const handle: { current: ComposerApi | null } = { current: null };
      const props = composer({ handle, ...over });
      return { handle, ...props };
    }

    function serveItems() {
      const posted: { kind: string; entries: { path: string }[]; deliver?: unknown }[] = [];
      serve(async (path, init) => {
        if (path === "/blobs/check") return json(200, { present: JSON.parse(init.body as string).sha256 });
        posted.push(JSON.parse(init.body as string));
        return json(201, item({ id: `I${posted.length}` }));
      });
      return posted;
    }

    /** A drop as `DataTransfer` gives it, of files a folder picker or a desktop would list. */
    const dropOf = (files: File[]) => ({ items: [], files, types: ["Files"] }) as unknown as DataTransfer;

    test("several files dropped on a machine are one item delivered to it; the composer's own choice is unchanged", async () => {
      const posted = serveItems();
      const onFiles = vi.fn();
      const { handle, onSent } = withHandle({ onFiles });
      act(() => handle.current?.sendDropped(dropOf([new File(["a"], "a.txt"), new File(["b"], "b.txt")]), toThinkpad));
      expect(onFiles).toHaveBeenCalledOnce();
      await vi.waitFor(() => expect(onSent).toHaveBeenCalledTimes(1));
      expect(posted).toEqual([expect.objectContaining({ kind: "files", deliver: TO_INBOX })]);
      expect(posted[0].entries.map((e) => e.path)).toEqual(["a.txt", "b.txt"]);
      expect(toButton()).toHaveTextContent(/^To: Feed$/);
    });

    test("two folders dropped on a machine are two items, each delivered to it: none is left out", async () => {
      const posted = serveItems();
      const { handle, onSent } = withHandle();
      act(() =>
        handle.current?.sendDropped(
          dropOf([inFolder("p/a.txt", new File(["a"], "a.txt")), inFolder("q/b.txt", new File(["b"], "b.txt")), new File(["c"], "c.txt")]),
          toThinkpad,
        ),
      );
      await vi.waitFor(() => expect(onSent).toHaveBeenCalledTimes(3));
      expect(posted).toHaveLength(3);
      for (const body of posted) expect(body.deliver).toEqual(TO_INBOX);
      expect(posted.map((b) => b.entries.map((e) => e.path)).flat().sort()).toEqual(["c.txt", "p/a.txt", "q/b.txt"]);
    });

    test("setTarget changes the To: button and is kept", () => {
      const { handle, unmount } = withHandle();
      act(() => handle.current?.setTarget(toThinkpad));
      expect(toButton()).toHaveTextContent(/^To: thinkpad › inbox$/);
      unmount();
      composer();
      expect(toButton()).toHaveTextContent(/^To: thinkpad › inbox$/);
    });

    test("files dropped on the window go to the composer's choice", async () => {
      const posted = serveItems();
      const { onSent } = composer();
      pick("thinkpad", "inbox");
      const dataTransfer = dropOf([new File(["a"], "a.txt")]);
      fireEvent.dragEnter(window, { dataTransfer });
      fireEvent.drop(window, { dataTransfer });
      await vi.waitFor(() => expect(onSent).toHaveBeenCalledTimes(1));
      expect(posted).toEqual([expect.objectContaining({ deliver: TO_INBOX })]);
    });
  });

  describe("the choice belongs to this tab: storage is read once, then the choice lives in the page", () => {
    const LARK_INBOX: Target = { kind: "machine", id: LARK.id, name: "lark-server", mode: "folder", root: "inbox" };
    const status = () => screen.queryByText(/is no longer available/);

    async function sendHi(f: ReturnType<typeof serve>) {
      fireEvent.change(box(), { target: { value: "hi" } });
      fireEvent.keyDown(box(), { key: "Enter" });
      await vi.waitFor(() => expect(f).toHaveBeenCalledTimes(1));
      return JSON.parse(f.mock.calls[0][1]?.body as string) as { deliver?: unknown };
    }

    test("another tab's choice, written after this composer loaded, changes neither its label nor what it sends", async () => {
      const f = serve(async () => json(201, item()));
      const { refetch } = composer();
      pick("thinkpad", "inbox");
      act(() => {
        localStorage.setItem("drop.to", JSON.stringify(LARK_INBOX));
        window.dispatchEvent(new StorageEvent("storage", { key: "drop.to", newValue: JSON.stringify(LARK_INBOX) }));
      });
      refetch([...DEVICES]);
      expect(toButton()).toHaveTextContent(/^To: thinkpad › inbox$/);
      expect((await sendHi(f)).deliver).toEqual(TO_INBOX);
    });

    test("a pick whose storage write throws stays for the life of the page", () => {
      vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
        throw new DOMException("Full.", "QuotaExceededError");
      });
      const { refetch } = composer();
      pick("thinkpad", "inbox");
      refetch([...DEVICES]);
      refetch([LARK, THINKPAD]);
      expect(toButton()).toHaveTextContent(/^To: thinkpad › inbox$/);
    });

    test("the devices fetched again with the same machine keep the pick, under the name they give now", () => {
      const { refetch } = composer();
      pick("thinkpad", "inbox");
      refetch([{ ...THINKPAD, name: "thinkpad-2" }, LARK]);
      expect(toButton()).toHaveTextContent(/^To: thinkpad-2 › inbox$/);
      expect(status()).toBeNull();
    });

    test("a choice made before the devices are known is not replaced by what storage holds when they arrive", () => {
      const handle: { current: ComposerApi | null } = { current: null };
      const { refetch } = composer({ devices: null, handle });
      act(() => handle.current?.setTarget({ kind: "machine", id: THINKPAD.id, name: "thinkpad", mode: "folder", root: "inbox" }));
      localStorage.setItem("drop.to", JSON.stringify(LARK_INBOX)); // another tab, meanwhile
      refetch(DEVICES);
      expect(toButton()).toHaveTextContent(/^To: thinkpad › inbox$/);
    });

    test("what is sent is what the label said at the press, even when the choice changes in that same moment", async () => {
      const f = serve(async () => json(201, item()));
      const handle: { current: ComposerApi | null } = { current: null };
      composer({ handle });
      pick("thinkpad", "inbox");
      fireEvent.change(box(), { target: { value: "hi" } });
      expect(toButton()).toHaveTextContent(/^To: thinkpad › inbox$/);
      act(() => {
        handle.current?.setTarget(LARK_INBOX);
        fireEvent.keyDown(box(), { key: "Enter" });
      });
      await vi.waitFor(() => expect(f).toHaveBeenCalledTimes(1));
      expect(JSON.parse(f.mock.calls[0][1]?.body as string).deliver).toEqual(TO_INBOX);
      expect(toButton()).toHaveTextContent(/^To: lark-server › inbox$/);
    });

    test("the machine gone from a later list: back to the feed, said once and politely", async () => {
      const f = serve(async () => json(201, item()));
      const { refetch } = composer();
      pick("thinkpad", "inbox");
      refetch([LARK]);
      expect(toButton()).toHaveTextContent(/^To: Feed$/);
      const said = screen.getByText("thinkpad › inbox is no longer available. Sending to the feed.");
      expect(said).toHaveAttribute("role", "status");
      refetch([LARK]);
      expect(screen.getAllByText(/is no longer available/)).toHaveLength(1);
      // The next send clears it, and goes to the feed.
      expect((await sendHi(f)).deliver).toBeUndefined();
      expect(status()).toBeNull();
    });

    test("the folder gone from the machine's agent: back to the feed, said; the next pick clears it", () => {
      const { refetch } = composer();
      pick("thinkpad", "inbox");
      const agent = { version: "0.3.0", platform: "linux", runs_as: "systemd" as const, home: "/h", roots: [{ alias: "music", path: "/h/M", configured: "~/M" }] };
      refetch([{ ...THINKPAD, agent }, LARK]);
      expect(toButton()).toHaveTextContent(/^To: Feed$/);
      expect(screen.getByText("thinkpad › inbox is no longer available. Sending to the feed.")).toHaveAttribute("role", "status");
      pick("lark-server", "inbox");
      expect(status()).toBeNull();
    });

    test("a kept choice already gone when the page loads says nothing: the label never showed it", () => {
      localStorage.setItem("drop.to", JSON.stringify(LARK_INBOX));
      composer({ devices: [THINKPAD] });
      expect(toButton()).toHaveTextContent(/^To: Feed$/);
      expect(status()).toBeNull();
    });
  });
});

describe("card drags are not file drops", () => {
  test("a window drag carrying only application/x-drop-item shows no drop strip", () => {
    render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} />);
    fireEvent.dragEnter(window, { dataTransfer: { types: ["application/x-drop-item"] } });
    expect(screen.queryByText(/^Drop to send\./)).toBeNull();
    fireEvent.dragEnter(window, { dataTransfer: { types: ["Files"] } });
    expect(screen.getByText(/^Drop to send\./)).toBeInTheDocument();
  });

  test("a card's picture dragged in Chrome carries Files as well as the item: still no strip, nothing sent", () => {
    const f = serve(async () => json(500, {}));
    startCardDrag("01JF8Z3Q4X5Y6Z7A8B9C0D1E2F"); // the card's dragstart, in this tab
    render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} />);
    const dataTransfer = { types: ["application/x-drop-item", "Files"], items: [], files: [new File(["x"], "pic.png")] };
    fireEvent.dragEnter(window, { dataTransfer });
    expect(screen.queryByText(/^Drop to send\./)).toBeNull();
    fireEvent.drop(window, { dataTransfer });
    expect(f).not.toHaveBeenCalled();
    expect(screen.queryByTestId("pending-card")).toBeNull();
    endCardDrag();
  });

  test("a drop that a machine row stopped still takes the strip away", () => {
    render(<Composer limits={LIMITS} signedOut={false} onSent={() => {}} />);
    fireEvent.dragEnter(window, { dataTransfer: { types: ["Files"] } });
    expect(screen.getByText(/^Drop to send\./)).toBeInTheDocument();
    const row = document.createElement("a");
    document.body.append(row);
    row.addEventListener("drop", (e) => e.stopPropagation());
    fireEvent.drop(row, { dataTransfer: { types: ["Files"], items: [], files: [] } });
    expect(screen.queryByText(/^Drop to send\./)).toBeNull();
    row.remove();
  });
});
